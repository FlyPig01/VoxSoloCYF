"""Environment overrides required by worker Python processes."""

PYTHON_UTF8_ENV = {
    "PYTHONUTF8": "1",
    "PYTHONIOENCODING": "utf-8",
}
