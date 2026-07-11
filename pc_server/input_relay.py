"""Windows input injection: replay incoming input events locally.

We use Win32's SendInput API for keyboard / mouse, and ViGEmBus virtual
controller for gamepad events. SendInput is generally preferred over
mouse_event / keybd_event because it's atomic and supports input IDs so
drivers don't lose track of device state.

Keys map via Windows Virtual Key codes (VK_*). Mac keycodes are translated
in mac_client/input_capture.py before transmission.
"""
from __future__ import annotations

import ctypes
import threading
from ctypes import byref
from typing import Optional

from common.protocol import InputEvent, InputType


# Win32 SendInput constants
INPUT_MOUSE    = 0
INPUT_KEYBOARD = 1
INPUT_HARDWARE = 2

MOUSE_MOVE        = 0x0001
MOUSE_LEFT_DOWN   = 0x0002
MOUSE_LEFT_UP     = 0x0004
MOUSE_RIGHT_DOWN  = 0x0008
MOUSE_RIGHT_UP    = 0x0010
MOUSE_MIDDLE_DOWN = 0x0020
MOUSE_MIDDLE_UP   = 0x0040
MOUSE_WHEEL       = 0x0800
MOUSE_ABSOLUTE    = 0x8000

KEYEVENTF_KEYUP   = 0x0002
KEYEVENTF_SCANCODE = 0x0008


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_uint16),
        ("wScan", ctypes.c_uint16),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.c_uint32),
        ("wParamL", ctypes.c_uint16),
        ("wParamH", ctypes.c_uint16),
    ]


class INPUTUNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    class _INPUT(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]
    _anonymous_ = ("u",)
    _fields_ = [("type", ctypes.c_uint32), ("u", INPUTUNION)]


class InputRelay:
    """Replays socket-side InputEvents as native Windows input."""

    def __init__(self, relative_mouse_scale: float = 1.0,
                 enable_gamepad: bool = True):
        self.relative_mouse_scale = relative_mouse_scale
        self.enable_gamepad = enable_gamepad
        self.user32 = ctypes.windll.user32 if hasattr(ctypes, "windll") else None
        self._vigem = None
        self._vigem_lock = threading.Lock()
        if enable_gamepad and hasattr(ctypes, "windll"):
            self._init_vigem()

    # ------------------------------------------------------------------
    # Gamepad / ViGEm (optional)
    # ------------------------------------------------------------------

    def _init_vigem(self) -> None:
        try:
            from pc_server.vigem import ViGEmGamepad
            self._vigem = ViGEmGamepad()
            print("[INFO] ViGEm virtual X360 controller connected")
        except Exception as e:
            self._vigem = None
            print(f"[WARN] gamepad disabled: {e}", file=__import__('sys').stderr)

    def _send_gamepad(self, ev: InputEvent):
        if not self._vigem:
            return
        with self._vigem_lock:
            try:
                if ev.type == InputType.GAMEPAD_BUTTON:
                    self._vigem.set_button(ev.code, ev.value != 0)
                elif ev.type == InputType.GAMEPAD_AXIS:
                    self._vigem.set_axis(ev.code, ev.value)
                # GAMEPAD_SET (connect/disconnect) is handled implicitly:
                # the virtual pad exists for the whole session.
            except Exception:
                # A single bad event should never crash the relay.
                pass

    def close(self) -> None:
        if self._vigem:
            try:
                self._vigem.close()
            except Exception:
                pass
            self._vigem = None

    # ------------------------------------------------------------------
    # Win32 SendInput glue
    # ------------------------------------------------------------------

    def _send_key(self, vk_code: int, down: bool):
        if not self.user32:
            return
        inp = INPUT()
        inp.type = INPUT_KEYBOARD
        inp.u.ki.wVk = vk_code
        inp.u.ki.dwFlags = 0 if down else KEYEVENTF_KEYUP
        self.user32.SendInput(1, byref(inp), ctypes.sizeof(inp))

    def _send_mouse(self, ev: InputEvent):
        if not self.user32:
            return
        inp = INPUT()
        inp.type = INPUT_MOUSE
        dx = int(ev.value * self.relative_mouse_scale)
        dy = int(ev.value2 * self.relative_mouse_scale)
        if ev.type == InputType.MOUSE_MOVE:
            inp.u.mi.dx = dx
            inp.u.mi.dy = dy
            inp.u.mi.dwFlags = MOUSE_MOVE
        elif ev.type == InputType.MOUSE_DOWN:
            inp.u.mi.dwFlags = {1: MOUSE_LEFT_DOWN, 2: MOUSE_RIGHT_DOWN,
                               3: MOUSE_MIDDLE_DOWN}.get(ev.code, 0)
        elif ev.type == InputType.MOUSE_UP:
            inp.u.mi.dwFlags = {1: MOUSE_LEFT_UP, 2: MOUSE_RIGHT_UP,
                               3: MOUSE_MIDDLE_UP}.get(ev.code, 0)
        elif ev.type == InputType.MOUSE_WHEEL:
            inp.u.mi.dwFlags = MOUSE_WHEEL
            inp.u.mi.mouseData = ev.value & 0xFFFFFFFF
        else:
            return
        self.user32.SendInput(1, byref(inp), ctypes.sizeof(inp))

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def apply(self, events: list[InputEvent]) -> None:
        for ev in events:
            if ev.type in (InputType.KEY_DOWN, InputType.KEY_UP):
                self._send_key(ev.code, ev.type == InputType.KEY_DOWN)
            elif ev.type in (InputType.MOUSE_MOVE, InputType.MOUSE_DOWN,
                             InputType.MOUSE_UP, InputType.MOUSE_WHEEL):
                self._send_mouse(ev)
            elif ev.type in (InputType.GAMEPAD_AXIS,
                             InputType.GAMEPAD_BUTTON,
                             InputType.GAMEPAD_SET):
                self._send_gamepad(ev)
