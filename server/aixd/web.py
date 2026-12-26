"""HTTP + WebSocket API used by the Android app."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import pty
import re
import socket
import tty
import time
from pathlib import Path

from aiohttp import WSMsgType, web

from . import __version__, auth, commands, prompts, theme
from .config import Config
from .fsguard import Denied, FsGuard
from .herdr import Herdr, HerdrError
from .sessions import Conflict, Manager
from .transcripts import BlobStore, Catalog
from .usage import SidebarReporter, UsageMonitor
from .voice import VirtualMic, Whisper

log = logging.getLogger("aixd.web")

PANE_RE = re.compile(r"^w[0-9A-Za-z]+:p[0-9A-Za-z]+$")
MAX_UPLOAD = 25 * 1024 * 1024


def _json(data, status: int = 200) -> web.Response:
    return web.json_response(data, status=status, dumps=lambda o: json.dumps(o, ensure_ascii=False))


async def _body(request: web.Request) -> dict:
    try:
        d = await request.json()
    except (json.JSONDecodeError, ValueError):
        raise web.HTTPBadRequest(text="expected a JSON body")
    if not isinstance(d, dict):
        raise web.HTTPBadRequest(text="expected a JSON object")
    return d


def _pane(request: web.Request) -> str:
    p = request.match_info["pane"]
    if not PANE_RE.match(p):
        raise web.HTTPBadRequest(text="bad pane id")
    return p


@web.middleware
async def errors_mw(request: web.Request, handler):
    try:
        return await handler(request)
    except web.HTTPException:
        raise
    except Denied as e:
        return _json({"error": "denied", "message": str(e)}, 403)
    except Conflict as e:
        return _json({"error": "conflict", "message": str(e)}, 409)
    except KeyError as e:
        return _json({"error": "not_found", "message": str(e).strip("'")}, 404)
    except ValueError as e:
        return _json({"error": "invalid", "message": str(e)}, 400)
    except HerdrError as e:
        return _json({"error": e.code, "message": e.message}, 502)
    except Exception as e:  # pragma: no cover
        log.exception("unhandled error on %s", request.path)
        return _json({"error": "internal", "message": str(e)}, 500)


class Api:
    def __init__(self, cfg: Config, herdr: Herdr | None = None, catalog: Catalog | None = None, whois=None, usage_fetchers=None):
        self.cfg = cfg
        self.blobs = BlobStore(cfg.blob_dir)
        self.catalog = catalog or Catalog(self.blobs)
        self.herdr = herdr or Herdr(cfg.herdr_socket)
        self.mgr = Manager(cfg, self.herdr, self.catalog)
        self.fs = FsGuard(cfg.roots_resolved, cfg.deny, cfg.allow_hidden)
        self.devices = auth.Devices(cfg.devices_file)
        self.mic = VirtualMic(cfg.voice_source)
        self.whisper = Whisper(cfg.whisper_bin, cfg.whisper_model_path)
        self._models_cache: dict[str, list[str]] = {}
        self._voice_lock = asyncio.Lock()
        self._voice_ws: web.WebSocketResponse | None = None
        self._whois = whois
        self.usage = UsageMonitor(cfg, self.mgr.publish, usage_fetchers)
        self.sidebar = SidebarReporter(
            self.herdr,
            self.usage,
            lambda: self.mgr.workspaces,
            cfg.state_dir / "usage-sidebar-hidden",
            enabled=bool((cfg.raw.get("usage") or {}).get("herdr_sidebar", True)),
        )
        self._sidebar_task: asyncio.Task | None = None

    # ------------------------------------------------------------------ app

    def app(self, whois=None) -> web.Application:
        whois = whois or self._whois
        app = web.Application(
            middlewares=[auth.middleware(self.devices, self.cfg.allowed_logins, self.cfg.allowed_tags, whois), errors_mw],
            client_max_size=MAX_UPLOAD,
        )
        r = app.router
        r.add_get("/healthz", self.healthz)
        r.add_get("/api/info", self.info)
        r.add_get("/api/theme", self.theme)
        r.add_get("/api/sessions", self.sessions)
        r.add_post("/api/sessions", self.new_session)
        r.add_post("/api/sessions/resume", self.resume)
        r.add_post("/api/tidy", self.tidy)
        r.add_get("/api/history/{agent}/{sid}", self.history)
        r.add_post("/api/panes/{pane}/prompt", self.prompt)
        r.add_post("/api/panes/{pane}/choose", self.choose)
        r.add_post("/api/panes/{pane}/answer", self.answer)
        r.add_post("/api/panes/{pane}/keys", self.keys)
        r.add_post("/api/panes/{pane}/login", self.login)
        r.add_post("/api/panes/{pane}/close", self.close)
        r.add_get("/api/panes/{pane}/screen", self.screen)
        r.add_get("/api/panes/{pane}/commands", self.pane_commands)
        r.add_post("/api/panes/{pane}/upload", self.upload)
        r.add_get("/api/fs", self.fs_list)
        r.add_post("/api/fs/mkdir", self.fs_mkdir)
        r.add_get("/api/blob/{name}", self.blob)
        r.add_post("/api/transcribe", self.transcribe)
        r.add_get("/api/usage", self.usage_get)
        r.add_post("/api/usage/sidebar", self.usage_sidebar)
        r.add_get("/api/ws", self.ws)
        r.add_get("/api/term/{pane}", self.term)
        r.add_get("/api/voice/{pane}", self.voice_ws)
        r.add_get("/app.apk", self.apk)
        app.on_startup.append(self._startup)
        app.on_cleanup.append(self._cleanup)
        return app

    async def _startup(self, app):
        await self.mgr.start()
        await self.usage.start()
        self._sidebar_task = asyncio.create_task(self._sidebar_loop(), name="sidebar-loop")

    async def _cleanup(self, app):
        if self._sidebar_task:
            self._sidebar_task.cancel()
        await self.usage.stop()
        await self.mgr.stop()

    async def _sidebar_loop(self) -> None:
        """Keep the usage rows on herdr's last space (it changes as spaces come and go)."""
        while True:
            await asyncio.sleep(5)
            if self.mgr.herdr_ok:
                try:
                    await self.sidebar.tick()
                except Exception:
                    log.exception("sidebar")

    # ------------------------------------------------------------------ usage

    async def usage_get(self, request):
        """Plan usage of every agent. ?refresh=1 re-fetches (at most once a minute)."""
        if request.query.get("refresh") in ("1", "true"):
            snap = await self.usage.refresh(force=True)
            await self.sidebar.tick()
        else:
            snap = self.usage.snapshot()
        return _json({**snap, "sidebar": self.sidebar.shown})

    async def usage_sidebar(self, request):
        """Show / hide the usage rows in herdr's sidebar. Body {"on": bool}; no body = toggle."""
        b = await _body(request) if request.can_read_body else {}
        on = b.get("on") if isinstance(b.get("on"), bool) else None
        shown = self.sidebar.set_shown(on)
        await self.sidebar.tick(force=True)
        return _json({"sidebar": shown})

    # ------------------------------------------------------------------ basics

    async def healthz(self, request):
        return _json({"ok": True, "version": __version__})

    async def _models(self, agent: str) -> list[str]:
        a = self.cfg.agent(agent)
        if a.get("models"):
            return list(a["models"])
        if agent == "agy" and "agy" not in self._models_cache:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *a["cmd"], "models", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
                )
                out, _ = await asyncio.wait_for(proc.communicate(), 15)
                self._models_cache["agy"] = _parse_agy_models(out.decode(errors="replace"))
            except Exception:
                self._models_cache["agy"] = []
        return self._models_cache.get(agent, [])

    async def info(self, request):
        agents = {}
        for k, a in self.cfg.agents.items():
            agents[k] = {
                "label": a.get("label", k),
                "models": await self._models(k),
                "voice": (a.get("voice") or {}).get("mode", "whisper"),
                "modes": a.get("modes") or [],
                "efforts": a.get("efforts") or [],
                "installed": bool(_which(a["cmd"][0])),
            }
        return _json(
            {
                "version": __version__,
                "host": socket.gethostname(),
                "herdr": {"ok": self.mgr.herdr_ok, "error": self.mgr.herdr_error},
                "agents": agents,
                "roots": [str(r) for r in self.fs.roots],
                "voice": {"virtual_mic": VirtualMic.available(), "whisper": self.whisper.status()},
                "device": request.get("device", {}).get("name"),
            }
        )

    async def theme(self, request):
        return _json(await asyncio.to_thread(theme.resolve))

    # ------------------------------------------------------------------ sessions

    async def sessions(self, request):
        q = request.query.get("q", "")
        agent = request.query.get("agent") or None
        if agent and agent not in self.cfg.agents:
            raise web.HTTPBadRequest(text="unknown agent")
        return _json(await self.mgr.list_sessions(q, agent))

    async def new_session(self, request):
        b = await _body(request)
        agent = b.get("agent")
        if agent not in self.cfg.agents:
            raise web.HTTPBadRequest(text="unknown agent")
        cwd = str(self.fs.check_dir(b.get("cwd", "")))
        lv = await self.mgr.new_session(agent, cwd, b.get("model") or None)
        return _json(lv.public())

    async def resume(self, request):
        b = await _body(request)
        agent, sid = b.get("agent"), b.get("sid", "")
        if agent not in self.cfg.agents or not re.fullmatch(r"[A-Za-z0-9-]{6,80}", sid):
            raise web.HTTPBadRequest(text="bad agent or session id")
        lv = await self.mgr.resume(agent, sid, b.get("model") or None, bool(b.get("force")))
        return _json(lv.public())

    async def tidy(self, request):
        """Fold spaces about the same folder into one."""
        return _json(await self.mgr.tidy())

    async def history(self, request):
        agent, sid = request.match_info["agent"], request.match_info["sid"]
        if agent not in self.cfg.agents or not re.fullmatch(r"[A-Za-z0-9-]{6,80}", sid):
            raise web.HTTPBadRequest()
        since = int(request.query.get("since", "0") or 0)
        limit = min(int(request.query.get("limit", "400") or 400), 5000)
        return _json(await self.mgr.history(agent, sid, since, limit))

    # ------------------------------------------------------------------ panes

    async def prompt(self, request):
        pane = _pane(request)
        b = await _body(request)
        text = str(b.get("text", ""))
        if not text.strip():
            raise web.HTTPBadRequest(text="empty prompt")
        await self.mgr.send_prompt(pane, text)
        return _json({"ok": True})

    async def choose(self, request):
        pane = _pane(request)
        b = await _body(request)
        await self.mgr.choose(pane, int(b.get("index", -1)))
        return _json({"ok": True})

    async def answer(self, request):
        pane = _pane(request)
        b = await _body(request)
        await self.mgr.answer(pane, str(b.get("text", "")))
        return _json({"ok": True})

    async def login(self, request):
        pane = _pane(request)
        b = await _body(request)
        await self.mgr.submit_login(pane, str(b.get("code", "")))
        return _json({"ok": True})

    async def keys(self, request):
        pane = _pane(request)
        b = await _body(request)
        keys = b.get("keys")
        if not isinstance(keys, list) or not all(isinstance(k, str) and len(k) < 32 for k in keys) or len(keys) > 64:
            raise web.HTTPBadRequest(text="keys must be a list of key names")
        await self.mgr.keys(pane, keys)
        return _json({"ok": True})

    async def close(self, request):
        await self.mgr.close(_pane(request))
        return _json({"ok": True})

    async def screen(self, request):
        pane = _pane(request)
        src = request.query.get("source", "visible")
        if src not in ("visible", "recent", "recent_unwrapped"):
            raise web.HTTPBadRequest()
        text = await self.herdr.read(pane, src, lines=int(request.query.get("lines", "0") or 0) or None)
        return _json({"text": text})

    async def pane_commands(self, request):
        lv = self.mgr.get_live(_pane(request))
        if not lv.agent:
            return _json({"commands": []})
        cmd = self.cfg.agent(lv.agent)["cmd"][0]
        items = await asyncio.to_thread(commands.for_agent, lv.agent, cmd, lv.cwd)
        return _json({"agent": lv.agent, "commands": items})

    async def upload(self, request):
        pane = _pane(request)
        lv = self.mgr.get_live(pane)
        ctype = request.content_type or ""
        ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif", "application/pdf": ".pdf", "text/plain": ".txt"}.get(ctype)
        if not ext:
            raise web.HTTPUnsupportedMediaType(text="send the raw file body with an image/*, pdf or text content type")
        data = await request.read()
        if not data or len(data) > MAX_UPLOAD:
            raise web.HTTPRequestEntityTooLarge(max_size=MAX_UPLOAD, actual_size=len(data))
        # inside the session folder when it is an allowed one, else aix's own state dir
        target_dir = None
        if lv.cwd:
            try:
                target_dir = self.fs.check_dir(lv.cwd) / ".aix" / "uploads"
            except Denied:
                target_dir = None
        if target_dir is None:
            target_dir = self.cfg.state_dir / "uploads"
        target_dir.mkdir(parents=True, exist_ok=True)
        gi = target_dir.parent / ".gitignore"
        if target_dir.parent.name == ".aix" and not gi.exists():
            gi.write_text("*\n")
        name = time.strftime("%Y%m%d-%H%M%S") + "-" + os.urandom(3).hex() + ext
        path = target_dir / name
        path.write_bytes(data)
        return _json({"path": str(path)})

    # ------------------------------------------------------------------ fs

    async def fs_list(self, request):
        return _json(self.fs.list_dir(request.query.get("path") or None))

    async def fs_mkdir(self, request):
        b = await _body(request)
        p = self.fs.mkdir(str(b.get("parent", "")), str(b.get("name", "")))
        return _json({"path": str(p)})

    async def blob(self, request):
        p = self.blobs.path_for(request.match_info["name"])
        if not p:
            raise web.HTTPNotFound()
        return web.FileResponse(p, headers={"Cache-Control": "private, max-age=31536000, immutable"})

    async def apk(self, request):
        p = self.cfg.apk
        if not p.exists():
            raise web.HTTPNotFound(text="no APK built yet: run `nix run .#build-apk` in the aix repo")
        return web.FileResponse(p, headers={"Content-Type": "application/vnd.android.package-archive", "Content-Disposition": "attachment; filename=aix.apk"})

    # ------------------------------------------------------------------ voice

    async def transcribe(self, request):
        data = await request.read()
        if not data:
            raise web.HTTPBadRequest(text="empty audio")
        try:
            text = await self.whisper.transcribe(data, request.query.get("lang", "auto"))
        except RuntimeError as e:
            return _json({"error": "stt_unavailable", "message": str(e)}, 503)
        return _json({"text": text})

    async def voice_ws(self, request):
        """Phone mic → virtual mic → the CLI's own hold-to-talk dictation.

        Client protocol: binary frames = s16le mono 16 kHz PCM; text {"op":"stop"} ends.
        """
        pane = _pane(request)
        lv = self.mgr.get_live(pane)
        vcfg = (self.cfg.agent(lv.agent).get("voice") or {}) if lv.agent else {}
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        if vcfg.get("mode") not in ("hold", "toggle") or not VirtualMic.available():
            await ws.send_json({"t": "error", "message": "CLI voice not available for this agent; use transcription"})
            await ws.close()
            return ws
        # A new dictation wins: a phone that lost track of its old one must not be locked out.
        old = self._voice_ws
        if old is not None and not old.closed:
            log.info("voice: new dictation supersedes the running one")
            asyncio.create_task(old.close(code=4000, message=b"superseded"))
        try:
            await asyncio.wait_for(self._voice_lock.acquire(), 15)
        except asyncio.TimeoutError:
            await ws.send_json({"t": "error", "message": "the previous dictation is still finishing; try again"})
            await ws.close()
            return ws
        self._voice_ws = ws
        try:
            await self._dictate(ws, pane, vcfg)
        finally:
            if self._voice_ws is ws:
                self._voice_ws = None
            self._voice_lock.release()
        return ws

    async def _dictate(self, ws: web.WebSocketResponse, pane: str, vcfg: dict) -> None:
        """Hold the CLI's talk key, feed it the phone's audio, and stream back what it types.

        mode "hold" (claude): the key is held down (auto-repeat) for the whole dictation.
        mode "toggle" (agy): the key is pressed once to start recording and once to stop.

        Server → client: {"t":"ready"} once holding, {"t":"partial","text"} as the CLI's
        prompt box fills, {"t":"done","text"} with the final prompt-box text.
        Audio that arrives before the CLI shows it is listening is buffered, so the first
        words aren't lost while it opens the microphone.
        """
        key = vcfg.get("key", "space")
        toggle = vcfg.get("mode") == "toggle"
        interval = float(vcfg.get("repeat_ms", 30)) / 1000
        ready_re = re.compile(vcfg.get("ready", r"listening"), re.I)
        busy_re = re.compile(vcfg.get("busy", r"listening|transcribing|keep holding"), re.I)
        state = {"feeding": False, "last": None, "baseline": None}
        buf = bytearray()
        player = holder = watcher = None

        async def hold():
            while True:
                await self.herdr.send_keys(pane, [key])
                await asyncio.sleep(interval)

        async def feed(data: bytes):
            assert player and player.stdin
            player.stdin.write(data)
            await player.stdin.drain()

        async def watch():
            t0 = time.monotonic()
            while True:
                try:
                    raw = await self.herdr.read(pane, "visible", ansi=True)
                except HerdrError:
                    raw = ""
                screen = prompts.strip_ansi(raw)  # status words ("listening…") may be dimmed
                typed = prompts.strip_dim(raw)  # the box without placeholders
                if not state["feeding"] and (ready_re.search(screen) or time.monotonic() - t0 > 4):
                    state["feeding"] = True
                    if buf:
                        await feed(bytes(buf))
                        buf.clear()
                text = prompts.input_text(typed)
                state["typed"] = typed
                if state["baseline"] is None:
                    state["baseline"] = text
                elif text != state["last"] and text != state["baseline"] and not ws.closed:
                    state["last"] = text
                    await ws.send_json({"t": "partial", "text": text})
                state["screen"] = screen
                await asyncio.sleep(0.15)

        try:
            await self.mic.begin()
            player = await self.mic.player()
            watcher = asyncio.create_task(watch())
            if toggle:
                await self.herdr.send_keys(pane, [key])
                state["recording"] = True
            else:
                holder = asyncio.create_task(hold())
            await ws.send_json({"t": "ready"})
            # The phone streams audio every 40 ms while held: a silence means it went away
            # without saying stop, so end rather than hold the talk key forever.
            idle = float(vcfg.get("idle_s", 3))
            deadline = time.monotonic() + float(vcfg.get("max_s", 600))
            while time.monotonic() < deadline:
                try:
                    msg = await ws.receive(timeout=idle)
                except asyncio.TimeoutError:
                    log.info("voice: no audio for %.0fs, ending the dictation", idle)
                    break
                if msg.type == WSMsgType.BINARY:
                    if state["feeding"]:
                        await feed(msg.data)
                    else:
                        buf.extend(msg.data)
                elif msg.type == WSMsgType.TEXT:
                    if json.loads(msg.data).get("op") == "stop":
                        break
                else:
                    break
            # let everything already captured play into the virtual mic before releasing
            state["feeding"] = True
            if buf:
                await feed(bytes(buf))
                buf.clear()
            if player.stdin:
                player.stdin.close()
            try:
                await asyncio.wait_for(player.wait(), 30)
            except asyncio.TimeoutError:
                player.kill()
            await asyncio.sleep(float(vcfg.get("tail_ms", 300)) / 1000)
            if toggle:
                state["recording"] = False
                await self.herdr.send_keys(pane, [key])  # stop: the CLI transcribes and types it
            else:
                holder.cancel()
                holder = None
            # wait for the CLI to finish transcribing, still streaming partials
            for _ in range(60):
                await asyncio.sleep(0.15)
                if not busy_re.search(state.get("screen", "")):
                    break
        finally:
            for t in (holder, watcher):
                if t:
                    t.cancel()
            if player and player.returncode is None:
                player.kill()
            if state.get("recording"):  # cut short: don't leave the CLI recording
                try:
                    await self.herdr.send_keys(pane, [key])
                except HerdrError:
                    pass
            await self.mic.end()
        if not ws.closed:
            final = prompts.input_text(state.get("typed", ""))
            await ws.send_json({"t": "done", "text": "" if final == state["baseline"] else final})
            await ws.close()

    # ------------------------------------------------------------------ websockets

    async def ws(self, request):
        """Push channel: live-session changes, attention events, transcript events.

        Client → server: {"op":"watch","agent":..,"sid":..,"since":N} / {"op":"unwatch",..}
        Server → client: {"t":"live",...} {"t":"attention",...} {"t":"events",...} {"t":"history",...}
        """
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=4 * 1024 * 1024)
        await ws.prepare(request)
        q = self.mgr.subscribe()
        watched: set[tuple[str, str]] = set()
        boxes: set[str] = set()
        await ws.send_json({"t": "live", "sessions": [lv.public() for lv in self.mgr.live.values()]})
        await ws.send_json({"t": "usage", **self.usage.snapshot()})

        async def pump():
            while True:
                msg = await q.get()
                if msg.get("t") == "events" and (msg["agent"], msg["sid"]) not in watched:
                    continue
                if msg.get("t") == "box" and msg["pane"] not in boxes:
                    continue
                await ws.send_json(msg)

        pump_task = asyncio.create_task(pump())
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    m = json.loads(msg.data)
                except json.JSONDecodeError:
                    continue
                op = m.get("op")
                agent, sid = m.get("agent"), str(m.get("sid", ""))
                if op in ("watch", "unwatch") and (agent not in self.cfg.agents or not re.fullmatch(r"[A-Za-z0-9-]{6,80}", sid)):
                    continue
                if op == "watch":
                    h = await self.mgr.history(agent, sid, int(m.get("since", 0) or 0))
                    watched.add((agent, sid))
                    self.mgr.watch_ref(agent, sid, +1)
                    await ws.send_json({"t": "history", **h})
                elif op == "unwatch" and (agent, sid) in watched:
                    watched.discard((agent, sid))
                    self.mgr.watch_ref(agent, sid, -1)
                elif op in ("box", "type", "submit", "mode", "effort"):
                    pane = str(m.get("pane", ""))
                    if not PANE_RE.match(pane):
                        continue
                    try:
                        if op == "box":
                            if m.get("on", True) and pane not in boxes:
                                boxes.add(pane)
                                self.mgr.box_watch(pane, +1)
                            elif not m.get("on", True) and pane in boxes:
                                boxes.discard(pane)
                                self.mgr.box_watch(pane, -1)
                        elif op == "mode":
                            await self.mgr.set_mode(pane, str(m.get("mode", "")))
                        elif op == "effort":
                            lv = self.mgr.get_live(pane)
                            level = str(m.get("level", ""))
                            if not lv.agent or level not in (self.cfg.agent(lv.agent).get("efforts") or []):
                                raise Conflict(f"unknown effort {level!r}")
                            await self.mgr.run_command(pane, f"/effort {level}")
                        elif op == "type":
                            await self.mgr.type_into(pane, str(m.get("text", ""))[:20000])
                        else:
                            await self.mgr.submit(pane)
                    except (Conflict, HerdrError) as e:
                        await ws.send_json({"t": "error", "op": op, "pane": pane, "message": str(e)})
                    except KeyError:
                        await ws.send_json({"t": "error", "op": op, "pane": pane, "message": "no such session"})
                elif op == "usage":
                    asyncio.create_task(self.usage.refresh(force=True))  # pushed as {"t":"usage"} when done
                elif op == "ping":
                    await ws.send_json({"t": "pong", "ts": time.time()})
        finally:
            pump_task.cancel()
            self.mgr.unsubscribe(q)
            for a, s in watched:
                self.mgr.watch_ref(a, s, -1)
            for p in boxes:
                self.mgr.box_watch(p, -1)
        return ws

    async def term(self, request):
        """Raw terminal for one pane, at the pane's real size.

        herdr's observer only crops the screen to the size asked for; it can't make the
        app re-layout. So the phone gets the pane's own size and scales it to fit.

        Server → client: {"t":"size","cols":N,"rows":N} (first, and on every change),
        then binary frames (terminal bytes for xterm.js).
        Client → server: text frames: {"op":"input","data":"..."} ("resize" is ignored).
        """
        pane = _pane(request)
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        state: dict = {"proc": None, "task": None, "transport": None, "size": None}

        async def pane_size() -> tuple[int, int]:
            try:
                lay = (await self.herdr.call("pane.layout", {"pane_id": pane}))["layout"]
                rect = next(p["rect"] for p in lay["panes"] if p["pane_id"] == pane)
                return _clamp(rect["width"], 20, 400, 120), _clamp(rect["height"], 5, 200, 40)
            except (HerdrError, KeyError, StopIteration, TypeError):
                return state["size"] or (120, 40)

        async def start(c: int, r: int):
            await stop()
            state["size"] = (c, r)
            await ws.send_json({"t": "size", "cols": c, "rows": r})
            args = [self.cfg.herdr_bin]
            if self.cfg.herdr_session:
                args += ["--session", self.cfg.herdr_session]
            args += ["terminal", "session", "observe", pane, "--cols", str(c), "--rows", str(r)]
            # herdr block-buffers observe output unless stdout is a terminal: give it a pty
            master, slave = pty.openpty()
            tty.setraw(slave)
            proc = await asyncio.create_subprocess_exec(
                *args, stdin=asyncio.subprocess.DEVNULL, stdout=slave, stderr=asyncio.subprocess.PIPE
            )
            os.close(slave)
            state["proc"] = proc
            loop = asyncio.get_running_loop()
            reader = asyncio.StreamReader(limit=16 * 1024 * 1024, loop=loop)
            transport, _ = await loop.connect_read_pipe(
                lambda: asyncio.StreamReaderProtocol(reader, loop=loop), os.fdopen(master, "rb", 0)
            )
            state["transport"] = transport

            async def pump():
                try:
                    async for line in reader:
                        try:
                            frame = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        b = frame.get("bytes")
                        if b:
                            await ws.send_bytes(base64.b64decode(b))
                except OSError:
                    pass  # EIO when the observer exits
                err = (await proc.stderr.read()).decode(errors="replace").strip() if proc.stderr else ""
                if not ws.closed:
                    await ws.send_json({"t": "closed", "message": err[-300:]})
                    await ws.close()

            state["task"] = asyncio.create_task(pump())

        async def stop():
            if state["task"]:
                state["task"].cancel()
            p = state["proc"]
            if p and p.returncode is None:
                p.kill()
                await p.wait()
            if state["transport"]:
                state["transport"].close()
            state["proc"] = state["task"] = state["transport"] = None

        async def follow_size():
            # the laptop may resize or split the pane: re-observe at the new size
            while True:
                await asyncio.sleep(2)
                size = await pane_size()
                if size != state["size"] and not ws.closed:
                    await start(*size)

        await start(*await pane_size())
        follower = asyncio.create_task(follow_size())
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    m = json.loads(msg.data)
                except json.JSONDecodeError:
                    continue
                if m.get("op") == "input" and isinstance(m.get("data"), str):
                    await self.herdr.send_text(pane, m["data"][:65536])
                elif m.get("op") == "debug":
                    log.info("term %s (phone): %s", pane, str(m.get("msg", ""))[:1000])
        finally:
            follower.cancel()
            await stop()
        return ws


def _clamp(v, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return default


def _which(cmd: str) -> str | None:
    import shutil

    return shutil.which(cmd)


def _parse_agy_models(out: str) -> list[str]:
    # lines look like "gemini-4-neon-high\tGemini Neon (High)"
    models = []
    for line in out.splitlines():
        if "\t" not in line:
            continue
        tok = line.split("\t", 1)[0].strip()
        if re.fullmatch(r"[A-Za-z0-9._:\-/\[\]]{2,80}", tok):
            models.append(tok)
    return models
