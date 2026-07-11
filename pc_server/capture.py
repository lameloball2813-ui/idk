"""DXGI Desktop Duplication capture for Windows.

Uses the Desktop Duplication API via ctypes to grab the desktop at native
resolution and refresh rate with minimal overhead, bypassing the DWM
compositor blit path. Output frames are BGRA buffers ready for NVENC.

Why not use mss/PIL? Those libraries do screen-scrape captures which are
slow (~30-60fps cap) and consume significant CPU. Desktop Duplication gives
us a GPU-resident texture that we can hand straight to NVENC, preserving the
monitor's native refresh rate (120/144/240Hz).

This module is Windows-only for the DXGI back-end, but the file itself is
import-safe on any platform (the DXGI class raises at runtime, not import
time). This lets the Mac side import the package without errors during
development and testing.
"""
from __future__ import annotations

import ctypes
import struct
import threading
import time
from ctypes import Structure, c_void_p, c_uint, c_uint32, c_uint64, c_int, c_ubyte
from typing import Optional


# On Windows, `ctypes.windll` exists; elsewhere it does not. Guard all uses.
IS_WINDOWS = hasattr(ctypes, "windll")


class DuplicatorError(RuntimeError):
    pass


# ----------------------------------------------------------------------------
# DXGI structures (used only on Windows by the real back-end)
# ----------------------------------------------------------------------------
class DXGI_OUTDUPL_FRAME_INFO(Structure):
    _fields_ = [
        ("LastPresentTime", c_uint64),
        ("LastMouseUpdateTime", c_uint64),
        ("PointerPositionX", c_int),
        ("PointerPositionY", c_int),
        ("PointerPositionVisible", c_int),
        ("PointerShapeBufferSize", c_uint32),
        ("PointerShapeUpdateValues", c_uint32),
    ]


class D3D11_BOX(Structure):
    _fields_ = [
        ("left", c_uint), ("top", c_uint), ("front", c_uint),
        ("right", c_uint), ("bottom", c_uint), ("back", c_uint),
    ]


class DXGICapturer:
    """Desktop Duplication based capturer.

    Capturing requires the process to:
      - Run as the interactive user (it does by default)
      - Have access to the desktop
      - NOT also be running in a remoted (RDP) session

    Backed by `dxgi_backend.DXGIDuplication`, a pure-ctypes COM implementation
    of the Windows Desktop Duplication API — no compiled extension required.
    """

    def __init__(self, monitor_index: int = 0):
        if not IS_WINDOWS:
            raise DuplicatorError("DXGI capture requires Windows")
        self.monitor_index = monitor_index
        self._lock = threading.Lock()
        self._backend = None
        self.width = 0
        self.height = 0

    def _init_dxgi(self) -> None:
        try:
            from pc_server.dxgi_backend import DXGIDuplication
        except Exception as e:  # pragma: no cover
            raise DuplicatorError(f"failed to load DXGI backend: {e}") from e
        try:
            self._backend = DXGIDuplication(self.monitor_index)
        except OSError as e:
            raise DuplicatorError(
                f"{e}. Set ETHSTREAM_CAPTURE=gdi to use the fallback capturer."
            ) from e

    def next_frame(self, timeout_ms: int = 100) -> Optional[tuple[bytes, int]]:
        with self._lock:
            if self._backend is None:
                raise DuplicatorError("DXGI backend not initialized; call _init_dxgi()")
            frame = self._backend.next_frame(timeout_ms)
            if frame is not None:
                # Keep our advertised size in sync with the backend.
                self.width = self._backend.width
                self.height = self._backend.height
            return frame

    def close(self) -> None:
        if self._backend is not None:
            self._backend.close()
            self._backend = None


# ----------------------------------------------------------------------------
# GDI/mss fallback capturer — cross-platform, for validating the pipeline.
# ----------------------------------------------------------------------------
class GDIFallbackCapturer:
    """Screen capture using mss (cross-platform) for prototyping.

    NOTE: development / validation only. Gaming at high refresh requires the
    DXGI back-end. Force this fallback with ETHSTREAM_CAPTURE=gdi.
    """

    def __init__(self, monitor_index: int = 0, resolution: str = "auto"):
        try:
            import mss  # noqa: F401
        except ImportError as e:
            raise RuntimeError(
                "Fallback capturer requires `pip install mss pillow`, "
                "or install the optional DXGI extension."
            ) from e
        import mss
        self._sct = mss.mss()
        self._monitors = self._sct.monitors[1:]  # drop the "all monitors" entry
        self.monitor_index = min(monitor_index, len(self._monitors) - 1)

        m = self._monitors[self.monitor_index]
        self.width = m["width"]
        self.height = m["height"]

        if resolution != "auto":
            try:
                w, h = (int(x) for x in resolution.lower().split("x"))
                self.width, self.height = w, h
            except Exception:
                pass

    def next_frame(self, timeout_ms: int = 100) -> Optional[tuple[bytes, int]]:
        m = self._monitors[self.monitor_index]
        region = {
            "left":   m["left"], "top":    m["top"],
            "width":  self.width, "height": self.height,
        }
        shot = self._sct.grab(region)
        # mss `.bgra` returns 4-byte BGRA — exactly what NVENC wants.
        return bytes(shot.bgra), int(time.time() * 1_000_000)


# ----------------------------------------------------------------------------
# Native monitor query helpers (Windows). Safe no-ops elsewhere.
# ----------------------------------------------------------------------------
# EnumDisplaySettings uses ENUM_CURRENT_SETTINGS = -1.
_ENUM_CURRENT_SETTINGS = 0xFFFFFFFF
# Offset of dmDisplayFrequency inside the DEVMODEW structure.
_DEVMODEW_FREQ_OFFSET = 112


def get_native_refresh_rate() -> int:
    """Best-effort query of the primary monitor's refresh rate (Hz).

    Returns 60 on failure so callers always have a usable value.
    """
    if not IS_WINDOWS:
        return 0
    try:
        user32 = ctypes.windll.user32
        user32.EnumDisplaySettingsW.restype = c_int
        user32.EnumDisplaySettingsW.argtypes = [c_void_p, c_uint32, c_void_p]
        # DEVMODEW is ~220 bytes; oversize the buffer to be safe.
        dm = (c_ubyte * 220)()
        # dmSize lives at offset 68 in DEVMODEW; set it so the call succeeds.
        struct.pack_into("<H", dm, 68, 220)
        if user32.EnumDisplaySettingsW(None, _ENUM_CURRENT_SETTINGS, dm):
            freq = struct.unpack_from("<I", dm, _DEVMODEW_FREQ_OFFSET)[0]
            return int(freq) or 60
    except Exception:
        pass
    return 60


def get_native_resolution() -> tuple[int, int]:
    """Return (width, height) of the primary monitor in pixels."""
    if IS_WINDOWS:
        try:
            user32 = ctypes.windll.user32
            user32.SetProcessDPIAware()
            return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
        except Exception:
            pass
    return 1920, 1080
