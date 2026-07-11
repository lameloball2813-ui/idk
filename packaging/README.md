# Packaging the EthStream Server into a Windows app / installer

This turns the Python server into a double-clickable **`EthStreamServer.exe`**
with a simple GUI (start/stop, settings, your PC's IP, and a log), plus an
optional one-click **installer** (`EthStreamServer-Setup.exe`).

> **Cross-compiling is not possible.** PyInstaller builds an exe for the OS it
> runs on, so you must run these steps **on the Windows PC**, not on the Mac.

---

## What you need on the Windows PC

1. **Python 3.10+** — https://www.python.org/downloads/windows/
   (tick "Add python.exe to PATH" in the installer)
2. **An NVENC-capable ffmpeg** (for bundling) — optional but recommended:
   download `ffmpeg-master-latest-win64-gpl.zip` from
   https://github.com/BtbN/FFmpeg-Builds/releases, extract, and copy its
   `bin\ffmpeg.exe` into this repo's `bin\` folder.
3. **Inno Setup 6** (for the installer) — optional —
   https://jrsoftware.org/isdl.php
4. **ViGEmBus driver** (for virtual gamepad on the *play* PC) — optional —
   https://github.com/ViGEm/ViGEmBus/releases
   (also copy `ViGEmClient.dll` next to `pc_server\` to bundle it)

---

## One-command build

From the repo root on the Windows PC:

```
packaging\build_windows.bat
```

That script:
1. creates a build virtualenv,
2. installs PyInstaller + capture deps,
3. builds `dist\EthStreamServer\EthStreamServer.exe` from `ethstream_server.spec`,
4. if Inno Setup is installed, builds `Output\EthStreamServer-Setup.exe`.

---

## Manual build (if you prefer)

```
python -m venv .buildenv
.buildenv\Scripts\activate
pip install pyinstaller mss pillow
pyinstaller --noconfirm --clean packaging\ethstream_server.spec
```

The app lands in `dist\EthStreamServer\`. Run `EthStreamServer.exe` to test.

Then, to build the installer:

```
"C:\Program Files (x86)\Inno Setup 6\ISCC.exe" packaging\ethstream_installer.iss
```

---

## What the installer does

- Installs to `C:\Program Files\EthStream\`
- Adds Start-menu and (optional) desktop shortcuts
- Adds Windows Firewall rules for the streaming ports
  (TCP 9000 control, UDP 9001-9002 video/audio) so the Mac can connect
- Registers an uninstaller that also removes the firewall rules

---

## Using the app

1. Launch **EthStream Server** on the Windows PC.
2. Note the **"This PC's IP"** shown at the top (click **Copy**).
3. Pick your codec/bitrate (defaults are fine; use **H.264** for best
   compatibility with Intel Macs) and click **▶ Start Streaming**.
4. On the Mac, run the client pointed at that IP:
   ```
   python client.py --host <PC_IP> --port 9000
   ```

Both machines should be on the same wired Ethernet network for best results.

---

## Files in this folder

| File | Purpose |
|------|---------|
| `ethstream_server.spec` | PyInstaller build recipe (bundles ffmpeg/ViGEm if present) |
| `build_windows.bat` | One-command build: venv → PyInstaller → Inno Setup |
| `ethstream_installer.iss` | Inno Setup installer definition |
| `ethstream.ico` | App icon (optional; add your own to customize) |
