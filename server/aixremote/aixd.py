"""aixd over its unix socket (HTTP plus a tiny websocket client). aixd authenticates us by uid, so there is no token."""

from __future__ import annotations

import base64
import http.client
import json
import logging
import os
import socket
import struct
import time
import urllib.parse

log = logging.getLogger("aixremote.aixd")


AIX_SOCKET = os.environ.get("AIX_SOCKET") or os.path.join(
    os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "aix", "aixd.sock")


class AixError(Exception):
    def __init__(self, status: int, body: dict):
        super().__init__(body.get("message") or body.get("error") or str(body))
        self.status, self.body = status, body


class _UnixConn(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)


def _ws_frame(payload: bytes, opcode: int = 1) -> bytes:
    """A masked client frame (RFC 6455 requires clients to mask)."""
    head = bytes([0x80 | opcode])
    n = len(payload)
    if n < 126:
        head += bytes([0x80 | n])
    elif n < 65536:
        head += bytes([0x80 | 126]) + struct.pack(">H", n)
    else:
        head += bytes([0x80 | 127]) + struct.pack(">Q", n)
    mask = os.urandom(4)
    return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))


def _recv_exact(s: socket.socket, n: int) -> bytes:
    out = b""
    while len(out) < n:
        chunk = s.recv(n - len(out))
        if not chunk:
            raise ConnectionError("websocket closed")
        out += chunk
    return out


def _ws_read(s: socket.socket) -> tuple[int, bytes]:
    b0, b1 = _recv_exact(s, 2)
    n = b1 & 0x7F
    if n == 126:
        n = struct.unpack(">H", _recv_exact(s, 2))[0]
    elif n == 127:
        n = struct.unpack(">Q", _recv_exact(s, 8))[0]
    mask = _recv_exact(s, 4) if b1 & 0x80 else None
    data = _recv_exact(s, n)
    if mask:
        data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
    return b0 & 0x0F, data


class Aix:
    """aixd over its unix socket; it authenticates us by uid, so there is no token."""

    def __init__(self, path: str = AIX_SOCKET):
        self.path = path

    def call(self, method: str, url: str, body=None, timeout: float = 10):
        data, headers = None, {}
        if body is not None:
            data, headers = json.dumps(body).encode(), {"Content-Type": "application/json"}
        conn = _UnixConn(self.path, timeout)
        try:
            conn.request(method, url, body=data, headers=headers)
            r = conn.getresponse()
            raw = r.read()
        finally:
            conn.close()
        try:
            js = json.loads(raw) if raw else {}
        except ValueError:
            js = {"error": "bad_json", "message": raw[:200].decode(errors="replace")}
        if r.status >= 400:
            raise AixError(r.status, js if isinstance(js, dict) else {"message": str(js)})
        return js

    def live(self) -> list[dict]:
        # the query matches no history entry, so only the small live list comes back
        return self.call("GET", "/api/sessions?q=__aixremote_no_history__", timeout=3)["live"]

    def history(self, agent: str) -> list[dict]:
        """An agent's past sessions, newest first; a running one carries its live description."""
        return self.call("GET", "/api/sessions?agent=" + urllib.parse.quote(agent, safe=""), timeout=20)["history"]

    def resume(self, agent: str, sid: str, force: bool = False) -> dict:
        return self.call("POST", "/api/sessions/resume", {"agent": agent, "sid": sid, "force": force}, timeout=30)

    def info(self) -> dict:
        return self.call("GET", "/api/info", timeout=5)

    def choose(self, pane: str, index: int) -> None:
        self.call("POST", f"/api/panes/{pane}/choose", {"index": index})

    def prompt(self, pane: str, text: str) -> None:
        self.call("POST", f"/api/panes/{pane}/prompt", {"text": text})

    def new_session(self, agent: str, cwd: str) -> dict:
        """Start a session; returns aixd's description of it (pane_id, ...)."""
        return self.call("POST", "/api/sessions", {"agent": agent, "cwd": cwd}, timeout=30)

    def fs(self, path: str | None) -> dict:
        """aixd's folder listing (the one the phone browses): path, parent, entries. None lists the roots."""
        q = "?path=" + urllib.parse.quote(path, safe="") if path else ""
        return self.call("GET", "/api/fs" + q, timeout=5)

    def typed_text(self, pane: str) -> str | None:
        """What is typed in the agent's prompt box (placeholders excluded); None when it can't be read."""
        got = self.ws_do([{"op": "box", "pane": pane, "on": True}],
                         lambda m: m.get("t") == "box" and m.get("pane") == pane, timeout=2)
        box = next((m for m in got if m.get("t") == "box" and m.get("pane") == pane), None)
        return None if box is None else box.get("text")

    def clear_box(self, pane: str) -> bool:
        """Empty the prompt box (aixd backspaces it away). True once the box is seen empty."""
        got = self.ws_do([{"op": "box", "pane": pane, "on": True}, {"op": "type", "pane": pane, "text": ""}],
                         lambda m: m.get("t") == "error" or (m.get("t") == "box" and m.get("pane") == pane and m.get("text") == ""),
                         timeout=4)
        err = next((m for m in got if m.get("t") == "error"), None)
        if err:
            raise AixError(0, {"message": err.get("message", "aixd refused")})
        return any(m.get("t") == "box" and m.get("pane") == pane and m.get("text") == "" for m in got)

    def ws_do(self, messages: list[dict], until, timeout: float = 10) -> list[dict]:
        """Send websocket ops to aixd and collect replies until `until(msg)` or the timeout."""
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(timeout)
        got: list[dict] = []
        try:
            s.connect(self.path)
            key = base64.b64encode(os.urandom(16)).decode()
            s.sendall((f"GET /api/ws HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                       f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
            head = b""
            while b"\r\n\r\n" not in head:
                head += _recv_exact(s, 1)
            if b" 101 " not in head.split(b"\r\n", 1)[0]:
                raise AixError(0, {"message": head.split(b"\r\n", 1)[0].decode(errors="replace")})
            for m in messages:
                s.sendall(_ws_frame(json.dumps(m).encode()))
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                op, data = _ws_read(s)
                if op == 9:  # ping
                    s.sendall(_ws_frame(data, 10))
                elif op == 8:
                    break
                elif op == 1:
                    msg = json.loads(data)
                    got.append(msg)
                    if until(msg):
                        break
        except socket.timeout:
            pass
        finally:
            try:
                s.sendall(_ws_frame(b"", 8))
            except OSError:
                pass
            s.close()
        return got
