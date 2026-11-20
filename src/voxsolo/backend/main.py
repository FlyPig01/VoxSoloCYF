"""Headless audio worker with bounded IPC and monitored process lifetime."""

import argparse
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
from enum import StrEnum
import json
import logging
from multiprocessing import AuthenticationError
import os
from pathlib import Path
import sys
from threading import Event, RLock, Thread
from time import monotonic
import uuid

from voxsolo.backend.control import Outbox
from voxsolo.shared.paths import model_files
from voxsolo.shared.protocol import receive_message
from voxsolo.shared.errors import user_error_message
from voxsolo.shared.runtime_env import PYTHON_UTF8_ENV

log = logging.getLogger("voxsolo.worker")
BLOCK_LENGTHS = (160, 200, 250)
CAPABILITIES = {"home": True, "voices": True, "preview": True, "diagnostics": True,
                "voice_preview": True, "import_voice": False, "voice_import": False,
                "file_conversion": False, "training": False}


class WorkerState(StrEnum):
    IDLE = "idle"
    LOADING = "loading"
    PREPARING = "preparing"
    RUNNING = "running"
    CANCELLING = "cancelling"
    STOPPING = "stopping"
    RECORDING = "recording"
    PLAYING = "playing"
    ERROR = "error"


_WORKER_TRANSITIONS = {
    WorkerState.IDLE: {WorkerState.IDLE, WorkerState.LOADING, WorkerState.PREPARING,
                       WorkerState.RECORDING, WorkerState.PLAYING, WorkerState.ERROR},
    WorkerState.LOADING: {WorkerState.LOADING, WorkerState.IDLE, WorkerState.RECORDING,
                          WorkerState.CANCELLING, WorkerState.STOPPING, WorkerState.ERROR},
    WorkerState.PREPARING: {WorkerState.PREPARING, WorkerState.RUNNING, WorkerState.CANCELLING,
                            WorkerState.STOPPING, WorkerState.IDLE, WorkerState.ERROR},
    WorkerState.RUNNING: {WorkerState.RUNNING, WorkerState.STOPPING, WorkerState.IDLE, WorkerState.ERROR},
    WorkerState.CANCELLING: {WorkerState.CANCELLING, WorkerState.IDLE, WorkerState.ERROR},
    WorkerState.STOPPING: {WorkerState.STOPPING, WorkerState.IDLE, WorkerState.ERROR},
    WorkerState.RECORDING: {WorkerState.RECORDING, WorkerState.LOADING, WorkerState.STOPPING,
                            WorkerState.IDLE, WorkerState.ERROR},
    WorkerState.PLAYING: {WorkerState.PLAYING, WorkerState.STOPPING, WorkerState.IDLE, WorkerState.ERROR},
    WorkerState.ERROR: {WorkerState.ERROR, WorkerState.IDLE, WorkerState.LOADING, WorkerState.PREPARING},
}


class Worker:
    def __init__(self, root, audio, connection, *, guard=None, session_id=None):
        self.root, self.audio, self.connection = root, audio, connection
        self.guard = guard
        self.session_id = session_id or uuid.uuid4().hex
        self.cancelled = Event()
        self.disconnected = Event()
        self.job = self.session = self.engine = None
        self.samples = {}
        self.engine_block_ms = None
        self.engine_warmed = False
        self.active_operation = ""
        self.current_state = WorkerState.IDLE
        self.state_lock = RLock()
        self.stop_requested_at = None
        self.hello_complete = False
        self.timeline = deque(maxlen=100)
        self.last_stats = {}
        self.outbox = Outbox(connection, self.abort)
        self.outbox.start()
        if guard is not None:
            guard.abort = self.abort

    def abort(self):
        self.cancelled.set()
        self.disconnected.set()

    def send(self, message, *, reliable=False):
        self.outbox.put(message, reliable=reliable)

    def emit(self, event, data):
        if event == "stats":
            self.last_stats = dict(data)
        self.send({"event": event, "data": data, "session_id": self.session_id})

    def status(self, state, message):
        next_state = WorkerState(state)
        with self.state_lock:
            if next_state not in _WORKER_TRANSITIONS[self.current_state]:
                log.warning("session=%s rejected state transition %s -> %s", self.session_id,
                            self.current_state.value, next_state.value)
                return False
            self.current_state = next_state
        self.emit("status", {"state": next_state.value, "message": message, "has_preview": bool(self.samples),
                              "operation": self.active_operation,
                              "preview_duration": len(self.samples.get("original", ())) / 48000})
        return True

    @contextmanager
    def stage(self, name, message, *, timeout=None):
        started = monotonic()
        record = {"stage": name, "started_utc": datetime.now(timezone.utc).isoformat(),
                  "session_id": self.session_id, "status": "running"}
        self.timeline.append(record)
        log.info("stage_started session=%s stage=%s", self.session_id, name)
        self.emit("stage", {**record, "message": message})
        if self.guard is not None and timeout is not None:
            self.guard.arm(name, timeout)
        try:
            yield
        except Exception as error:
            record.update(status="failed", error=str(error))
            raise
        else:
            record["status"] = "complete"
        finally:
            record["elapsed_ms"] = round((monotonic() - started) * 1000, 2)
            log.info("stage_finished session=%s %s", self.session_id, record)
            if self.guard is not None and timeout is not None:
                self.guard.disarm()
            self.emit("stage", dict(record))

    def hello(self, args):
        from voxsolo.shared.release import runtime_identity
        identity = runtime_identity(self.root)
        expected = args.get("build_id")
        if expected is not None and (not isinstance(expected, str) or expected != identity["build_id"]):
            raise ValueError("界面与声音引擎版本不匹配，请使用同一完整软件目录")
        requested_version = args.get("protocol_version")
        if requested_version is not None and (type(requested_version) is not int or requested_version != identity["protocol_version"]):
            raise ValueError("界面与声音引擎协议不兼容，请更新完整软件")
        self.hello_complete = True
        if self.guard is not None:
            self.guard.disarm()
        return {**identity, "session_id": self.session_id, "block_ms": list(BLOCK_LENGTHS),
                "supported_block_ms": list(BLOCK_LENGTHS), "sample_rate": 48000,
                "engine": "rvc-v2-cuda", "capabilities": dict(CAPABILITIES)}

    def get_engine(self, block_ms, pitch):
        from voxsolo.backend.engines.rvc import RvcEngine
        if self.engine_block_ms != block_ms:
            self.engine = None
            self.engine_block_ms = None
            self.engine_warmed = False
            files = model_files(self.root)
            with self.stage("model_load", "正在加载本地音色", timeout=120):
                self.engine = RvcEngine(files.base, files.voice, files.index, block_ms=block_ms, pitch=pitch)
                self.engine_block_ms = block_ms
        self.engine.set_pitch(pitch)
        if not self.engine_warmed:
            with self.stage("warmup", "正在预热声音引擎", timeout=60):
                self.engine.warmup()
            self.engine_warmed = True
        else:
            self.engine.reset()
        return self.engine

    @staticmethod
    def get_pitch(args):
        pitch = args.get("pitch", 0)
        if type(pitch) is not int or not -24 <= pitch <= 24:
            raise ValueError("音高须为 -24 到 +24 之间的整数")
        return pitch

    @staticmethod
    def get_block(args):
        block = args.get("block_ms", 250)
        if type(block) is not int or block not in BLOCK_LENGTHS:
            raise ValueError("请选择支持的分块长度：160、200 或 250 ms")
        return block

    def device(self, value, kind, *, physical=False):
        if type(value) is not int or value < 0:
            raise ValueError("请选择有效的音频设备")
        devices = self.audio.devices()[kind + "s"]
        chosen = next((entry for entry in devices if entry["id"] == value), None)
        if chosen is None:
            raise ValueError("所选音频设备已断开，请刷新设备列表")
        if physical and chosen["name"].upper().startswith("CABLE"):
            raise ValueError("请选择实体麦克风或耳机，不能使用虚拟音频线")
        return chosen

    def validate_start(self, args):
        mode = args.get("mode")
        if mode not in ("cable", "headphones"):
            raise ValueError("未知的输出模式")
        self.get_block(args)
        self.get_pitch(args)
        self.device(args.get("input"), "input", physical=True)
        output = args.get("output")
        self.device(output, "output", physical=mode == "headphones")
        if mode == "cable" and output != self.audio.devices()["cable"]:
            raise ValueError("请选择 VB-CABLE 的 CABLE Input 输出设备")
        monitor = args.get("monitor")
        if monitor is not None:
            self.device(monitor, "output", physical=True)

    def live(self, args):
        from voxsolo.backend.session.live import LiveSession
        self.validate_start(args)
        engine = self.get_engine(self.get_block(args), self.get_pitch(args))
        if self.cancelled.is_set():
            return
        self.session = LiveSession(self.audio, engine, self.get_block(args), self.cancelled, self.emit)

        def ready():
            if self.guard is not None:
                self.guard.disarm()
            self.status("running", "实时转换中")

        try:
            with self.stage("audio_session", "正在启动音频设备"):
                if self.guard is not None:
                    self.guard.arm("audio_device_start", 15)
                self.session.run(args["input"], args["output"],
                                 args.get("monitor") if args["mode"] == "cable" else None,
                                 ready)
        finally:
            if self.guard is not None:
                self.guard.disarm()
            self.session = None

    def record(self, args):
        from voxsolo.backend.session import preview
        self.get_block(args)
        self.get_pitch(args)
        self.device(args.get("input"), "input", physical=True)
        engine = self.get_engine(self.get_block(args), self.get_pitch(args))
        if self.cancelled.is_set():
            return
        with self.stage("preview_record", "正在录制最多五秒试听", timeout=15):
            self.status("recording", "正在录音，请说话")
            original = preview.record(self.audio, args["input"], self.cancelled)
        if not self.cancelled.is_set() and len(original):
            self.status("loading", "正在转换试听录音")
            with self.stage("preview_convert", "正在转换试听录音", timeout=60):
                converted = preview.convert(original, engine, self.get_block(args), self.cancelled)
            if converted is not None and not self.cancelled.is_set():
                self.samples = {"original": original, "converted": converted}

    def play(self, args):
        from voxsolo.backend.session import preview
        self.device(args.get("output"), "output", physical=True)
        with self.stage("preview_play", "正在播放试听", timeout=15):
            preview.play(self.audio, args["output"], self.samples[args["kind"]], self.cancelled)

    def background(self, action, args, state, message, *, operation, clear_preview=False):
        if self.job is not None and self.job.is_alive():
            raise RuntimeError("当前会话正在使用音频设备，请先停止")
        if clear_preview:
            self.samples.clear()
        self.cancelled.clear()
        self.active_operation = operation
        self.stop_requested_at = None
        self.status(state, message)

        def run():
            from voxsolo.backend.audio.wasapi import com_apartment
            try:
                # WASAPI COM initialization must belong to this exact job thread.
                with com_apartment():
                    action(args)
            except Exception as error:
                log.exception("Audio task failed session=%s", self.session_id)
                message = user_error_message(error)
                if type(error).__module__.startswith("sounddevice"):
                    message = "无法启动所选音频设备，请检查设备连接、采样率和独占占用；详细信息已写入日志"
                self.emit("error", {"message": message, "stage": self.timeline[-1]["stage"] if self.timeline else "audio"})
                self.active_operation = ""
                self.status("error", message)
            else:
                if self.last_stats:
                    self.send({"event": "stats", "data": dict(self.last_stats), "session_id": self.session_id}, reliable=True)
                self.active_operation = ""
                self.status("idle", "试听已就绪" if self.samples else "就绪")
            finally:
                if self.stop_requested_at is not None:
                    elapsed_ms = round((monotonic() - self.stop_requested_at) * 1000, 2)
                    log.info("session=%s stop_to_release_ms=%.2f", self.session_id, elapsed_ms)
                    self.timeline.append({"stage": "stop_release", "elapsed_ms": elapsed_ms})
                    self.stop_requested_at = None
                self.active_operation = ""
                self.emit("levels", {"input": 0.0, "output": 0.0})

        self.job = Thread(target=run, name="voxsolo-audio", daemon=True)
        self.job.start()

    def diagnostics(self):
        from voxsolo.shared.release import runtime_identity
        return {"session_id": self.session_id, "identity": runtime_identity(self.root),
                "timeline": list(self.timeline), "stats": dict(self.last_stats),
                "control": {"sent": self.outbox.sent, "coalesced": self.outbox.coalesced,
                            "queued": len(self.outbox.controls)}, "worker_pid": os.getpid()}

    def dispatch(self, operation, args):
        if operation == "hello":
            return self.hello(args)
        if getattr(sys, "frozen", False) and not self.hello_complete:
            raise ValueError("声音引擎尚未完成版本握手")
        if not self.hello_complete and self.guard is not None:
            # Source-only compatibility for the original acceptance script.
            self.guard.disarm()
        if operation == "list_devices":
            with self.stage("devices", "正在检查音频设备"):
                return self.audio.devices()
        if operation == "diagnostics":
            return self.diagnostics()
        if operation == "start":
            self.background(self.live, args, "preparing", "正在加载音色并预热 GPU", operation="start")
        elif operation == "record":
            self.background(self.record, args, "loading", "正在准备录音", operation="record", clear_preview=True)
        elif operation == "play":
            if args.get("kind") not in ("original", "converted") or args["kind"] not in self.samples:
                raise ValueError("请先录制一段试听，再选择原声或变声播放")
            self.background(self.play, args, "playing", "正在播放试听", operation="play")
        elif operation == "stop":
            if self.job is not None and self.job.is_alive():
                if self.current_state not in ("stopping", "cancelling"):
                    self.stop_requested_at = monotonic()
                    self.cancelled.set()
                    cancelling = self.active_operation == "start" and self.current_state == "preparing"
                    self.status("cancelling" if cancelling else "stopping",
                                "正在取消启动" if cancelling else "正在停止")
            else:
                self.cancelled.set()
        elif operation == "shutdown":
            self.cancelled.set()
        elif operation == "pitch":
            pitch = self.get_pitch(args)
            if self.session is not None:
                self.session.pitch = pitch
        elif operation == "save":
            from voxsolo.backend.session import preview
            if self.job is not None and self.job.is_alive():
                raise RuntimeError("请先停止录音或播放，再保存试听")
            if not self.samples:
                raise ValueError("请先录制一段试听")
            with self.stage("preview_save", "正在保存试听"):
                return {"path": preview.save(self.root / "data/recordings", self.samples)}
        else:
            raise ValueError(f"未知命令 {operation}")
        return {}

    def run(self):
        self.status("idle", "就绪")
        try:
            while not self.disconnected.is_set():
                if self.outbox.blocked():
                    log.error("UI stopped reading control messages; stopping audio session=%s", self.session_id)
                    self.abort()
                    break
                if not self.connection.poll(0.2):
                    continue
                request = receive_message(self.connection)
                request_id, operation, args = request.get("id"), request.get("op"), request.get("args", {})
                try:
                    if type(request_id) is not int or not 0 <= request_id <= 2**53 or not isinstance(args, dict):
                        raise ValueError("命令格式错误")
                    if not isinstance(operation, str) or len(operation) > 32:
                        raise ValueError("命令名称无效")
                    result = self.dispatch(operation, args)
                    self.send({"id": request_id, "ok": True, "result": result})
                except (KeyError, TypeError, ValueError, RuntimeError, OSError) as error:
                    log.warning("Command rejected session=%s op=%r error=%s", self.session_id, operation, error)
                    self.send({"id": request_id, "ok": False, "error": user_error_message(error)})
                if operation == "shutdown":
                    break
        except (OSError, EOFError, ValueError, UnicodeError):
            log.info("Control connection ended session=%s", self.session_id)
        finally:
            if self.guard is not None:
                self.guard.arm("audio_shutdown", 8)
            self.cancelled.set()
            if self.job:
                self.job.join(timeout=5)
            self.samples.clear()
            self.outbox.close()


def main():
    import multiprocessing
    multiprocessing.freeze_support()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--pipe")
    parser.add_argument("--parent-pid", type=int, default=os.getppid())
    parser.add_argument("--session-id", default=None)
    parser.add_argument("--startup-timeout", type=float, default=35)
    parser.add_argument("--list-devices", action="store_true")
    parser.add_argument("--test-input", type=Path, help="Inject a paced public WAV only for acceptance tests")
    args = parser.parse_args()
    root = args.root.expanduser().resolve()
    if not root.is_dir():
        parser.error("Application root must be an existing directory")
    if not 3 <= args.startup_timeout <= 180:
        parser.error("Startup timeout must be between 3 and 180 seconds")
    session_id = args.session_id or uuid.uuid4().hex
    if len(session_id) > 64 or any(character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for character in session_id):
        parser.error("Invalid session identifier")
    if not getattr(sys, "frozen", False):
        sys.path.insert(0, str(root / ".work/phase1/rvc"))
    cache = root / "data/cache/worker"
    for name, suffix in (("HF_HOME", "huggingface"), ("TORCH_HOME", "torch"),
                         ("NUMBA_CACHE_DIR", "numba"), ("XDG_CACHE_HOME", "xdg"),
                         ("CUDA_CACHE_PATH", "cuda"), ("TRITON_CACHE_DIR", "triton"),
                         ("TEMP", "tmp/" + session_id), ("TMP", "tmp/" + session_id)):
        target = cache / suffix
        target.mkdir(parents=True, exist_ok=True)
        os.environ[name] = str(target)
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ.update(PYTHON_UTF8_ENV)
    os.environ.setdefault("RVC_CUDA_GRAPH", "0")
    os.environ.setdefault("OMP_NUM_THREADS", "4")
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    from logging.handlers import RotatingFileHandler
    log_dir = root / "data/logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, handlers=[RotatingFileHandler(
        log_dir / "worker.log", maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8")],
        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    log.info("Worker starting pid=%s parent=%s session=%s", os.getpid(), args.parent_pid, session_id)
    guard = None
    if not args.list_devices:
        if not args.pipe or not args.pipe.startswith("\\\\.\\pipe\\voxsolo-"):
            parser.error("A local VoxSolo named pipe is required")
        try:
            authkey = bytes.fromhex(os.environ.pop("VOXSOLO_PIPE_KEY", ""))
        except ValueError:
            parser.error("Invalid per-launch IPC key")
        if len(authkey) != 32:
            parser.error("Missing per-launch IPC key")
        from voxsolo.backend.lifecycle import ParentGuard
        guard = ParentGuard(args.parent_pid, args.startup_timeout)
        guard.start()
    try:
        from voxsolo.backend.audio.wasapi import WasapiAudio
        audio = WasapiAudio()
        if args.list_devices:
            devices = json.dumps(audio.devices(), ensure_ascii=False, indent=2) + "\n"
            if sys.stdout is not None:
                print(devices, end="")
            else:
                directory = root / "data/reports"
                directory.mkdir(parents=True, exist_ok=True)
                (directory / "devices.json").write_text(devices, encoding="utf-8")
            return 0
        if args.test_input is not None:
            from voxsolo.backend.audio.fixture import FixtureAudio
            audio = FixtureAudio(audio, args.test_input)
        from voxsolo.backend.secure_pipe import CurrentUserPipeListener
        with CurrentUserPipeListener(args.pipe, authkey=authkey) as listener:
            with listener.accept() as connection:
                Worker(root, audio, connection, guard=guard, session_id=session_id).run()
        return 0
    except (AuthenticationError, ImportError, ValueError, OSError):
        log.exception("Worker startup or authentication failed session=%s", session_id)
        return 2
    finally:
        if guard is not None:
            guard.close()


if __name__ == "__main__":
    raise SystemExit(main())
