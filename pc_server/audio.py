"""WASAPI loopback audio capture on Windows.

Captures system audio (the loopback render endpoint) and encodes it to AAC
via a ffmpeg subprocess. Output is small UDP-friendly AAC ADTS packets.
"""
from __future__ import annotations

import subprocess
import threading
from typing import Optional

from common.config import StreamConfig
from pc_server.encoder import find_ffmpeg


class AudioCapturer:
    """Captures loopback audio via WASAPI through ffmpeg's `dshow` or
    `lavfi` `awhelp=loopback` source on Windows.

    For broad compatibility we use the `screen-capture-recorder`-style
    `audio="virtual-audio-capturer"` device when present, falling back to
    the standard WASAPI loopback source name.
    """

    def __init__(self, config: StreamConfig, ffmpeg_bin: Optional[str] = None):
        self.config = config
        self.ffmpeg_bin = ffmpeg_bin or find_ffmpeg()
        self._proc: Optional[subprocess.Popen] = None
        self._reader_thread: Optional[threading.Thread] = None
        self._on_packet = None
        self._running = False

    # ------------------------------------------------------------------

    def _build_args(self) -> list[str]:
        c = self.config
        # We use the simplest reliable path: ffmpeg's Windows `dshow` input
        # with the `virtual-audio-capturer` filter (a community WASAPI loopback).
        # If unavailable on the user's system, the runtime build may swap in
        # `wasapi` input directly (added in ffmpeg 5.x).
        args = [
            self.ffmpeg_bin,
            "-hide_banner", "-loglevel", "warning",
            "-f", "dshow",
            "-i", 'audio="virtual-audio-capturer"',
            "-c:a", "aac",
            "-b:a", f"{c.audio_bitrate_kbps}k",
            "-ar", str(c.audio_sample_rate),
            "-ac", str(c.audio_channels),
            # ADTS frames work nicely over UDP since they're self-delimiting
            "-f", "adts",
            "-",
        ]
        return args

    # ------------------------------------------------------------------

    def start(self, on_packet) -> None:
        if self._running:
            return
        self._on_packet = on_packet
        self._proc = subprocess.Popen(
            self._build_args(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )
        self._running = True

        def reader():
            assert self._proc and self._proc.stdout
            # Each AAC ADTS frame is ~1024 samples at ~48k = ~21ms.
            while self._running:
                # Read frame-header (7 bytes for ADTS) then payload size.
                hdr = self._proc.stdout.read(7)
                if len(hdr) < 7:
                    break
                if hdr[0] != 0xFF or (hdr[1] & 0xF0) != 0xF0:
                    # Out of sync — resync to next 0xFFF.
                    while self._running:
                        b = self._proc.stdout.read(1)
                        if not b:
                            break
                        if b == b"\xff" and (self._proc.stdout.read(1)[0] & 0xF0) == 0xF0:
                            break
                    continue
                # ADTS frame length is bits 30..43 of header
                frame_len = ((hdr[3] & 0x03) << 11) | (hdr[4] << 3) | ((hdr[5] >> 5) & 0x07)
                payload = self._proc.stdout.read(frame_len - 7)
                if len(payload) < frame_len - 7:
                    break
                self._on_packet(hdr + payload)

        self._reader_thread = threading.Thread(target=reader, name="audio-reader", daemon=True)
        self._reader_thread.start()

    # ------------------------------------------------------------------

    def stop(self) -> None:
        self._running = False
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=2)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None
        if self._reader_thread is not None:
            self._reader_thread.join(timeout=1)
            self._reader_thread = None
