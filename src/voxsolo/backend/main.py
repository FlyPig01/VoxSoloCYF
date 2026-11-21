"""Headless audio worker with bounded IPC and monitored process lifetime."""

import argparse
from collections import deque
from contextlib import contextmanager
from dataclasses import asdict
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

from voxsolo.backend.calibration_session import CalibrationStore, PROMPTS, capture_clips, play_preview, profile_key
from voxsolo.backend.control import Outbox
from voxsolo.shared.errors import user_error_message
from voxsolo.shared.protocol import receive_message
from voxsolo.shared.runtime_env import PYTHON_UTF8_ENV
from voxsolo.shared.voices import DEFAULT_VOICE, voice_catalog

log = logging.getLogger("voxsolo.worker")
BLOCK_LENGTHS = (160, 200, 250)
CAPABILITIES = {"home": True, "voices": True, "diagnostics": True,
                "virtual_microphone_setup": True,
                "calibration": True,
                "live_sources": True,
                "import_voice": True, "voice_import": True,
                "file_conversion": True, "training": False}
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
    WorkerState.RUNNING: {WorkerState.RUNNING, WorkerState.STOPPING, WorkerState.IDLE, WorkerState.ERROR},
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
        self.job = self.session = self.engine = None
        self.pending_source = None
        self.engine_block_ms = None
        self.engine_voice = None
        self.engine_config = None
        self.engine_warmed = False
        self.voices = None
        self.converted_audio = None
        self.calibration_store = CalibrationStore(root)
        self.calibration_key = None
        self.calibration_candidates = {}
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
        self.hello_complete = True
        if self.guard is not None:
            self.guard.disarm()
        return {**identity, "session_id": self.session_id, "block_ms": list(BLOCK_LENGTHS),
                "supported_block_ms": list(BLOCK_LENGTHS), "sample_rate": 48000,
                "engine": "rvc-v2-cuda", "capabilities": dict(CAPABILITIES),
                "voices": [voice.public() for voice in self.voices.values()],
                "calibration_prompts": list(PROMPTS)}

    def get_voice(self, voice_id):
        if self.voices is None:
            self.voices = voice_catalog(self.root)
        if not isinstance(voice_id, str) or voice_id not in self.voices:
            raise ValueError("所选音色不可用，请检查本地音色文件或重新选择音色")
        return self.voices[voice_id]

    def import_voice(self, args):
        from voxsolo.backend.voice_import import install_voice

        with self.stage("voice_import", "正在检查并导入音色", timeout=120):
            try:
                imported = install_voice(self.root, args.get("model"), args.get("index"), self.cancelled)
            except OSError as error:
                raise ValueError("无法读取或保存音色文件，请检查文件权限和磁盘空间。") from error
        if imported:
            self.voices = voice_catalog(self.root)
            self.emit("voices_imported", {"selected": imported, "voices": [voice.public() for voice in self.voices.values()]})

    @staticmethod
    def create_engine(voice, block_ms, pitch, index_rate, formant, context_ms):
        from voxsolo.backend.engines.rvc import RvcEngine

        files = voice.files
        return RvcEngine(files.base, files.voice, files.index if index_rate else None,
                         block_ms=block_ms, pitch=pitch, index_rate=index_rate,
                         formant=formant, context_ms=context_ms,
                         expected_model_sha256=voice.model_sha256,
                         expected_index_sha256=voice.index_sha256)

    def clear_engine(self):
        self.engine = self.engine_voice = self.engine_block_ms = self.engine_config = None
        self.engine_warmed = False

    def release_live_engine(self):
        if self.engine is None:
            return
        cuda = self.engine.torch.cuda
        self.clear_engine()
        try:
            cuda.empty_cache()
        except RuntimeError:
            log.exception("Could not empty the CUDA allocator after releasing the audio engine")

    def get_engine(self, block_ms, pitch, voice_id=DEFAULT_VOICE, *, profile=None):
        if self.cancelled.is_set():
            return None
        voice = self.get_voice(voice_id)
        if profile is None:
            configuration = (voice.index_rate, 0.0, 1000)
        else:
            pitch = profile.pitch
            configuration = (profile.index_rate, profile.formant, profile.context_ms)
        if (self.engine_voice != voice or self.engine_block_ms != block_ms or
                self.engine_config != configuration):
            self.clear_engine()
            with self.stage("model_load", "正在加载本地音色", timeout=120):
                self.engine = self.create_engine(voice, block_ms, pitch, *configuration)
                self.engine_block_ms = block_ms
                self.engine_voice = voice
                self.engine_config = configuration
        if self.cancelled.is_set():
            return None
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
        if physical and (chosen.get("virtual") or chosen["name"].upper().startswith("CABLE")):
            raise ValueError("请选择实体麦克风或耳机，不能使用虚拟音频线")
        return chosen

    def validate_start(self, args):
        if args.get("mode") != "cable":
            raise ValueError("实时变声需要使用虚拟麦克风")
        self.get_block(args)
        self.get_pitch(args)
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

    def live(self, args):
        from voxsolo.backend.session.live import CONVERTED, LiveSession
        input_device = self.validate_start(args)
        block, pitch = self.get_block(args), self.get_pitch(args)
        voice_id = args.get("voice_id", DEFAULT_VOICE)

        def prepare_engine():
            profile = self.calibration_store.confirmed(profile_key(self.get_voice(voice_id), input_device, block))
            return self.get_engine(block, pitch, voice_id, profile=profile)

        initial_source = self.pending_source or self.get_source(args)
        engine = prepare_engine() if initial_source == CONVERTED else None
        with self.state_lock:
            if self.cancelled.is_set():
                return
            source = self.pending_source or initial_source
            self.session = LiveSession(self.audio, engine, block, self.cancelled, self.emit, source=source,
                                       prepare_engine=prepare_engine, release_engine=self.release_live_engine)
        del engine

        def ready():
            if self.guard is not None:
                self.guard.disarm()
            self.status("running", "正在输出麦克风音频")

        try:
            with self.stage("audio_session", "正在启动音频设备"):
                if self.guard is not None:
                    self.guard.arm("audio_device_start", 15)
                self.session.run(args["input"], args["output"], args.get("monitor"), ready)
        finally:
            if self.guard is not None:
                self.guard.disarm()
            with self.state_lock:
                self.session = self.pending_source = None

    @staticmethod
    def get_source(args, default="converted"):
        from voxsolo.backend.session.live import SOURCES

        source = args.get("source", default)
        if source not in SOURCES:
            raise ValueError("请选择原声或变声")
        return source

    def warmup(self, args):
        block, pitch = self.get_block(args), self.get_pitch(args)
        voice_id = args.get("voice_id", DEFAULT_VOICE)
        profile = None
        if "input" in args:
            device = self.device(args["input"], "input", physical=True)
            profile = self.calibration_store.confirmed(profile_key(self.get_voice(voice_id), device, block))
        self.get_engine(block, pitch, voice_id, profile=profile)

    def clear_calibration(self):
        self.calibration_key = None
        self.calibration_candidates = {}

    def calibrate(self, args):
        from voxsolo.backend.calibration import run_calibration
        from voxsolo.backend.recognition import open_recognizer

        voice = self.get_voice(args.get("voice_id", DEFAULT_VOICE))
        block = self.get_block(args)
        device = self.device(args.get("input"), "input", physical=True)
        with self.stage("calibration_record", "正在录制校准短文", timeout=35):
            clips = capture_clips(self.audio, device["id"], self.cancelled,
                                  lambda prompt: self.emit("calibration_prompt", prompt))
        if clips is None or self.cancelled.is_set():
            self.emit("calibration_result", {"status": "cancelled", "reasons": [], "candidates": []})
            return
        key = profile_key(voice, device, block)
        confirmed = self.calibration_store.confirmed(key)
        pitch = confirmed.pitch if confirmed else (5 if voice.id in ("p231", "maobailing") else self.get_pitch(args))
        index_rate = confirmed.index_rate if confirmed and confirmed.index_rate else voice.index_rate
        if voice.id == "maobailing" and voice.files.index is not None and not index_rate:
            index_rate = 0.6
        self.clear_engine()
        self.emit("calibration_progress", {"done": 0, "total": 0})
        with self.stage("calibration_search", "正在比较变声设置", timeout=360):
            recognize = open_recognizer(self.root)
            def build_trial_engine(config):
                engine = self.create_engine(voice, block, config.pitch, config.index_rate,
                                            config.formant, config.context_ms)
                engine.warmup()
                return engine

            result = run_calibration(
                *clips, build_trial_engine, pitch=pitch, index_rate=index_rate, cancel=self.cancelled, quick=True,
                excluded=self.calibration_store.excluded(key), recognize=recognize,
                progress=lambda done, total: self.emit("calibration_progress", {"done": done, "total": total}),
            )
        with self.state_lock:
            if self.cancelled.is_set():
                self.emit("calibration_result", {"status": "cancelled", "reasons": [], "candidates": []})
                return
            self.calibration_candidates = {candidate.id: candidate for candidate in result.candidates[:2]}
            self.calibration_key = key if self.calibration_candidates else None
            self.emit("calibration_result", {"status": result.status, "reasons": list(result.reasons),
                "candidates": [{"id": candidate_id} for candidate_id in self.calibration_candidates]})

    def calibration_candidate(self, args):
        candidate_id = args.get("id")
        if not isinstance(candidate_id, str) or candidate_id not in self.calibration_candidates:
            raise ValueError("校准结果已失效，请重新校准")
        return self.calibration_candidates[candidate_id]

    def play_calibration(self, args):
        candidate = self.calibration_candidate(args)
        device = self.device(args.get("output"), "output", physical=True)
        with self.stage("calibration_play", "正在播放校准样本", timeout=12):
            play_preview(self.audio, device["id"], candidate.preview, self.cancelled)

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
        from voxsolo.backend.audio.wasapi import RATE
        from voxsolo.backend.session.file_conversion import convert_audio, read_source_audio

        self.converted_audio = None
        self.file_event("convert_file", "loading", progress=0.0)
        with self.stage("file_read", "正在读取音频", timeout=120):
            source = read_source_audio(self.file_path(args), RATE, self.cancelled)
        if source is not None and not self.cancelled.is_set():
            block, pitch = self.get_block(args), self.get_pitch(args)
            voice_id = args.get("voice_id", DEFAULT_VOICE)
            profile = None
            if type(args.get("input")) is int and args["input"] >= 0:
                try:
                    device = self.device(args["input"], "input", physical=True)
                except (ValueError, RuntimeError, OSError):
                    log.info("Calibration input unavailable for file conversion")
                else:
                    profile = self.calibration_store.confirmed(profile_key(self.get_voice(voice_id), device, block))
            engine = self.get_engine(block, pitch, voice_id, profile=profile)
            if engine is not None:
                with self.stage("file_convert", "正在处理音频"):
                    result = convert_audio(source, engine, self.cancelled, lambda done, total: self.file_event(
                        "convert_file", "converting", progress=done / total))
                with self.state_lock:
                    if result is not None and not self.cancelled.is_set():
                        self.converted_audio = result
                        self.file_event("convert_file", "ready", progress=1.0)
                        return
        self.file_event("convert_file", "cancelled")

    def play_file(self, args):
        from voxsolo.backend.audio.wasapi import RATE
        from voxsolo.backend.session.file_conversion import read_source_audio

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
                play_preview(self.audio, device["id"], audio.pcm, self.cancelled)
        self.file_event("play_file", "stopped", kind=kind)

    def export_file(self, args):
        from voxsolo.backend.session.file_conversion import export_wave

        with self.stage("file_export", "正在导出 WAV", timeout=120):
            target = export_wave(self.converted_audio, self.file_path(args), overwrite=args.get("overwrite") is True)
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
                if operation == "start":
                    self.pending_source = None
                    phase = "error" if final_state == WorkerState.ERROR else "stopped"
                    self.emit("route", {"source": "stopped", "phase": phase})
                self.emit("levels", {"input": 0.0, "output": 0.0})
                self.status(final_state, final_message)

        with self.state_lock:
            if self.job is not None:
                raise RuntimeError("当前会话正在使用音频设备，请先停止")
            if operation == "calibrate":
                self.clear_calibration()
            self.cancelled.clear()
            self.active_operation = operation
            self.stop_requested_at = None
            self.status(state, message)
            if operation == "start":
                self.pending_source = args["source"]
                self.emit("route", {"source": self.pending_source, "phase": "starting"})
            self.job = Thread(target=run, name="voxsolo-audio", daemon=True)
            self.job.start()

    def diagnostics(self):
        from voxsolo.shared.release import runtime_identity
        engine, voice, config = self.engine, self.engine_voice, self.engine_config
        effective = None
        if engine is not None and config is not None:
            index_rate, formant, context_ms = config
            effective = {"pitch": engine.pitch, "index_rate": index_rate, "formant": formant,
                         "context_ms": context_ms, "block_ms": self.engine_block_ms}
        return {"session_id": self.session_id, "identity": runtime_identity(self.root),
                "timeline": list(self.timeline), "stats": dict(self.last_stats),
                "voice_id": voice.id if voice is not None else None, "effective_voice_settings": effective,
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
        if operation == "test_virtual_microphone":
            self.background(self.test_virtual_microphone, args, "preparing", "正在测试虚拟麦克风", operation=operation)
            return {}
        if operation == "install_virtual_microphone":
            self.background(self.install_virtual_microphone, args, "preparing", "正在准备驱动安装", operation=operation)
            return {}
        if operation == "start":
            source = self.get_source(args)
            if source == "converted":
                self.get_voice(args.get("voice_id", DEFAULT_VOICE))
            self.background(self.live, {**args, "source": source}, "preparing", "正在准备音频输出", operation=operation)
        elif operation == "switch_source":
            source = self.get_source(args, default=None)
            with self.state_lock:
                if self.active_operation != "start" or self.pending_source is None or self.cancelled.is_set():
                    raise RuntimeError("麦克风输出尚未启动")
                if source != self.pending_source:
                    if self.session is None:
                        self.emit("route", {"source": source, "phase": "starting"})
                    else:
                        self.session.switch_source(source)
                    self.pending_source = source
        elif operation == "warmup":
            self.get_voice(args.get("voice_id", DEFAULT_VOICE))
            self.get_block(args)
            self.get_pitch(args)
            self.background(self.warmup, args, "preparing", "正在预热声音引擎", operation=operation)
        elif operation == "import_voice":
            self.background(self.import_voice, args, "preparing", "正在导入音色", operation=operation)
        elif operation == "calibrate":
            self.get_voice(args.get("voice_id", DEFAULT_VOICE))
            self.get_block(args)
            self.get_pitch(args)
            self.background(self.calibrate, args, "preparing", "正在准备校准", operation=operation)
        elif operation == "calibration_play":
            self.calibration_candidate(args)
            self.background(self.play_calibration, args, "preparing", "正在播放样本", operation=operation)
        elif operation == "convert_file":
            self.file_path(args)
            self.get_voice(args.get("voice_id", DEFAULT_VOICE))
            self.get_block(args)
            self.get_pitch(args)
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
        elif operation in ("calibration_confirm", "calibration_discard"):
            with self.state_lock:
                if self.job is not None:
                    raise RuntimeError("请先等待当前校准操作结束")
                if operation == "calibration_confirm":
                    candidate = self.calibration_candidate(args)
                    self.calibration_store.store_choice(self.calibration_key, candidate.config, accept=True)
                    self.clear_calibration()
                    return {"config": asdict(candidate.config)}
                if args.get("reject") is True and self.calibration_key is not None:
                    self.calibration_store.store_choice(
                        self.calibration_key, [candidate.config for candidate in self.calibration_candidates.values()],
                        accept=False,
                    )
                self.clear_calibration()
        elif operation == "stop":
            with self.state_lock:
                self.cancelled.set()
                if self.job is None or self.active_operation == "calibrate":
                    self.clear_calibration()
                if self.job is not None and self.current_state not in (WorkerState.STOPPING, WorkerState.CANCELLING):
                    self.stop_requested_at = monotonic()
                    cancelling = self.current_state == WorkerState.PREPARING
                    self.status("cancelling" if cancelling else "stopping",
                                "正在取消启动" if cancelling else "正在停止")
        elif operation == "shutdown":
            self.cancelled.set()
        elif operation == "pitch":
            pitch = self.get_pitch(args)
            if self.session is not None:
                self.session.pitch = pitch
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
            self.clear_calibration()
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
