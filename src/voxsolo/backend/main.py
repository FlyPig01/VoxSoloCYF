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
from tempfile import TemporaryDirectory
from threading import Event, RLock, Thread
from time import monotonic
import uuid

from voxsolo.backend.control import Outbox
from voxsolo.shared.engine_routes import ENGINE_NAMES, route_name
from voxsolo.shared.errors import user_error_message
from voxsolo.shared.file_pitch import FilePitch
from voxsolo.shared.protocol import receive_message
from voxsolo.shared.runtime_env import PYTHON_UTF8_ENV
from voxsolo.backend.reference_voices import DEFAULT_VOICE, voice_catalog

log = logging.getLogger("voxsolo.worker")
CAPABILITIES = {"home": True, "voices": True, "diagnostics": True,
                "virtual_microphone_setup": True, "calibration": False,
                "import_voice": True, "voice_import": True, "voice_manage": True,
                "live_conversion": True, "file_conversion": True}
ENGINES = {mode: names["gpu"] for mode, names in ENGINE_NAMES.items()}
FILE_OPERATIONS = {"convert_file", "play_file", "export_file"}


class WorkerState(StrEnum):
    IDLE = "idle"
    PREPARING = "preparing"
    RUNNING = "running"
    CANCELLING = "cancelling"
    STOPPING = "stopping"
    ERROR = "error"


_WORKER_TRANSITIONS = {
    WorkerState.IDLE: {WorkerState.IDLE, WorkerState.PREPARING, WorkerState.ERROR},
    WorkerState.PREPARING: {WorkerState.PREPARING, WorkerState.RUNNING, WorkerState.CANCELLING,
                            WorkerState.STOPPING, WorkerState.IDLE, WorkerState.ERROR},
    WorkerState.RUNNING: {WorkerState.RUNNING, WorkerState.PREPARING, WorkerState.STOPPING,
                          WorkerState.IDLE, WorkerState.ERROR},
    WorkerState.CANCELLING: {WorkerState.CANCELLING, WorkerState.IDLE, WorkerState.ERROR},
    WorkerState.STOPPING: {WorkerState.STOPPING, WorkerState.IDLE, WorkerState.ERROR},
    WorkerState.ERROR: {WorkerState.ERROR, WorkerState.IDLE, WorkerState.PREPARING},
}


class Worker:
    def __init__(self, root, audio, connection, *, guard=None, session_id=None):
        self.root, self.audio, self.connection = root, audio, connection
        self.guard = guard
        self.session_id = session_id or uuid.uuid4().hex
        self.cancelled = Event()
        self.disconnected = Event()
        self.job = self.session = None
        self.live_engine = self.live_voice = self.file_engine = None
        self.live_device = self.file_device = None
        self.ptt_engine = None
        self.gpu_reason = None
        self.voices = None
        self.converted_audio = None
        self.converted_voice_id = None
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
            self.emit("status", {"state": next_state.value, "message": message,
                                  "operation": self.active_operation})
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

    def gpu_unavailable_reason(self):
        if self.gpu_reason is None:
            try:
                import torch
                available = torch.cuda.is_available()
            except (ImportError, OSError, RuntimeError):
                log.exception("Could not initialize GPU support")
                self.gpu_reason = "显卡驱动或推理组件无法加载"
            else:
                self.gpu_reason = "" if available else "未检测到可用的 NVIDIA GPU 或驱动"
        return self.gpu_reason

    def compute_device(self, mode, requested):
        if not isinstance(requested, str) or requested not in ENGINE_NAMES[mode]:
            raise ValueError("请选择 CPU 或 GPU。")
        reason = self.gpu_unavailable_reason() if requested == "gpu" else ""
        if reason:
            self.fallback_to_cpu(mode, reason)
            return "cpu"
        return requested

    def fallback_to_cpu(self, mode, reason, *, retryable=False):
        if not self.cancelled.is_set():
            self.send({"event": "compute_fallback", "session_id": self.session_id,
                       "data": {"mode": mode, "reason": reason, "retryable": retryable}}, reliable=True)

    def hello(self, args):
        from voxsolo.shared.release import runtime_identity
        identity = runtime_identity(self.root)
        expected = args.get("build_id")
        if expected is not None and (not isinstance(expected, str) or expected != identity["build_id"]):
            raise ValueError("界面与声音引擎版本不匹配，请使用同一完整软件目录")
        requested_version = args.get("protocol_version")
        if requested_version is not None and (type(requested_version) is not int or requested_version != identity["protocol_version"]):
            raise ValueError("界面与声音引擎协议不兼容，请更新完整软件")
        self.voices = voice_catalog(self.root)
        reason = self.gpu_unavailable_reason()
        self.hello_complete = True
        if self.guard is not None:
            self.guard.disarm()
        return {**identity, "session_id": self.session_id, "sample_rate": 48000,
                "engine": "meanvc2-seedvc", "engines": dict(ENGINES),
                 "capabilities": dict(CAPABILITIES), "voices": self.public_voices(),
                 "gpu_unavailable_reason": reason}

    def public_voices(self):
        from voxsolo.backend.engines.meanvc2 import MeanVcPaths

        can_prepare = MeanVcPaths.for_app(self.root).can_prepare_speaker()
        return [{**voice.public(), "cpu": voice.speaker is not None or can_prepare, "gpu": True}
                for voice in self.voices.values()]

    def get_voice(self, voice_id):
        if self.voices is None:
            self.voices = voice_catalog(self.root)
        if not isinstance(voice_id, str) or voice_id not in self.voices:
            raise ValueError("所选音色不可用，请检查本地音色文件或重新选择音色")
        return self.voices[voice_id]

    def import_voice(self, args):
        from voxsolo.backend.engines.meanvc2 import MeanVcPaths, prepare_speaker
        from voxsolo.backend.reference_voices import install_reference

        paths = MeanVcPaths.for_app(self.root)
        can_prepare = paths.can_prepare_speaker()
        feature_pending = not can_prepare

        def prepare(reference, output):
            nonlocal feature_pending
            try:
                prepare_speaker(paths, reference, output)
            except Exception:
                log.exception("Could not prepare the imported CPU voice feature")
                output.unlink(missing_ok=True)
                feature_pending = True

        message = "正在导入音色并生成 CPU 特征" if can_prepare else "正在导入参考录音"
        with self.stage("voice_import", message, timeout=120):
            try:
                imported = install_reference(self.root, self.file_path(args), self.cancelled,
                                             prepare_speaker=prepare if can_prepare else None)
            except OSError as error:
                raise ValueError("无法读取或保存音色文件，请检查文件权限和磁盘空间。") from error
        if imported:
            self.voices = voice_catalog(self.root)
            self.emit("voices_imported", {"selected": imported, "voices": self.public_voices(),
                                          "cpu_feature_pending": feature_pending})

    def update_reference(self, operation, args):
        from voxsolo.backend.reference_voices import delete_reference, rename_reference

        with self.state_lock:
            if self.job is not None:
                raise RuntimeError("请先停止变声或试听，再管理音色。")
            voice_id = args.get("voice_id")
            try:
                if operation == "rename_voice":
                    rename_reference(self.root, voice_id, args.get("name"))
                else:
                    delete_reference(self.root, voice_id)
            except OSError as error:
                raise ValueError("无法修改音色库，请检查软件数据目录的写入权限后重试。") from error

            self.voices = voice_catalog(self.root)
            if self.live_voice is not None and self.live_voice.id == voice_id:
                if voice_id in self.voices:
                    self.live_voice = self.voices[voice_id]
                else:
                    self.release_live_engine()
            if voice_id not in self.voices and self.converted_voice_id == voice_id:
                self.converted_audio = self.converted_voice_id = None
            return {"voices": self.public_voices()}

    def cpu_speaker(self, voice):
        if voice.speaker is not None and not voice.imported:
            return voice.speaker
        from voxsolo.backend.engines.meanvc2 import MeanVcPaths, prepare_speaker, speaker_is_valid

        target = voice.reference.with_name("speaker.npy") if voice.imported else None
        if target is not None and speaker_is_valid(target):
            return target

        paths = MeanVcPaths.for_app(self.root)
        if not paths.can_prepare_speaker():
            raise ValueError("缺少 CPU 音色提取组件，请使用完整发行包，或选择内置音色或 GPU。")
        if self.cancelled.is_set():
            return None
        if target is None:
            from hashlib import file_digest

            with voice.reference.open("rb") as source:
                key = file_digest(source, "sha256").hexdigest()
            target = self.root / "data/cache/meanvc2-speakers" / f"{key}.npy"
            if speaker_is_valid(target):
                return target
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with self.stage("warmup", "正在生成 CPU 音色特征", timeout=120):
                with TemporaryDirectory(dir=target.parent, prefix=".speaker-") as temporary:
                    staged = Path(temporary) / target.name
                    prepare_speaker(paths, voice.reference, staged)
                    if self.cancelled.is_set():
                        return None
                    staged.replace(target)
        except Exception as error:
            raise ValueError("无法生成 CPU 音色特征。请重试或暂用 GPU，并在问题持续时导出诊断报告。") from error
        return target

    def release_live_engine(self):
        if self.live_engine is not None:
            self.live_engine.unload()
        self.live_engine = self.live_voice = self.live_device = None

    def release_file_engine(self):
        if self.file_engine is not None:
            self.file_engine.unload()
        self.file_engine = self.file_device = None

    def release_ptt_engine(self):
        if self.ptt_engine is not None:
            self.ptt_engine.unload()
        self.ptt_engine = None

    def get_live_engine(self, voice_id):
        from voxsolo.backend.engines.meanvc2 import MeanVcEngine, MeanVcPaths

        voice = self.get_voice(voice_id)
        if self.cancelled.is_set():
            return None
        self.release_file_engine()
        if self.live_voice != voice or self.live_device != "cpu":
            self.release_live_engine()
            speaker = self.cpu_speaker(voice)
            if speaker is None:
                return None
            self.live_engine = MeanVcEngine(
                MeanVcPaths.for_app(self.root, model="120ms"), speaker, device="cpu",
                # A single 120 ms synthesis block cannot satisfy this threshold.
                output_prime_ms=150, steps=3, waveform_suppression=True,
            )
            self.live_voice = voice
            self.live_device = "cpu"
        with self.stage("warmup", "正在准备实时声音引擎", timeout=120):
            if not self.live_engine.warmup(self.cancelled):
                self.live_engine.restore_threads()
                return None
            self.live_engine.reset()
        return self.live_engine

    def device(self, value, kind, *, physical=False):
        if type(value) is not int or value < 0:
            raise ValueError("请选择有效的音频设备")
        devices = self.audio.devices()[kind + "s"]
        chosen = next((entry for entry in devices if entry["id"] == value), None)
        if chosen is None:
            raise ValueError("所选音频设备已断开，请刷新设备列表")
        if physical and (chosen.get("virtual") or chosen["name"].upper().startswith("CABLE")):
            raise ValueError("请选择实体麦克风或耳机，不能使用虚拟音频线")
        return chosen

    def validate_start(self, args):
        if args.get("mode") != "cable":
            raise ValueError("实时变声需要使用虚拟麦克风")
        input_device = self.device(args.get("input"), "input", physical=True)
        cable = self.audio.devices()["cable"]
        if cable is None:
            raise ValueError("未检测到完整的 VB-CABLE 设备，请检查 Windows 声音设置")
        output = args.get("output")
        if type(output) is not int or output != cable:
            raise ValueError("虚拟麦克风设备已变化，请刷新设备列表后重试")
        monitor = args.get("monitor")
        if monitor is not None:
            self.device(monitor, "output", physical=True)
        return input_device

    def prepare_live(self, args):
        return self.get_live_engine(args.get("voice_id", DEFAULT_VOICE)), "cpu"

    @staticmethod
    def gpu_execution_error(error):
        return isinstance(error, RuntimeError) and any(marker in str(error).casefold() for marker in (
            "cuda", "cudnn", "cublas", "cusolver", "gpu", "out of memory",
        ))

    def live(self, args):
        self.validate_start(args)
        device = self.compute_device("live", args.get("compute_device", "cpu"))
        if device == "gpu":
            self.run_ptt(args, device)
            return
        self.run_live(args, self.get_live_engine(args.get("voice_id", DEFAULT_VOICE)))

    def prepare_ptt_engine(self):
        from voxsolo.backend.engines.seed_vc_small import SeedVcSmallEngine, SeedVcSmallPaths

        if self.cancelled.is_set():
            return None
        if self.ptt_engine is None:
            self.release_file_engine()
            self.release_live_engine()
            self.ptt_engine = SeedVcSmallEngine(SeedVcSmallPaths.for_app(self.root))
        with self.stage("model_load", "正在加载 GPU 实时模型", timeout=180):
            if not self.ptt_engine.warmup(self.cancelled):
                self.ptt_engine.unload()
                self.ptt_engine = None
                return None
        return self.ptt_engine

    def run_ptt(self, args, device):
        from contextlib import nullcontext

        from voxsolo.backend.audio.wasapi import RATE
        from voxsolo.backend.ptt_key import PttKey
        from voxsolo.backend.session.ptt import PttSession
        from voxsolo.backend.vrchat_osc import VrchatOsc

        voice = self.get_voice(args.get("voice_id", DEFAULT_VOICE))
        key_label = PttKey(args.get("ptt_key", "F8")).label
        engine = self.prepare_ptt_engine()
        if engine is None:
            return
        osc = None
        try:
            candidate = VrchatOsc()
            candidate.__enter__()
            osc = candidate
        except Exception:
            log.info("VRChat OSC is unavailable; GPU PTT will output to CABLE only", exc_info=True)
        try:
            reference = voice.reference

            def convert(pcm):
                with self.stage("ptt_convert", "正在转换本次发言", timeout=180):
                    def progress(_fraction):
                        if self.guard is not None:
                            self.guard.arm("ptt_convert", 180)
                    return engine.convert(
                        pcm, RATE, reference, self.cancelled, progress, pitch=FilePitch(),
                    )

            # One "start" owns a continuous PTT session.  Each utterance opens
            # its own capture/listener, then returns to waiting for the next
            # press; the engine and OSC connection stay alive.
            while not self.cancelled.is_set():
                key = PttKey(args.get("ptt_key", "F8"))
                self.session = PttSession(self.audio, convert, self.cancelled, self.emit)
                try:
                    self.session.run(
                        args["input"], args["output"], args.get("monitor"),
                        lambda: self.status("running", f"按住 {key_label} 发言"),
                        osc=nullcontext(osc) if osc is not None else None, key=key,
                    )
                except InterruptedError:
                    if not self.cancelled.is_set():
                        raise
                finally:
                    self.session = None
                if self.cancelled.is_set():
                    break
                self.status("running", f"按住 {key_label} 发言")
        finally:
            if osc is not None:
                osc.__exit__(None, None, None)

    def run_live(self, args, engine):
        from voxsolo.backend.session.live import LiveSession

        if engine is None or self.cancelled.is_set():
            return
        self.session = LiveSession(self.audio, engine, engine.block_ms, self.cancelled, self.emit)

        def ready():
            if self.guard is not None:
                self.guard.disarm()
            self.status("running", "实时变声中")

        try:
            with self.stage("audio_session", "正在启动音频设备"):
                if self.guard is not None:
                    self.guard.arm("audio_device_start", 15)
                self.session.run(args["input"], args["output"], args.get("monitor"), ready)
        finally:
            if self.guard is not None:
                self.guard.disarm()
            restore = getattr(engine, "restore_threads", None)
            if callable(restore):
                restore()
            self.session = None

    def warmup(self, args):
        engine, _ = self.prepare_live(args)
        if engine is not None:
            engine.restore_threads()

    def file_event(self, operation, phase, **data):
        self.send({"event": "file_conversion", "session_id": self.session_id,
                   "data": {"operation": operation, "phase": phase, **data}}, reliable=True)

    @staticmethod
    def file_path(args):
        value = args.get("path")
        if not isinstance(value, str) or not value or "\0" in value or not Path(value).is_absolute():
            raise ValueError("请选择有效的本地音频文件路径")
        return Path(value)

    def convert_file(self, args):
        import numpy as np

        from voxsolo.backend.audio.wasapi import RATE
        from voxsolo.backend.session.file_conversion import ConvertedAudio, read_source_audio

        operation = "convert_file"
        path = self.file_path(args)
        pitch = FilePitch.from_args(args)
        voice = self.get_voice(args.get("voice_id", DEFAULT_VOICE))
        if (self.converted_audio is not None and
                (self.converted_audio.source != path.resolve() or self.converted_voice_id != voice.id)):
            self.converted_audio = None
            self.converted_voice_id = None
        self.file_event(operation, "loading", progress=0.0)
        with self.stage("file_read", "正在读取音频", timeout=120):
            source = read_source_audio(path, RATE, self.cancelled)
        if source is None or self.cancelled.is_set():
            self.file_event(operation, "cancelled")
            return

        self.release_live_engine()
        device = self.compute_device("file", args.get("compute_device", "gpu"))
        pcm, device = self.run_file_conversion(source, voice, device, pitch)
        if pcm is None or self.cancelled.is_set():
            self.file_event(operation, "cancelled")
            return
        peak = float(np.max(np.abs(pcm)))
        if peak > 0.99:
            pcm = pcm * (0.99 / peak)
        pcm.setflags(write=False)
        with self.state_lock:
            if self.cancelled.is_set():
                self.file_event(operation, "cancelled")
                return
            self.converted_audio = ConvertedAudio(source.source, pcm, source.sample_rate)
            self.converted_voice_id = voice.id
            settings = {}
            if device == "gpu":
                settings = {"pitch_mode": pitch.mode, "pitch_tenths": pitch.tenths if pitch.mode == "manual" else 0}
                if pitch.mode == "auto":
                    auto_tenths = getattr(self.file_engine, "last_pitch_tenths", None)
                    if type(auto_tenths) is int:
                        settings["pitch_auto_tenths"] = auto_tenths
            self.file_event(operation, "ready", progress=1.0, engine=route_name("file", device),
                            voice_id=voice.id, **settings)

    def run_file_conversion(self, source, voice, device, pitch: FilePitch):
        if device == "gpu":
            try:
                ready = self.prepare_file_engine(device)
            except (ImportError, OSError, RuntimeError, ValueError):
                if self.cancelled.is_set():
                    return None, device
                log.exception("GPU file warmup failed")
                self.fallback_to_cpu("file", "GPU 文件引擎无法启动")
            else:
                if not ready:
                    return None, device
                try:
                    return self.convert_with_engine(source, voice, pitch=pitch), device
                except RuntimeError as error:
                    if self.cancelled.is_set() or not self.gpu_execution_error(error):
                        raise
                    log.exception("GPU file conversion failed")
                    self.fallback_to_cpu("file", "GPU 文件推理中断")
            device = "cpu"
            self.file_event("convert_file", "loading", progress=0.0)
        if self.prepare_file_engine(device):
            return self.convert_with_engine(source, voice), device
        return None, device

    def prepare_file_engine(self, device):
        if self.cancelled.is_set():
            return False
        self.release_ptt_engine()
        if self.file_device != device:
            self.release_file_engine()
            if device == "gpu":
                from voxsolo.backend.engines.seed_vc import SeedVcEngine, SeedVcPaths

                self.file_engine = SeedVcEngine(SeedVcPaths.for_app(self.root))
            else:
                from voxsolo.backend.engines.meanvc2 import MeanVcPaths
                from voxsolo.backend.engines.meanvc2_file import MeanVcFileEngine

                self.file_engine = MeanVcFileEngine(
                    MeanVcPaths.for_app(self.root, "120ms"), steps=4, fricative_repair=True,
                )
            self.file_device = device
        with self.stage("model_load", "正在加载文件变声模型", timeout=180):
            return self.file_engine.warmup(self.cancelled)

    def convert_with_engine(self, source, voice, *, pitch: FilePitch | None = None):
        reference = voice.reference if pitch is not None else self.cpu_speaker(voice)
        if reference is None:
            return None

        def progress(fraction):
            if self.guard is not None:
                self.guard.arm("file_convert", 180)
            self.file_event("convert_file", "converting", progress=fraction)

        self.file_event("convert_file", "converting", progress=0.0)
        with self.stage("file_convert", "正在变声", timeout=180):
            options = {"pitch": pitch} if pitch is not None else {}
            return self.file_engine.convert(source.pcm, source.sample_rate, reference, self.cancelled, progress, **options)

    def play_file(self, args):
        from voxsolo.backend.audio.wasapi import RATE
        from voxsolo.backend.session.file_conversion import play_audio, read_source_audio

        kind = args.get("kind")
        device = self.device(args.get("output"), "output", physical=True)
        if kind == "original":
            with self.stage("file_read", "正在读取原声", timeout=120):
                audio = read_source_audio(self.file_path(args), RATE, self.cancelled)
        else:
            audio = self.converted_audio
        if audio is not None and not self.cancelled.is_set():
            self.file_event("play_file", "playing", kind=kind)
            with self.stage("file_play", "正在试听音频"):
                play_audio(self.audio, device["id"], audio, self.cancelled)
        self.file_event("play_file", "stopped", kind=kind)

    def export_file(self, args):
        from voxsolo.backend.session.file_conversion import export_audio

        with self.stage("file_export", "正在导出音频", timeout=120):
            target = export_audio(self.converted_audio, self.file_path(args), overwrite=args.get("overwrite") is True)
        self.file_event("export_file", "saved", file_name=target.name)

    def background(self, action, args, state, message, *, operation):
        def run():
            try:
                from voxsolo.backend.audio.wasapi import com_apartment

                # WASAPI COM initialization must belong to this exact job thread.
                with com_apartment():
                    action(args)
            except Exception as error:
                log.exception("Audio task failed session=%s", self.session_id)
                error_message = user_error_message(error)
                if type(error).__module__.startswith("sounddevice"):
                    error_message = "无法启动所选音频设备，请检查设备连接、采样率和独占占用；详细信息已写入日志"
                if operation in FILE_OPERATIONS:
                    self.file_event(operation, "error", error=error_message)
                else:
                    self.emit("error", {"message": error_message, "stage": self.timeline[-1]["stage"] if self.timeline else "audio"})
                final_state, final_message = WorkerState.ERROR, error_message
            else:
                if self.last_stats:
                    self.send({"event": "stats", "data": dict(self.last_stats), "session_id": self.session_id}, reliable=True)
                final_state, final_message = WorkerState.IDLE, "就绪"
            with self.state_lock:
                if self.stop_requested_at is not None:
                    elapsed_ms = round((monotonic() - self.stop_requested_at) * 1000, 2)
                    log.info("session=%s stop_to_release_ms=%.2f", self.session_id, elapsed_ms)
                    self.timeline.append({"stage": "stop_release", "elapsed_ms": elapsed_ms})
                    self.stop_requested_at = None
                self.active_operation = ""
                self.job = None
                self.emit("levels", {"input": 0.0, "output": 0.0})
                self.status(final_state, final_message)

        with self.state_lock:
            if self.job is not None:
                raise RuntimeError("当前会话正在使用音频设备，请先停止")
            self.cancelled.clear()
            self.active_operation = operation
            self.stop_requested_at = None
            self.status(state, message)
            self.job = Thread(target=run, name="voxsolo-audio", daemon=True)
            self.job.start()

    def diagnostics(self):
        from voxsolo.shared.release import runtime_identity
        return {"session_id": self.session_id, "identity": runtime_identity(self.root),
                "timeline": list(self.timeline), "stats": dict(self.last_stats),
                "voice_id": self.live_voice.id if self.live_voice is not None else None, "engines": dict(ENGINES),
                "control": {"sent": self.outbox.sent, "coalesced": self.outbox.coalesced,
                            "queued": len(self.outbox.controls)}, "worker_pid": os.getpid()}

    def test_virtual_microphone(self, _):
        with self.stage("virtual_microphone_test", "正在测试虚拟麦克风", timeout=12):
            result = self.audio.test_virtual_microphone(self.cancelled)
        if result is not None:
            self.emit("virtual_microphone_test", result)

    def install_virtual_microphone(self, _):
        from voxsolo.backend.audio.vendor_cable import install_cable

        with self.stage("virtual_microphone_install", "正在准备驱动安装"):
            result = install_cable(self.cancelled)
        self.emit("virtual_microphone_install", result)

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
        if operation in ("rename_voice", "delete_voice"):
            return self.update_reference(operation, args)
        if operation == "test_virtual_microphone":
            self.background(self.test_virtual_microphone, args, "preparing", "正在测试虚拟麦克风", operation=operation)
            return {}
        if operation == "install_virtual_microphone":
            self.background(self.install_virtual_microphone, args, "preparing", "正在准备驱动安装", operation=operation)
            return {}
        if operation == "start":
            if args.get("source", "converted") != "converted":
                raise ValueError("虚拟麦克风仅支持变声输出。")
            self.get_voice(args.get("voice_id", DEFAULT_VOICE))
            self.background(self.live, args, "preparing", "正在准备实时变声", operation=operation)
        elif operation == "warmup":
            self.get_voice(args.get("voice_id", DEFAULT_VOICE))
            self.background(self.warmup, args, "preparing", "正在预热声音引擎", operation=operation)
        elif operation == "import_voice":
            self.background(self.import_voice, args, "preparing", "正在导入音色", operation=operation)
        elif operation == "convert_file":
            self.file_path(args)
            self.get_voice(args.get("voice_id", DEFAULT_VOICE))
            self.background(self.convert_file, args, "preparing", "正在准备音频变声", operation=operation)
        elif operation == "play_file":
            kind = args.get("kind")
            if kind == "original":
                self.file_path(args)
            elif kind != "converted" or self.converted_audio is None:
                raise ValueError("请先完成音频变声")
            self.background(self.play_file, args, "preparing", "正在准备试听", operation=operation)
        elif operation == "export_file":
            if self.converted_audio is None:
                raise ValueError("请先完成音频变声")
            self.file_path(args)
            self.background(self.export_file, args, "preparing", "正在导出音频", operation=operation)
        elif operation == "stop":
            with self.state_lock:
                if self.job is None:
                    return {}
                self.cancelled.set()
                if self.current_state not in (WorkerState.STOPPING, WorkerState.CANCELLING):
                    self.stop_requested_at = monotonic()
                    cancelling = self.current_state == WorkerState.PREPARING
                    self.status("cancelling" if cancelling else "stopping",
                                "正在取消启动" if cancelling else "正在停止")
        elif operation == "shutdown":
            self.cancelled.set()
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
            job = self.job
            if job is not None:
                job.join(timeout=5)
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
    parser.add_argument("--check-default-input", action="store_true")
    parser.add_argument("--test-input", type=Path, help="Inject a paced public WAV only for acceptance tests")
    args = parser.parse_args()
    root = args.root.expanduser().resolve()
    if not root.is_dir():
        parser.error("Application root must be an existing directory")
    if args.check_default_input:
        from voxsolo.backend.audio.windows_endpoints import default_input_check
        return default_input_check()
    if not 3 <= args.startup_timeout <= 180:
        parser.error("Startup timeout must be between 3 and 180 seconds")
    session_id = args.session_id or uuid.uuid4().hex
    if len(session_id) > 64 or any(character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for character in session_id):
        parser.error("Invalid session identifier")
    if not getattr(sys, "frozen", False):
        for location in (".work/seed-vc-probe/site-packages", ".work/meanvc2-probe/deps"):
            if (root / location).is_dir():
                sys.path.append(str(root / location))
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
