"""Qt Linguist entry point for Python-owned UI text."""

from PySide6.QtCore import QCoreApplication
from voxsolo.shared.errors import user_error_message


_CALIBRATION_REASONS = {
    "source_full_scale": "录音过响，部分声音已失真。请稍微离麦克风远一点，再读一遍。",
    "source_near_mute": "几乎没有录到声音，请检查麦克风或靠近一些再读。",
    "source_insufficient_speech": "录到的说话时间太短了，请按提示把两段都读完。",
    "source_missing_segments": "两段录音没有录全，请重新读一遍。",
    "source_duration": "录音长度不完整，请重新读一遍。",
    "source_unrecognized": "有一段原声难以辨认。请在安静一些的地方，按屏幕上的句子重读。",
    "candidate_full_scale": "试过的设置出现失真，未得到可试听的结果。",
    "candidate_near_mute": "试过的设置输出声音太小，未得到可试听的结果。",
    "candidate_sustained_dropout": "试过的设置出现断音或漏掉词尾。可以换一个音色再试。",
    "recognition_new_errors": "有些原本听得清的字在变声后听不清。可以换一个音色再试。",
    "recognition_candidate_empty": "变声后的话难以辨认。可以换一个音色再试。",
    "processing_too_slow": "试过的设置处理太慢，可能出现断音。可在设置中增大音频块后再试。",
    "conversion_failed": "这次变声处理失败。可以重试，或换一个音色。",
    "no_new_settings": "已经试过这批设置。可以换一个音色再试。",
}


def tr(source: str) -> str:
    return QCoreApplication.translate("VoxSoloCYF", source)


def user_message(source: str) -> str:
    return tr(user_error_message(source))


def calibration_failure(status: str, reasons: list[str]) -> str:
    for reason in reasons:
        if reason in _CALIBRATION_REASONS:
            return tr(_CALIBRATION_REASONS[reason])
    if status == "invalid_source":
        return tr("这次录音没能完成判断，请按屏幕上的句子重读。")
    return tr("没有找到可试听的设置。可以重新录音或换一个音色。")
