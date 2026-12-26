"""Device pairing + request authentication.

Two independent checks on every API request:
  1. Tailscale identity: requests that came through `tailscale serve` carry
     `Tailscale-User-Login`; it must be in `allowed_logins` (if that list is set).
     Requests without the header (tagged devices, or local processes hitting the
     TCP port directly) are refused.
  2. A paired device token (`Authorization: Bearer <token>`), created by `aix pair`.
     Only a SHA-256 of each token is stored.

The laptop's own CLI uses a separate unix socket instead, authenticated by the
peer's uid.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import struct
import time
from pathlib import Path

from aiohttp import web

TS_LOGIN = "Tailscale-User-Login"


class Devices:
    def __init__(self, path: Path):
        self.path = path

    def _load(self) -> list[dict]:
        try:
            return json.loads(self.path.read_text())
        except (OSError, json.JSONDecodeError):
            return []

    def _save(self, devices: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(devices, f, indent=1)
        tmp.replace(self.path)

    def create(self, name: str) -> str:
        token = "aix_" + secrets.token_urlsafe(32)
        devs = self._load()
        devs.append(
            {
                "id": secrets.token_hex(4),
                "name": name,
                "sha256": hashlib.sha256(token.encode()).hexdigest(),
                "created": int(time.time()),
                "last_seen": None,
            }
        )
        self._save(devs)
        return token

    def list(self) -> list[dict]:
        return [{k: v for k, v in d.items() if k != "sha256"} for d in self._load()]

    def revoke(self, ident: str) -> bool:
        devs = self._load()
        keep = [d for d in devs if d["id"] != ident and d["name"] != ident]
        if len(keep) == len(devs):
            return False
        self._save(keep)
        return True

    def verify(self, token: str) -> dict | None:
        if not token:
            return None
        h = hashlib.sha256(token.encode()).hexdigest()
        for d in self._load():
            if hmac.compare_digest(d["sha256"], h):
                return d
        return None


def _token_from(request: web.Request) -> str:
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        return auth[7:].strip()
    # WebView/xterm websocket fallback (Android can set headers, but keep this for debugging)
    return request.query.get("token", "")


def _peer_uid(request: web.Request) -> int | None:
    """uid of the process on the other end of a unix-socket connection (SO_PEERCRED)."""
    tr = request.transport
    sock = tr.get_extra_info("socket") if tr else None
    if sock is None or sock.family != socket.AF_UNIX:
        return None
    data = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    _pid, uid, _gid = struct.unpack("3i", data)
    return uid


_TS_IP = re.compile(r"^(100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}|fd7a:115c:a1e0:[0-9a-f:]+)$")


class Whois:
    """Ask tailscaled who a tailnet IP belongs to (`tailscale whois --json`), cached."""

    def __init__(self, ttl: float = 60.0):
        self.ttl = ttl
        self._cache: dict[str, tuple[float, dict | None]] = {}

    async def __call__(self, ip: str) -> dict | None:
        hit = self._cache.get(ip)
        now = time.monotonic()
        if hit and now - hit[0] < self.ttl:
            return hit[1]
        info = None
        try:
            proc = await asyncio.create_subprocess_exec(
                "tailscale", "whois", "--json", ip, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
            )
            out, _ = await asyncio.wait_for(proc.communicate(), 5)
            if proc.returncode == 0:
                d = json.loads(out)
                node = d.get("Node") or {}
                info = {"tags": list(node.get("Tags") or []), "name": node.get("ComputedName") or node.get("Name") or ip}
        except (OSError, asyncio.TimeoutError, json.JSONDecodeError):
            info = None
        self._cache[ip] = (now, info)
        return info


def middleware(devices: Devices, allowed_logins: list[str], allowed_tags: list[str] | None = None, whois=None):
    """Two listeners, two rules.

    * unix socket (the laptop's own `aix` CLI): the peer must be this same user
      (checked with SO_PEERCRED); no Tailscale header or token needed.
    * TCP (only reachable through `tailscale serve`): the caller must be identified
      by Tailscale, then present a paired device token. Identified means either
        - a user-owned device: `Tailscale-User-Login` header, in `allowed_logins`
          (any login if that list is empty), or
        - a tagged device (serve sends no login for those): its tailnet IP from
          `X-Forwarded-For` is looked up with `tailscale whois`, and it must carry
          one of `allowed_tags`.
      Anything else is refused.
    """
    allowed_tags = list(allowed_tags or [])
    whois = whois or Whois()

    async def identify(request: web.Request) -> str:
        login = request.headers.get(TS_LOGIN)
        if login:
            if allowed_logins and login not in allowed_logins:
                raise web.HTTPForbidden(text="tailscale login not allowed")
            return login
        if not allowed_tags:
            raise web.HTTPForbidden(
                text="no Tailscale user identity: tagged device (set allowed_tags) or not via tailscale serve"
            )
        ip = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        if not _TS_IP.match(ip):
            raise web.HTTPForbidden(text="no tailnet identity for this request")
        info = await whois(ip)
        if not info:
            raise web.HTTPForbidden(text="tailscale whois could not identify the caller")
        tags = set(info.get("tags") or [])
        if not tags & set(allowed_tags):
            raise web.HTTPForbidden(text=f"device tags {sorted(tags)} not in allowed_tags")
        return f"{info.get('name', ip)} ({', '.join(sorted(tags & set(allowed_tags)))})"

    @web.middleware
    async def mw(request: web.Request, handler):
        uid = _peer_uid(request)
        if uid is not None:
            if uid != os.getuid():
                raise web.HTTPForbidden(text="unix socket peer is a different user")
            request["device"] = {"name": "local-cli"}
            return await handler(request)
        if request.path == "/healthz":
            return await handler(request)
        request["tailnet_identity"] = await identify(request)
        if request.path == "/app.apk":
            # downloadable without a token so a fresh phone can install the app,
            # but only by an identified, allowed tailnet device
            return await handler(request)
        dev = devices.verify(_token_from(request))
        if not dev:
            raise web.HTTPUnauthorized(text="missing or unknown device token; run `aix pair` on the laptop")
        request["device"] = dev
        return await handler(request)

    return mw
