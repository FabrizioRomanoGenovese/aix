"""The overlay window: a floating terminal that only shows what we send it. All input comes from the device."""

from __future__ import annotations

import logging
import os
import signal
import socket
import struct
import sys
import threading
import time

log = logging.getLogger("aixremote.picker")


class Picker:
    """A floating terminal that only displays what we send it; all input comes from the device.
    The window itself is the window plug-in's job (`open_overlay`)."""

    def __init__(self, window, on_close, exe: list[str], on_resize=None):
        self.window, self.on_close, self.exe, self.on_resize = window, on_close, exe, on_resize
        self.srv: socket.socket | None = None
        self.conn: socket.socket | None = None
        self.rows, self.cols = 14, 60  # the window's size in characters, reported by its program
        self.pid: int | None = None  # the window's terminal, reported by its program
        self.sized = threading.Event()
        self.path = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or "/tmp", "aix-remote-picker.sock")

    @property
    def is_open(self) -> bool:
        return self.conn is not None

    def open(self) -> bool:
        if self.conn:
            return True  # the panel's window is reused by the picker
        self.close()
        self.sized.clear()
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass
        self.srv = socket.socket(socket.AF_UNIX)
        self.srv.bind(self.path)
        self.srv.listen(1)
        self.srv.settimeout(5)
        try:
            self.window.open_overlay([*self.exe, self.path], 640, 400)
            self.conn, _ = self.srv.accept()
        except (socket.timeout, OSError):
            self.close()
            return False
        threading.Thread(target=self._watch, args=(self.conn,), daemon=True).start()
        self.sized.wait(1.0)  # draw at the real size, not a guess
        return True

    def _watch(self, conn: socket.socket) -> None:
        buf = b""
        try:
            while data := conn.recv(1024):
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    self._line(conn, line.split())
        except OSError:
            pass
        if conn is self.conn:  # the window was closed by hand
            self.conn = None
            self.on_close()

    def _line(self, conn: socket.socket, parts: list[bytes]) -> None:
        if len(parts) in (3, 4) and parts[0] == b"S" and all(p.isdigit() for p in parts[1:]):
            if len(parts) == 4 and conn is self.conn:
                self.pid = int(parts[3])
            size = (int(parts[1]), int(parts[2]))
            changed = self.sized.is_set() and size != (self.rows, self.cols)
            self.rows, self.cols = size
            self.sized.set()
            if changed and self.on_resize and conn is self.conn:
                self.on_resize()

    def show(self, text: str) -> None:
        if self.conn:
            try:
                self.conn.sendall(text.encode())
            except OSError:
                pass

    def close(self) -> None:
        conn, self.conn = self.conn, None
        pid, self.pid = self.pid, None
        for s in (conn, self.srv):
            if s:
                try:
                    # shutdown first: close() alone does not wake the reader thread blocked on this
                    # socket, so the window's program would never see the hang-up and the window stays
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    s.close()
                except OSError:
                    pass
        self.srv = None
        self.sized.clear()
        if pid:
            threading.Thread(target=self._reap, args=(pid, self.path), daemon=True).start()

    @staticmethod
    def _reap(pid: int, path: str) -> None:
        """Safety net: if the window is still there 2 s after the hang-up, terminate its terminal."""
        time.sleep(2.0)
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                ours = path.encode() in fh.read()  # the terminal was started with our socket's path: not a recycled pid
            if ours:
                os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


def picker_command() -> list[str]:
    """argv (minus the socket path) that runs the overlay's program. A window plug-in starts it through the
    compositor, which hands it none of our environment, so it is the installed `aix-remote` wrapper (it sets up
    its own imports), and short: some compositors cut long commands. From a source checkout (`python -m
    aixremote`) it is `python -m aixremote`, which needs the same import path as this process."""
    entry = os.path.realpath(sys.argv[0]) if sys.argv and sys.argv[0] else ""
    if entry and not entry.endswith((".py", ".pyc")) and os.access(entry, os.X_OK):
        return [entry, "picker"]
    return [sys.executable, "-m", "aixremote", "picker"]


def run_picker(path: str) -> int:
    """The window's program: print whatever the daemon sends, quit when it hangs up.
    It reports its size (and resizes) so the daemon can fit the lists to the window."""
    import fcntl
    import signal
    import termios
    s = socket.socket(socket.AF_UNIX)
    s.connect(path)

    def report(*_) -> None:
        try:
            rows, cols = struct.unpack("HHHH", fcntl.ioctl(1, termios.TIOCGWINSZ, bytes(8)))[:2]
        except OSError:
            rows = cols = 0
        try:
            s.sendall(f"S {rows or 24} {cols or 80} {os.getppid()}\n".encode())
        except OSError:
            pass

    signal.signal(signal.SIGWINCH, report)
    report()
    try:
        while chunk := s.recv(65536):
            sys.stdout.write(chunk.decode(errors="replace"))
            sys.stdout.flush()
    except ConnectionError:
        pass  # aix went away without a clean hang-up: the window has nothing left to show
    finally:
        sys.stdout.write("\x1b[?25h")
    return 0
