"""EthStream client: runs on the Mac. Connects to the Windows PC server,
displays incoming video frames, plays audio, and forwards local input.

Run with:
    python client.py --host <PC_IP> --port 9000

Hotkeys (during gameplay):
    Ctrl + Alt + F12  : toggle cursor capture
    F11               : toggle fullscreen
    Esc               : quit
"""
from __future__ import annotations

import argparse
import os
import socket
import struct
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from common.config import StreamConfig
from common.protocol import (
    CtrlMsg, HelloPayload, OllehPayload, unpack_params,
    pack_ping, unpack_ping,
)
from common.transport import ControlChannel, VideoReceiver, AudioReceiver

from mac_client.decoder import VideoDecoder
from mac_client.audio_player import AudioPlayer
from mac_client.input_capture import InputCapture
from mac_client.renderer import FrameRenderer


class EthStreamClient:
    def __init__(self, host: str, port: int, config: StreamConfig):
        self.host = host
        self.port = port
        self.config = config
        self.width = 0
        self.height = 0
        self.fps = 0
        self.codec = "h264"
        self.decoder: VideoDecoder | None = None
        self.audio_player: AudioPlayer | None = None
        self.input_capture: InputCapture | None = None
        self.ctrl_channel: ControlChannel | None = None
        self.video_sock: socket.socket | None = None
        self.audio_sock: socket.socket | None = None
        self.video_receiver: VideoReceiver | None = None
        self.audio_receiver: AudioReceiver | None = None
        self._stop = threading.Event()
        self._screen = None
        # Stats
        self._frames_received = 0
        self._last_frame_ts = time.time()
        self.last_latency_ms: int = 0
        # Displayed texture barcode of the latest decoded frame
        self._latest_frame: bytes | None = None
        self._frame_lock = threading.Lock()
        self._release_cursor = False

    # ------------------------------------------------------------------

    def _open_udp(self, port: int, want_multicast: bool = False) -> socket.socket:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        except OSError:
            pass
        s.bind(("0.0.0.0", port))
        s.settimeout(1.0)
        return s

    # ------------------------------------------------------------------

    def _handle_control(self, mtype: int, payload: bytes):
        if mtype in (CtrlMsg.OLLEH,):
            olleh = OllehPayload.unpack(payload)
            self.width  = olleh.width
            self.height = olleh.height
            self.fps    = olleh.fps
            self.codec  = olleh.codec
            print(f"[INFO] server offers {self.width}x{self.height}@{self.fps} {self.codec}")
        elif mtype == CtrlMsg.PARAMS:
            width, height, fps, codec, bitrate = unpack_params(payload)
            self.width, self.height, self.fps, self.codec = width, height, fps, codec
            print(f"[INFO] params WxH={width}x{height} fps={fps} codec={codec} bitrate={bitrate}Mbps")
        elif mtype == CtrlMsg.PONG:
            # Compute round-trip time from the echoed timestamp.
            sent_ns = unpack_ping(payload)
            if sent_ns:
                rtt_ms = (time.monotonic_ns() - sent_ns) / 1e6
                # Exponential moving average to smooth jitter.
                if self.last_latency_ms == 0:
                    self.last_latency_ms = int(rtt_ms)
                else:
                    self.last_latency_ms = int(0.8 * self.last_latency_ms + 0.2 * rtt_ms)
        elif mtype == CtrlMsg.BYE:
            self._stop.set()
        elif mtype == -1:
            self._stop.set()

    # ------------------------------------------------------------------

    def _on_video_frame(self, frame_id: int, nalus: bytes):
        if self.decoder is not None:
            self.decoder.feed(nalus)
        self._frames_received += 1
        now = time.time()
        if now - self._last_frame_ts > 1.0:
            fps = self._frames_received / (now - self._last_frame_ts)
            self._frames_received = 0
            self._last_frame_ts = now
            print(f"[INFO] video fps received: {fps:.1f}")

    def _on_decoded_frame(self, bgra: bytes):
        with self._frame_lock:
            self._latest_frame = bgra

    def _on_audio_packet(self, payload: bytes, ts: int):
        if self.audio_player is not None:
            self.audio_player.feed(payload)

    # ------------------------------------------------------------------

    def _run_pygame(self) -> None:
        import pygame

        pygame.init()
        # We open the window in fullscreen by default (toggle with F11)
        flags = pygame.FULLSCREEN if self.config.fullscreen else 0
        if self.config.vsync:
            flags = flags  # leave default; vsync handling differs across platforms

        self._screen = pygame.display.set_mode(
            (self.width or 1920, self.height or 1080), flags=flags, vsync=0)
        pygame.display.set_caption("EthStream")

        # Pick the fastest blit path (numpy if available).
        renderer = FrameRenderer(self.width, self.height)

        clock = pygame.time.Clock()

        font = pygame.font.SysFont("menlo", 14)
        running = True
        cursor_grabbed = False

        while running and not self._stop.is_set():
            for ev in pygame.event.get():
                if ev.type == pygame.QUIT:
                    running = False
                elif ev.type == pygame.KEYDOWN:
                    if ev.key == pygame.K_ESCAPE:
                        running = False
                    elif ev.key == pygame.K_F11:
                        # toggle fullscreen
                        self.config.fullscreen = not self.config.fullscreen
                        flags = pygame.FULLSCREEN if self.config.fullscreen else 0
                        pygame.display.set_mode(
                            (self.width, self.height), flags=flags, vsync=0)
                    elif ev.key == pygame.K_F12 and (pygame.key.get_mods() &
                                                     (pygame.KMOD_CTRL | pygame.KMOD_ALT)):
                        cursor_grabbed = not cursor_grabbed
                        if cursor_grabbed:
                            pygame.event.set_grab(True)
                            pygame.mouse.set_visible(False)
                        else:
                            pygame.event.set_grab(False)
                            pygame.mouse.set_visible(True)
                    else:
                        if self.input_capture:
                            # pygame stores scancode in ev.scancode (lower 7 bits for SDL2)
                            self.input_capture.on_key(ev.scancode, pressed=True)
                elif ev.type == pygame.KEYUP:
                    if self.input_capture:
                        self.input_capture.on_key(ev.scancode, pressed=False)
                elif ev.type == pygame.MOUSEBUTTONDOWN:
                    if self.input_capture:
                        self.input_capture.on_mouse_button(ev.button, pressed=True)
                elif ev.type == pygame.MOUSEBUTTONUP:
                    if self.input_capture:
                        self.input_capture.on_mouse_button(ev.button, pressed=False)
                elif ev.type == pygame.MOUSEMOTION:
                    rel = pygame.mouse.get_rel()
                    if self.input_capture:
                        self.input_capture.on_mouse_move(rel[0], rel[1])
                elif ev.type == pygame.JOYBUTTONDOWN:
                    if self.input_capture:
                        self.input_capture.on_gamepad_button(ev.button, True,
                                                              ev.instance_id if hasattr(ev, "instance_id") else 0)
                elif ev.type == pygame.JOYBUTTONUP:
                    if self.input_capture:
                        self.input_capture.on_gamepad_button(ev.button, False,
                                                              ev.instance_id if hasattr(ev, "instance_id") else 0)
                elif ev.type == pygame.JOYAXISMOTION:
                    if self.input_capture:
                        self.input_capture.on_gamepad_axis(ev.axis, ev.value,
                                                           ev.instance_id if hasattr(ev, "instance_id") else 0)

            # ----- Display frame -----
            with self._frame_lock:
                bgra = self._latest_frame
            if bgra:
                try:
                    renderer.blit_to(self._screen, bgra)
                except Exception:
                    pass
            if self.config.show_stats:
                dec_mode = "hw" if (self.decoder and self.decoder.use_hw) else "sw"
                stats = font.render(
                    f"{int(clock.get_fps())} fps  rtt={self.last_latency_ms}ms  "
                    f"codec={self.codec}({dec_mode})",
                    True, (255, 255, 255), (0, 0, 0))
                self._screen.blit(stats, (8, 8))
            pygame.display.flip()
            clock.tick(0 if self.config.vsync else self.fps or 240)

        self._stop.set()
        try:
            pygame.quit()
        except Exception:
            pass

    # ------------------------------------------------------------------

    def run(self) -> None:
        # connect TCP control channel
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.connect((self.host, self.port))
        print(f"[INFO] connected to {self.host}:{self.port}")

        self.ctrl_channel = ControlChannel(sock, self._handle_control)
        self.ctrl_channel.send(CtrlMsg.HELLO, HelloPayload("mac-client").pack())

        # Open UDP receiver sockets bound to the audio/video ports.
        self.video_sock = self._open_udp(self.config.video_port)
        self.audio_sock = self._open_udp(self.config.audio_port)

        self.video_receiver = VideoReceiver(on_frame=self._on_video_frame,
                                            jitter_buffer_frames=self.config.jitter_buffer_frames)
        self.audio_receiver = AudioReceiver(on_packet=self._on_audio_packet)

        # Set up input capture
        def send_input(batch: bytes):
            if self.ctrl_channel:
                self.ctrl_channel.send(CtrlMsg.INPUT, batch)
        self.input_capture = InputCapture(send_input)

        # Open sockets in background receiver threads
        threading.Thread(target=self._video_recv_loop, daemon=True,
                         name="video-recv").start()
        threading.Thread(target=self._audio_recv_loop, daemon=True,
                         name="audio-recv").start()
        threading.Thread(target=self._ping_loop, daemon=True,
                         name="ping").start()

        # Wait until the server sends OLLEH so we know dimensions/codec.
        # Simple spin until then.
        deadline = time.time() + 5.0
        while not (self.width and self.height and self.fps) and time.time() < deadline:
            time.sleep(0.05)
        if not (self.width and self.height and self.fps):
            print(f"[WARN] server handshake timed out (WxH={self.width}x{self.height} fps={self.fps}). "
                  "Using defaults.", file=sys.stderr)
            if self.width == 0 or self.height == 0 or self.fps == 0:
                self.width, self.height, self.fps = 1920, 1080, 60

        # Spin up the decoder and audio player now that we know the stream params.
        self.decoder = VideoDecoder(self.codec, self.width, self.height, self.config,
                                     on_frame=self._on_decoded_frame)
        self.decoder.start()
        # Watchdog: on Macs where hardware decode is chosen but silently yields
        # no frames (common with HEVC on older Intel GPUs), fall back to
        # software decode automatically after a short grace period.
        threading.Thread(target=self._decoder_watchdog, daemon=True,
                         name="decoder-watchdog").start()
        try:
            self.audio_player = AudioPlayer(self.config)
            self.audio_player.start()
        except Exception as e:
            print(f"[WARN] audio player init failed: {e}", file=sys.stderr)
            self.audio_player = None

        # Run the main pygame loop (this thread becomes the pygame main thread.)
        try:
            self._run_pygame()
        except KeyboardInterrupt:
            pass

        self.shutdown()

    # ------------------------------------------------------------------

    def _ping_loop(self) -> None:
        """Send a timestamped PING twice a second; RTT is computed on PONG in
        _handle_control(). The smoothed value is shown in the stats overlay."""
        while not self._stop.is_set():
            if self.ctrl_channel:
                self.ctrl_channel.send(CtrlMsg.PING, pack_ping(time.monotonic_ns()))
            time.sleep(0.5)

    def _decoder_watchdog(self) -> None:
        """If hardware decode was selected but no decoded frames appear within
        the grace window while packets ARE arriving, restart in software.

        This is the safety net for older Intel Macs where VideoToolbox may
        accept an HEVC stream but fail to produce frames on the GPU.
        """
        grace_s = 4.0
        deadline = time.time() + grace_s
        while not self._stop.is_set() and time.time() < deadline:
            time.sleep(0.25)
            if self.decoder and self.decoder.frames_emitted() > 0:
                return  # decoding is working fine
        if (self.decoder and self.decoder.use_hw
                and self._frames_received > 0
                and self.decoder.frames_emitted() == 0):
            self.decoder.fallback_to_software()

    def _video_recv_loop(self) -> None:
        sock = self.video_sock
        while not self._stop.is_set():
            try:
                datagram, _ = sock.recvfrom(64 * 1024)
                if self.video_receiver:
                    self.video_receiver.handle(datagram)
            except socket.timeout:
                continue
            except OSError:
                if not self._stop.is_set():
                    print("[WARN] video socket error", file=sys.stderr)
                return

    def _audio_recv_loop(self) -> None:
        sock = self.audio_sock
        while not self._stop.is_set():
            try:
                datagram, _ = sock.recvfrom(64 * 1024)
                if self.audio_receiver:
                    self.audio_receiver.handle(datagram)
            except socket.timeout:
                continue
            except OSError:
                if not self._stop.is_set():
                    print("[WARN] audio socket error", file=sys.stderr)
                return

    # ------------------------------------------------------------------

    def shutdown(self) -> None:
        self._stop.set()
        if self.ctrl_channel:
            try:
                self.ctrl_channel.send(CtrlMsg.BYE)
            except Exception:
                pass
            self.ctrl_channel.close()
        if self.decoder:
            self.decoder.stop()
        if self.audio_player:
            self.audio_player.stop()
        if self.video_sock:
            try: self.video_sock.close()
            except OSError: pass
        if self.audio_sock:
            try: self.audio_sock.close()
            except OSError: pass
        if self.input_capture:
            self.input_capture.stop()


# ----------------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------------
def main():
    p = argparse.ArgumentParser("EthStream Mac client")
    p.add_argument("--host", required=True, help="Windows PC IP address")
    p.add_argument("--port", type=int, default=9000)
    p.add_argument("--no-fullscreen", action="store_true")
    p.add_argument("--no-audio", action="store_true")
    p.add_argument("--no-gamepad", action="store_true")
    p.add_argument("--vsync", action="store_true")
    args = p.parse_args()

    cfg = StreamConfig.from_env()
    cfg.fullscreen = not args.no_fullscreen
    cfg.vsync = args.vsync
    cfg.enable_gamepad = not args.no_gamepad

    c = EthStreamClient(args.host, args.port, cfg)
    c.run()


if __name__ == "__main__":
    main()
