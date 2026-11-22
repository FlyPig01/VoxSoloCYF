"""Protect audio alignment, cancellation, and completed-file export."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

import numpy as np
import soundfile as sf

from voxsolo.backend.session.file_conversion import convert_audio, export_audio, read_source_audio


class DelayedEngine:
    sample_rate = 48000
    block_frames = 8
    algorithm_hold_frames = 3

    def reset(self):
        self.tail = np.zeros(self.algorithm_hold_frames, dtype=np.float32)

    def process(self, block):
        delayed = np.concatenate((self.tail, block * 0.5))
        self.tail = delayed[-self.algorithm_hold_frames:]
        return delayed[:self.block_frames]


class AudioFileTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name).resolve()
        self.cancel = Event()

    def source(self, name="原始音频.wav", *, sample_rate=48000, pcm=None):
        path = self.folder / name
        if pcm is None:
            pcm = np.linspace(0.1, 0.5, 23, dtype=np.float32)
        sf.write(path, pcm, sample_rate, subtype="FLOAT" if path.suffix == ".wav" else None)
        return path

    def test_downmixes_stereo_flac_and_resamples(self):
        mono = np.full(400, 0.1, dtype=np.float32)
        path = self.source("原始音频.flac", sample_rate=24000, pcm=np.column_stack((mono, 3 * mono)))
        source = read_source_audio(path, 48000, self.cancel)
        self.assertEqual(source.source, path)
        self.assertEqual(source.pcm.shape, (800,))
        self.assertEqual(source.pcm.dtype, np.float32)
        self.assertAlmostEqual(source.duration_seconds, 1 / 60)
        np.testing.assert_allclose(source.pcm[100:-100], 0.2, atol=0.001)

    def test_recovers_tail_and_preserves_duration(self):
        # With this length the complete result needs an extra silent input block.
        source = read_source_audio(self.source(), 48000, self.cancel)
        progress = Mock()
        result = convert_audio(source, DelayedEngine(), self.cancel, progress)
        np.testing.assert_array_equal(result.pcm, source.pcm * 0.5)
        self.assertEqual(result.duration_seconds, source.duration_seconds)
        self.assertEqual([event.args for event in progress.call_args_list], [(0, 23), (23, 23)])

    def test_cancellation_at_last_block_discards_result(self):
        source = read_source_audio(self.source(), 48000, self.cancel)
        progress = Mock(side_effect=lambda done, total: self.cancel.set() if done == total else None)
        self.assertIsNone(convert_audio(source, DelayedEngine(), self.cancel, progress))

    def test_export_refuses_the_source_and_preserves_existing_output(self):
        path = self.source()
        source = read_source_audio(path, 48000, self.cancel)
        alias = self.folder / "同一音频.wav"
        os.link(path, alias)
        for target in (path, alias):
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, "覆盖原始音频"):
                export_audio(source, target, overwrite=True)
        target = self.folder / "导出音频.wav"
        self.assertEqual(export_audio(source, target), target)
        self.assertEqual(sf.info(target).subtype, "PCM_16")
        before = target.read_bytes()
        with self.assertRaisesRegex(ValueError, "同名文件已存在"):
            export_audio(source, target)
        self.assertEqual(target.read_bytes(), before)

        def fail_write(temporary, *args, **kwargs):
            temporary.write(b"incomplete")
            raise OSError("test disk write failure")

        with patch("voxsolo.backend.session.file_conversion.sf.write", side_effect=fail_write):
            with self.assertRaisesRegex(ValueError, "无法保存音频"):
                export_audio(source, target, overwrite=True)
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(list(self.folder.glob(".voxsolo-*.tmp")), [])

    def test_can_read_each_export_with_its_actual_format(self):
        frames = (0.1 * np.sin(np.arange(4800, dtype=np.float32) * 0.02)).astype(np.float32)
        source = read_source_audio(self.source(pcm=frames), 48000, self.cancel)
        for fmt in ("WAV", "FLAC", "MP3"):
            with self.subTest(format=fmt):
                target = self.folder / f"导出音频.{fmt.lower()}"
                self.assertEqual(export_audio(source, target), target)
                self.assertEqual(sf.info(target).format, fmt)
                decoded = read_source_audio(target, 48000, self.cancel)
                self.assertEqual(len(decoded.pcm), len(frames))
                self.assertGreater(np.corrcoef(decoded.pcm, frames)[0, 1], 0.98)
