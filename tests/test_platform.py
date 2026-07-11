"""Tests for macOS platform detection and decoder codec selection.

These run on any OS. On non-macOS the sysctl/ffmpeg probes simply return
conservative defaults, which we assert are still internally consistent.

Run:  python tests/test_platform.py   (or via pytest)
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from mac_client import platform_mac as pm


def test_mac_arch_is_known_value():
    arch = pm.mac_arch()
    # Whatever the host, it should be a plausible arch string.
    assert isinstance(arch, str) and arch


def test_apple_silicon_consistency():
    # is_apple_silicon() must agree with mac_arch().
    assert pm.is_apple_silicon() == (pm.mac_arch() == "arm64")


def test_av1_hw_requires_apple_silicon():
    """Business rule: AV1 hardware decode is claimed only on Apple Silicon.

    We monkeypatch the ffmpeg probes so the test is deterministic regardless of
    what's installed on the CI runner.
    """
    orig_find = pm.find_ffmpeg
    orig_hwaccels = pm._ffmpeg_hwaccels
    try:
        pm.find_ffmpeg = lambda: "/fake/ffmpeg"          # type: ignore
        pm._ffmpeg_hwaccels = lambda _b: frozenset({"videotoolbox"})  # type: ignore
        # Clear the cache on videotoolbox_supports' dependencies by calling fresh.
        av1_supported = pm.videotoolbox_supports("av1", "/fake/ffmpeg")
        assert av1_supported == pm.is_apple_silicon()
        # h264 is always supported when videotoolbox is present.
        assert pm.videotoolbox_supports("h264", "/fake/ffmpeg") is True
    finally:
        pm.find_ffmpeg = orig_find
        pm._ffmpeg_hwaccels = orig_hwaccels


def test_videotoolbox_absent_means_no_hw():
    orig_hwaccels = pm._ffmpeg_hwaccels
    try:
        pm._ffmpeg_hwaccels = lambda _b: frozenset()  # type: ignore
        assert pm.videotoolbox_supports("h264", "/fake/ffmpeg") is False
        assert pm.videotoolbox_supports("hevc", "/fake/ffmpeg") is False
        assert pm.videotoolbox_supports("av1", "/fake/ffmpeg") is False
    finally:
        pm._ffmpeg_hwaccels = orig_hwaccels


def test_describe_keys():
    d = pm.describe()
    for key in ("arch", "apple_silicon", "ffmpeg",
                "videotoolbox", "hw_h264", "hw_hevc", "hw_av1"):
        assert key in d


def test_decoder_builds_hwaccel_before_input():
    """The decoder must place -hwaccel BEFORE -i (ffmpeg requires this), and it
    must use -hwaccel (decode) not the *_videotoolbox encoders."""
    from common.config import StreamConfig
    from mac_client.decoder import VideoDecoder

    # Force hardware on so we can inspect the hw arg ordering.
    dec = VideoDecoder("h264", 1920, 1080, StreamConfig(),
                       ffmpeg_bin="/fake/ffmpeg", force_software=False)
    dec.use_hw = True  # force regardless of host capability
    args = dec._build_args()

    assert "-hwaccel" in args
    # No encoder names should appear (those would re-encode, not decode).
    joined = " ".join(args)
    assert "_videotoolbox" not in joined
    # -hwaccel index must be before the -i index.
    assert args.index("-hwaccel") < args.index("-i")


def test_decoder_software_mode_has_no_hwaccel():
    from common.config import StreamConfig
    from mac_client.decoder import VideoDecoder

    dec = VideoDecoder("av1", 1280, 720, StreamConfig(),
                       ffmpeg_bin="/fake/ffmpeg", force_software=True)
    args = dec._build_args()
    assert "-hwaccel" not in args
    assert dec.use_hw is False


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
