@echo off
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" (
  set "PYTHON_EXE=.venv\Scripts\python.exe"
) else if exist "..\.venv_revision\Scripts\python.exe" (
  set "PYTHON_EXE=..\.venv_revision\Scripts\python.exe"
) else (
  set "PYTHON_EXE=py -3"
)

%PYTHON_EXE% -B -m src.captura_secuencial %*
pause
endlocal
