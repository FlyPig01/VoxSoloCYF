"""Run the headless worker on a private Windows named pipe."""

import argparse
import logging
from multiprocessing.connection import Listener
from pathlib import Path
import os
import sys
from threading import Event, Lock, Thread

from voxsolo.shared.paths import model_files
from voxsolo.shared.protocol import receive_message, send_message

log = logging.getLogger("voxsolo.worker")
BLOCK_LENGTHS = (160, 200, 250)


class Worker:
    def __init__(self, root, audio, connection):
        self.root = root
        self.audio = audio
        self.connection = connection
        self.send_lock = Lock()
        self.cancelled = Event()
        self.job = None
        self.session = None
        self.samples = {}
        self.engine = None
        self.engine_block_ms = None

    def send(self, message):
        with self.send_lock:
            send_message(self.connection, message)

    def emit(self, event, data):
        try:
            self.send({"event": event, "data": data})
        except (EOFError, OSError):
            self.cancelled.set()

    def status(self, state, message):
        self.emit("status", {"state": state, "message": message, "has_preview": bool(self.samples)})

    def get_engine(self, block_ms, pitch):
        from voxsolo.backend.engines.rvc import RvcEngine

        if block_ms not in BLOCK_LENGTHS:
            raise ValueError(f"不支持的分块长度 {block_ms}")
        if self.engine_block_ms != block_ms:
            self.engine = None
            self.engine_block_ms = None
            files = model_files(self.root)
            self.engine = RvcEngine(files.base, files.voice, files.index, block_ms=block_ms, pitch=pitch)
            self.engine_block_ms = block_ms
        self.engine.set_pitch(pitch)
        self.engine.warmup()
        return self.engine

    @staticmethod
    def get_pitch(args):
        pitch = args.get("pitch", 0)
        if type(pitch) is not int or not -24 <= pitch <= 24:
            raise ValueError("音高须为 -24 到 +24 之间的整数")
        return pitch

    def live(self, args):
        from voxsolo.backend.session.live import LiveSession

        mode = args["mode"]
        cable = self.audio.devices()["cable"]
        output = args["output"]
        monitor = args.get("monitor")
        if mode == "cable":
            if cable is None or output != cable:
                raise ValueError("请选择 VB-CABLE 的 CABLE Input 输出设备")
        elif mode == "headphones":
            self.require_physical_output(output)
            monitor = None
        else:
            raise ValueError("未知的输出模式")
        if monitor is not None:
            self.require_physical_output(monitor)
        block_ms = args.get("block_ms", 250)
        engine = self.get_engine(block_ms, self.get_pitch(args))
        if self.cancelled.is_set():
            return
        self.session = LiveSession(self.audio, engine, block_ms, self.cancelled, self.emit)
        try:
            self.session.run(args["input"], output, monitor, lambda: self.status("running", "实时转换中"))
        finally:
            self.session = None

    def require_physical_output(self, device):
        outputs = self.audio.devices()["outputs"]
        chosen = next((entry for entry in outputs if entry["id"] == device), None)
        if chosen is None or chosen["name"].upper().startswith("CABLE"):
            raise ValueError("请选择耳机或扬声器作为本地试听设备")

    def record(self, args):
        from voxsolo.backend.session import preview

        block_ms = args.get("block_ms", 250)
        engine = self.get_engine(block_ms, self.get_pitch(args))
        if self.cancelled.is_set():
            return
        self.status("recording", "正在录音，请说话")
        original = preview.record(self.audio, args["input"], self.cancelled)
        if not self.cancelled.is_set() and len(original):
            self.status("loading", "正在转换试听录音")
            converted = preview.convert(original, engine, block_ms, self.cancelled)
            if converted is not None:
                self.samples = {"original": original, "converted": converted}

    def play(self, args):
        from voxsolo.backend.session import preview

        self.require_physical_output(args["output"])
        preview.play(self.audio, args["output"], self.samples[args["kind"]], self.cancelled)

    def background(self, action, args, state, message):
        if self.job is not None and self.job.is_alive():
            raise RuntimeError("当前会话正在使用音频设备，请先停止")
        self.cancelled.clear()
        self.status(state, message)

        def run():
            try:
                action(args)
            except Exception as exc:
                log.exception("Audio task failed")
                self.emit("error", {"message": str(exc)})
                self.status("error", str(exc))
            else:
                self.status("idle", "试听已就绪" if self.samples else "就绪")
            finally:
                self.emit("levels", {"input": 0.0, "output": 0.0})

        self.job = Thread(target=run, name="voxsolo-audio", daemon=True)
        self.job.start()

    def dispatch(self, operation, args):
        if operation == "list_devices":
            return self.audio.devices()
        if operation == "start":
            self.background(self.live, args, "loading", "正在加载音色并预热 GPU")
        elif operation == "record":
            self.background(self.record, args, "loading", "正在准备录音")
        elif operation == "play":
            if args.get("kind") not in self.samples:
                raise ValueError("请先录制一段试听")
            self.background(self.play, args, "playing", "正在播放试听")
        elif operation in ("stop", "shutdown"):
            self.cancelled.set()
        elif operation == "pitch":
            pitch = self.get_pitch(args)
            if self.session is not None:
                self.session.pitch = pitch
        elif operation == "save":
            from voxsolo.backend.session import preview

            if not self.samples:
                raise ValueError("请先录制一段试听")
            return {"path": preview.save(self.root / "data" / "recordings", self.samples)}
        else:
            raise ValueError(f"未知命令 {operation}")
        return {}

    def run(self):
        self.status("idle", "就绪")
        try:
            while True:
                request = receive_message(self.connection)
                request_id = request.get("id")
                operation = request.get("op")
                args = request.get("args", {})
                try:
                    if type(request_id) is not int or not isinstance(args, dict):
                        raise ValueError("命令格式错误")
                    result = self.dispatch(operation, args)
                    self.send({"id": request_id, "ok": True, "result": result})
                except (KeyError, ValueError, RuntimeError, OSError) as exc:
                    self.send({"id": request_id, "ok": False, "error": str(exc)})
                if operation == "shutdown":
                    break
        except (EOFError, BrokenPipeError, ConnectionResetError):
            pass
        finally:
            self.cancelled.set()
            if self.job:
                self.job.join(timeout=5)


def main():
    import multiprocessing

    multiprocessing.freeze_support()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--pipe")
    parser.add_argument("--list-devices", action="store_true")
    parser.add_argument("--test-input", type=Path, help="Inject a fixed WAV at real-time speed for cable tests")
    args = parser.parse_args()
    root = args.root.resolve()
    if not getattr(sys, "frozen", False):
        sys.path.insert(0, str(root / ".work" / "phase1" / "rvc"))
    cache = root / "data" / "cache"
    for name, subfolder in (("HF_HOME", "huggingface"), ("TORCH_HOME", "torch"),
                            ("NUMBA_CACHE_DIR", "numba"), ("TEMP", "tmp"), ("TMP", "tmp")):
        target = cache / subfolder
        target.mkdir(parents=True, exist_ok=True)
        os.environ[name] = str(target)
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ.setdefault("RVC_CUDA_GRAPH", "0")
    log_dir = root / "data" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    from logging.handlers import RotatingFileHandler

    logging.basicConfig(level=logging.INFO, handlers=[RotatingFileHandler(
        log_dir / "worker.log", maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8")],
        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    from voxsolo.backend.audio.wasapi import WasapiAudio

    audio = WasapiAudio()
    if args.list_devices:
        import json

        print(json.dumps(audio.devices()))
        return 0
    if not args.pipe or not args.pipe.startswith("\\\\.\\pipe\\voxsolo-"):
        parser.error("A local VoxSolo named pipe is required")
    authkey = bytes.fromhex(os.environ.pop("VOXSOLO_PIPE_KEY", ""))
    if len(authkey) < 16:
        parser.error("Missing per-launch IPC key")
    if args.test_input is not None:
        from voxsolo.backend.audio.fixture import FixtureAudio

        audio = FixtureAudio(audio, args.test_input)
    with Listener(args.pipe, family="AF_PIPE", authkey=authkey) as listener:
        with listener.accept() as connection:
            Worker(root, audio, connection).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
