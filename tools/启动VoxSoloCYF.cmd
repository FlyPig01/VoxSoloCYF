@echo off
setlocal
cd /d "%~dp0.."
set "PYTHONPATH=%CD%\src"
set "PYTHONUTF8=1"
set "VOXSOLO_DEV_PYTHON=%CD%\.venv\Scripts\voxsolo-python.exe"
if not exist "%VOXSOLO_DEV_PYTHON%" set "VOXSOLO_DEV_PYTHON=%CD%\.venv\Scripts\python.exe"
"%VOXSOLO_DEV_PYTHON%" -B -m voxsolo.frontend.main %*
if errorlevel 1 pause
