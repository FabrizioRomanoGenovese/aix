"""herdr's JSON-lines socket API (spaces, tabs, panes, keys, scrolling)."""

from __future__ import annotations

import json
import logging
import os
import socket
import threading

log = logging.getLogger("aixremote.herdr")


class HerdrError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code


class Herdr:
    """herdr's JSON-lines socket API, over one persistent connection."""

    def __init__(self, path: str | None = None):
        self.path = path or os.environ.get("HERDR_SOCKET_PATH") or os.path.expanduser("~/.config/herdr/herdr.sock")
        self._sock: socket.socket | None = None
        self._buf = b""
        self._lock = threading.Lock()
        self._n = 0

    def _connect(self) -> None:
        self._sock = socket.socket(socket.AF_UNIX)
        self._sock.settimeout(5)
        self._sock.connect(self.path)
        self._buf = b""

    def call(self, method: str, params: dict | None = None) -> dict:
        with self._lock:
            for attempt in (0, 1):
                try:
                    if self._sock is None:
                        self._connect()
                    self._n += 1
                    rid = str(self._n)
                    self._sock.sendall((json.dumps({"id": rid, "method": method, "params": params or {}}) + "\n").encode())
                    while b"\n" not in self._buf:
                        chunk = self._sock.recv(65536)
                        if not chunk:
                            raise ConnectionError("herdr closed the socket")
                        self._buf += chunk
                    line, self._buf = self._buf.split(b"\n", 1)
                    resp = json.loads(line)
                    break
                except (OSError, ValueError):
                    self._sock = None
                    if attempt:
                        raise
        if "error" in resp:
            raise HerdrError(resp["error"].get("code", "error"), resp["error"].get("message", ""))
        return resp.get("result", {})

    def snapshot(self) -> dict:
        return self.call("session.snapshot")["snapshot"]

    def send_keys(self, pane: str, keys: list[str]) -> None:
        self.call("pane.send_keys", {"pane_id": pane, "keys": keys})

    def read(self, pane: str, lines: int = 0) -> str:
        p = {"pane_id": pane, "source": "visible"}
        if lines:
            p["lines"] = lines
        return self.call("pane.read", p).get("read", {}).get("text", "")

    def scroll(self, pane: str, offset: int) -> None:
        self.call("pane.scroll", {"pane_id": pane, "offset_from_bottom": max(0, int(offset))})

    def create_tab(self, workspace: str, cwd: str | None = None) -> dict:
        """A new tab (one shell pane) in `workspace`. Returns {"tab": {...}, "root_pane": {...}}."""
        params = {"workspace_id": workspace, "focus": True}
        if cwd:
            params["cwd"] = cwd
        return self.call("tab.create", params)

    def send_text(self, pane: str, text: str) -> None:
        """Raw bytes to the pane's program (escape sequences included)."""
        self.call("pane.send_text", {"pane_id": pane, "text": text})

    def focus_workspace(self, wid: str) -> None:
        self.call("workspace.focus", {"workspace_id": wid})

    def focus_tab(self, tid: str) -> None:
        self.call("tab.focus", {"tab_id": tid})

    def focus_pane(self, pid: str) -> None:
        self.call("pane.focus", {"pane_id": pid})

    # the entries of herdr's own pane menu (what a mouse right click offers)
    def split(self, direction: str) -> None:
        """Split the focused pane (herdr takes no pane id here); direction: right | down."""
        self.call("pane.split", {"direction": direction})

    def zoom(self, pid: str) -> None:
        self.call("pane.zoom", {"pane_id": pid})  # toggles

    def close_pane(self, pid: str) -> None:
        self.call("pane.close", {"pane_id": pid})
