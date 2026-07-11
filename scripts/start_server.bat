@echo off
REM Start the EthStream server on Windows.
REM Edit the variables below to taste, then double-click this file.

setlocal
set BIND=0.0.0.0
set PORT=9000
set BITRATE=50
set CODEC=h264
set PRESET=p1

echo Starting EthStream server (%CODEC% @ %BITRATE%Mbps, native res/refresh)...
python "%~dp0..\pc_server\server.py" --bind %BIND% --port %PORT% --bitrate %BITRATE% --codec %CODEC% --preset %PRESET%

endlocal
pause
