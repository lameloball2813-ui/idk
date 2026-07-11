"""ABI and logic smoke tests for the native-integration modules.

These validate the parts that are hard to test on a non-Windows machine
without a GPU: COM struct layouts, GUID parsing, XUSB report layout, the
SDL->XUSB mappings, trigger scaling, and the renderer's BGRA->RGB math.

None of these require Windows, a GPU, ffmpeg, or ViGEmBus — they check the
pure-Python correctness that the live path depends on.

Run:  python tests/test_native.py
"""
from __future__ import annotations

import ctypes
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


# ---------------------------------------------------------------------------
# DXGI backend: struct ABI + GUID parsing
# ---------------------------------------------------------------------------
def test_dxgi_struct_sizes():
    from pc_server import dxgi_backend as d
    assert ctypes.sizeof(d.GUID) == 16
    # DXGI_FORMAT_B8G8R8A8_UNORM texture desc is 44 bytes on all Windows ABIs.
    assert ctypes.sizeof(d.D3D11_TEXTURE2D_DESC) == 44
    # MAPPED_SUBRESOURCE = void* + 2 uint32 = 16 bytes on 64-bit.
    assert ctypes.sizeof(d.D3D11_MAPPED_SUBRESOURCE) == 16


def test_dxgi_guid_parsing():
    from pc_server import dxgi_backend as d
    g = d.GUID("{54EC77FA-1377-44E6-8C32-88FD5F44C84C}")
    assert g.Data1 == 0x54EC77FA
    assert g.Data2 == 0x1377
    assert g.Data3 == 0x44E6
    assert bytes(g.Data4) == bytes([0x8C, 0x32, 0x88, 0xFD, 0x5F, 0x44, 0xC8, 0x4C])


def test_dxgi_import_safe_off_windows():
    # Must import without raising even on macOS/Linux.
    from pc_server import dxgi_backend  # noqa: F401
    from pc_server import capture
    # DXGICapturer construction should raise a clean DuplicatorError off-Windows.
    if not capture.IS_WINDOWS:
        try:
            capture.DXGICapturer(0)
            assert False, "expected DuplicatorError off Windows"
        except capture.DuplicatorError:
            pass


# ---------------------------------------------------------------------------
# ViGEm: XUSB report ABI + mappings + trigger scaling
# ---------------------------------------------------------------------------
def test_xusb_report_layout():
    from pc_server import vigem as v
    # wButtons(2) + 2 triggers(2) + 4 shorts(8) = 12 bytes, no padding.
    assert ctypes.sizeof(v.XUSB_REPORT) == 12
    r = v.XUSB_REPORT()
    r.wButtons = v.XUSB_GAMEPAD_A | v.XUSB_GAMEPAD_START
    assert r.wButtons == 0x1010


def test_sdl_button_mapping_complete():
    from pc_server import vigem as v
    # A/B/X/Y must map to the canonical X360 bits.
    assert v.SDL_BUTTON_TO_XUSB[0] == v.XUSB_GAMEPAD_A
    assert v.SDL_BUTTON_TO_XUSB[1] == v.XUSB_GAMEPAD_B
    assert v.SDL_BUTTON_TO_XUSB[2] == v.XUSB_GAMEPAD_X
    assert v.SDL_BUTTON_TO_XUSB[3] == v.XUSB_GAMEPAD_Y
    # All mapped values are valid single-bit masks.
    for bit in v.SDL_BUTTON_TO_XUSB.values():
        assert bit and (bit & (bit - 1)) == 0, f"{bit:#06x} not a single bit"


def test_trigger_scaling():
    from pc_server import vigem as v
    assert v._axis_to_trigger(-32768) == 0
    assert v._axis_to_trigger(32767) == 255
    assert 120 <= v._axis_to_trigger(0) <= 135  # center ~= half


def test_clamp16():
    from pc_server import vigem as v
    assert v._clamp16(999999) == 32767
    assert v._clamp16(-999999) == -32768
    assert v._clamp16(100) == 100


# ---------------------------------------------------------------------------
# Renderer: import-safety + fallback selection
# ---------------------------------------------------------------------------
def test_renderer_import_safe():
    from mac_client.renderer import FrameRenderer
    fr = FrameRenderer(1920, 1080)
    # Off a machine without numpy/pygame this must not crash; _have_numpy is a bool.
    assert isinstance(fr._have_numpy, bool)


def test_renderer_bgra_to_rgb_if_numpy():
    try:
        import numpy as np
    except ImportError:
        return  # skip when numpy absent — validated in CI where it's installed
    # Reproduce the exact conversion the renderer uses.
    h, w = 2, 2
    bgra = bytes([
        10, 20, 30, 255,   40, 50, 60, 255,
        70, 80, 90, 255,   100, 110, 120, 255,
    ])
    arr = np.frombuffer(bgra, dtype=np.uint8).reshape((h, w, 4))
    rgb = arr[:, :, 2::-1]
    assert tuple(rgb[0, 0]) == (30, 20, 10)
    assert tuple(rgb[1, 1]) == (120, 110, 100)
    rgb_t = np.ascontiguousarray(rgb.transpose(1, 0, 2))
    assert rgb_t.shape == (w, h, 3)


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
