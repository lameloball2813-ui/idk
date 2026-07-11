"""Smoke tests for the benchmark harness and ping/pong RTT protocol.

Ensures the benchmark's core paths run without a live server and that the
timestamped PING/PONG round-trips correctly.

Run:  python tests/test_bench.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from common.protocol import pack_ping, unpack_ping


def test_ping_roundtrip():
    ts = 1234567890123456
    assert unpack_ping(pack_ping(ts)) == ts


def test_ping_masks_high_bit():
    # Very large timestamps are masked to stay within signed int64.
    big = (1 << 63) + 5
    out = unpack_ping(pack_ping(big))
    assert out >= 0


def test_ping_short_payload_is_zero():
    assert unpack_ping(b"") == 0
    assert unpack_ping(b"\x00\x01") == 0


def test_bench_loopback_runs():
    # Import and run a tiny loopback benchmark; it must complete and not raise.
    from bench.latency_bench import bench_loopback
    bench_loopback(count=20)


def test_bench_transport_runs():
    from bench.latency_bench import bench_transport
    # Short, low-fps run just to exercise the frag/reassembly path.
    bench_transport(width=640, height=480, fps=30, bitrate_mbps=10, seconds=0.3)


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
