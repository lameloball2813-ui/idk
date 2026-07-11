"""EthStream server entrypoint: runs on the Windows PC.

Responsibilities:
  - Find an available capturer (DXGI Desktop Duplication preferred)
  - Start NVENC encoder via ffmpeg
  - Open TCP control channel + UDP video/audio channels
  - Handshake with the Mac client (send native res, fps, codec)
  - Push encoded NALUs as fragmented UDP packets
  - Receive InputEvents over TCP, relay via Win32/ViGEm
  - Honor flow-control (bitrate adjustments)

Run with:
    python server.py --bind 0.0.0.0 --port 9000 --bitrate 50
"""
from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time

# Ensure `common` package is importable when server.py is run directly.
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from common.config import StreamConfig
from common.protocol import (
    CtrlMsg, HelloPayload, OllehPayload, pack_params, unpack_params,
    pack_flow_ctrl, unpack_flow_ctrl, pack_input_batch, unpack_input_batch,
)
from common.transport import ControlChannel, VideoSender, AudioSender

from pc_server.capture import (
    DXGICapturer, GDIFallbackCapturer,
    get_native_refresh_rate, get_native_resolution,
)
from pc_server.encoder import NVEncoder, find_ffmpeg
from pc_server.audio import AudioCapturer
from pc_server.input_relay import InputRelay


class EthStreamServer:
    def __init__(self, config: StreamConfig):
        self.config = config
        self.client_addr: tuple[str, int] | None = None
        self.video_sock: socket.socket | None = None
        self.audio_sock: socket.socket | None = None
        self.video_sender: VideoSender | None = None
        self.audio_sender: AudioSender | None = None
        self.encoder: NVEncoder | None = None
        self.audio: AudioCapturer | None = None
        self.input_relay = InputRelay(
            relative_mouse_scale=config.mouse_relative_scale,
            enable_gamepad=config.enable_gamepad,
        )
        self.capturer: DXGICapturer | GDIFallbackCapturer | None = None
        self.width = 0
        self.height = 0
        self.fps = 0
        self.frame_id = 0
        self._stop = threading.Event()

    # ------------------------------------------------------------------

    def _select_capturer(self):
        """Pick DXGI Desktop Duplication if available; fall back to GDI."""
        mode = os.environ.get("ETHSTREAM_CAPTURE", "auto").lower()
        if mode == "gdi":
            return GDIFallbackCapturer(self.config.capture_monitor,
                                       self.config.capture_resolution)
        try:
            cap = DXGICapturer(self.config.capture_monitor)
            cap._init_dxgi()
            return cap
        except Exception as e:
            print(f"[WARN] DXGI init failed ({e}); using GDI fallback", file=sys.stderr)
            return GDIFallbackCapturer(self.config.capture_monitor,
                                       self.config.capture_resolution)

    # ------------------------------------------------------------------

    def _make_udp_socket(self, port: int) -> socket.socket:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 * 1024 * 1024)
        try:
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MTU_DISCOVER, 2)  # PMTUD on
        except (AttributeError, OSError):
            pass
        s.bind((self.config.bind_address, port))
        return s

    # ------------------------------------------------------------------

    def _handshake(self, ctrl: ControlChannel, hello: bytes) -> bool:
        HelloPayload.unpack(hello)
        # Detect native resolution / refresh
        if self.config.capture_resolution != "auto":
            w, h = (int(x) for x in self.config.capture_resolution.lower().split("x"))
        else:
            w, h = get_native_resolution()
        self.config.capture_fps = (
            self.config.capture_fps or get_native_refresh_rate() or 60
        )
        self.width, self.height = w, h
        self.fps = self.config.capture_fps

        # Initialize the capturer with chosen resolution
        self.capturer = self._select_capturer()
        self.capturer.width, self.capturer.height = w, h

        olleh = OllehPayload(
            width=w, height=h, fps=self.fps,
            codec=self.config.codec,
            audio_rate=self.config.audio_sample_rate,
            audio_channels=self.config.audio_channels,
        )
        ctrl.send(CtrlMsg.OLLEH, olleh.pack())
        ctrl.send(CtrlMsg.PARAMS,
                  pack_params(w, h, self.fps, self.config.codec,
                              self.config.bitrate_mbps))
        return True

    # ------------------------------------------------------------------

    def _on_nalu(self, nalus: bytes) -> None:
        """Called by the encoder thread for each complete NALU bundle."""
        if not self.client_addr or not self.video_sender:
            return
        self.frame_id = (self.frame_id + 1) & 0xFFFFFFFF
        self.video_sender.send_frame(self.frame_id, nalus, self.client_addr)

    # ------------------------------------------------------------------

    def _on_audio(self, payload: bytes) -> None:
        if not self.client_addr or not self.audio_sender:
            return
        self.audio_sender.send_packet(payload, int(time.time() * 1000), self.client_addr)

    # ------------------------------------------------------------------

    def _capture_loop(self) -> None:
        assert self.capturer is not None
        assert self.encoder is not None
        frame_interval = 1.0 / max(1, self.fps)
        next_time = time.monotonic()
        last_frame: bytes | None = None
        # If the desktop is static, DXGI returns None. To keep the encoded
        # stream flowing (and let a freshly-connected or lossy client catch a
        # keyframe), we re-feed the last frame at a reduced ~10Hz idle rate.
        idle_interval = max(frame_interval, 1.0 / 10.0)
        last_fed = 0.0
        while not self._stop.is_set():
            try:
                frame = self.capturer.next_frame(timeout_ms=int(frame_interval * 1000) or 8)
                now = time.monotonic()
                if frame is not None:
                    bgra, _ts = frame
                    last_frame = bgra
                    self.encoder.feed(bgra)
                    last_fed = now
                elif last_frame is not None and (now - last_fed) >= idle_interval:
                    # Static desktop — keep the stream alive.
                    self.encoder.feed(last_frame)
                    last_fed = now
            except Exception as e:
                print(f"[ERROR] capture loop: {e}", file=sys.stderr)
                time.sleep(0.01)
            next_time += frame_interval
            sleep = next_time - time.monotonic()
            if sleep > 0:
                time.sleep(sleep)
            else:
                # we're behind — don't accumulate drift but don't pause either
                next_time = time.monotonic()

    # ------------------------------------------------------------------

    def _on_control_message(self, mtype: int, payload: bytes):
        if mtype == CtrlMsg.HELLO:
            return self._handshake_ctrl
        return None

    # ------------------------------------------------------------------

    def serve(self, listen_port: int) -> None:
        # Set up the listening socket on the control port.
        lsock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        lsock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        lsock.bind((self.config.bind_address, listen_port))
        lsock.listen(1)
        print(f"[INFO] listening for client on {self.config.bind_address}:{listen_port}")

        client, addr = lsock.accept()
        lsock.close()
        client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        print(f"[INFO] client connected from {addr}")

        # Open UDP sockets bound to fixed ports next to the control port.
        self.video_sock = self._make_udp_socket(self.config.video_port)
        self.audio_sock = self._make_udp_socket(self.config.audio_port)
        self.video_sender = VideoSender(self.video_sock)
        self.audio_sender = AudioSender(self.audio_sock)

        # Initialize encoder; we'll learn WxH from handshake. Default to
        # the monitor we just queried.
        # The encoder is created *after* the handshake HELLO arrives.
        def on_control(msg_type: int, payload: bytes):
            if msg_type == CtrlMsg.HELLO:
                ok = self._handshake(None, payload)
                if not ok:
                    self._stop.set()
                    return
                # Spin up encoder/audio/capture now that we know WxH/FPS.
                self.encoder = NVEncoder(self.width, self.height, self.fps,
                                          self.config)
                self.encoder.start(self._on_nalu)
                self.audio = AudioCapturer(self.config)
                # Note: audio device availability is best-effort on systems
                # that lack the virtual-audio-capturer filter; failures are
                # caught so audio simply won't stream.
                try:
                    self.audio.start(self._on_audio)
                except Exception as e:
                    print(f"[WARN] audio init failed: {e}", file=sys.stderr)
                    self.audio = None
                # Start the capture loop
                t = threading.Thread(target=self._capture_loop, daemon=True,
                                     name="capture-loop")
                t.start()
                self.client_addr = (addr[0], self.config.video_port)
                print(f"[INFO] streaming {self.width}x{self.height}@{self.fps} "
                      f"codec={self.config.codec} bitrate={self.config.bitrate_mbps}Mbps "
                      f"to {self.client_addr}")
            elif msg_type == CtrlMsg.INPUT:
                events = unpack_input_batch(payload)
                try:
                    self.input_relay.apply(events)
                except Exception as e:
                    print(f"[WARN] input replay error: {e}", file=sys.stderr)
            elif msg_type == CtrlMsg.FLOW_CTRL:
                _target, bitrate = unpack_flow_ctrl(payload)
                if bitrate and self.encoder:
                    self.encoder.set_bitrate(bitrate)
            elif msg_type == CtrlMsg.PING:
                # Echo the client's timestamp bytes so it can compute RTT.
                ctrl.send(CtrlMsg.PONG, payload)
            elif msg_type == CtrlMsg.BYE:
                self._stop.set()
                return
            elif msg_type == -1:
                self._stop.set()
                return

        ctrl = ControlChannel(client, on_control)

        # Heartbeat sender
        def heartbeat():
            while not self._stop.is_set():
                time.sleep(1.0)
                if not ctrl.send(CtrlMsg.PING):
                    self._stop.set()
                    return
        threading.Thread(target=heartbeat, daemon=True, name="hb").start()

        # Wait until either the stop event or the control channel dies.
        while not self._stop.is_set():
            time.sleep(0.5)
        ctrl.close()
        if self.encoder:
            self.encoder.stop()
        if self.audio:
            self.audio.stop()
        if self.capturer and hasattr(self.capturer, "close"):
            self.capturer.close()
        if self.input_relay:
            self.input_relay.close()
        if self.video_sock:
            self.video_sock.close()
        if self.audio_sock:
            self.audio_sock.close()
        print("[INFO] server shutting down")


# ----------------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------------
def main():
    p = argparse.ArgumentParser("EthStream PC server")
    p.add_argument("--bind",   default="0.0.0.0")
    p.add_argument("--port",   type=int, default=9000)
    p.add_argument("--bitrate", type=int, default=50,
                   help="target bitrate in Mbps")
    p.add_argument("--codec",  default="h264", choices=["h264", "hevc", "av1"])
    p.add_argument("--capture-fps", type=int, default=0,
                   help="0 = use native monitor refresh rate")
    p.add_argument("--capture-res", default="auto",
                   help='resolution such as "1920x1080" or "auto"')
    p.add_argument("--no-gamepad", action="store_true")
    p.add_argument("--mtu", type=int, default=1400)
    p.add_argument("--preset", default="p1")
    p.add_argument("--rc",     default="cbr", choices=["cbr", "vbr"])
    args = p.parse_args()

    # Validate that ffmpeg is available up-front
    ff = find_ffmpeg()

    cfg = StreamConfig.from_env()
    cfg.bind_address       = args.bind
    cfg.bitrate_mbps      = args.bitrate
    cfg.max_bitrate_mbps  = args.bitrate * 2
    cfg.codec             = args.codec
    cfg.preset            = args.preset
    cfg.rc                = args.rc
    cfg.capture_fps       = args.capture_fps
    cfg.capture_resolution= args.capture_res
    cfg.enable_gamepad    = not args.no_gamepad

    server = EthStreamServer(cfg)
    try:
        server.serve(args.port)
    except KeyboardInterrupt:
        print("\n[INFO] interrupted", file=sys.stderr)
        server._stop.set()


if __name__ == "__main__":
    main()
