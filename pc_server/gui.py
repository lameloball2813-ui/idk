"""EthStream Server — Windows desktop GUI.

A tkinter front-end that wraps the streaming server so end users can start/stop
streaming, tweak settings, and see their PC's IP address without touching a
command line. This is the entry point packaged into `EthStreamServer.exe`.

tkinter ships with CPython on Windows, so this adds no third-party dependency.
"""
from __future__ import annotations

import os
import queue
import socket
import sys
import threading
import time

# Allow running both from source (python -m pc_server.gui) and when frozen.
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import tkinter as tk
from tkinter import ttk, scrolledtext, messagebox

from common.config import StreamConfig
from pc_server.server import EthStreamServer


APP_TITLE = "EthStream Server"
DEFAULT_PORT = 9000


def get_local_ips() -> list[str]:
    """Return this PC's non-loopback IPv4 addresses (best effort)."""
    ips: list[str] = []
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    # Fallback: open a UDP socket to a public address to learn the primary NIC IP.
    if not ips:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ips.append(s.getsockname()[0])
            s.close()
        except Exception:
            pass
    return ips or ["(no network detected)"]


class _StdoutRedirector:
    """Redirect print()/stderr into a thread-safe queue the GUI drains."""

    def __init__(self, q: "queue.Queue[str]"):
        self._q = q

    def write(self, text: str):
        if text:
            self._q.put(text)

    def flush(self):
        pass


class ServerGUI:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("640x520")
        self.root.minsize(560, 460)

        self._server: EthStreamServer | None = None
        self._server_thread: threading.Thread | None = None
        self._log_queue: "queue.Queue[str]" = queue.Queue()
        self._running = False

        self._build_ui()
        self._poll_log()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------
    def _build_ui(self):
        pad = {"padx": 8, "pady": 4}

        # --- Connection info banner ---
        info = ttk.LabelFrame(self.root, text="Connect from your Mac")
        info.pack(fill="x", **pad)

        ips = get_local_ips()
        self.ip_var = tk.StringVar(value=ips[0])
        row = ttk.Frame(info)
        row.pack(fill="x", padx=8, pady=6)
        ttk.Label(row, text="This PC's IP:").pack(side="left")
        ip_combo = ttk.Combobox(row, textvariable=self.ip_var, values=ips,
                                width=22, state="readonly")
        ip_combo.pack(side="left", padx=6)
        ttk.Button(row, text="Copy", command=self._copy_ip).pack(side="left")

        self.hint_var = tk.StringVar()
        ttk.Label(info, textvariable=self.hint_var, foreground="#555").pack(
            anchor="w", padx=8, pady=(0, 6))
        self._update_hint()

        # --- Settings ---
        settings = ttk.LabelFrame(self.root, text="Settings")
        settings.pack(fill="x", **pad)

        grid = ttk.Frame(settings)
        grid.pack(fill="x", padx=8, pady=6)

        # Port
        ttk.Label(grid, text="Port:").grid(row=0, column=0, sticky="w")
        self.port_var = tk.IntVar(value=DEFAULT_PORT)
        ttk.Spinbox(grid, from_=1024, to=65535, textvariable=self.port_var,
                    width=8).grid(row=0, column=1, sticky="w", padx=6)

        # Codec
        ttk.Label(grid, text="Codec:").grid(row=0, column=2, sticky="w", padx=(16, 0))
        self.codec_var = tk.StringVar(value="h264")
        ttk.Combobox(grid, textvariable=self.codec_var,
                     values=["h264", "hevc", "av1"], width=8,
                     state="readonly").grid(row=0, column=3, sticky="w", padx=6)

        # Bitrate
        ttk.Label(grid, text="Bitrate (Mbps):").grid(row=1, column=0, sticky="w")
        self.bitrate_var = tk.IntVar(value=50)
        ttk.Spinbox(grid, from_=5, to=150, textvariable=self.bitrate_var,
                    width=8).grid(row=1, column=1, sticky="w", padx=6)

        # FPS
        ttk.Label(grid, text="FPS (0=native):").grid(row=1, column=2, sticky="w",
                                                     padx=(16, 0))
        self.fps_var = tk.IntVar(value=0)
        ttk.Spinbox(grid, from_=0, to=360, textvariable=self.fps_var,
                    width=8).grid(row=1, column=3, sticky="w", padx=6)

        # Resolution
        ttk.Label(grid, text="Resolution:").grid(row=2, column=0, sticky="w")
        self.res_var = tk.StringVar(value="auto")
        ttk.Entry(grid, textvariable=self.res_var, width=12).grid(
            row=2, column=1, sticky="w", padx=6)
        ttk.Label(grid, text='("auto" or e.g. 1920x1080)',
                  foreground="#777").grid(row=2, column=2, columnspan=2, sticky="w")

        # Gamepad
        self.gamepad_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(grid, text="Virtual gamepad (ViGEm)",
                        variable=self.gamepad_var).grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(4, 0))

        # --- Controls ---
        controls = ttk.Frame(self.root)
        controls.pack(fill="x", **pad)
        self.start_btn = ttk.Button(controls, text="▶  Start Streaming",
                                    command=self.start)
        self.start_btn.pack(side="left")
        self.stop_btn = ttk.Button(controls, text="■  Stop", command=self.stop,
                                   state="disabled")
        self.stop_btn.pack(side="left", padx=6)

        self.status_var = tk.StringVar(value="Idle")
        ttk.Label(controls, textvariable=self.status_var,
                  font=("Segoe UI", 10, "bold")).pack(side="right")

        # --- Log ---
        logframe = ttk.LabelFrame(self.root, text="Log")
        logframe.pack(fill="both", expand=True, **pad)
        self.log = scrolledtext.ScrolledText(logframe, height=10, wrap="word",
                                             state="disabled",
                                             font=("Consolas", 9))
        self.log.pack(fill="both", expand=True, padx=4, pady=4)

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------------
    def _update_hint(self):
        self.hint_var.set(
            f"On the Mac run:  python client.py --host {self.ip_var.get()} "
            f"--port {self.port_var.get() if hasattr(self, 'port_var') else DEFAULT_PORT}"
        )

    def _copy_ip(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.ip_var.get())
        self._log_line(f"Copied {self.ip_var.get()} to clipboard\n")

    # ------------------------------------------------------------------
    # Server lifecycle
    # ------------------------------------------------------------------
    def start(self):
        if self._running:
            return
        try:
            # Validate ffmpeg presence early with a friendly message.
            from pc_server.encoder import find_ffmpeg
            find_ffmpeg()
        except Exception as e:
            messagebox.showerror(
                "ffmpeg not found",
                f"{e}\n\nEthStream needs an NVENC-capable ffmpeg.exe. "
                "Install one and put it on PATH, or place it in the app's "
                "bin\\ folder.")
            return

        cfg = StreamConfig.from_env()
        cfg.bind_address = "0.0.0.0"
        cfg.control_port = self.port_var.get()
        cfg.bitrate_mbps = self.bitrate_var.get()
        cfg.max_bitrate_mbps = self.bitrate_var.get() * 2
        cfg.codec = self.codec_var.get()
        cfg.capture_fps = self.fps_var.get()
        cfg.capture_resolution = self.res_var.get().strip() or "auto"
        cfg.enable_gamepad = self.gamepad_var.get()

        port = self.port_var.get()
        self._server = EthStreamServer(cfg)

        # Redirect the server's prints into the GUI log.
        self._orig_stdout = sys.stdout
        self._orig_stderr = sys.stderr
        redirect = _StdoutRedirector(self._log_queue)
        sys.stdout = redirect
        sys.stderr = redirect

        def run():
            try:
                self._server.serve(port)
            except Exception as e:
                self._log_queue.put(f"[ERROR] server stopped: {e}\n")
            finally:
                self.root.after(0, self._on_server_stopped)

        self._server_thread = threading.Thread(target=run, daemon=True,
                                                name="server")
        self._server_thread.start()
        self._running = True
        self.start_btn.config(state="disabled")
        self.stop_btn.config(state="normal")
        self.status_var.set("● Waiting for Mac to connect…")
        self._update_hint()
        self._log_line(f"Server listening on 0.0.0.0:{port}\n"
                       f"Tell the Mac to connect to {self.ip_var.get()}:{port}\n")

    def stop(self):
        if not self._running or self._server is None:
            return
        self._log_line("Stopping…\n")
        try:
            self._server._stop.set()
        except Exception:
            pass

    def _on_server_stopped(self):
        self._running = False
        self._server = None
        self.start_btn.config(state="normal")
        self.stop_btn.config(state="disabled")
        self.status_var.set("Idle")
        # Restore stdout/stderr.
        try:
            sys.stdout = self._orig_stdout
            sys.stderr = self._orig_stderr
        except Exception:
            pass
        self._log_line("Server stopped.\n")

    # ------------------------------------------------------------------
    # Log plumbing
    # ------------------------------------------------------------------
    def _log_line(self, text: str):
        self.log.config(state="normal")
        self.log.insert("end", text)
        self.log.see("end")
        self.log.config(state="disabled")

    def _poll_log(self):
        drained = False
        try:
            while True:
                text = self._log_queue.get_nowait()
                self._log_line(text)
                drained = True
        except queue.Empty:
            pass
        # Update status when a client connects (cheap heuristic on log text).
        if drained and self._running:
            self.status_var.set("● Streaming")
        self.root.after(100, self._poll_log)

    def _on_close(self):
        if self._running:
            if not messagebox.askokcancel(
                    "Quit", "Streaming is active. Stop and quit?"):
                return
            self.stop()
            time.sleep(0.3)
        self.root.destroy()


def main():
    root = tk.Tk()
    # Use the native Windows theme when available.
    try:
        ttk.Style().theme_use("vista")
    except Exception:
        pass
    ServerGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
