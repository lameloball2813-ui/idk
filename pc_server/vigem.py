"""ViGEmBus virtual Xbox 360 controller binding (ctypes -> ViGEmClient.dll).

Lets the server present a virtual X360 pad to Windows and feed it button/axis
state received from the Mac. Requires:
  - ViGEmBus driver installed (https://github.com/ViGEm/ViGEmBus/releases)
  - ViGEmClient.dll on PATH or next to this file

We translate SDL/pygame gamepad button and axis indices (what the Mac sends)
into the XUSB_REPORT layout the X360 driver expects.
"""
from __future__ import annotations

import ctypes
import os
from ctypes import (
    Structure, c_ushort, c_ubyte, c_short, c_void_p, c_int, byref, POINTER,
)
from typing import Optional

IS_WINDOWS = hasattr(ctypes, "windll")


# ---------------------------------------------------------------------------
# XUSB_REPORT — the wire format of an Xbox 360 controller state packet.
# ---------------------------------------------------------------------------
class XUSB_REPORT(Structure):
    _fields_ = [
        ("wButtons", c_ushort),  # bitmask of pressed buttons
        ("bLeftTrigger", c_ubyte),
        ("bRightTrigger", c_ubyte),
        ("sThumbLX", c_short),
        ("sThumbLY", c_short),
        ("sThumbRX", c_short),
        ("sThumbRY", c_short),
    ]


# XUSB button bitmask constants
XUSB_GAMEPAD_DPAD_UP        = 0x0001
XUSB_GAMEPAD_DPAD_DOWN      = 0x0002
XUSB_GAMEPAD_DPAD_LEFT      = 0x0004
XUSB_GAMEPAD_DPAD_RIGHT     = 0x0008
XUSB_GAMEPAD_START          = 0x0010
XUSB_GAMEPAD_BACK           = 0x0020
XUSB_GAMEPAD_LEFT_THUMB     = 0x0040
XUSB_GAMEPAD_RIGHT_THUMB    = 0x0080
XUSB_GAMEPAD_LEFT_SHOULDER  = 0x0100
XUSB_GAMEPAD_RIGHT_SHOULDER = 0x0200
XUSB_GAMEPAD_GUIDE          = 0x0400
XUSB_GAMEPAD_A              = 0x1000
XUSB_GAMEPAD_B              = 0x2000
XUSB_GAMEPAD_X              = 0x4000
XUSB_GAMEPAD_Y              = 0x8000

# SDL/pygame controller button index -> XUSB bit.
# Matches the SDL_GameController standard mapping.
SDL_BUTTON_TO_XUSB = {
    0:  XUSB_GAMEPAD_A,
    1:  XUSB_GAMEPAD_B,
    2:  XUSB_GAMEPAD_X,
    3:  XUSB_GAMEPAD_Y,
    4:  XUSB_GAMEPAD_BACK,
    5:  XUSB_GAMEPAD_GUIDE,
    6:  XUSB_GAMEPAD_START,
    7:  XUSB_GAMEPAD_LEFT_THUMB,
    8:  XUSB_GAMEPAD_RIGHT_THUMB,
    9:  XUSB_GAMEPAD_LEFT_SHOULDER,
    10: XUSB_GAMEPAD_RIGHT_SHOULDER,
    11: XUSB_GAMEPAD_DPAD_UP,
    12: XUSB_GAMEPAD_DPAD_DOWN,
    13: XUSB_GAMEPAD_DPAD_LEFT,
    14: XUSB_GAMEPAD_DPAD_RIGHT,
}

# SDL axis indices
SDL_AXIS_LEFTX  = 0
SDL_AXIS_LEFTY  = 1
SDL_AXIS_RIGHTX = 2
SDL_AXIS_RIGHTY = 3
SDL_AXIS_TRIGGERLEFT  = 4
SDL_AXIS_TRIGGERRIGHT = 5


class ViGEmError(RuntimeError):
    pass


class ViGEmGamepad:
    """A single virtual X360 controller backed by ViGEmBus.

    State is kept locally and pushed on each update via
    vigem_target_x360_update.
    """

    def __init__(self, dll_path: Optional[str] = None):
        if not IS_WINDOWS:
            raise ViGEmError("ViGEm requires Windows")
        self._dll = self._load_dll(dll_path)
        self._client = None
        self._target = None
        self._report = XUSB_REPORT()
        self._connect()

    # ------------------------------------------------------------------

    @staticmethod
    def _load_dll(dll_path: Optional[str]) -> ctypes.CDLL:
        candidates = [
            dll_path,
            os.environ.get("VIGEM_CLIENT_DLL"),
            "ViGEmClient.dll",
            os.path.join(os.path.dirname(__file__), "ViGEmClient.dll"),
        ]
        last_err = None
        for c in candidates:
            if not c:
                continue
            try:
                return ctypes.WinDLL(c)
            except OSError as e:
                last_err = e
        raise ViGEmError(
            "ViGEmClient.dll not found. Install ViGEmBus and place "
            "ViGEmClient.dll on PATH or next to input_relay.py. "
            f"(last error: {last_err})"
        )

    def _bind(self):
        d = self._dll
        d.vigem_alloc.restype = c_void_p
        d.vigem_connect.restype = c_int
        d.vigem_connect.argtypes = [c_void_p]
        d.vigem_target_x360_alloc.restype = c_void_p
        d.vigem_target_add.restype = c_int
        d.vigem_target_add.argtypes = [c_void_p, c_void_p]
        d.vigem_target_x360_update.restype = c_int
        d.vigem_target_x360_update.argtypes = [c_void_p, c_void_p, XUSB_REPORT]
        d.vigem_target_remove.argtypes = [c_void_p, c_void_p]
        d.vigem_target_free.argtypes = [c_void_p]
        d.vigem_disconnect.argtypes = [c_void_p]
        d.vigem_free.argtypes = [c_void_p]

    def _connect(self):
        self._bind()
        self._client = self._dll.vigem_alloc()
        if not self._client:
            raise ViGEmError("vigem_alloc failed")
        # VIGEM_ERROR_NONE == 0x20000000; anything else is failure.
        rc = self._dll.vigem_connect(self._client)
        if rc != 0x20000000:
            raise ViGEmError(f"vigem_connect failed rc={rc:#010x} "
                             "(is the ViGEmBus driver installed?)")
        self._target = self._dll.vigem_target_x360_alloc()
        rc = self._dll.vigem_target_add(self._client, self._target)
        if rc != 0x20000000:
            raise ViGEmError(f"vigem_target_add failed rc={rc:#010x}")

    # ------------------------------------------------------------------

    def set_button(self, sdl_button: int, pressed: bool) -> None:
        bit = SDL_BUTTON_TO_XUSB.get(sdl_button)
        if bit is None:
            return
        if pressed:
            self._report.wButtons |= bit
        else:
            self._report.wButtons &= ~bit
        self._push()

    def set_axis(self, sdl_axis: int, value: int) -> None:
        """value is signed 16-bit (-32768..32767) from the Mac side."""
        if sdl_axis == SDL_AXIS_LEFTX:
            self._report.sThumbLX = _clamp16(value)
        elif sdl_axis == SDL_AXIS_LEFTY:
            self._report.sThumbLY = _clamp16(-value)  # Y is inverted vs SDL
        elif sdl_axis == SDL_AXIS_RIGHTX:
            self._report.sThumbRX = _clamp16(value)
        elif sdl_axis == SDL_AXIS_RIGHTY:
            self._report.sThumbRY = _clamp16(-value)
        elif sdl_axis == SDL_AXIS_TRIGGERLEFT:
            self._report.bLeftTrigger = _axis_to_trigger(value)
        elif sdl_axis == SDL_AXIS_TRIGGERRIGHT:
            self._report.bRightTrigger = _axis_to_trigger(value)
        else:
            return
        self._push()

    def _push(self) -> None:
        self._dll.vigem_target_x360_update(self._client, self._target,
                                           self._report)

    # ------------------------------------------------------------------

    def close(self) -> None:
        try:
            if self._target and self._client:
                self._dll.vigem_target_remove(self._client, self._target)
            if self._target:
                self._dll.vigem_target_free(self._target)
            if self._client:
                self._dll.vigem_disconnect(self._client)
                self._dll.vigem_free(self._client)
        except Exception:
            pass
        self._client = self._target = None


def _clamp16(v: int) -> int:
    return max(-32768, min(32767, int(v)))


def _axis_to_trigger(value: int) -> int:
    """SDL triggers report -32768 (released) .. 32767 (fully pressed).
    XUSB triggers are 0..255."""
    # Map -32768..32767 -> 0..255
    return max(0, min(255, int((value + 32768) * 255 / 65535)))
