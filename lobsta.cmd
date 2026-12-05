@echo off
rem Run lobsta from this folder without installing: lobsta.cmd start ^| stop ^| status ^| setup ^| doctor
set "PYTHONPATH=%~dp0;%PYTHONPATH%"
python -m lobsta %*
