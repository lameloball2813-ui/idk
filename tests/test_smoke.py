"""Loopback smoke tests for the EthStream protocol and transport layers.

These tests do NOT require ffmpeg, a GPU, pygame, or Windows. They verify:
  - protocol packing/unpacking round-trips
  - TCP control-channel framing delivers whole messages
  - UDP video fragmentation + reassembly reconstructs the original frame

Run:  python -m pytest tests/  (or)  python tests/test_smoke.py
"""
from __future__ import annotations

import os
import socket
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from common.protocol import (
    CtrlMsg, HelloPayload, OllehPayload, InputEvent, InputType,
    pack_input_batch, unpack_input_batch, pack_params, unpack_params,
    pack_flow_ctrl, unpack_flow_ctrl,
)
from common.transport import ControlChannel, VideoSender, VideoReceiver


def test_hello_roundtrip():
    h = HelloPayload("mac-client")
    assert HelloPayload.unpack(h.pack()).client_name == "mac-client"


def test_olleh_roundtrip():
    o = OllehPayload(3840, 2160, 144, "hevc", 48000, 2)
    got = OllehPayload.unpack(o.pack())
    assert (got.width, got.height, got.fps, got.codec) == (3840, 2160, 144, "hevc")
    assert got.audio_rate == 48000 and got.audio_channels == 2


def test_params_roundtrip():
    data = pack_params(2560, 1440, 240, "av1", 80)
    assert unpack_params(data) == (2560, 1440, 240, "av1", 80)


def test_flow_ctrl_roundtrip():
    assert unpack_flow_ctrl(pack_flow_ctrl(25, 60)) == (25, 60)


def test_input_batch_roundtrip():
    events = [
        InputEvent(int(InputType.KEY_DOWN), 0, 0x57, 1, 0),   # W down
        InputEvent(int(InputType.MOUSE_MOVE), 0, 0, 12, -8),  # mouse move
        InputEvent(int(InputType.GAMEPAD_AXIS), 1, 0, 16384, 0),
    ]
    out = unpack_input_batch(pack_input_batch(events))
    assert len(out) == 3
    assert out[0].type == int(InputType.KEY_DOWN) and out[0].code == 0x57
    assert out[1].value == 12 and out[1].value2 == -8
    assert out[2].value == 16384


def test_control_channel_loopback():
    """Verify the TCP control channel frames and delivers whole messages."""
    a, b = socket.socketpair()
    received: list[tuple[int, bytes]] = []
    done = threading.Event()

    def on_msg(mtype, payload):
        if mtype == -1:
            return
        received.append((mtype, payload))
        if len(received) == 3:
            done.set()

    server = ControlChannel(b, on_msg)
    client = ControlChannel(a, lambda *_: None)

    client.send(CtrlMsg.HELLO, HelloPayload("mac-client").pack())
    client.send(CtrlMsg.INPUT, pack_input_batch(
        [InputEvent(int(InputType.KEY_DOWN), 0, 0x41, 1, 0)]))
    client.send(CtrlMsg.PING)

    assert done.wait(timeout=3.0), "did not receive all 3 messages"
    types = [m[0] for m in received]
    assert types == [int(CtrlMsg.HELLO), int(CtrlMsg.INPUT), int(CtrlMsg.PING)]

    events = unpack_input_batch(received[1][1])
    assert events[0].code == 0x41

    client.close()
    server.close()


def test_video_fragmentation_reassembly():
    """A frame larger than one MTU must reassemble byte-for-byte."""
    recv_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    recv_sock.bind(("127.0.0.1", 0))
    port = recv_sock.getsockname()[1]
    recv_sock.settimeout(2.0)

    send_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sender = VideoSender(send_sock)

    original = bytes((i % 256) for i in range(10000))  # ~7 fragments
    reassembled: dict[int, bytes] = {}
    got = threading.Event()

    receiver = VideoReceiver(
        on_frame=lambda fid, data: (reassembled.__setitem__(fid, data), got.set()))

    def rx():
        while not got.is_set():
            try:
                dg, _ = recv_sock.recvfrom(65536)
                receiver.handle(dg)
            except socket.timeout:
                break

    t = threading.Thread(target=rx, daemon=True)
    t.start()

    time.sleep(0.05)
    n = sender.send_frame(42, original, ("127.0.0.1", port))
    assert n > 1, "expected multiple fragments"

    assert got.wait(timeout=2.0), "frame not reassembled"
    assert reassembled[42] == original

    recv_sock.close()
    send_sock.close()


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in tests:
        try:
            fn()
            print(f"PASS  {fn.__name__}")
        except Exception as e:
            failed += 1
            print(f"FAIL  {fn.__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
