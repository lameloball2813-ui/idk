# PyInstaller spec for EthStream Server (Windows).
#
# Build with:  pyinstaller packaging/ethstream_server.spec
#
# Produces dist/EthStreamServer/EthStreamServer.exe  (a one-folder build, which
# starts faster and is friendlier to antivirus than a one-file build).
#
# If you drop an NVENC-capable ffmpeg.exe into the repo's bin/ folder before
# building, it gets bundled so end users don't need ffmpeg on PATH.

import os
from PyInstaller.utils.hooks import collect_submodules

block_cipher = None

REPO_ROOT = os.path.abspath(os.path.join(os.getcwd()))

# Bundle a bundled ffmpeg if present (optional).
datas = []
binaries = []
_ffmpeg = os.path.join(REPO_ROOT, "bin", "ffmpeg.exe")
if os.path.exists(_ffmpeg):
    binaries.append((_ffmpeg, "bin"))

# Bundle ViGEmClient.dll if the builder placed it next to the server package.
_vigem = os.path.join(REPO_ROOT, "pc_server", "ViGEmClient.dll")
if os.path.exists(_vigem):
    binaries.append((_vigem, "."))

hiddenimports = []
hiddenimports += collect_submodules("common")
hiddenimports += collect_submodules("pc_server")

a = Analysis(
    ["../pc_server/gui.py"],
    pathex=[REPO_ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=[
        # The client-only bits aren't needed in the server exe.
        "pygame", "numpy", "mac_client",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="EthStreamServer",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,           # GUI app — no console window
    disable_windowed_traceback=False,
    icon=os.path.join(REPO_ROOT, "packaging", "ethstream.ico")
        if os.path.exists(os.path.join(REPO_ROOT, "packaging", "ethstream.ico"))
        else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="EthStreamServer",
)
