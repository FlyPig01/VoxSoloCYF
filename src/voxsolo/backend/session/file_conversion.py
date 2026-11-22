"""Local audio decoding, playback, and export."""

from dataclasses import dataclass
from math import gcd
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic

import numpy as np
from scipy.signal import resample_poly
import soundfile as sf


_EXPORT_FORMATS = {".wav": ("WAV", "PCM_16"), ".flac": ("FLAC", "PCM_16"), ".mp3": ("MP3", "MPEG_LAYER_III")}
_MEDIA_EXTENSIONS = {".m4a", ".aac", ".mp4"}


@dataclass(frozen=True)
class ConvertedAudio:
    source: Path
    pcm: np.ndarray
    sample_rate: int

    @property
    def duration_seconds(self) -> float:
        return len(self.pcm) / self.sample_rate


def play_audio(audio, device, waveform: ConvertedAudio, cancel):
    cursor = 0

    def fill(target, underflow):
        nonlocal cursor
        target.fill(0)
        if cancel.is_set():
            return
        count = min(len(target), len(waveform.pcm) - cursor)
        target[:count] = waveform.pcm[cursor:cursor + count]
        cursor += count

    with audio.playback(device, fill) as stream:
        deadline = monotonic() + waveform.duration_seconds + 3
        while cursor < len(waveform.pcm) and not cancel.wait(0.01):
            if not stream.active or monotonic() >= deadline:
                raise RuntimeError("试听中断，请检查耳机后重试")
        cancel.wait(max(0.1, float(stream.latency)))


def read_source_audio(path: str | Path, sample_rate: int, cancel) -> ConvertedAudio | None:
    """Decode audio in batches and retain its mono PCM for playback and conversion."""
    if cancel.is_set():
        return None
    try:
        source = Path(path).expanduser().resolve(strict=True)
        if not source.is_file():
            raise ValueError("请选择一个本地音频文件。")
        decoded = _decode_source(source, cancel)
        if decoded is None:
            return None
        pcm, rate = decoded
        if not len(pcm):
            raise ValueError("文件中没有可转换的音频。")
        if cancel.is_set():
            return None
        if rate != sample_rate:
            factor = gcd(sample_rate, rate)
            pcm = resample_poly(pcm, sample_rate // factor, rate // factor)
            np.clip(pcm, -1, 1, out=pcm)
    except (OSError, sf.SoundFileError) as error:
        raise ValueError("无法读取音频。请检查文件是否可访问、是否损坏，或改用 WAV、FLAC、OGG、MP3 文件。") from error
    except MemoryError as error:
        raise ValueError("内存不足。请关闭其他程序或使用较短的音频文件。") from error

    if cancel.is_set():
        return None
    pcm.setflags(write=False)
    return ConvertedAudio(source, pcm, sample_rate)


def _decode_source(source, cancel):
    try:
        audio = sf.SoundFile(source)
    except sf.SoundFileError:
        with source.open("rb") as stream:
            header = stream.read(12)
        adts = len(header) >= 2 and header[0] == 0xFF and header[1] & 0xF6 == 0xF0
        if source.suffix.lower() not in _MEDIA_EXTENSIONS and header[4:8] != b"ftyp" and not adts:
            raise
        from voxsolo.backend.audio.media_foundation import decode_mpeg_audio

        return decode_mpeg_audio(source, cancel)
    with audio:
        pcm = np.empty(audio.frames, dtype=np.float32)
        written = 0
        for channels in audio.blocks(blocksize=32768, dtype="float32", always_2d=True):
            if cancel.is_set():
                return None
            if not np.isfinite(channels).all():
                raise ValueError("音频文件含有无效的采样数据。")
            mixed = pcm[written:written + len(channels)]
            if audio.channels == 1:
                mixed[:] = channels[:, 0]
            else:
                np.mean(channels, axis=1, dtype=np.float64, out=mixed)
            np.clip(mixed, -1, 1, out=mixed)
            written += len(channels)
        return pcm[:written], audio.samplerate


def convert_audio(source: ConvertedAudio, engine, cancel, progress=None) -> ConvertedAudio | None:
    """Keep context across input blocks and remove the engine's fixed startup hold."""
    if cancel.is_set():
        return None
    if source.sample_rate != engine.sample_rate:
        raise ValueError("音频采样率与转换引擎不匹配。")
    try:
        total = len(source.pcm)
        hold = engine.algorithm_hold_frames
        block_frames = engine.block_frames
        output = np.empty(total, dtype=np.float32)
        block = np.zeros(block_frames, dtype=np.float32)
        engine.reset()
        if progress is not None:
            progress(0, total)
        next_progress = source.sample_rate // 2
        for offset in range(0, total + hold, block_frames):
            if cancel.is_set():
                return None
            chunk = source.pcm[offset:offset + block_frames]
            block[:len(chunk)] = chunk
            block[len(chunk):] = 0
            converted = engine.process(block)
            if cancel.is_set():
                return None
            if converted.shape != block.shape or not np.isfinite(converted).all():
                raise RuntimeError("转换引擎返回了无效的音频。")
            start = max(offset - hold, 0)
            end = min(offset + block_frames - hold, total)
            if end > start:
                chunk_start = start + hold - offset
                np.clip(converted[chunk_start:chunk_start + end - start], -1, 1, out=output[start:end])
                if progress is not None and (end >= next_progress or end == total):
                    progress(end, total)
                    next_progress = end + source.sample_rate // 2
    except MemoryError as error:
        raise ValueError("内存不足。请关闭其他程序或使用较短的音频文件。") from error

    if cancel.is_set():
        return None
    output.setflags(write=False)
    return ConvertedAudio(source.source, output, source.sample_rate)


def export_audio(result: ConvertedAudio, target: str | Path, *, overwrite: bool = False) -> Path:
    """Export an encoded file atomically on the same volume as the destination."""
    candidate = Path(target).expanduser()
    format_settings = _EXPORT_FORMATS.get(candidate.suffix.lower())
    if format_settings is None:
        raise ValueError("请选择 WAV、FLAC 或 MP3 作为导出格式。")
    audio_format, subtype = format_settings
    temporary = None
    try:
        destination = candidate.parent.resolve(strict=True) / candidate.name
        if destination.resolve() == result.source:
            raise ValueError("请使用另一个文件名，避免覆盖原始音频。")
        if destination.exists():
            if result.source.exists() and destination.samefile(result.source):
                raise ValueError("请使用另一个文件名，避免覆盖原始音频。")
            if not overwrite:
                raise FileExistsError(destination)

        with NamedTemporaryFile(dir=destination.parent, prefix=".voxsolo-", suffix=".tmp", delete=False) as file:
            temporary = Path(file.name)
            sf.write(file, result.pcm, result.sample_rate, format=audio_format, subtype=subtype)
            file.flush()
            os.fsync(file.fileno())
        if overwrite:
            os.replace(temporary, destination)
        elif os.name == "nt":
            # Windows rename fails if another process creates the destination.
            os.rename(temporary, destination)
        else:
            os.link(temporary, destination)
    except FileExistsError as error:
        raise ValueError("同名文件已存在，请选择另一个文件名。") from error
    except (OSError, sf.SoundFileError) as error:
        raise ValueError("无法保存音频，请检查目录权限及剩余磁盘空间。") from error
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return destination
