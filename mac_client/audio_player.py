"""Audio playback on the Mac using PyAudio.

Pulls AAC ADTS packets off the network, hands them to ffmpeg for decode to
PCM, and renders PCM via PyAudio's callback. The callback approach avoids
blocking the receiving thread and gives us sub-10ms latency targets.
"""
from __future__ import annotations

import subprocess
import threading
from queue import Queue
from typing import Optional, Callable

from mac_client.platform_mac import find_ffmpeg
from common.config import StreamConfig


class AudioPlayer:
    def __init__(self, config: StreamConfig, ffmpeg_bin: Optional[str] = None):
        self.config = config
        self.ffmpeg_bin = ffmpeg_bin or find_ffmpeg()
        self._proc: Optional[subprocess.Popen] = None
        self._reader: Optional[threading.Thread] = None
        self._pyaudio = None
        self._stream = None
        self._running = False
        self._queue: Queue[bytes] = Queue(maxsize=120)
        self._buffer_lock = threading.Lock()

    def _build_args(self) -> list[str]:
        c = self.config
        return [
            self.ffmpeg_bin,
            "-hide_banner", "-loglevel", "warning",
            "-probesize", "32",
            "-analyzeduration", "0",
            "-fflags", "nobuffer",
            "-flags", "low_delay",
            "-f", "adts",                # input codec container
            "-i", "-",
            "-c:a", "pcm_s16le",
            "-ar", str(c.audio_sample_rate),
            "-ac", str(c.audio_channels),
            "-f", "s16le",
            "-",
        ]

    def start(self) -> None:
        try:
            import pyaudio
        except ImportError as e:
            raise RuntimeError(
                "pyaudio not installed: `pip install pyaudio`. "
                "On Apple Silicon you may also need `brew install portaudio`."
            ) from e

        self._proc = subprocess.Popen(
            self._build_args(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )

        self._pyaudio = pyaudio.PyAudio()
        c = self.config

        # callback for output stream
        def callback(in_data, frame_count, time_info, status):
            chunk = frame_count * c.audio_channels * 2  # s16le
            out = b""
            while len(out) < chunk:
                try:
                    out += self._queue.get_nowait()
                except Exception:
                    break
            if len(out) < chunk:
                out += b"\x00" * (chunk - len(out))
            return (out, pyaudio.paContinue)

        self._stream = self._pyaudio.open(
            format=pyaudio.paInt16,
            channels=c.audio_channels,
            rate=c.audio_sample_rate,
            output=True,
            frames_per_buffer=1024,
            stream_callback=callback,
        )
        self._running = True

        def reader():
            assert self._proc and self._proc.stdout
            try:
                while self._running:
                    data = self._proc.stdout.read(4096)
                    if not data:
                        break
                    try:
                        self._queue.put_nowait(data)
                    except Exception:
                        # drop oldest to maintain low latency
                        try:
                            self._queue.get_nowait()
                            self._queue.put_nowait(data)
                        except Exception:
                            pass
            finally:
                self._running = False

        self._reader = threading.Thread(target=reader, daemon=True,
                                         name="audio-pcm-reader")
        self._reader.start()

    def feed(self, adts_packet: bytes) -> None:
        if not self._proc or not self._proc.stdin:
            return
        try:
            self._proc.stdin.write(adts_packet)
            self._proc.stdin.flush()
        except (BrokenPipeError, OSError):
            self._running = False

    def stop(self) -> None:
        self._running = False
        try:
            if self._stream:
                self._stream.stop_stream()
                self._stream.close()
        except Exception:
            pass
        try:
            if self._pyaudio:
                self._pyaudio.terminate()
        except Exception:
            pass
        if self._proc:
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
        if self._reader:
            self._reader.join(timeout=1)
            self._reader = None
