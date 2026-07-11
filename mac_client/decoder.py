"""Hardware-accelerated video decoder on macOS using ffmpeg's VideoToolbox.

Receives Annex-B NALU bundles from the network receiver, hands them to an
ffmpeg subprocess that decodes via VideoToolbox on the GPU (or software when
hardware decode isn't available for the codec on this Mac), and emits decoded
BGRA frames for display via pygame.

Works on both Apple Silicon and Intel Macs:
  - We use `-hwaccel videotoolbox` (NOT the `*_videotoolbox` *encoders*) so the
    plain h264/hevc/av1 decoders run on the GPU when supported.
  - On Intel Macs (no AV1 hardware decode; older iGPUs lack HEVC), we fall back
    to software decode automatically, and can retry in software if the GPU path
    fails to produce frames.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
from typing import Optional, Callable

from common.config import StreamConfig
from mac_client.platform_mac import find_ffmpeg, videotoolbox_supports, describe


class VideoDecoder:
    """Drives an ffmpeg subprocess for hardware-accelerated decoding.

    Input  : Annex-B H.264/HEVC/AV1 NALUs (piped via stdin).
    Output : rawvideo BGRA frames on stdout, called back per frame.

    If hardware decode is unavailable (or fails to yield frames within the
    startup window), the decoder transparently restarts in software mode.
    """

    def __init__(self, codec: str, width: int, height: int,
                 config: StreamConfig, ffmpeg_bin: Optional[str] = None,
                 on_frame: Optional[Callable[[bytes], None]] = None,
                 force_software: bool = False):
        self.codec = codec        # "h264", "hevc", "av1"
        self.width = width
        self.height = height
        self.config = config
        self.ffmpeg_bin = ffmpeg_bin or find_ffmpeg()
        self._on_frame = on_frame
        self._proc: Optional[subprocess.Popen] = None
        self._reader: Optional[threading.Thread] = None
        self._running = False
        # Decide whether to try hardware decode for this codec on this Mac.
        self.use_hw = (not force_software
                       and videotoolbox_supports(codec, self.ffmpeg_bin))
        self._frames_emitted = 0

    def _build_args(self) -> list[str]:
        ff_codec = {"h264": "h264", "hevc": "hevc", "av1": "av1"}[self.codec]
        args = [
            self.ffmpeg_bin,
            "-hide_banner", "-loglevel", "warning",
            # Low-latency demux of the piped Annex-B stream.
            "-probesize",  "32",
            "-analyzeduration", "0",
            "-flags", "low_delay",
            "-fflags", "nobuffer",
        ]
        # Hardware decode: request VideoToolbox and let it read frames back to
        # system memory as BGRA. On Intel Macs this uses the Intel/AMD GPU;
        # on Apple Silicon the media engine. NOTE: -hwaccel goes BEFORE -i.
        if self.use_hw:
            args += ["-hwaccel", "videotoolbox",
                     "-hwaccel_output_format", "nv12"]
        args += [
            "-f", ff_codec,
            "-i", "-",
            "-pix_fmt", "bgra",
            "-f", "rawvideo",
            "-",
        ]
        return args

    def start(self) -> None:
        if self._running:
            return
        info = describe()
        mode = "hardware(VideoToolbox)" if self.use_hw else "software"
        print(f"[INFO] decoder: {self.codec} via {mode} on {info['arch']} Mac")
        self._spawn()

    def _spawn(self) -> None:
        self._proc = subprocess.Popen(
            self._build_args(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )
        self._running = True
        self._frames_emitted = 0

        frame_bytes = self.width * self.height * 4

        def reader():
            assert self._proc and self._proc.stdout
            try:
                while self._running:
                    buf = self._proc.stdout.read(frame_bytes)
                    if len(buf) != frame_bytes:
                        break
                    self._frames_emitted += 1
                    if self._on_frame:
                        self._on_frame(buf)
            except Exception:
                pass
            finally:
                self._running = False

        self._reader = threading.Thread(target=reader, daemon=True,
                                         name="vt-decoder")
        self._reader.start()

    def fallback_to_software(self) -> bool:
        """Restart the decoder in software mode. Returns True if a switch
        actually happened (i.e. we weren't already in software)."""
        if not self.use_hw:
            return False
        print("[WARN] hardware decode produced no frames; "
              "falling back to software decode")
        self._teardown_proc()
        self.use_hw = False
        self._spawn()
        return True

    def frames_emitted(self) -> int:
        return self._frames_emitted

    def feed(self, nalus: bytes) -> None:
        if not self._running or self._proc is None or self._proc.stdin is None:
            return
        try:
            self._proc.stdin.write(nalus)
            self._proc.stdin.flush()
        except (BrokenPipeError, OSError):
            self._running = False

    def _teardown_proc(self) -> None:
        self._running = False
        if self._proc is not None:
            try:
                if self._proc.stdin:
                    self._proc.stdin.close()
                self._proc.terminate()
                self._proc.wait(timeout=2)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None
        if self._reader is not None and self._reader is not threading.current_thread():
            self._reader.join(timeout=1)
            self._reader = None

    def stop(self) -> None:
        self._teardown_proc()

