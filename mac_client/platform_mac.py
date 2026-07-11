"""macOS platform + ffmpeg capability detection.

Works on both Apple Silicon (arm64) and Intel (x86_64) Macs. The two differ in:

  - **Homebrew prefix**: `/opt/homebrew` on Apple Silicon, `/usr/local` on Intel.
  - **VideoToolbox decode support**:
      * H.264: hardware decode on essentially all Macs (Intel since Sandy Bridge).
      * HEVC : hardware decode on Intel Macs with Kaby Lake+ iGPU / newer AMD
               dGPU, and all Apple Silicon. Older Intel Macs fall back to
               software decode.
      * AV1  : hardware decode ONLY on Apple Silicon M3+; NO Intel Mac has AV1
               hardware decode. Everything else decodes AV1 in software (dav1d).

This module probes the *actual* ffmpeg binary at runtime so we make decisions
based on what's installed rather than guessing from the CPU alone.
"""
from __future__ import annotations

import functools
import os
import platform
import shutil
import subprocess
from typing import Optional


@functools.lru_cache(maxsize=1)
def mac_arch() -> str:
    """Return 'arm64' (Apple Silicon) or 'x86_64' (Intel).

    Note: under Rosetta 2, platform.machine() may report 'x86_64' even on
    Apple Silicon. We cross-check with sysctl to detect the real hardware.
    """
    arch = platform.machine()
    # Detect Rosetta: sysctl sysctl.proc_translated == 1 means we're translated.
    try:
        out = subprocess.run(
            ["sysctl", "-n", "sysctl.proc_translated"],
            capture_output=True, text=True, timeout=2,
        ).stdout.strip()
        if out == "1":
            # We're an x86_64 process on Apple Silicon — report native arch.
            return "arm64"
    except Exception:
        pass
    return arch


def is_apple_silicon() -> bool:
    return mac_arch() == "arm64"


@functools.lru_cache(maxsize=1)
def find_ffmpeg() -> str:
    """Locate ffmpeg, checking both Homebrew prefixes."""
    candidates = [
        os.environ.get("FFMPEG_BIN"),
        shutil.which("ffmpeg"),
        "/opt/homebrew/bin/ffmpeg",   # Apple Silicon Homebrew
        "/usr/local/bin/ffmpeg",       # Intel Homebrew
        "/usr/bin/ffmpeg",
    ]
    for c in candidates:
        if c and os.path.exists(c):
            return c
    raise RuntimeError(
        "ffmpeg not found. Install via `brew install ffmpeg` "
        "(Homebrew lives in /opt/homebrew on Apple Silicon, /usr/local on Intel)."
    )


@functools.lru_cache(maxsize=1)
def _ffmpeg_hwaccels(ffmpeg_bin: str) -> frozenset[str]:
    try:
        out = subprocess.run(
            [ffmpeg_bin, "-hide_banner", "-hwaccels"],
            capture_output=True, text=True, timeout=5,
        ).stdout
        # Output is "Hardware acceleration methods:\n videotoolbox\n ..."
        lines = [ln.strip() for ln in out.splitlines()[1:] if ln.strip()]
        return frozenset(lines)
    except Exception:
        return frozenset()


@functools.lru_cache(maxsize=1)
def _ffmpeg_decoders(ffmpeg_bin: str) -> str:
    try:
        return subprocess.run(
            [ffmpeg_bin, "-hide_banner", "-decoders"],
            capture_output=True, text=True, timeout=5,
        ).stdout
    except Exception:
        return ""


def has_videotoolbox(ffmpeg_bin: Optional[str] = None) -> bool:
    ffmpeg_bin = ffmpeg_bin or find_ffmpeg()
    return "videotoolbox" in _ffmpeg_hwaccels(ffmpeg_bin)


# Which codecs can be *hardware*-decoded via VideoToolbox, per architecture.
# We deliberately keep AV1 hardware-decode off for Intel (never supported) and
# conservative for Apple Silicon (only M3+ has it; if absent, ffmpeg falls back
# to software transparently anyway when we don't force -hwaccel).
def videotoolbox_supports(codec: str, ffmpeg_bin: Optional[str] = None) -> bool:
    """Return True if VideoToolbox HW decode is worth attempting for `codec`."""
    ffmpeg_bin = ffmpeg_bin or find_ffmpeg()
    if not has_videotoolbox(ffmpeg_bin):
        return False
    codec = codec.lower()
    if codec == "h264":
        return True                       # universal on Mac
    if codec == "hevc":
        return True                       # attempt HW; ffmpeg falls back if the
                                          # GPU can't (older Intel) — see decoder
    if codec == "av1":
        # Only Apple Silicon (M3+) has AV1 HW decode. Never on Intel.
        return is_apple_silicon()
    return False


def describe() -> dict:
    """Human-readable summary for logging / diagnostics."""
    try:
        ff = find_ffmpeg()
    except RuntimeError:
        ff = None
    return {
        "arch": mac_arch(),
        "apple_silicon": is_apple_silicon(),
        "ffmpeg": ff,
        "videotoolbox": has_videotoolbox(ff) if ff else False,
        "hw_h264": videotoolbox_supports("h264", ff) if ff else False,
        "hw_hevc": videotoolbox_supports("hevc", ff) if ff else False,
        "hw_av1":  videotoolbox_supports("av1", ff) if ff else False,
    }
