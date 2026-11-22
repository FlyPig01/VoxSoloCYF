"""Select local voiced excerpts for the regular calibration search."""

from dataclasses import dataclass
from heapq import nlargest
from itertools import chain

import numpy as np

from ..calibration import CalibrationClip, RATE, _pitch


@dataclass(frozen=True)
class FileClips:
    tuning: tuple[CalibrationClip, ...]
    holdout: tuple[CalibrationClip, ...]

    def durations(self):
        tuning = [round(len(clip.pcm) / RATE, 2) for clip in self.tuning]
        return {
            "tuning_seconds": round(sum(tuning), 2),
            "tuning_segments_seconds": tuning,
            "holdout_seconds": round(len(self.holdout[0].pcm) / RATE, 2),
        }


def _select_window(pcm, first, end, span, cancel):
    last = end - span
    # Bound the search on long recordings and cover both ends of each region.
    stride = max(span // 2, (last - first + 47) // 48)

    def scored_windows():
        for start in chain(range(first, last, stride), (last,)):
            if cancel.is_set():
                return
            window = pcm[start:start + span]
            power = float(np.dot(window, window) / span)
            if power > 1e-8 and np.count_nonzero(np.abs(window) >= 0.999) <= span // 100:
                yield (power, -start)

    best = None
    for _, neg_start in nlargest(6, scored_windows()):
        if cancel.is_set():
            return None
        start = -neg_start
        window = pcm[start:start + span]
        contour = _pitch(window)
        voiced = np.flatnonzero(contour)
        if len(voiced) < 180 or voiced[-1] - voiced[0] < 200:
            continue
        score = (len(voiced), -start)
        if best is None or score > best[0]:
            best = (score, window)
    if best is None:
        return None
    window = best[1].copy()
    if np.max(np.abs(window)) >= 1.0:
        window *= 0.999
    return CalibrationClip(window)


def select_clips(pcm, cancel):
    """Use separate beginning, middle and ending excerpts within a fixed budget."""
    if len(pcm) < 24 * RATE:
        return None
    cuts = (0, len(pcm) // 3, len(pcm) * 2 // 3, len(pcm))
    clips = []
    for start, end, seconds in zip(cuts, cuts[1:], (8, 8, 12)):
        clip = _select_window(pcm, start, end, min(seconds * RATE, end - start), cancel)
        if clip is None or cancel.is_set():
            return None
        clips.append(clip)
    return FileClips((clips[0], clips[1]), (clips[2],))


def select_adaptation_clips(pcm, cancel):
    """Give tuning and holdout separate passages across the recording."""
    if len(pcm) < 32 * RATE:
        return None
    regions = [len(pcm) * i // 4 for i in range(5)]
    clips = []
    for first, end in zip(regions, regions[1:]):
        clip = _select_window(pcm, first, end, min(12 * RATE, end - first), cancel)
        if clip is None or cancel.is_set():
            return None
        clips.append(clip)
    return FileClips((clips[0], clips[2], clips[3]), (clips[1],))
