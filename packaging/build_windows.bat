@echo off
REM ==========================================================================
REM  EthStream Server - Windows build script
REM
REM  Produces:
REM    dist\EthStreamServer\EthStreamServer.exe   (the app)
REM    Output\EthStreamServer-Setup.exe           (installer, if Inno Setup found)
REM
REM  Run this from the repo root on a Windows PC with Python 3.10+ installed:
REM      packaging\build_windows.bat
REM ==========================================================================
setlocal enabledelayedexpansion

echo.
echo === EthStream Server build ===
echo.

REM --- 1. Ensure Python is available ---
where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python not found on PATH. Install Python 3.10+ from python.org.
    pause
    exit /b 1
)

REM --- 2. Create/refresh a build virtualenv ---
if not exist ".buildenv" (
    echo Creating build virtualenv...
    python -m venv .buildenv
)
call .buildenv\Scripts\activate.bat

echo Installing build dependencies...
python -m pip install --upgrade pip >nul
python -m pip install pyinstaller mss pillow >nul

REM --- 3. Optional: fetch a bundled NVENC ffmpeg if none present ---
if not exist "bin\ffmpeg.exe" (
    echo.
    echo [NOTE] bin\ffmpeg.exe not found.
    echo        The app will still build, but users will need ffmpeg on PATH.
    echo        To bundle it, download an NVENC build from:
    echo          https://github.com/BtbN/FFmpeg-Builds/releases
    echo        and copy ffmpeg.exe into the bin\ folder, then rebuild.
    echo.
)

REM --- 4. Build the exe with PyInstaller ---
echo Building EthStreamServer.exe ...
pyinstaller --noconfirm --clean packaging\ethstream_server.spec
if errorlevel 1 (
    echo [ERROR] PyInstaller build failed.
    pause
    exit /b 1
)

echo.
echo Built: dist\EthStreamServer\EthStreamServer.exe
echo.

REM --- 5. Build the installer if Inno Setup is available ---
set ISCC="C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
if exist %ISCC% (
    echo Building installer with Inno Setup...
    %ISCC% packaging\ethstream_installer.iss
    if errorlevel 1 (
        echo [WARN] Installer build failed, but the app exe is ready.
    ) else (
        echo Installer built in: Output\
    )
) else (
    echo [NOTE] Inno Setup not found; skipping installer.
    echo        Install it from https://jrsoftware.org/isdl.php to build
    echo        a one-click setup.exe. The app in dist\ works standalone.
)

echo.
echo === Done ===
pause
