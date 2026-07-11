"""Wire protocol: packet framing and message types for EthStream.

Protocol overview
=================

Three logical channels:

1. **TCP control channel** (port 9000)
   - Handshake (HELLO / OLLEH exchange carrying monitor info and codec caps)
   - **Input events** from Mac -> PC (binary framed messages)
   - Heartbeats (PING/PONG) for liveness

2. **UDP video channel** (port 9001)
   - Each NALU is fragmented into <= 1400-byte chunks to stay under typical MTU.
   - Each chunk carries: stream_id | frame_id | frag_id | frag_count | payload.

3. **UDP audio channel** (port 9002)
   - Small, self-contained AAC/Opus packets (no fragmentation needed at
     gigabit speeds with our bitrate).

The framing helpers below are shared by both ends so message layouts are
identical regardless of platform.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntEnum
from typing import Optional


# ----------------------------------------------------------------------------
# Magic + version
# ----------------------------------------------------------------------------
PROTOCOL_MAGIC = 0x4553  # "ES"
PROTOCOL_VERSION = 1

# ----------------------------------------------------------------------------
# Message types (used on the TCP control channel)
# ----------------------------------------------------------------------------
class CtrlMsg(IntEnum):
    HELLO      = 1     # client -> server : initiate session
    OLLEH      = 2     # server -> client : accept + server caps
    INPUT      = 3     # client -> server : an input event batch
    PING       = 4
    PONG       = 5
    BYE        = 6
    PARAMS     = 7     # server -> client : runtime parameters (codec, width, ...)
    FLOW_CTRL  = 8     # client -> server : dynamic-bitrate / FPS hints

# ----------------------------------------------------------------------------
# Input event types (payload of CtrlMsg.INPUT)
# ----------------------------------------------------------------------------
class InputType(IntEnum):
    KEY_DOWN   = 1
    KEY_UP     = 2
    MOUSE_MOVE = 3
    MOUSE_DOWN = 4
    MOUSE_UP   = 5
    MOUSE_WHEEL = 6
    GAMEPAD_AXIS   = 7
    GAMEPAD_BUTTON = 8
    GAMEPAD_SET    = 9   # virtual gamepad connect/disconnect

# ----------------------------------------------------------------------------
# TCP control-frame header
# ----------------------------------------------------------------------------
#  uint16 magic  | uint8 version | uint8 type | uint32 payload_len
CTRL_HEADER_FMT = ">HBBi"
CTRL_HEADER_SIZE = struct.calcsize(CTRL_HEADER_FMT)


def pack_ctrl(msg_type: CtrlMsg, payload: bytes = b"") -> bytes:
    return struct.pack(CTRL_HEADER_FMT, PROTOCOL_MAGIC, PROTOCOL_VERSION,
                       int(msg_type), len(payload)) + payload


def parse_ctrl_header(buf: bytes) -> Optional[tuple[int, int, int, int]]:
    """Return (magic, version, type, payload_len) or None if not enough bytes."""
    if len(buf) < CTRL_HEADER_SIZE:
        return None
    magic, version, mtype, plen = struct.unpack(CTRL_HEADER_FMT, buf[:CTRL_HEADER_SIZE])
    if magic != PROTOCOL_MAGIC or version != PROTOCOL_VERSION:
        raise ValueError(f"bad magic/version: {magic:#x} v{version}")
    return magic, version, mtype, plen


# ----------------------------------------------------------------------------
# Handshake payloads
# ----------------------------------------------------------------------------
@dataclass
class HelloPayload:
    client_name: str = "mac-client"

    def pack(self) -> bytes:
        name = self.client_name.encode("utf-8")[:32]
        name = name + b"\x00" * (32 - len(name))
        return name

    @classmethod
    def unpack(cls, data: bytes) -> "HelloPayload":
        name = data[:32].rstrip(b"\x00").decode("utf-8", errors="replace")
        return cls(name)


@dataclass
class OllehPayload:
    width: int
    height: int
    fps: int
    codec: str           # "h264" / "hevc" / "av1"
    audio_rate: int
    audio_channels: int

    FMT = ">HHHH32sHH"

    def pack(self) -> bytes:
        codec = self.codec.encode("utf-8")[:32]
        codec = codec + b"\x00" * (32 - len(codec))
        return struct.pack(
            self.FMT,
            self.width, self.height, self.fps, 0,
            codec, self.audio_rate, self.audio_channels,
        )

    @classmethod
    def unpack(cls, data: bytes) -> "OllehPayload":
        w, h, fps, _, codec_b, ar, ac = struct.unpack(cls.FMT, data)
        codec = codec_b.rstrip(b"\x00").decode("ascii", errors="replace")
        return cls(w, h, fps, codec, ar, ac)


# ----------------------------------------------------------------------------
# Runtime parameters message (CtrlMsg.PARAMS)
# ----------------------------------------------------------------------------
PARAMS_FMT = ">HHHH32sI"  # width, height, fps, _, codec, bitrate


def pack_params(width: int, height: int, fps: int, codec: str, bitrate_mbps: int) -> bytes:
    c = codec.encode("utf-8")[:32]
    c = c + b"\x00" * (32 - len(c))
    return struct.pack(PARAMS_FMT, width, height, fps, 0, c, bitrate_mbps)


def unpack_params(data: bytes):
    w, h, fps, _, codec_b, bitrate = struct.unpack(PARAMS_FMT, data)
    codec = codec_b.rstrip(b"\x00").decode("ascii", errors="replace")
    return w, h, fps, codec, bitrate


# ----------------------------------------------------------------------------
# Input event payload (CtrlMsg.INPUT)
# ----------------------------------------------------------------------------
# Each event is a fixed-size record:
#
#   uint8 type | uint8 flags | uint16 code_or_button | int32 value_or_dx | int32 value2_or_dy
#
# A batch is prefix u16 count + N records packed back-to-back.
INPUT_EVENT_FMT = ">BBHii"
INPUT_EVENT_SIZE = struct.calcsize(INPUT_EVENT_FMT)


@dataclass
class InputEvent:
    type: int
    flags: int
    code: int       # key code / mouse button / gamepad index
    value: int      # state / dx / axis value (scaled int)
    value2: int = 0 # dy / axis 2

    def pack(self) -> bytes:
        return struct.pack(INPUT_EVENT_FMT, self.type, self.flags, self.code,
                           self.value, self.value2)

    @classmethod
    def unpack(cls, data: bytes) -> "InputEvent":
        t, f, c, v1, v2 = struct.unpack(INPUT_EVENT_FMT, data)
        return cls(t, f, c, v1, v2)


def pack_input_batch(events: list[InputEvent]) -> bytes:
    out = bytearray(struct.pack(">H", len(events)))
    for e in events:
        out += e.pack()
    return bytes(out)


def unpack_input_batch(data: bytes) -> list[InputEvent]:
    if len(data) < 2:
        return []
    count = struct.unpack(">H", data[:2])[0]
    out = []
    off = 2
    for _ in range(count):
        if off + INPUT_EVENT_SIZE > len(data):
            break
        out.append(InputEvent.unpack(data[off:off + INPUT_EVENT_SIZE]))
        off += INPUT_EVENT_SIZE
    return out


# ----------------------------------------------------------------------------
# Flow-control payload (CtrlMsg.FLOW_CTRL)
# ----------------------------------------------------------------------------
FLOW_CTRL_FMT = ">ii"  # target_latency_ms, suggested_bitrate_mbps  (0 = unchanged)


def pack_flow_ctrl(target_latency_ms: int, suggested_bitrate_mbps: int) -> bytes:
    return struct.pack(FLOW_CTRL_FMT, target_latency_ms, suggested_bitrate_mbps)


def unpack_flow_ctrl(data: bytes) -> tuple[int, int]:
    return struct.unpack(FLOW_CTRL_FMT, data)


# ----------------------------------------------------------------------------
# Ping/Pong timestamp payload (CtrlMsg.PING / CtrlMsg.PONG)
# ----------------------------------------------------------------------------
# The client stamps a monotonic-ns timestamp into PING; the server echoes the
# exact bytes back in PONG. The client subtracts to get round-trip time without
# needing clock sync between the two machines.
PING_FMT = ">q"  # int64 nanoseconds (client monotonic clock)


def pack_ping(ts_ns: int) -> bytes:
    return struct.pack(PING_FMT, ts_ns & 0x7FFFFFFFFFFFFFFF)


def unpack_ping(data: bytes) -> int:
    if len(data) < struct.calcsize(PING_FMT):
        return 0
    return struct.unpack(PING_FMT, data[:struct.calcsize(PING_FMT)])[0]



# ----------------------------------------------------------------------------
# UDP video-frame fragmentation
# ----------------------------------------------------------------------------
VIDEO_CHUNK_FMT = ">IIHH"  # frame_id, frag_id, frag_count, _ (size derived from datagram)
VIDEO_HEADER_SIZE = struct.calcsize(VIDEO_CHUNK_FMT)
MAX_VIDEO_PAYLOAD = 1400 - VIDEO_HEADER_SIZE


def pack_video_chunk(frame_id: int, frag_id: int, frag_count: int, payload: bytes) -> bytes:
    return struct.pack(VIDEO_CHUNK_FMT, frame_id, frag_id, frag_count, 0) + payload


def parse_video_chunk(datagram: bytes):
    if len(datagram) < VIDEO_HEADER_SIZE:
        return None
    frame_id, frag_id, frag_count, _ = struct.unpack(
        VIDEO_CHUNK_FMT, datagram[:VIDEO_HEADER_SIZE])
    payload = datagram[VIDEO_HEADER_SIZE:]
    return frame_id, frag_id, frag_count, payload


# ----------------------------------------------------------------------------
# UDP audio packet
# ----------------------------------------------------------------------------
AUDIO_HEADER_FMT = ">II"  # seq, timestamp (samples)
AUDIO_HEADER_SIZE = struct.calcsize(AUDIO_HEADER_FMT)


def pack_audio_packet(seq: int, ts: int, payload: bytes) -> bytes:
    return struct.pack(AUDIO_HEADER_FMT, seq, ts) + payload


def parse_audio_packet(datagram: bytes):
    if len(datagram) < AUDIO_HEADER_SIZE:
        return None
    seq, ts = struct.unpack(AUDIO_HEADER_FMT, datagram[:AUDIO_HEADER_SIZE])
    return seq, ts, datagram[AUDIO_HEADER_SIZE:]
