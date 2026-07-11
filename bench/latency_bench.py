"""EthStream latency & throughput benchmark harness.

Measures the parts of the pipeline you can quantify without a second machine,
plus a live network probe you can point at a running server.

Modes
-----
  loopback   : Spin up a control channel over a socketpair and measure
               protocol + framing RTT (no network, isolates CPU/serialization).

  net        : Connect to a running EthStream server (--host) and measure real
               control-channel RTT over your Ethernet link using timestamped
               PING/PONG. Reports min/avg/p50/p95/max over N samples.

  transport  : Measure UDP video fragmentation + reassembly throughput for a
               synthetic frame stream at a target resolution/bitrate — tells you
               whether the Python send/reassembly path can keep up with your
               target fps before you involve the GPU.

Examples
--------
  python bench/latency_bench.py loopback
  python bench/latency_bench.py net --host 192.168.1.50 --count 200
  python bench/latency_bench.py transport --width 2560 --height 1440 --fps 144
"""
from __future__ import annotations

import argparse
import os
import socket
import statistics
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from common.protocol import (
    CtrlMsg, HelloPayload, pack_ping, unpack_ping,
)
from common.transport import ControlChannel, VideoSender, VideoReceiver


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _summarize(name: str, samples_ms: list[float]) -> None:
    if not samples_ms:
        print(f"{name}: no samples")
        return
    s = sorted(samples_ms)
    p = lambda q: s[min(len(s) - 1, int(q * len(s)))]
    print(f"\n{name}  (n={len(s)})")
    print(f"  min  {min(s):8.3f} ms")
    print(f"  avg  {statistics.fmean(s):8.3f} ms")
    print(f"  p50  {p(0.50):8.3f} ms")
    print(f"  p95  {p(0.95):8.3f} ms")
    print(f"  max  {max(s):8.3f} ms")
    if len(s) > 1:
        print(f"  jit  {statistics.pstdev(s):8.3f} ms (stddev)")


# ---------------------------------------------------------------------------
# loopback: control-channel RTT over an in-process socketpair
# ---------------------------------------------------------------------------
def bench_loopback(count: int) -> None:
    a, b = socket.socketpair()

    # Echo server: bounce PONG with the same payload.
    def on_server(mtype, payload):
        if mtype == int(CtrlMsg.PING):
            server.send(CtrlMsg.PONG, payload)

    pongs: list[float] = []
    got = threading.Event()

    def on_client(mtype, payload):
        if mtype == int(CtrlMsg.PONG):
            sent = unpack_ping(payload)
            if sent:
                pongs.append((time.monotonic_ns() - sent) / 1e6)
            if len(pongs) >= count:
                got.set()

    server = ControlChannel(b, on_server)
    client = ControlChannel(a, on_client)

    time.sleep(0.05)
    for _ in range(count):
        client.send(CtrlMsg.PING, pack_ping(time.monotonic_ns()))
        time.sleep(0.001)

    got.wait(timeout=10)
    _summarize("loopback control RTT", pongs)
    client.close()
    server.close()


# ---------------------------------------------------------------------------
# net: RTT to a real server over Ethernet
# ---------------------------------------------------------------------------
def bench_net(host: str, port: int, count: int) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    sock.settimeout(5.0)
    sock.connect((host, port))

    rtts: list[float] = []
    done = threading.Event()

    def on_msg(mtype, payload):
        if mtype == int(CtrlMsg.PONG):
            sent = unpack_ping(payload)
            if sent:
                rtts.append((time.monotonic_ns() - sent) / 1e6)
            if len(rtts) >= count:
                done.set()

    ch = ControlChannel(sock, on_msg)
    # Handshake so the server treats us as a client and its heartbeat/echo runs.
    ch.send(CtrlMsg.HELLO, HelloPayload("bench").pack())
    time.sleep(0.2)

    print(f"pinging {host}:{port} x{count} ...")
    for _ in range(count):
        ch.send(CtrlMsg.PING, pack_ping(time.monotonic_ns()))
        time.sleep(0.01)

    done.wait(timeout=max(5.0, count * 0.05))
    _summarize(f"network control RTT to {host}", rtts)
    ch.send(CtrlMsg.BYE)
    ch.close()


# ---------------------------------------------------------------------------
# transport: UDP fragmentation + reassembly throughput
# ---------------------------------------------------------------------------
def bench_transport(width: int, height: int, fps: int, bitrate_mbps: int,
                    seconds: float) -> None:
    # Estimate per-frame encoded size from the target bitrate.
    frame_bytes = int(bitrate_mbps * 1_000_000 / 8 / max(1, fps))
    frame_bytes = max(frame_bytes, 1200)
    payload = bytes((i % 256) for i in range(frame_bytes))

    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 * 1024 * 1024)
    rx.bind(("127.0.0.1", 0))
    port = rx.getsockname()[1]
    rx.settimeout(1.0)

    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    tx.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 8 * 1024 * 1024)
    sender = VideoSender(tx)

    completed = {"n": 0}
    per_frame_latency: list[float] = []
    send_times: dict[int, float] = {}
    stop = threading.Event()

    def on_frame(fid, data):
        completed["n"] += 1
        t0 = send_times.pop(fid, None)
        if t0 is not None:
            per_frame_latency.append((time.monotonic() - t0) * 1000.0)

    receiver = VideoReceiver(on_frame=on_frame)

    def rx_loop():
        while not stop.is_set():
            try:
                dg, _ = rx.recvfrom(65536)
                receiver.handle(dg)
            except socket.timeout:
                continue
            except OSError:
                return

    t = threading.Thread(target=rx_loop, daemon=True)
    t.start()

    print(f"transport bench: {width}x{height}@{fps} ~{bitrate_mbps}Mbps "
          f"-> {frame_bytes} bytes/frame, {seconds}s")
    frame_interval = 1.0 / fps
    frame_id = 0
    packets = 0
    start = time.monotonic()
    next_t = start
    while time.monotonic() - start < seconds:
        frame_id += 1
        send_times[frame_id] = time.monotonic()
        packets += sender.send_frame(frame_id, payload, ("127.0.0.1", port))
        next_t += frame_interval
        sleep = next_t - time.monotonic()
        if sleep > 0:
            time.sleep(sleep)

    time.sleep(0.3)  # let stragglers arrive
    stop.set()
    elapsed = time.monotonic() - start

    sent = frame_id
    recv = completed["n"]
    loss = 100.0 * (1 - recv / sent) if sent else 0
    mbps = packets * 1400 * 8 / elapsed / 1e6
    print(f"\nframes sent      : {sent}")
    print(f"frames reassembled: {recv}  ({loss:.2f}% loss)")
    print(f"udp packets      : {packets}")
    print(f"wire throughput  : {mbps:.1f} Mbps")
    print(f"achieved fps     : {recv / elapsed:.1f}")
    _summarize("frame fragment->reassembly latency", per_frame_latency)

    rx.close()
    tx.close()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main():
    p = argparse.ArgumentParser("EthStream benchmark")
    sub = p.add_subparsers(dest="mode", required=True)

    lp = sub.add_parser("loopback", help="in-process control-channel RTT")
    lp.add_argument("--count", type=int, default=500)

    npar = sub.add_parser("net", help="RTT to a live server over Ethernet")
    npar.add_argument("--host", required=True)
    npar.add_argument("--port", type=int, default=9000)
    npar.add_argument("--count", type=int, default=200)

    tp = sub.add_parser("transport", help="UDP frag/reassembly throughput")
    tp.add_argument("--width", type=int, default=1920)
    tp.add_argument("--height", type=int, default=1080)
    tp.add_argument("--fps", type=int, default=60)
    tp.add_argument("--bitrate", type=int, default=50)
    tp.add_argument("--seconds", type=float, default=3.0)

    args = p.parse_args()
    if args.mode == "loopback":
        bench_loopback(args.count)
    elif args.mode == "net":
        bench_net(args.host, args.port, args.count)
    elif args.mode == "transport":
        bench_transport(args.width, args.height, args.fps, args.bitrate,
                        args.seconds)


if __name__ == "__main__":
    main()
