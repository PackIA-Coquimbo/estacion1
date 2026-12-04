@echo off
cd /d "%~dp0"
call iniciar_estacion1_tres_camaras.bat --collect-training %*
