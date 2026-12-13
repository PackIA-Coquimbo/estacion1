@echo off
REM Punto de entrada de la estacion 1: ciclo de 4 segundos con dos camaras USB.
REM Se le pueden anadir argumentos, por ejemplo:
REM   iniciar_estacion.bat --indices 1,2
REM   iniciar_estacion.bat --brillo-arranque 3
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" (
  set "PYTHON_EXE=.venv\Scripts\python.exe"
) else if exist "..\.venv_revision\Scripts\python.exe" (
  set "PYTHON_EXE=..\.venv_revision\Scripts\python.exe"
) else (
  where py >nul 2>nul
  if not errorlevel 1 (
    set "PYTHON_EXE=py -3"
  ) else (
    set "PYTHON_EXE=python"
  )
)

REM Direccion de la estacion 5. Para otra IP:  set PACKIA_E5_URL=http://...
set "E5_URL=http://192.168.0.10:8000"
if defined PACKIA_E5_URL set "E5_URL=%PACKIA_E5_URL%"

REM Umbral de YOLO. Con las naranjas de la pista la confianza baila entre
REM 0.30 y 0.61 segun la luz; 0.25 deja pasar ambas camaras.
REM Modo automatico por defecto. Para el modo manual con la tecla C:
REM   iniciar_estacion.bat --manual
%PYTHON_EXE% -m src.windows_camera_launcher --timed-cycle --cameras 2 --multi-fruta --yolo-confidence 0.25 --yolo-confidence-2 0.25 --automatico --enviar-e5 %E5_URL% --e5-vistas todas %*
if errorlevel 1 pause
endlocal
