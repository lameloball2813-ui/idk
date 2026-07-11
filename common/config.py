"""Shared default configuration for EthStream."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


@dataclass
class StreamConfig:
    # Network
    control_port: int = 9000           # TCP control + input
    video_port: int = 9001             # UDP video frames
    audio_port: int = 9002             # UDP audio frames
    bind_address: str = "0.0.0.0"

    # Video / encoder
    codec: str = "h264"                # h264 | hevc | av1  (chosen by GPU capability)
    preset: str = "p1"                 # NVENC preset: p1 (fastest/lowest latency) .. p7
    tune: str = "ull"                  # ultra low latency
    rc: str = "cbr"                    # constant bitrate for stable stream
    bitrate_mbps: int = 50             # megabits per second
    max_bitrate_mbps: int = 80
    keyint: int = 0                    # 0 = use encoder default (every ~2s)
    gop_size: int = 120                # keyframe interval in frames
    zerolatency: bool = True
    bframes: int = 0                   # disable B-frames for lowest latency
    encoder_backend: str = "nvenc"     # only nvenc supported out of the box

    # Capture
    capture_fps: int = 0              # 0 = use monitor's native refresh rate
    capture_resolution: str = "auto"  # "auto" or "WxH"
    capture_monitor: int = 0          # 0-based index of monitor to capture

    # Audio
    audio_sample_rate: int = 48000
    audio_channels: int = 2
    audio_bitrate_kbps: int = 256
    audio_format: str = "s16le"

    # Input
    input_coalesce_ms: int = 1        # coalesce input events for batching
    mouse_relative_scale: float = 1.0 # scaling factor for relative mouse moves
    enable_gamepad: bool = True
    capture_keyboard_hotkeys: bool = False  # capture system hotkeys (risky)

    # Display
    fullscreen: bool = True
    vsync: bool = False               # disable vsync to present frames as they arrive
    show_stats: bool = True           # overlay fps/latency stats

    # Latency budget (ms) — if measured round trip exceeds this, the client
    # will downscale via dynamic-bitrate feedback to the server.
    target_latency_ms: int = 30
    jitter_buffer_frames: int = 0     # 0 = no buffer, present immediately

    @classmethod
    def from_env(cls) -> "StreamConfig":
        cfg = cls()
        if v := os.environ.get("ETHSTREAM_CODEC"):
            cfg.codec = v
        if v := os.environ.get("ETHSTREAM_BITRATE"):
            try:
                cfg.bitrate_mbps = int(v)
            except ValueError:
                pass
        return cfg
