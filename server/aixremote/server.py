"""The aix remote protocol, server side: one unix socket, one JSON object per line, many devices.

A device (through a small piece of glue that knows its hardware) connects, says `hello`, and then relays what
happens on it (`button`, `dial`, `release`) and applies what aix asks of it (`lights`, `capture`). aix owns
everything else: what the controls mean, gestures, the panel and menus. See docs/REMOTE.md.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import struct
import threading

from .profiles import PROFILES, Profile

log = logging.getLogger("aixremote.server")

PROTOCOL = 1
MAX_LINE = 64 * 1024
HELLO_TIMEOUT_S = 5.0


def default_socket_path() -> str:
    if os.environ.get("AIX_REMOTE_SOCKET"):
        return os.environ["AIX_REMOTE_SOCKET"]
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/aix-{os.getuid()}"
    return os.path.join(runtime, "aix", "remote.sock")


class Session:
    """One connected device."""

    def __init__(self, conn: socket.socket, profile: Profile, kind: str):
        self.conn, self.profile, self.kind = conn, profile, kind
        self.sent: dict[str, str] | None = None  # the lights the device was last told
        self._send_lock = threading.Lock()
        self.capture_n = 0
        self.capture_waits: dict[int, tuple[threading.Event, list[bool]]] = {}

    def send(self, msg: dict) -> bool:
        data = (json.dumps(msg, separators=(",", ":")) + "\n").encode()
        try:
            with self._send_lock:
                self.conn.sendall(data)
            return True
        except OSError:
            return False

    def close(self) -> None:
        for fn in (lambda: self.conn.shutdown(socket.SHUT_RDWR), self.conn.close):
            try:
                fn()
            except OSError:
                pass


class RemoteServer:
    """Accepts devices and connects them to a controller (anything with `button`, `turn`, `device_lost`, `leds`
    and `detent_frames` / `labels` attributes)."""

    def __init__(self, ctl, path: str | None = None, profiles: dict[str, Profile] | None = None,
                 capture_timeout: float = 2.0, lights_every: float = 0.1):
        self.ctl, self.path = ctl, path or default_socket_path()
        self.profiles = profiles if profiles is not None else PROFILES
        self.capture_timeout, self.lights_every = capture_timeout, lights_every
        self.sessions: list[Session] = []
        self.talker: Session | None = None  # the device whose talk button went down last
        self.capturing: Session | None = None
        self.lock = threading.Lock()
        self.srv: socket.socket | None = None
        self.stopping = threading.Event()

    # -- lifecycle

    def start(self) -> None:
        os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
        if os.path.exists(self.path):
            probe = socket.socket(socket.AF_UNIX)
            try:
                probe.settimeout(1)
                probe.connect(self.path)
            except OSError:
                os.unlink(self.path)  # stale: nobody is listening
            else:
                raise OSError(f"another aix-remote is already listening on {self.path}")
            finally:
                probe.close()
        self.srv = socket.socket(socket.AF_UNIX)
        self.srv.bind(self.path)
        os.chmod(self.path, 0o600)
        self.srv.listen(8)
        threading.Thread(target=self._accept, daemon=True, name="remote-accept").start()
        threading.Thread(target=self._lights_loop, daemon=True, name="remote-lights").start()
        log.info("listening on %s", self.path)

    def stop(self) -> None:
        self.stopping.set()
        if self.srv:
            try:
                self.srv.close()
            except OSError:
                pass
        with self.lock:
            sessions = list(self.sessions)
        for s in sessions:
            s.close()
        try:
            os.unlink(self.path)
        except OSError:
            pass

    # -- what the controller asks of the devices

    def capture(self, on: bool) -> bool:
        """Ask the device that is being talked into to make its microphone the one recording (True) or to give
        the previous one back (False). True once the device says it did; False if there is no device or it
        could not."""
        with self.lock:
            s = self.capturing if not on else (self.talker if self.talker in self.sessions else (self.sessions[:1] or [None])[0])
        if s is None:
            return False
        s.capture_n += 1
        n = s.capture_n
        if not on:
            self.capturing = None
            return s.send({"t": "capture", "n": n, "on": False})
        ev, result = threading.Event(), [False]
        s.capture_waits[n] = (ev, result)
        try:
            if not s.send({"t": "capture", "n": n, "on": True}):
                return False
            if ev.wait(self.capture_timeout) and result[0]:
                self.capturing = s
                return True
            return False
        finally:
            s.capture_waits.pop(n, None)

    def _lights_loop(self) -> None:
        while not self.stopping.wait(self.lights_every):
            try:
                effects = self.ctl.leds()
            except Exception:
                log.exception("leds")
                continue
            with self.lock:
                sessions = list(self.sessions)
            for s in sessions:
                mapped = {s.profile.lights[role]: effect for role, effect in effects.items() if role in s.profile.lights}
                if mapped != s.sent:
                    if s.send({"t": "lights", "effects": mapped}):
                        s.sent = mapped

    # -- one device

    def _accept(self) -> None:
        while not self.stopping.is_set():
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._device, args=(conn,), daemon=True, name="remote-device").start()

    @staticmethod
    def _peer_is_us(conn: socket.socket) -> bool:
        try:
            _, uid, _ = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
        except (OSError, struct.error):
            return False
        return uid == os.getuid()

    @staticmethod
    def _lines(conn: socket.socket, first_timeout: float | None = None):
        """Yield decoded JSON objects (or None for a line that is not one) until the peer hangs up."""
        buf = b""
        conn.settimeout(first_timeout)
        while True:
            try:
                data = conn.recv(4096)
                conn.settimeout(None)
            except OSError:  # hung up, timed out, or closed under us by stop() / a bye
                return
            if not data:
                return
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    msg = json.loads(line)
                    yield msg if isinstance(msg, dict) else None
                except ValueError:
                    yield None
            if len(buf) > MAX_LINE:
                return

    def _device(self, conn: socket.socket) -> None:
        session: Session | None = None
        try:
            if not self._peer_is_us(conn):
                log.warning("refused a connection from another user")
                return
            for msg in self._lines(conn, HELLO_TIMEOUT_S if session is None else None):
                if session is None:
                    session = self._hello(conn, msg)
                    if session is None:
                        return
                    continue
                self._message(session, msg)
        finally:
            if session is not None:
                with self.lock:
                    if session in self.sessions:
                        self.sessions.remove(session)
                    if self.talker is session:
                        self.talker = None
                    if self.capturing is session:
                        self.capturing = None
                for ev, _ in list(session.capture_waits.values()):
                    ev.set()
                log.info("%s disconnected", session.kind)
                self.ctl.device_lost()
            try:
                conn.close()
            except OSError:
                pass

    def _hello(self, conn: socket.socket, msg: dict | None) -> Session | None:
        def refuse(why: str) -> None:
            data = (json.dumps({"t": "error", "message": why}) + "\n").encode()
            try:
                conn.sendall(data)
            except OSError:
                pass
            log.warning("refused a device: %s", why)

        if not msg or msg.get("t") != "hello":
            refuse("the first message must be hello")
            return None
        if msg.get("protocol") != PROTOCOL:
            refuse(f"unsupported protocol {msg.get('protocol')!r}; this is {PROTOCOL}")
            return None
        kind = msg.get("device")
        profile = self.profiles.get(kind) if isinstance(kind, str) else None
        if profile is None:
            refuse(f"unknown device {kind!r}; known: {', '.join(sorted(self.profiles))}")
            return None
        per_detent = msg.get("ticks_per_detent", 1)
        if not isinstance(per_detent, int) or isinstance(per_detent, bool) or not 1 <= per_detent <= 64:
            refuse("ticks_per_detent must be an integer from 1 to 64")
            return None
        session = Session(conn, profile, kind)
        self.ctl.detent_frames = per_detent
        self.ctl.labels = dict(profile.labels)
        with self.lock:
            self.sessions.append(session)
        session.send({"t": "welcome", "protocol": PROTOCOL, "device": kind, "lights": sorted(profile.lights.values())})
        log.info("%s connected (%d ticks per detent)", profile.name, per_detent)
        return session

    def _message(self, s: Session, msg: dict | None) -> None:
        if msg is None:
            s.send({"t": "error", "message": "not a JSON object"})
            return
        t = msg.get("t")
        if t == "button":
            role = s.profile.role_of(str(msg.get("id")))
            if role is None:
                log.debug("%s: unknown button %r", s.kind, msg.get("id"))
                return
            down = bool(msg.get("down"))
            if role == "talk" and down:
                self.talker = s
            self.ctl.button(role, down)
        elif t == "dial":
            ticks = msg.get("ticks")
            if msg.get("id", s.profile.dial) == s.profile.dial and isinstance(ticks, int) and not isinstance(ticks, bool):
                self.ctl.turn(max(-200, min(200, ticks)))
        elif t == "release":
            self.ctl.device_lost()
        elif t == "capture_done":
            wait = s.capture_waits.get(msg.get("n"))
            if wait:
                wait[1][0] = bool(msg.get("ok"))
                wait[0].set()
        elif t == "bye":
            s.close()
        else:
            log.debug("%s: ignoring %r", s.kind, t)  # unknown messages are ignored: newer devices may say more
