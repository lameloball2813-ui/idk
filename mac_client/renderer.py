"""Fast frame presentation for the Mac client.

Chooses the fastest available blit path at runtime:

  1. **numpy path** (preferred): decode BGRA bytes into a numpy array and copy
     directly into a persistent pygame Surface's pixel buffer with
     `pygame.surfarray.blit_array` (or an in-place buffer write). This avoids
     allocating a new Surface every frame and lets numpy do the byte-order
     swap in vectorized C.

  2. **frombuffer fallback**: `pygame.image.frombuffer(..., "BGRA")` — still
     zero-copy for the source bytes but allocates a Surface wrapper each frame.

The renderer also handles the case where the window size differs from the
stream size (e.g. the Mac's Retina display vs the PC's 1080p output) by
scaling once per frame with `pygame.transform.smoothscale` only when needed.
"""
from __future__ import annotations

from typing import Optional


class FrameRenderer:
    def __init__(self, width: int, height: int):
        self.width = width
        self.height = height
        self._np = None
        self._persistent_surface = None
        self._have_numpy = False
        self._init_numpy()

    def _init_numpy(self) -> None:
        try:
            import numpy as np
            import pygame  # noqa: F401
            self._np = np
            self._have_numpy = True
        except Exception:
            self._have_numpy = False

    # ------------------------------------------------------------------

    def make_surface(self, bgra: bytes):
        """Return a pygame Surface for the given BGRA frame using the fastest
        path available. `bgra` must be width*height*4 bytes."""
        import pygame
        expected = self.width * self.height * 4
        if len(bgra) != expected:
            # Stream size changed underneath us; caller should recreate us.
            return None

        if self._have_numpy:
            return self._make_surface_numpy(bgra)
        return pygame.image.frombuffer(bgra, (self.width, self.height), "BGRA")

    # ------------------------------------------------------------------

    def _make_surface_numpy(self, bgra: bytes):
        import pygame
        np = self._np
        # View the raw bytes as an (H, W, 4) BGRA array without copying.
        arr = np.frombuffer(bgra, dtype=np.uint8).reshape(
            (self.height, self.width, 4))
        # pygame surfarray works in (W, H, 3) RGB with axes transposed.
        # Convert BGRA -> RGB and transpose to (W, H, 3).
        rgb = arr[:, :, 2::-1]              # BGR(A) -> RGB by reversing first 3
        rgb = np.ascontiguousarray(rgb.transpose(1, 0, 2))  # (W, H, 3)

        if (self._persistent_surface is None
                or self._persistent_surface.get_size() != (self.width, self.height)):
            self._persistent_surface = pygame.Surface((self.width, self.height))
        pygame.surfarray.blit_array(self._persistent_surface, rgb)
        return self._persistent_surface

    # ------------------------------------------------------------------

    def blit_to(self, screen, bgra: bytes) -> bool:
        """Blit the frame onto `screen`, scaling if the screen size differs
        from the stream size. Returns True if something was drawn."""
        import pygame
        surface = self.make_surface(bgra)
        if surface is None:
            return False
        screen_size = screen.get_size()
        if screen_size != (self.width, self.height):
            surface = pygame.transform.smoothscale(surface, screen_size)
        screen.blit(surface, (0, 0))
        return True
