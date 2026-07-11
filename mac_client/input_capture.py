"""Capture keyboard / mouse / gamepad events on the Mac and forward as
InputEvents over the control channel.

Keymap: pygame / SDL scancodes are translated to Windows VK codes here so the
server can simply `SendInput(...)` without an extra mapping step.
"""
from __future__ import annotations

import threading
import time
from typing import Callable

from common.protocol import InputEvent, InputEvent as IE, InputType, pack_input_batch

# SDL2 scancode -> Windows VK code (US layout).
# Abridged — extend as needed for your locale.
SDL_SCANCODE_TO_VK = {
    # Letters (pygame.K_a..K_z defined in pygame.locals)
    4: 0x41, 5: 0x42, 6: 0x43, 7: 0x44, 8: 0x45, 9: 0x46,
    10: 0x47, 11: 0x48, 12: 0x49, 13: 0x4A, 14: 0x4B, 15: 0x4C,
    16: 0x4D, 17: 0x4E, 18: 0x4F, 19: 0x50, 20: 0x51, 21: 0x52,
    22: 0x53, 23: 0x54, 24: 0x55, 25: 0x56, 26: 0x57, 27: 0x58,
    28: 0x59, 29: 0x5A,
    # Digits
    30: 0x31, 31: 0x32, 32: 0x33, 33: 0x34, 34: 0x35,
    35: 0x36, 36: 0x37, 37: 0x38, 38: 0x39, 39: 0x30,
    # Return + Backspace
    40: 0x0D, 42: 0x08,
    # Space
    44: 0x20,
    # Modifier
    225: 0xA0, 229: 0xA1,    # left/right shift
    224: 0xA2, 228: 0xA3,    # left/right ctrl
    226: 0xA4, 230: 0xA5,    # left/right alt
    # Function row
    58: 0x70, 59: 0x71, 60: 0x72, 61: 0x73, 62: 0x74, 63: 0x75,
    64: 0x76, 65: 0x77, 66: 0x78, 67: 0x79, 68: 0x7A, 69: 0x7B,
    # Navigation
    79: 0x25, 80: 0x26, 81: 0x27, 82: 0x28,    # arrows
    74: 0x21, 75: 0x22, 76: 0x23, 77: 0x24,   # page/home/end
}


class InputCapture:
    """Hooks pygame events and batches them for low-latency UDP-style send.

    A background thread flushes the batched events to the network at up to
    ~1kHz so input latency is dominated by network RTT rather than batching.
    """

    def __init__(self, send_fn: Callable[[bytes], None]):
        self._send_fn = send_fn
        self._batch: list[IE] = []
        self._lock = threading.Lock()
        self.cursor_captured = False
        self._stop = threading.Event()
        self._flush_thread = threading.Thread(target=self._flush_loop,
                                              daemon=True, name="input-flush")
        self._flush_thread.start()

    # ------------------------------------------------------------------

    def _flush_loop(self) -> None:
        while not self._stop.is_set():
            time.sleep(0.001)  # 1kHz
            with self._lock:
                batch = self._batch
                self._batch = []
            if batch:
                self._send_fn(pack_input_batch(batch))

    # ------------------------------------------------------------------

    def on_key(self, scancode: int, pressed: bool):
        vk = SDL_SCANCODE_TO_VK.get(scancode, scancode & 0xFF)
        ev = IE(
            type=int(InputType.KEY_DOWN if pressed else InputType.KEY_UP),
            flags=0, code=vk, value=1 if pressed else 0, value2=0,
        )
        with self._lock:
            self._batch.append(ev)

    def on_mouse_button(self, button: int, pressed: bool):
        # pygame buttons: 1=left 2=middle 3=right 4=wheel_up 5=wheel_down
        if button in (4, 5):
            ev = IE(type=int(InputType.MOUSE_WHEEL), flags=0, code=0,
                    value=120 if button == 4 else -120)
        else:
            ev = IE(
                type=int(InputType.MOUSE_DOWN if pressed else InputType.MOUSE_UP),
                flags=0, code=button, value=1,
            )
        with self._lock:
            self._batch.append(ev)

    def on_mouse_move(self, dx: int, dy: int):
        if not self.cursor_captured:
            return  # ignore play-cursor events from the desktop
        ev = IE(
            type=int(InputType.MOUSE_MOVE), flags=0, code=0,
            value=int(dx), value2=int(dy),
        )
        with self._lock:
            self._batch.append(ev)

    def on_gamepad_button(self, button: int, pressed: bool, idx: int = 0):
        ev = IE(
            type=int(InputType.GAMEPAD_BUTTON), flags=idx, code=button,
            value=1 if pressed else 0,
        )
        with self._lock:
            self._batch.append(ev)

    def on_gamepad_axis(self, axis: int, value: float, idx: int = 0):
        v = int(max(-1.0, min(1.0, value)) * 32767)
        ev = IE(
            type=int(InputType.GAMEPAD_AXIS), flags=idx, code=axis,
            value=v, value2=0,
        )
        with self._lock:
            self._batch.append(ev)

    # ------------------------------------------------------------------

    def capture_cursor(self) -> None:
        try:
            import pygame
            pygame.event.set_grab(True)
            pygame.mouse.set_visible(False)
            self.cursor_captured = True
        except Exception:
            pass

    def release_cursor(self) -> None:
        try:
            import pygame
            pygame.event.set_grab(False)
            pygame.mouse.set_visible(True)
        except Exception:
            pass
        self.cursor_captured = False

    def stop(self) -> None:
        self._stop.set()
