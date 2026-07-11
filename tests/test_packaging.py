"""Tests for the Windows GUI helpers and PyInstaller-aware ffmpeg lookup.

Cross-platform: tkinter/import checks and the frozen-path logic run anywhere.

Run:  python tests/test_packaging.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


def test_gui_imports_and_ip_helper():
    # The GUI module must import without a display (we don't create a Tk root).
    from pc_server import gui
    ips = gui.get_local_ips()
    assert isinstance(ips, list) and len(ips) >= 1
    assert all(isinstance(x, str) for x in ips)


def test_gui_main_exists():
    from pc_server import gui
    assert callable(gui.main)


def test_find_ffmpeg_checks_frozen_paths(monkeypatch=None):
    """When frozen, find_ffmpeg must look next to the executable and in
    sys._MEIPASS. We simulate a frozen bundle with a fake ffmpeg on disk."""
    import tempfile
    from pc_server import encoder

    with tempfile.TemporaryDirectory() as d:
        bindir = os.path.join(d, "bin")
        os.makedirs(bindir)
        fake = os.path.join(bindir, "ffmpeg.exe")
        with open(fake, "w") as f:
            f.write("")

        # Simulate PyInstaller: set sys._MEIPASS to our temp dir.
        old_meipass = getattr(sys, "_MEIPASS", None)
        old_path = os.environ.get("PATH", "")
        old_ffmpeg_env = os.environ.pop("FFMPEG_BIN", None)
        try:
            sys._MEIPASS = d  # type: ignore[attr-defined]
            os.environ["PATH"] = ""  # ensure shutil.which finds nothing
            found = encoder.find_ffmpeg()
            assert os.path.normcase(found) == os.path.normcase(fake)
        finally:
            if old_meipass is None:
                if hasattr(sys, "_MEIPASS"):
                    delattr(sys, "_MEIPASS")
            else:
                sys._MEIPASS = old_meipass  # type: ignore[attr-defined]
            os.environ["PATH"] = old_path
            if old_ffmpeg_env is not None:
                os.environ["FFMPEG_BIN"] = old_ffmpeg_env


def test_find_ffmpeg_env_override():
    """FFMPEG_BIN env var wins if it points to a real file."""
    import tempfile
    from pc_server import encoder

    with tempfile.NamedTemporaryFile(suffix=".exe", delete=False) as tf:
        path = tf.name
    old = os.environ.get("FFMPEG_BIN")
    try:
        os.environ["FFMPEG_BIN"] = path
        assert encoder.find_ffmpeg() == path
    finally:
        if old is None:
            os.environ.pop("FFMPEG_BIN", None)
        else:
            os.environ["FFMPEG_BIN"] = old
        os.unlink(path)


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
