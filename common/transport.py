"""Low-latency transport: TCP control + input channel, UDP video and audio.

Used by both the PC server and the Mac client. The transport layer abstracts
socket plumbing so the server/client logic stays platform-agnostic.
"""
from __future__ import annotations

import socket
import struct
import threading
import time
from typing import Optional, Callable

from common.protocol import (
    CTRL_HEADER_SIZE, pack_ctrl, parse_ctrl_header, CtrlMsg,
    pack_video_chunk, parse_video_chunk, MAX_VIDEO_PAYLOAD,
    pack_audio_packet, parse_audio_packet,
)


# ----------------------------------------------------------------------------
# TCP control / input channel
# ----------------------------------------------------------------------------
class ControlChannel:
    """Length-prefixed TCP channel that delivers complete CtrlMsg entries to
    a callback. Thread-safe to send() from any thread."""

    def __init__(self, sock: socket.socket, on_message: Callable[[int, bytes], None]):
        self._sock = sock
        self._on_message = on_message
        self._send_lock = threading.Lock()
        self._rx_buf = bytearray()
        self._running = True
        self._reader = threading.Thread(target=self._read_loop, daemon=True,
                                         name="ctrl-reader")
        self._reader.start()

    # ------------------------------------------------------------------

    def _read_loop(self) -> None:
        try:
            while self._running:
                data = self._sock.recv(4096)
                if not data:
                    break
                self._rx_buf += data
                self._drain_buffer()
        except OSError:
            pass
        finally:
            if self._running:
                self._running = False
                try:
                    self._on_message(-1, b"")
                except Exception:
                    pass

    def _drain_buffer(self) -> None:
        while True:
            hdr = parse_ctrl_header(bytes(self._rx_buf))
            if hdr is None:
                return
            _, _, mtype, plen = hdr
            if len(self._rx_buf) < CTRL_HEADER_SIZE + plen:
                return
            payload = bytes(self._rx_buf[CTRL_HEADER_SIZE:CTRL_HEADER_SIZE + plen])
            del self._rx_buf[:CTRL_HEADER_SIZE + plen]
            self._on_message(mtype, payload)

    # ------------------------------------------------------------------

    def send(self, mtype: CtrlMsg, payload: bytes = b"") -> bool:
        if not self._running:
            return False
        try:
            with self._send_lock:
                self._sock.sendall(pack_ctrl(mtype, payload))
            return True
        except OSError:
            self._running = False
            return False

    def close(self) -> None:
        self._running = False
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
            self._sock.close()
        except OSError:
            pass


# ----------------------------------------------------------------------------
# UDP video channel: send side (PC) + reassembly (Mac)
# ----------------------------------------------------------------------------
class VideoSender:
    def __init__(self, sock: socket.socket, mtu: int = 1400):
        self._sock = sock
        self.mtu = mtu
        self._counter = 0
        self._send_lock = threading.Lock()

    def send_frame(self, frame_id: int, nalus: bytes,
                   dest: tuple[str, int]) -> int:
        """Fragment an encoded frame (Annex-B NAL bundle) into <= mtu sized
        UDP datagrams and send. Returns the number of packets sent."""
        sent = 0
        frag_count = (len(nalus) + MAX_VIDEO_PAYLOAD - 1) // MAX_VIDEO_PAYLOAD
        if frag_count == 0:
            # Tiny frames still want a single chunk to mark end-of-frame.
            frag_count = 1

        for i in range(frag_count):
            chunk = nalus[i * MAX_VIDEO_PAYLOAD:(i + 1) * MAX_VIDEO_PAYLOAD]
            pkt = pack_video_chunk(frame_id, i, frag_count, chunk)
            with self._send_lock:
                try:
                    self._sock.sendto(pkt, dest)
                except OSError:
                    break
            sent += 1
        return sent


class VideoReceiver:
    """Reassembles NALU bundles from UDP chunks, dropping incomplete or stale
    frames aggressively for lowest latency."""

    def __init__(self, on_frame: Callable[[int, bytes], None],
                 jitter_buffer_frames: int = 0):
        self._on_frame = on_frame
        self.jitter_buffer_frames = jitter_buffer_frames
        self._fragments: dict[int, dict[int, bytes]] = {}
        self._frame_ids: list[int] = []
        self._lock = threading.Lock()

    # ------------------------------------------------------------------

    def handle(self, datagram: bytes):
        hdr = parse_video_chunk(datagram)
        if hdr is None:
            return
        frame_id, frag_id, frag_count, payload = hdr
        with self._lock:
            frame = self._fragments.setdefault(frame_id, {})
            frame[frag_id] = payload
            if len(frame) == frag_count:
                nalus = b"".join(frame[i] for i in range(frag_count))
                del self._fragments[frame_id]
                # Drop any in-flight frames older than the one we just completed
                for fid in list(self._fragments):
                    if fid < frame_id:
                        self._fragments.pop(fid, None)
                self._on_frame(frame_id, nalus)


# ----------------------------------------------------------------------------
# UDP audio channel
# ----------------------------------------------------------------------------
class AudioSender:
    def __init__(self, sock: socket.socket):
        self._sock = sock
        self._seq = 0

    def send_packet(self, payload: bytes, sample_ts: int,
                    dest: tuple[str, int]) -> None:
        self._seq += 1
        try:
            self._sock.sendto(pack_audio_packet(self._seq, sample_ts, payload), dest)
        except OSError:
            pass


class AudioReceiver:
    def __init__(self, on_packet: Callable[[bytes, int], None]):
        self._on_packet = on_packet

    def handle(self, datagram: bytes):
        hdr = parse_audio_packet(datagram)
        if hdr is None:
            return
        _seq, ts, payload = hdr
        self._on_packet(payload, ts)
