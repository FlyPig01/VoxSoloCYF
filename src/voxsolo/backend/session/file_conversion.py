"""File audio decoding, offline use of the live RVC engine, and WAV export."""

from dataclasses import dataclass
from math import gcd
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
from scipy.signal import resample_poly
import soundfile as sf


@dataclass(frozen=True)
class ConvertedAudio:
    source: Path
    pcm: np.ndarray
    sample_rate: int

    @property
    def duration_seconds(self) -> float:
        return len(self.pcm) / self.sample_rate


def read_source_audio(path: str | Path, sample_rate: int, cancel) -> ConvertedAudio | None:
    """Decode audio in batches and retain its mono PCM for playback and conversion."""
    if cancel.is_set():
        return None
    try:
        source = Path(path).expanduser().resolve(strict=True)
        if not source.is_file():
            raise ValueError("请选择一个本地音频文件。")
        with sf.SoundFile(source) as audio:
            rate = audio.samplerate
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
            pcm = pcm[:written]
        if not len(pcm):
            raise ValueError("文件中没有可转换的音频。")
        if cancel.is_set():
            return None
        if rate != sample_rate:
            factor = gcd(sample_rate, rate)
            pcm = resample_poly(pcm, sample_rate // factor, rate // factor)
            np.clip(pcm, -1, 1, out=pcm)
    except (OSError, sf.SoundFileError) as error:
        raise ValueError("无法读取音频。请检查文件是否损坏、是否可访问，或改用 WAV、FLAC、MP3 文件。") from error
    except MemoryError as error:
        raise ValueError("内存不足。请关闭其他程序或使用较短的音频文件。") from error

    if cancel.is_set():
        return None
    pcm.setflags(write=False)
    return ConvertedAudio(source, pcm, sample_rate)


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


def export_wave(result: ConvertedAudio, target: str | Path, *, overwrite: bool = False) -> Path:
    """Commit a complete PCM16 WAV beside its temporary file on the same volume."""
    candidate = Path(target).expanduser()
    if candidate.suffix.lower() != ".wav":
        raise ValueError("请选择扩展名为 WAV 的导出文件。")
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
            sf.write(file, result.pcm, result.sample_rate, format="WAV", subtype="PCM_16")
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
        raise ValueError("无法保存 WAV，请检查目录权限及剩余磁盘空间。") from error
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return destination
