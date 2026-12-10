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

echo ================= CAMARAS QUE VE WINDOWS =================
powershell -NoProfile -Command "Get-PnpDevice -Class Camera,Image -PresentOnly | Select-Object Status,FriendlyName | Format-Table -AutoSize"

echo ============ PROGRAMAS QUE PUEDEN TENER UNA CAMARA ============
powershell -NoProfile -Command "Get-Process | Where-Object { $_.ProcessName -match 'Teams|Zoom|obs|Discord|WindowsCamera|python|chrome|msedge|firefox' } | Select-Object Id,ProcessName | Format-Table -AutoSize"

echo ================= PRUEBA DE COMBINACIONES =================
%PYTHON_EXE% -B -m src.diagnostico_usb %*

pause
endlocal
