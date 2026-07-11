# EthStream - Low-Latency Remote Desktop for Gaming (Windows PC -> Mac)

A custom-built, Python-based remote desktop optimized for **gaming** that streams your Windows
PC's display to a Mac over a wired Ethernet connection, using the PC's NVIDIA GPU (NVENC) for
hardware video encoding. Designed to preserve native resolution and refresh rate with
minimal input latency.

## Architecture

```
+-------------------+        Ethernet (TCP control + UDP video/audio)        +------------------+
|   Windows PC      |  =====================================================>  |    Mac Client    |
|  (pc_server)     |                                                          | (mac_client)     |
|                  |                                                          |                  |
|  - DXGI Capture  |   <---- input events (keyboard/mouse/gamepad)  <-----  |  - Pygame display |
|  - NVENC H264/   |                                                          |  - ffmpeg decode |
|    HEVC/AV1 enc  |                                                          |  - Input capture  |
|  - WASAPI audio  |   -----> video frames (UDP) ------------------------>  |  - AVAudio playback|
|  - Win32 input   |   -----> audio frames (UDP) ------------------------>  |                  |
|    injection     |                                                          |                  |
+-------------------+                                                          +------------------+
```

## Why this beats generic remote desktop

- **Hardware encoding via NVENC** (NVIDIA GPU) — near-zero capture/encode cost.
- **Native res + refresh** — the server queries the primary monitor's actual
  resolution and refresh rate and streams at that rate (up to 240Hz+).
- **UDP for video** — no head-of-line blocking; dropped frames are skipped.
- **Separate input channel on TCP** — reliable, ordered input delivery for exact
  reproducibility (a missed keypress ruins gameplay).
- **No OS-level desktop composition** — uses Desktop Duplication API via DXGI
  for direct capture before the compositor blits.

## Requirements

### Windows PC (Server)
- Windows 10 1903+ or Windows 11
- NVIDIA GPU with drivers supporting NVENC (GTX 900 series / newer recommended)
- Python 3.10+
- ffmpeg with NVENC support (bundled build from gyan.dev or BtbN)
- Wired Ethernet to the Mac (gigabit switch or direct cable)

### Mac (Client)
- macOS 12+ — **Apple Silicon and Intel both supported**
- Python 3.10+
- ffmpeg (`brew install ffmpeg`) — hardware decode via VideoToolbox
- pygame-ce (+ numpy for the fast display path)

#### Apple Silicon vs Intel

The client auto-detects your Mac's architecture and ffmpeg capabilities:

| Codec | Apple Silicon | Intel Mac |
|-------|---------------|-----------|
| H.264 | HW decode | HW decode |
| HEVC  | HW decode | HW decode (Kaby Lake+); auto-falls back to software otherwise |
| AV1   | HW decode (M3+); else software | **Software only** (no Intel Mac has AV1 HW decode) |

If VideoToolbox accepts a stream but produces no frames (seen on some older
Intel GPUs with HEVC), a watchdog transparently restarts the decoder in
software mode after a few seconds. For the lowest-latency experience on an
Intel Mac, prefer **H.264** (`--codec h264` on the server).

## Quick start

1. On **Windows PC**:
   ```
   cd pc_server
   pip install -r requirements.txt
   python server.py --bind 0.0.0.0 --port 9000 --bitrate 50
   ```

2. On **Mac**:
   ```
   cd mac_client
   pip install -r requirements.txt
   python client.py --host <PC_IP> --port 9000
   ```

3. Play. Press `F12` on the Mac to release the cursor. `Esc` to quit.

## Configuration

Edit `common/config.py` to tune encoder, bitrate, input behavior, etc. The
server auto-detects resolution and refresh rate unless overridden via flags.

## Files

| Path                  | Purpose                                           |
|-----------------------|---------------------------------------------------|
| `pc_server/server.py`   | Main server entrypoint (capture, encode, send)    |
| `pc_server/capture.py`  | DXGI Desktop Duplication wrapper                  |
| `pc_server/encoder.py`  | NVENC ffmpeg encoder management                   |
| `pc_server/audio.py`    | WASAPI loopback audio capture                     |
| `pc_server/input_relay.py` | Win32 input injection (SendInput)              |
| `pc_server/dxgi_backend.py` | Pure-ctypes COM Desktop Duplication capture   |
| `pc_server/vigem.py`    | ViGEmBus virtual X360 controller (gamepad)        |
| `mac_client/client.py`  | Main client entrypoint (recv, decode, display)    |
| `mac_client/decoder.py` | ffmpeg decoder (VideoToolbox hardware decode)     |
| `mac_client/renderer.py`| Fast numpy/pygame frame blit path                 |
| `mac_client/input_capture.py` | pygame keyboard/mouse/gamepad capture       |
| `mac_client/audio_player.py` | Audio playback via PyAudio/AVAudio           |
| `common/protocol.py`    | Packet framing and message types                  |
| `common/config.py`      | Shared default config                              |
| `scripts/pc_ip.bat`     | Helper: show the PC's IPv4 address                 |

## Notes & limitations

- Ethernet strongly recommended. Wi-Fi will work but expect jitter and frame drops.
- For HDR / >120Hz 4K, AV1 encoding requires an RTX 40-series card. Falls back to HEVC/H.264.
- The server runs as the current desktop user (capture APIs require a logged-in session).
- **Screen capture** uses the Windows Desktop Duplication API implemented in pure
  ctypes (`dxgi_backend.py`) — no compiled extension or third-party binary needed.
  It hands NVENC tightly-packed BGRA frames at the monitor's native refresh. Set
  `ETHSTREAM_CAPTURE=gdi` to force the slower cross-platform `mss` fallback (useful
  for development on non-NVIDIA machines).
- **Gamepad** input is injected via a ViGEmBus virtual Xbox 360 controller
  (`vigem.py`). Requires the ViGEmBus driver + `ViGEmClient.dll`. If either is
  missing, the server logs a warning and continues without gamepad support.
- **Display** on the Mac uses a vectorized numpy blit path when numpy is present,
  falling back to `pygame.image.frombuffer` otherwise. Window/stream size
  mismatches are scaled automatically.

## Testing

Cross-platform tests (no GPU/ffmpeg/Windows needed). CI runs these on Apple
Silicon macOS (macos-14/15), Intel macOS (macos-13), Windows, and Linux — see
`.github/workflows/ci.yml`.

```
pip install -r requirements-dev.txt
pytest tests/                  # run everything

# or run individual suites directly:
python tests/test_smoke.py     # protocol + TCP/UDP transport round-trips
python tests/test_native.py    # DXGI/ViGEm ABI, mappings, color-conversion math
python tests/test_platform.py  # Intel/Apple-Silicon detection + decoder args
python tests/test_bench.py     # benchmark harness + ping/pong RTT
```

## Benchmarking latency

`bench/latency_bench.py` measures the quantifiable pieces of the pipeline:

```
# In-process control-channel RTT (isolates CPU/serialization cost)
python bench/latency_bench.py loopback

# Real RTT to a running server over your Ethernet link
python bench/latency_bench.py net --host 192.168.1.50 --count 200

# UDP fragmentation + reassembly throughput at a target res/refresh
python bench/latency_bench.py transport --width 2560 --height 1440 --fps 144
```

The live client also shows smoothed round-trip time (`rtt=NNms`) and the active
decode mode (`hw`/`sw`) in the on-screen stats overlay.

## License

MIT. See `LICENSE`.
