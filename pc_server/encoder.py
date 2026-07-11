"""NVENC encoder control via ffmpeg for hardware-accelerated video encoding.

We launch ffmpeg as a subprocess:
  - Reads raw BGRA frames from stdin (PID-mapped pipe)
  - Writes Annex-B H.264/HEVC/AV1 NALUs to stdout
  - Uses the GPU's NVENC block — no CPU encode path, ~1ms encode latency
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from typing import Optional

from common.config import StreamConfig


class NVEncError(RuntimeError):
    pass


def find_ffmpeg() -> str:
    """Find ffmpeg on PATH, in a PyInstaller bundle, or in the repo's `bin/` dir."""
    candidates = [
        os.environ.get("FFMPEG_BIN"),
        shutil.which("ffmpeg"),
    ]
    # When frozen by PyInstaller, bundled data lives under sys._MEIPASS.
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(os.path.join(meipass, "bin", "ffmpeg.exe"))
        candidates.append(os.path.join(meipass, "ffmpeg.exe"))
    # Next to the running executable (installed app layout: app.exe + bin/ffmpeg.exe)
    exe_dir = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else None
    if exe_dir:
        candidates.append(os.path.join(exe_dir, "bin", "ffmpeg.exe"))
        candidates.append(os.path.join(exe_dir, "ffmpeg.exe"))
    # Source-tree fallback: <repo>/bin/ffmpeg.exe
    candidates.append(os.path.join(os.path.dirname(__file__), "..", "bin", "ffmpeg.exe"))

    for c in candidates:
        if c and os.path.exists(c):
            return c
    raise NVEncError(
        "ffmpeg not found. Install a build with NVENC support "
        "(https://github.com/BtbN/FFmpeg-Builds), or place ffmpeg.exe in the "
        "app's bin/ folder."
    )


def supports_codec(ffmpeg_bin: str, codec: str) -> bool:
    """Check if this ffmpeg supports a given NVENC codec."""
    try:
        out = subprocess.run(
            [ffmpeg_bin, "-hide_banner", "-encoders"],
            capture_output=True, text=True, check=False,
        ).stdout
        name = {"h264": "h264_nvenc", "hevc": "hevc_nvenc", "av1": "av1_nvenc"}[codec]
        return name in out
    except Exception:
        return False


def pick_codec(ffmpeg_bin: str, requested: str) -> str:
    """Pick the best available codec matching the request's intent."""
    # Try requested first, then fall back through tiers.
    tiers = {
        "av1":  ["av1",  "hevc", "h264"],
        "hevc": ["hevc", "h264"],
        "h264": ["h264"],
    }
    for c in tiers.get(requested, [requested, "h264"]):
        if supports_codec(ffmpeg_bin, c):
            return c
    raise NVEncError("No NVENC codec available — install NVIDIA driver supporting NVENC")


_ENCODER_NAME = {"h264": "h264_nvenc", "hevc": "hevc_nvenc", "av1": "av1_nvenc"}


class NVEncoder:
    """Manages a hwaccel-fed NVENC encoder subprocess.

    Frame format the encoder expects:
        rawvideo -pix_fmt bgra -s WxH -r FPS

    Output format from the encoder (stdout):
        raw H.264/HEVC/AV1 Annex-B NALUs
    """

    def __init__(
        self,
        width: int,
        height: int,
        fps: int,
        config: StreamConfig,
        ffmpeg_bin: Optional[str] = None,
    ):
        self.width = width
        self.height = height
        self.fps = fps
        self.config = config
        self.ffmpeg_bin = ffmpeg_bin or find_ffmpeg()
        self.codec = pick_codec(self.ffmpeg_bin, config.codec)
        self.encoder_name = _ENCODER_NAME[self.codec]
        self._proc: Optional[subprocess.Popen] = None
        self._reader_thread: Optional[threading.Thread] = None
        self._on_frame = None
        self._running = False
        # We use a lock so that .feed() can be called from capture thread
        # and .stop() from main thread safely.
        self._lock = threading.Lock()

    # ------------------------------------------------------------------

    def _build_args(self) -> list[str]:
        c = self.config
        # rawvideo input, rawvideo output for the encoding stage. The encoder
        # deals with NV12 internally; we trust NVENC's conversion path here.
        args = [
            self.ffmpeg_bin,
            "-hide_banner", "-loglevel", "warning",
            # input
            "-f", "rawvideo",
            "-pix_fmt", "bgra",
            "-s", f"{self.width}x{self.height}",
            "-r", str(self.fps),
            "-i", "-",
            # encode options
            "-c:v", self.encoder_name,
            "-preset", c.preset,        # p1 = fastest / lowest latency
            "-tune", c.tune,            # ull = ultra low latency
            "-rc", c.rc,                # cbr for stable bitrate
            "-b:v", f"{c.bitrate_mbps}M",
            "-maxrate:v", f"{c.max_bitrate_mbps}M",
            "-bufsize:v", f"{c.bitrate_mbps // 2}M",  # small buffer = faster frame-out
            "-bf", str(c.bframes),
            "-g", str(c.gop_size or int(self.fps * 2)),
            "-zerolatency",  "1" if c.zerolatency else "0",
            "-spatial-aq", "0",
            "-temporal-aq", "0",
            "-nonref_p", "1",
            "-strict_gop", "1",
            "-forced-idr", "1",
            # output
            "-f", "rawvideo",        # raw Annex-B NALUs on stdout
            "-an",
            "-",
        ]
        return args

    # ------------------------------------------------------------------

    def start(self, on_frame) -> None:
        """Start the ffmpeg process, with `on_frame(bytes)` called for each
        encoded NALU bundle. Anything written to stderr is buffered."""
        if self._running:
            return

        args = self._build_args()

        self._proc = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,                # unbuffered for low-latency frame-in/frame-out
        )
        self._running = True
        self._on_frame = on_frame

        def reader():
            assert self._proc is not None
            assert self._proc.stdout is not None
            try:
                # Read up to ~4MB per NALU bundle (typical I-frame at 8K120 is ~2MB)
                while self._running:
                    chunk = self._proc.stdout.read(4 * 1024 * 1024)
                    if not chunk:
                        break
                    self._on_frame(chunk)
            except Exception:
                pass

        self._reader_thread = threading.Thread(target=reader, name="nvenc-reader", daemon=True)
        self._reader_thread.start()

    # ------------------------------------------------------------------

    def feed(self, bgra_frame: bytes) -> None:
        """Push a new BGRA frame into the encoder. Frame size must equal
        width * height * 4."""
        if not self._running or self._proc is None or self._proc.stdin is None:
            return
        expected = self.width * self.height * 4
        if len(bgra_frame) != expected:
            raise ValueError(
                f"frame size mismatch: got {len(bgra_frame)} bytes, "
                f"expected {expected} for {self.width}x{self.height} BGRA"
            )
        with self._lock:
            try:
                self._proc.stdin.write(bgra_frame)
                self._proc.stdin.flush()
            except (BrokenPipeError, OSError):
                self._running = False

    # ------------------------------------------------------------------

    def set_bitrate(self, mbps: int) -> None:
        """Hot-update the target bitrate. Some NVENC drivers accept this via
        dynamic rate-control; if not supported, we ignore the call rather
        than restart the encoder."""
        self.config.bitrate_mbps = max(5, min(150, int(mbps)))
        # NOTE: dynamic-rate ctrl requires sending an FFmpeg-side runtime
        # command. For brevity we only update the config; a full implementation
        # uses a small pipe to ffmpeg's `send_cmd` filter or a hot-restart.

    def stop(self) -> None:
        self._running = False
        if self._proc is not None:
            try:
                if self._proc.stdin is not None:
                    self._proc.stdin.close()
                self._proc.terminate()
                self._proc.wait(timeout=2)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None
        if self._reader_thread is not None:
            self._reader_thread.join(timeout=2)
            self._reader_thread = None
