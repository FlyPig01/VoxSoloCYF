"""Optional local Mandarin recognition for calibration, using only in-memory PCM."""

import logging


log = logging.getLogger(__name__)


def open_recognizer(root):
    locations = (
        root / "models/calibration/paraformer",
        root / ".work/voice-quality/sherpa-onnx-paraformer-zh-small-2024-03-09",
    )
    directory = next((path for path in locations if (path / "model.int8.onnx").is_file()
                      and (path / "tokens.txt").is_file()), None)
    if directory is None:
        return None
    try:
        import numpy as np
        from scipy.signal import resample_poly
        from sherpa_onnx import OfflineRecognizer

        recognizer = OfflineRecognizer.from_paraformer(
            paraformer=str(directory / "model.int8.onnx"), tokens=str(directory / "tokens.txt"),
            num_threads=2, decoding_method="greedy_search", provider="cpu",
        )
    except (ImportError, OSError, RuntimeError, ValueError):
        log.warning("Local calibration recognition unavailable", exc_info=True)
        return None
    log.info("Local calibration recognition initialized with Paraformer on CPU")

    def decode(pcm):
        samples = resample_poly(pcm, 1, 3)
        rms = float(np.sqrt(np.mean(np.square(samples, dtype=np.float64))))
        peak = float(np.max(np.abs(samples)))
        if rms > 0 and peak > 0:
            samples *= min(0.08 / rms, 0.95 / peak)
        stream = recognizer.create_stream()
        stream.accept_waveform(16000, samples)
        recognizer.decode_stream(stream)
        return stream.result.text

    return decode
