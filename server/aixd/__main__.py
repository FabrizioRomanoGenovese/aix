"""aixd command line.

  aixd serve                 run the daemon (127.0.0.1 only)
  aixd pair [--name N]       create a device token and print a pairing QR code
  aixd devices               list paired devices
  aixd unpair <id|name>      revoke a device
  aixd catalog [--tsv]       every past session across claude / codex / agy
  aixd setup                 write a starter config, enable herdr integrations
  aixd usage [--line]        plan usage of claude / codex / agy (from the running daemon)
  aixd doctor                check everything aix depends on
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
import time

from . import __version__
from .config import SAMPLE, load


def _public_url(cfg) -> str:
    if cfg.public_url:
        return cfg.public_url.rstrip("/")
    try:
        st = json.loads(subprocess.run(["tailscale", "status", "--self", "--json"], capture_output=True, text=True, timeout=5).stdout)
        dns = st["Self"]["DNSName"].rstrip(".")
        return f"https://{dns}"
    except Exception:
        return f"http://127.0.0.1:{cfg.port}"


def cmd_serve(args, cfg) -> int:
    from aiohttp import web

    from .web import Api

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if cfg.bind not in ("127.0.0.1", "::1", "localhost") and not args.i_know:
        print("aixd: refusing to bind to anything but localhost; expose it with `tailscale serve`.", file=sys.stderr)
        return 2
    api = Api(cfg)
    logging.getLogger("aixd").info(
        "aixd %s on http://%s:%s and %s (roots: %s)", __version__, cfg.bind, cfg.port, cfg.socket_path, ", ".join(map(str, api.fs.roots))
    )
    # the unix socket (for the local CLI) must only be usable by this user
    sock = cfg.socket_path
    sock.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(sock.parent, 0o700)
    if sock.exists() or sock.is_symlink():
        sock.unlink()
    old_umask = os.umask(0o077)
    try:
        web.run_app(api.app(), host=cfg.bind, port=cfg.port, path=str(sock), print=None, access_log=None)
    finally:
        os.umask(old_umask)
    return 0


def cmd_pair(args, cfg) -> int:
    from .auth import Devices

    token = Devices(cfg.devices_file).create(args.name)
    url = _public_url(cfg)
    payload = json.dumps({"aix": 1, "url": url, "token": token}, separators=(",", ":"))
    if shutil.which("qrencode"):
        subprocess.run(["qrencode", "-t", "ansiutf8", "-m", "2", payload])
    print(f"\nScan this with the aix app (Pair → Scan), or enter manually:\n  URL:   {url}\n  Token: {token}\n")
    print("The token is shown once. Revoke it any time with: aix unpair " + args.name)
    return 0


def cmd_devices(args, cfg) -> int:
    from .auth import Devices

    for d in Devices(cfg.devices_file).list():
        print(f"{d['id']}  {d['name']:<20} created {time.strftime('%Y-%m-%d %H:%M', time.localtime(d['created']))}")
    return 0


def cmd_unpair(args, cfg) -> int:
    from .auth import Devices

    ok = Devices(cfg.devices_file).revoke(args.ident)
    print("revoked" if ok else "no such device")
    return 0 if ok else 1


def cmd_catalog(args, cfg) -> int:
    from .transcripts import BlobStore, Catalog

    cat = Catalog(BlobStore(cfg.blob_dir))
    for s in cat.list(args.agent):
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(s.updated))
        if args.tsv:
            title = s.title.replace("\t", " ").replace("\n", " ")
            print(f"{s.agent}\t{s.id}\t{when}\t{s.cwd or ''}\t{title}")
        else:
            print(f"{s.agent:<6} {when}  {s.id[:8]}  {s.title[:60]:<60}  {s.cwd or '?'}")
    return 0


def cmd_find(args, cfg) -> int:
    from .transcripts import BlobStore, Catalog

    s = Catalog(BlobStore(cfg.blob_dir)).find(args.agent, args.sid)
    if not s:
        return 1
    print(json.dumps(s.public()))
    return 0


def cmd_focus(args, cfg) -> int:
    from .herdr import Herdr

    async def go():
        h = Herdr(cfg.herdr_socket)
        await h.call("pane.focus", {"pane_id": args.pane})

    try:
        asyncio.run(go())
    except Exception as e:
        print(f"aixd focus: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_setup(args, cfg) -> int:
    if args.herdr_sidebar and not args.integrations:
        return setup_herdr_sidebar(cfg)
    path = cfg.config_dir / "config.toml"
    if not path.exists():
        login = ""
        try:
            st = json.loads(subprocess.run(["tailscale", "status", "--self", "--json"], capture_output=True, text=True, timeout=5).stdout)
            uid = str(st["Self"]["UserID"])
            login = st["User"][uid]["LoginName"]
        except Exception:
            pass
        path.write_text(SAMPLE.format(login=json.dumps(login) if login else ""))
        print(f"wrote {path}")
    else:
        print(f"{path} exists; leaving it alone")
    if args.herdr_sidebar:
        setup_herdr_sidebar(cfg)
    if args.integrations:
        from .herdr import Herdr

        async def go():
            h = Herdr(cfg.herdr_socket)
            for target in ("claude", "codex", "antigravity_cli"):
                try:
                    msgs = await h.install_integration(target)
                    print(f"herdr integration {target}: " + ("; ".join(msgs) or "ok"))
                except Exception as e:
                    print(f"herdr integration {target}: {e}")

        asyncio.run(go())
    return 0


def _local(cfg, method: str, path: str, body: dict | None = None, timeout: float = 40) -> dict:
    """Call the running daemon over its unix socket."""
    import http.client
    import socket as _socket

    class Conn(http.client.HTTPConnection):
        def connect(self):
            self.sock = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
            self.sock.settimeout(timeout)
            self.sock.connect(str(cfg.socket_path))

    c = Conn("aixd", timeout=timeout)
    data = json.dumps(body).encode() if body is not None else None
    c.request(method, path, body=data, headers={"Content-Type": "application/json"} if data else {})
    r = c.getresponse()
    out = json.loads(r.read() or b"{}")
    if r.status >= 300:
        raise RuntimeError(out.get("message") or f"HTTP {r.status}")
    return out


def cmd_usage(args, cfg) -> int:
    from . import usage

    try:
        if args.toggle or args.show or args.hide:
            on = True if args.show else False if args.hide else None
            r = _local(cfg, "POST", "/api/usage/sidebar", {"on": on} if on is not None else None)
            print("usage rows in herdr's sidebar: " + ("shown" if r["sidebar"] else "hidden"))
            return 0
        snap = _local(cfg, "GET", "/api/usage" + ("?refresh=1" if args.refresh else ""))
    except (OSError, RuntimeError) as e:
        if args.line:
            return 0  # herdr's tab bar entry just stays empty
        print(f"aixd usage: daemon not reachable ({e})", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(snap, indent=1))
    elif args.line:
        print(usage.one_line(snap))
    else:
        print(usage.report(snap))
    return 0


def setup_herdr_sidebar(cfg) -> int:
    import tomllib

    from .config import XDG_CONFIG
    from .usage import herdr_config_snippet

    path = XDG_CONFIG / "herdr" / "config.toml"
    import re

    original = path.read_text() if path.exists() else ""
    # an older aix block is replaced by the current one
    text = re.sub(r"\n*# --- aix:.*?# --- end aix\n?", "\n", original, flags=re.S)
    replacing = text != original
    try:
        cur = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        print(f"{path} doesn't parse ({e}); not touching it")
        return 1
    sidebar = (cur.get("ui") or {}).get("sidebar") or {}
    taken = [k for k in ("spaces", "agents") if k in sidebar]
    keys = {k.get("key") for k in ((cur.get("keys") or {}).get("command") or [])}
    snippet = herdr_config_snippet()
    if taken or keys & {"prefix+u", "prefix+shift+u"}:
        print(f"{path} already sets ui.sidebar.{'/'.join(taken) or '…'} or prefix+u; add this by hand:\n{snippet}")
        return 1
    text = text.rstrip("\n") + "\n" if text.strip() else ""
    new = text + snippet
    if new == original:
        print(f"{path} already has the current aix sidebar block")
        return 0
    tomllib.loads(new)  # never write a config herdr can't read
    if path.exists() and not replacing:  # keep the backup of the config from before aix
        shutil.copy2(path, path.with_suffix(".toml.aix-backup"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(new)
    try:
        chk = subprocess.run([cfg.herdr_bin, "config", "check"], capture_output=True, text=True, timeout=10)
        if "issues found" in chk.stdout + chk.stderr:
            path.write_text(original)
            print(f"herdr rejected the change, restored {path}:\n{chk.stdout}{chk.stderr}")
            return 1
    except (OSError, subprocess.TimeoutExpired):
        pass
    print(f"{'updated' if replacing else 'added'} the aix sidebar block in {path}" + (f" (backup: {path.with_suffix('.toml.aix-backup')})" if original else ""))
    try:
        subprocess.run([cfg.herdr_bin, "server", "reload-config"], timeout=10, check=False)
    except Exception:
        print("reload herdr's config with prefix+shift+r (or restart herdr)")
    return 0


def cmd_doctor(args, cfg) -> int:
    from .voice import VirtualMic, Whisper

    ok = True

    def line(good: bool, what: str, hint: str = ""):
        nonlocal ok
        ok = ok and good
        print(("  ok   " if good else "  FAIL ") + what + (f"  → {hint}" if hint and not good else ""))

    print(f"aixd {__version__}")
    line(bool(shutil.which(cfg.herdr_bin)), f"herdr on PATH ({cfg.herdr_bin})", "install herdr")
    line(cfg.herdr_socket.exists(), f"herdr server socket {cfg.herdr_socket}", "start `herdr` (or the herdr-server user service)")
    for k, a in cfg.agents.items():
        line(bool(shutil.which(a["cmd"][0])), f"agent {k}: {a['cmd'][0]}", "not installed (optional)")
    roots = cfg.roots_resolved
    line(bool(roots), "roots: " + (", ".join(map(str, roots)) or "none exist"), "set `roots` in config.toml")
    line(cfg.socket_path.exists(), f"local socket {cfg.socket_path}", "aixd not running")
    line(True, "allowed_tags: " + (", ".join(cfg.allowed_tags) or "none (tagged devices refused)"))
    line(bool(cfg.allowed_logins), "allowed_logins: " + (", ".join(cfg.allowed_logins) or "any tailnet user"), "run `aix setup`")
    try:
        out = subprocess.run(["tailscale", "serve", "status", "--json"], capture_output=True, text=True, timeout=5).stdout
        served = f"127.0.0.1:{cfg.port}" in out
    except Exception:
        served = False
    line(served, "tailscale serve → 127.0.0.1:%d" % cfg.port, f"sudo tailscale serve --bg --https=443 http://127.0.0.1:{cfg.port}")
    line(VirtualMic.available(), "pactl/pacat (phone mic → CLI /voice)", "add pulseaudio (pactl) to PATH")
    line(bool(shutil.which("sox") or shutil.which("rec")), "sox (claude's /voice recorder)", "add sox to your user packages")
    w = Whisper(cfg.whisper_bin, cfg.whisper_model_path)
    line(w.available(), "whisper transcription: " + w.status(), "aix setup-whisper")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="aixd", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", help="config file (default ~/.config/aix/config.toml)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("serve")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--i-know", action="store_true", help=argparse.SUPPRESS)
    p = sub.add_parser("pair")
    p.add_argument("--name", default="phone")
    sub.add_parser("devices")
    p = sub.add_parser("unpair")
    p.add_argument("ident")
    p = sub.add_parser("catalog")
    p.add_argument("--tsv", action="store_true")
    p.add_argument("--agent")
    p = sub.add_parser("find")
    p.add_argument("agent")
    p.add_argument("sid")
    p = sub.add_parser("focus")
    p.add_argument("pane")
    p = sub.add_parser("setup")
    p.add_argument("--integrations", action="store_true", help="install herdr's claude/codex/agy integrations (edits those CLIs' hook config)")
    p.add_argument("--herdr-sidebar", action="store_true", help="add usage bars and context fill to herdr's sidebar (edits herdr's config.toml)")
    p = sub.add_parser("usage", help="plan usage of claude / codex / agy")
    p.add_argument("--line", action="store_true", help="one line (for herdr's tab_bar_right)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--refresh", action="store_true", help="fetch now instead of the last poll (at most once a minute)")
    p.add_argument("--toggle", action="store_true", help="hide / show the usage rows in herdr's sidebar")
    p.add_argument("--show", action="store_true")
    p.add_argument("--hide", action="store_true")
    sub.add_parser("doctor")
    sub.add_parser("socket")
    sub.add_parser("version")
    args = ap.parse_args(argv)
    if args.cmd == "version":
        print(__version__)
        return 0
    cfg = load(args.config)
    return {
        "serve": cmd_serve,
        "pair": cmd_pair,
        "devices": cmd_devices,
        "unpair": cmd_unpair,
        "catalog": cmd_catalog,
        "find": cmd_find,
        "setup": cmd_setup,
        "usage": cmd_usage,
        "focus": cmd_focus,
        "socket": lambda a, c: print(c.socket_path) or 0,
        "doctor": cmd_doctor,
    }[args.cmd](args, cfg)


if __name__ == "__main__":
    sys.exit(main())
