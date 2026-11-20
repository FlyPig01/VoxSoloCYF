"""Qt Linguist entry point for Python-owned UI text."""

from PySide6.QtCore import QCoreApplication
from voxsolo.shared.errors import user_error_message


def tr(source: str) -> str:
    return QCoreApplication.translate("VoxSoloCYF", source)


def user_message(source: str) -> str:
    return tr(user_error_message(source))
