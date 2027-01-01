"""Session manager: herdr panes (live) + transcripts (history) = one session model.

A *session* is identified by (agent, sid) — the CLI's own session id, so it is the
same id `claude --resume`, `codex resume` and `agy --conversation` take.
A session may be *live* in a herdr pane, which is where all control happens.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import layout, prompts
from .config import Config
from .herdr import TOPOLOGY_EVENTS, Herdr, HerdrError, status_subscriptions
from .transcripts import Catalog, SessionRef
from .usage import ContextMeter, ctx_text

log = logging.getLogger("aixd.sessions")

ATTENTION = ("blocked", "done")


class Conflict(Exception):
    pass


@dataclass
class Live:
    pane_id: str
    agent: str | None  # our agent key (claude/codex/agy) or None for non-agent panes
    sid: str | None
    cwd: str | None
    status: str
    title: str | None
    name: str | None
    workspace_id: str
    tab_id: str
    terminal_id: str
    choice: dict | None = None
    ctx: dict | None = None  # context fill: {"used", "max", "pct"}
    login: dict | None = None  # a sign-in screen: {"url", "code", "device_code", "local"}
    ref_title: str | None = None  # the session's title in history (transcript)

    def weak_title(self) -> bool:
        """The terminal title is just the agent's command line (agy titles its terminal
        "agy --conversation <id>"), the shell's own (`user@host:/path`), or missing."""
        t = (self.title or "").strip()
        return not t or t.split()[0] in (self.agent, "agy", "codex", "claude", "gemini") or layout.is_shell_title(t)

    def shown_title(self) -> str | None:
        """The terminal title, or the title history shows when that one says nothing."""
        return (self.ref_title or self.title) if self.weak_title() else self.title

    def public(self) -> dict:
        return {
            "pane_id": self.pane_id,
            "agent": self.agent,
            "sid": self.sid,
            "cwd": self.cwd,
            "status": self.status,
            "title": self.shown_title(),
            "name": self.name,
            "choice": self.choice,
            "ctx": self.ctx,
            "login": self.login,
        }


@dataclass
class Watch:
    agent: str
    sid: str
    path: str
    offset: int = 0
    line: int = 0
    seq: int = 0
    events: list[dict] = field(default_factory=list)  # full parsed history, seq-numbered
    seen: set[str] = field(default_factory=set)
    subscribers: int = 0
    last_used: float = field(default_factory=time.time)


class Manager:
    def __init__(self, cfg: Config, herdr: Herdr, catalog: Catalog):
        self.cfg = cfg
        self.herdr = herdr
        self.catalog = catalog
        self.live: dict[str, Live] = {}
        self.registry_path = cfg.state_dir / "panes.json"
        self.registry: dict[str, dict] = self._load_registry()
        self.watches: dict[tuple[str, str], Watch] = {}
        self._queues: set[asyncio.Queue] = set()
        self._refresh_lock = asyncio.Lock()
        self._refresh_want = 0
        self._refresh_done = 0
        self._tasks: list[asyncio.Task] = []
        self.herdr_ok = False
        self.herdr_error: str | None = None
        self.pane_env: dict[str, str] = {}
        self._ref_titles_at = 0.0
        # prompt-box mirroring (phone input bar <-> the agent's real prompt box)
        self.box_subs: dict[str, int] = {}
        self.box_tasks: dict[str, asyncio.Task] = {}
        self.box_last: dict[str, tuple[str | None, str | None, str | None]] = {}
        self.box_model: dict[str, str] = {}  # exactly what we typed, to undo the TUI's wrapping
        self.box_locks: dict[str, asyncio.Lock] = {}
        # agy keeps reporting the old conversation id after /clear until the next message
        # starts a new one: pane -> that old id, so the phone shows an empty conversation
        self._cleared: dict[str, str] = {}
        # herdr agent label -> our agent key
        self.kind_map = {a["kind"]: k for k, a in cfg.agents.items()}
        self.kind_map.update({k: k for k in cfg.agents})
        self.kind_map.setdefault("antigravity_cli", "agy")
        self.kind_map.setdefault("antigravity", "agy")
        # context fill per live session, also shown in herdr's sidebar as the $aix_ctx pane token
        self.meter = ContextMeter(cfg.agents)
        self._paths: dict[tuple[str, str], str] = {}
        self._ctx_reported: dict[str, tuple[str | None, float]] = {}
        self.workspaces: list[dict] = []
        self.tabs: list[dict] = []
        self._place_lock = asyncio.Lock()
        self._tab_set = self._load_tab_names()  # tab id -> the label aix last gave it

    # ------------------------------------------------------------------ registry

    def _load_registry(self) -> dict[str, dict]:
        try:
            return json.loads(self.registry_path.read_text())
        except (OSError, json.JSONDecodeError):
            return {}

    def _save_registry(self) -> None:
        tmp = self.registry_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.registry, indent=1))
        tmp.replace(self.registry_path)

    # ------------------------------------------------------------------ pub/sub

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=2000)
        self._queues.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._queues.discard(q)

    def publish(self, msg: dict) -> None:
        for q in list(self._queues):
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                # slow client: drop it (the websocket handler notices and closes;
                # the app reconnects and resyncs with `since`)
                self._queues.discard(q)

    # ------------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        self._tasks.append(asyncio.create_task(self._herdr_loop(), name="herdr-loop"))
        self._tasks.append(asyncio.create_task(self._tail_loop(), name="tail-loop"))
        self._tasks.append(asyncio.create_task(self._poll_loop(), name="poll-loop"))
        self._tasks.append(asyncio.create_task(self._ctx_loop(), name="ctx-loop"))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _herdr_loop(self) -> None:
        backoff = 0.5
        while True:
            try:
                await self.refresh()
                self.herdr_ok, self.herdr_error = True, None
                backoff = 0.5
                panes = sorted(self.live)
                subs: list = TOPOLOGY_EVENTS + status_subscriptions(panes)
                async for _ev in self.herdr.subscribe(subs):
                    await self.refresh()
                    if sorted(self.live) != panes:
                        break  # pane set changed: resubscribe with per-pane status events
                continue
            except asyncio.CancelledError:
                raise
            except Exception as e:  # herdr down / restarted: keep retrying
                if self.herdr_ok or self.herdr_error != str(e):
                    log.warning("herdr connection: %s", e)
                self.herdr_ok, self.herdr_error = False, str(e)
                if self.live:
                    self.live = {}
                    self.publish({"t": "live", "sessions": []})
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 5)

    async def _poll_loop(self) -> None:
        """Safety net: events can be missed (e.g. during a resubscribe)."""
        while True:
            await asyncio.sleep(3)
            if self.herdr_ok:
                try:
                    await self.refresh()
                except Exception:
                    pass

    async def refresh(self) -> None:
        """Re-read herdr's snapshot and publish changes.

        Concurrent calls are coalesced, but every caller returns only after a pass that
        *started after its call* has completed, so callers always see their own changes
        (e.g. a pane they just created)."""
        self._refresh_want += 1
        mine = self._refresh_want
        async with self._refresh_lock:
            if self._refresh_done >= mine:
                return  # a pass that began after our request already finished
            target = self._refresh_want
            snap = await self.herdr.snapshot()
            await self._apply(snap)
            self._refresh_done = target

    async def _apply(self, snap: dict) -> None:
        agents = {a["pane_id"]: a for a in snap.get("agents", [])}
        new: dict[str, Live] = {}
        for p in snap.get("panes", []):
            pid = p["pane_id"]
            a = agents.get(pid, {})
            label = p.get("agent") or a.get("agent")
            akey = self.kind_map.get(label) if label else None
            reg = self.registry.get(pid, {})
            if reg and reg.get("terminal_id") and reg["terminal_id"] != p.get("terminal_id"):
                reg = {}  # pane id reused by a different terminal (shouldn't happen, but be safe)
            akey = akey or reg.get("agent")
            if akey is None:
                continue  # plain shells are not sessions (still reachable via the terminal API)
            # herdr's live id wins: it follows /clear, /resume and the like inside the pane,
            # while our registry only knows the id the pane was started with
            hsid = _sid_from_herdr(p.get("agent_session") or a.get("agent_session"))
            sid = hsid or reg.get("sid")
            gone = self._cleared.get(pid)
            if gone and sid == gone:
                sid = hsid = None  # cleared: no conversation until the agent starts the next one
            elif gone:
                self._cleared.pop(pid, None)
            if hsid and reg and reg.get("sid") != hsid:
                reg["sid"] = hsid
                self._save_registry()
            cwd = p.get("foreground_cwd") or p.get("cwd") or reg.get("cwd")
            old = self.live.get(pid)
            lv = Live(
                pane_id=pid,
                agent=akey,
                sid=sid,
                cwd=cwd,
                status=p.get("agent_status") or a.get("agent_status") or "unknown",
                title=p.get("terminal_title_stripped") or p.get("title"),
                name=a.get("name"),
                workspace_id=p.get("workspace_id", ""),
                tab_id=p.get("tab_id", ""),
                terminal_id=p.get("terminal_id", ""),
                choice=old.choice if old and old.status == "blocked" else None,
                ctx=old.ctx if old and old.sid == sid else None,
                login=old.login if old else None,
                ref_title=old.ref_title if old and old.sid == sid else None,
            )
            new[pid] = lv
        # discover ids for panes we know the agent of but not the session id
        taken = {lv.sid for lv in new.values() if lv.sid} | set(self._cleared.values())
        # no herdr integration: notice a pane that switched conversation (/clear) by a newer
        # transcript of the same agent appearing in its folder after the pane started
        for lv in new.values():
            reg = self.registry.get(lv.pane_id, {})
            if not (lv.sid and reg and lv.agent and lv.cwd) or _sid_from_herdr(
                next((p.get("agent_session") for p in snap.get("panes", []) if p["pane_id"] == lv.pane_id), None)
            ):
                continue
            ref = await asyncio.to_thread(self.catalog.newest_in, lv.agent, lv.cwd, reg.get("started", 0) - 5)
            if ref and ref.id != lv.sid and ref.id not in taken:
                cur = await asyncio.to_thread(self.catalog.find, lv.agent, lv.sid)
                if cur is None or ref.updated > cur.updated + 5:
                    taken.discard(lv.sid)
                    lv.sid = reg["sid"] = ref.id
                    taken.add(ref.id)
                    self._save_registry()
        for lv in new.values():
            if not lv.sid and lv.agent and lv.cwd:
                reg = self.registry.get(lv.pane_id, {})
                since = reg.get("started", 0) - 5
                ref = await asyncio.to_thread(self.catalog.newest_in, lv.agent, lv.cwd, since if reg else time.time() - 86400)
                if ref and ref.id not in taken:
                    lv.sid = ref.id
                    taken.add(ref.id)
                    if reg:
                        reg["sid"] = ref.id
                        self._save_registry()
        # blocked panes: extract the dialog so the phone can render buttons
        for lv in new.values():
            if lv.status == "blocked":
                # read every time: a multi-question dialog stays blocked from one question to the next
                lv.choice = await self.read_choice(lv.pane_id) or lv.choice
        changed = _fingerprint(new) != _fingerprint(self.live)
        transitions = []
        for pid, lv in new.items():
            old = self.live.get(pid)
            if (old is None or old.status != lv.status) and lv.status in ATTENTION:
                transitions.append(lv)
        # forget registry entries whose panes are gone
        gone = [pid for pid in self.registry if pid not in {p["pane_id"] for p in snap.get("panes", [])}]
        if gone and snap.get("panes") is not None:
            for pid in gone:
                self.registry.pop(pid, None)
            self._save_registry()
        self.live = new
        if snap.get("workspaces") is not None:
            self.workspaces = snap["workspaces"]
        if snap.get("tabs") is not None:
            self.tabs = snap["tabs"]
        if changed:
            self.publish({"t": "live", "sessions": [lv.public() for lv in new.values()]})
        for lv in transitions:
            self.publish({"t": "attention", "session": lv.public()})

    # ------------------------------------------------------------------ context fill

    def _transcript_path(self, agent: str, sid: str) -> str | None:
        key = (agent, sid)
        if key in self._paths:
            return self._paths[key]
        store = self.catalog.stores.get(agent)
        if agent == "agy":
            path = str(store.transcript_path(sid))  # type: ignore[union-attr]
        elif agent == "claude" and re.fullmatch(r"[0-9a-fA-F-]{8,64}", sid):
            path = next((str(f) for f in store.root.glob(f"*/{sid}.jsonl")), None)  # type: ignore[union-attr]
        else:
            ref = self.catalog.find(agent, sid)
            path = ref.path if ref else None
        if path:
            self._paths[key] = path
        return path

    def _measure_all(self) -> dict[str, dict | None]:
        out = {}
        for pid, lv in list(self.live.items()):
            if lv.agent and lv.sid:
                try:
                    out[pid] = self.meter.measure(lv.agent, self._transcript_path(lv.agent, lv.sid))
                except Exception:
                    log.debug("context of %s", pid, exc_info=True)
                    out[pid] = lv.ctx
        return out

    async def _ctx_loop(self) -> None:
        while True:
            await asyncio.sleep(3)
            try:
                await self.update_ctx()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("context meter")

    def _ref_titles(self) -> dict[str, str | None]:
        # history lookups can scan every transcript: only for weak titles, every ~30 s
        now = time.time()
        due = now - self._ref_titles_at > 30
        out = {}
        for pid, lv in list(self.live.items()):
            if lv.agent and lv.sid and lv.weak_title() and (due or lv.ref_title is None):
                try:
                    ref = self.catalog.find(lv.agent, lv.sid)
                    out[pid] = ref.title if ref and ref.title else None
                except Exception:
                    out[pid] = lv.ref_title
        if due:
            self._ref_titles_at = now
        return out

    async def update_ctx(self) -> None:
        measured = await asyncio.to_thread(self._measure_all)
        changed = False
        for pid, t in (await asyncio.to_thread(self._ref_titles)).items():
            lv = self.live.get(pid)
            if lv and t != lv.ref_title:
                lv.ref_title = t
                changed = True
        for pid, ctx in measured.items():
            lv = self.live.get(pid)
            if lv and ctx != lv.ctx:
                lv.ctx = ctx
                changed = True
        if self.herdr_ok and await self._scan_logins():
            changed = True
        try:
            await self.sync_tab_titles()
        except Exception:
            log.exception("tab titles")
        if changed:
            self.publish({"t": "live", "sessions": [lv.public() for lv in self.live.values()]})
        if self.herdr_ok:
            await self._report_ctx()

    async def _scan_logins(self) -> bool:
        """Look for sign-in screens (OAuth URL + paste-the-code box) on panes that aren't
        working: those don't show up in any transcript, so the phone would see nothing."""
        changed = False
        for pid, lv in list(self.live.items()):
            if lv.status == "working":
                continue
            try:
                login = prompts.login_of(await self.herdr.read(pid, "visible"))
            except HerdrError:
                continue
            if login != lv.login:
                lv.login = login
                changed = True
        return changed

    async def submit_login(self, pane_id: str, code: str) -> None:
        """Finish a sign-in from the phone. A pasted code is typed into the pane. A pasted
        http://localhost… URL (the page the phone's browser couldn't open, because the
        agent listens on the laptop) is opened here, on the laptop, which completes it."""
        self.get_live_or_pane(pane_id)
        code = code.strip()
        if re.match(r"(?i)https?://(localhost|127\.0\.0\.1)(:\d+)?/", code):
            import aiohttp

            try:
                async with aiohttp.ClientSession() as s, s.get(code, timeout=aiohttp.ClientTimeout(total=15)) as r:
                    await r.read()
                    if r.status >= 400:
                        raise Conflict(f"the agent's sign-in page answered {r.status}")
            except aiohttp.ClientError as e:
                raise Conflict(f"couldn't reach the agent's sign-in page: {e}") from e
        elif re.match(r"(?i)https?://", code):
            raise Conflict("that's a web address; paste the code the page shows, or the localhost address it failed to open")
        else:
            if not code or "\n" in code or len(code) > 4096:
                raise Conflict("paste a single-line code")
            await self.herdr.send_text(pane_id, code)
            await asyncio.sleep(0.1)
            await self.herdr.send_keys(pane_id, ["enter"])
        lv = self.live.get(pane_id)
        if lv:
            lv.login = None
            self.publish({"t": "live", "sessions": [x.public() for x in self.live.values()]})

    async def _report_ctx(self) -> None:
        """Pane token $aix_ctx for herdr's agent rows. Re-sent before its TTL runs out, so a
        stopped aixd leaves no stale numbers behind."""
        now = time.time()
        for pid, lv in list(self.live.items()):
            text = ctx_text(lv.ctx)
            last = self._ctx_reported.get(pid)
            if last and last[0] == text and now - last[1] < 600:
                continue
            try:
                await self.herdr.call(
                    "pane.report_metadata",
                    {"pane_id": pid, "source": "aix", "tokens": {"aix_ctx": text}, "ttl_ms": 1_800_000},
                )
                self._ctx_reported[pid] = (text, now)
            except HerdrError as e:
                log.debug("report ctx %s: %s", pid, e)
        for pid in [p for p in self._ctx_reported if p not in self.live]:
            self._ctx_reported.pop(pid, None)

    async def read_choice(self, pane_id: str) -> dict | None:
        try:
            screen = await self.herdr.read(pane_id, "visible")
        except HerdrError:
            return None
        ch = prompts.extract(screen)
        if ch:
            return ch.public()
        # unknown dialog: send the bottom of the screen so the user can decide in the terminal
        tail = "\n".join(screen.rstrip().splitlines()[-14:])
        return {"question": tail, "options": [], "selected": 0, "hints": [], "unparsed": True}

    # ------------------------------------------------------------------ queries

    def find_live(self, agent: str, sid: str) -> Live | None:
        for lv in self.live.values():
            if lv.agent == agent and lv.sid == sid:
                return lv
        return None

    def get_live(self, pane_id: str) -> Live:
        lv = self.live.get(pane_id)
        if not lv:
            raise KeyError(pane_id)
        return lv

    async def list_sessions(self, q: str = "", agent: str | None = None, limit: int = 200) -> dict:
        refs = await asyncio.to_thread(self.catalog.list, agent)
        live_by_key = {(lv.agent, lv.sid): lv for lv in self.live.values() if lv.sid}
        items = []
        ql = q.lower().strip()
        for r in refs:
            if ql and ql not in (r.title + " " + (r.cwd or "") + " " + r.preview).lower():
                continue
            d = r.public()
            lv = live_by_key.get((r.agent, r.id))
            d["live"] = lv.public() if lv else None
            items.append(d)
            if len(items) >= limit:
                break
        live_only = [lv.public() for lv in self.live.values() if not lv.sid or (lv.agent, lv.sid) not in {(r.agent, r.id) for r in refs}]
        return {"live": [lv.public() for lv in self.live.values()], "unmatched_live": live_only, "history": items}

    # ------------------------------------------------------------------ actions

    def _agent_args(self, agent: str, model: str | None, extra: list[str] | None) -> list[str]:
        a = self.cfg.agent(agent)
        args: list[str] = []
        if model:
            if not re.fullmatch(r"[A-Za-z0-9._:\-\[\]/]{1,80}", model):
                raise ValueError("invalid model name")
            args += [x.replace("{model}", model) for x in a.get("model_args", [])]
        args += list(extra or [])
        return args

    async def _place(self, cwd: str, label: str) -> tuple[str, str]:
        """One space per folder: a new tab in the space that already holds `cwd`, else a new space.
        Returns (pane_id, terminal_id) of a fresh shell. What holds the folder is read from herdr itself, so
        a space made by hand counts too, and a closed one is forgotten."""
        env = {"AIX": "1", **await asyncio.to_thread(desktop_env), **self.pane_env}
        async with self._place_lock:  # two sessions started together must not both make the space
            ws_id = layout.space_for(await self.herdr.snapshot(), cwd)
            if ws_id:
                r = await self.herdr.create_tab(ws_id, cwd, label, env)
            else:
                r = await self.herdr.create_workspace(cwd, os.path.basename(cwd.rstrip("/")) or cwd, env)
        pane = r["root_pane"]
        return pane["pane_id"], pane.get("terminal_id", "")

    # ------------------------------------------------------------------ arrangement

    def _load_tab_names(self) -> dict[str, str]:
        try:
            return json.loads((self.cfg.state_dir / "tab_titles.json").read_text())
        except (OSError, json.JSONDecodeError):
            return {}

    async def sync_tab_titles(self) -> None:
        """Name each tab after the topic of the agent session in it (what the agents list shows). Only tabs
        still carrying herdr's number, the agent's name or an earlier topic are touched: a name typed by
        hand stays."""
        if not self.herdr_ok or not self.tabs:
            return
        agent_names = {n.lower() for k, a in self.cfg.agents.items() for n in (k, a.get("label", ""), a.get("kind", "")) if n}
        todo = layout.tab_renames(self.tabs, self.live.values(), agent_names, self._tab_set)
        changed = False
        for tab_id, title in todo.items():
            try:
                await self.herdr.rename_tab(tab_id, title)
            except HerdrError as e:
                log.debug("rename %s: %s", tab_id, e)
                continue
            self._tab_set[tab_id] = title
            for t in self.tabs:
                if t["tab_id"] == tab_id:
                    t["label"] = title
            changed = True
        gone = [t for t in self._tab_set if t not in {x["tab_id"] for x in self.tabs}]
        for t in gone:
            del self._tab_set[t]
        if changed or gone:
            try:
                (self.cfg.state_dir / "tab_titles.json").write_text(json.dumps(self._tab_set, indent=1))
            except OSError:
                log.warning("cannot save tab_titles.json")

    async def tidy(self) -> dict:
        """Fold spaces about the same folder into one (the first), each agent a tab of it. Running processes
        keep running: herdr moves the terminal. For agents started by hand in a space of their own."""
        snap = await self.herdr.snapshot()
        moved: list[dict] = []
        for pane_id, ws in layout.merge_plan(snap):
            r = await self.herdr.move_pane_to_space(pane_id, ws)
            new = ((r.get("move_result") or {}).get("pane") or {}).get("pane_id")
            if new and new != pane_id:  # the pane has a new id: its session id has to follow it
                if pane_id in self.registry:
                    self.registry[new] = self.registry.pop(pane_id)
                if pane_id in self._cleared:
                    self._cleared[new] = self._cleared.pop(pane_id)
            moved.append({"from": pane_id, "to": new or pane_id, "space": ws})
        if moved:
            self._save_registry()
            await self.refresh()
        return {"moved": moved}

    def _unique_name(self, agent: str, cwd: str) -> str:
        base = re.sub(r"[^a-z0-9_-]+", "-", f"{agent}-{os.path.basename(cwd.rstrip('/')).lower()}").strip("-")[:26]
        if not re.match(r"[a-z]", base):
            base = "a-" + base
        names = {lv.name for lv in self.live.values() if lv.name}
        name, i = base, 2
        while name in names:
            name = f"{base}-{i}"
            i += 1
        return name

    async def _launch(self, agent: str, cwd: str, args: list[str], sid: str | None) -> Live:
        a = self.cfg.agent(agent)
        pane_id, term_id = await self._place(cwd, agent)
        self.registry[pane_id] = {"agent": agent, "sid": sid, "cwd": cwd, "started": time.time(), "terminal_id": term_id}
        self._save_registry()
        name = self._unique_name(agent, cwd)
        last: Exception | None = None
        for _ in range(20):  # the new shell needs a moment to reach its prompt
            try:
                await self.herdr.start_agent(pane_id, a["kind"], name, args)
                last = None
                break
            except HerdrError as e:
                last = e
                if e.code in ("agent_not_ready", "agent_blocked"):
                    last = None  # started, but sitting at a dialog (e.g. "trust this folder?")
                    break
                if e.code in ("pane_not_available", "shell_not_ready", "pane_busy", "not_ready") or "prompt" in e.message:
                    await asyncio.sleep(0.5)
                    continue
                break
        if last:
            # Fall back to typing the command: works even for kinds herdr can't validate.
            log.warning("agent.start failed (%s); typing the command instead", last)
            cmd = " ".join(_shq(x) for x in a["cmd"] + args)
            await self.herdr.send_text(pane_id, cmd + "\r")
        await self.refresh()
        return self.live.get(pane_id) or Live(pane_id, agent, sid, cwd, "unknown", None, name, "", "", term_id)

    async def new_session(self, agent: str, cwd: str, model: str | None = None) -> Live:
        a = self.cfg.agent(agent)
        sid = None
        extra: list[str] = []
        if "{id}" in " ".join(a.get("new_args", [])):
            sid = str(uuid.uuid4())
            extra = [x.replace("{id}", sid) for x in a["new_args"]]
        else:
            extra = list(a.get("new_args", []))
        args = self._agent_args(agent, model, extra)
        return await self._launch(agent, cwd, args, sid)

    async def resume(self, agent: str, sid: str, model: str | None = None, force: bool = False) -> Live:
        lv = self.find_live(agent, sid)
        if lv:
            return lv
        ref = await asyncio.to_thread(self.catalog.find, agent, sid)
        if not ref:
            raise KeyError(f"no {agent} session {sid}")
        if not force and time.time() - ref.updated < 20:
            raise Conflict("this session was active in the last 20 seconds outside herdr; resume anyway?")
        cwd = ref.cwd
        if not cwd or not os.path.isdir(cwd):
            raise ValueError("the session's folder no longer exists")
        a = self.cfg.agent(agent)
        extra = [x.replace("{id}", sid) for x in a["resume_args"]]
        args = self._agent_args(agent, model, extra)
        return await self._launch(agent, cwd, args, sid)

    async def send_prompt(self, pane_id: str, text: str) -> None:
        lv = self.get_live(pane_id)
        if lv.status == "blocked":
            if lv.choice and lv.choice.get("write_in") is not None and not text.startswith("/"):
                return await self.answer(pane_id, text)  # typed in the input bar: the write-in answer
            raise Conflict("the agent is waiting on a dialog; answer it first")
        if text.strip() in ("/clear", "/new") and lv.sid and self._agent_kind(lv.agent) == "agy":
            self._cleared[pane_id] = lv.sid
        if lv.login and lv.login.get("code") and not text.startswith("/"):
            return await self.submit_login(pane_id, text)  # the code, typed in the input bar
        try:
            await self.herdr.prompt(pane_id, text)
        except HerdrError as e:
            if e.code in ("agent_not_found", "not_an_agent", "agent_not_ready"):
                await self.herdr.send_text(pane_id, text)
                await asyncio.sleep(0.05)
                await self.herdr.send_keys(pane_id, ["enter"])
            else:
                raise

    async def choose(self, pane_id: str, index: int) -> None:
        screen = await self.herdr.read(pane_id, "visible")
        ch = prompts.extract(screen)
        if not ch:
            raise Conflict("no dialog on screen anymore")
        await self.herdr.send_keys(pane_id, ch.keys_for(index))
        await asyncio.sleep(0.25)  # let the dialog redraw before it is read again
        lv = self.live.get(pane_id)
        if lv:
            lv.choice = None
        await self.refresh()

    async def answer(self, pane_id: str, text: str) -> None:
        """Answer a question dialog with free text, through its write-in option."""
        text = text.strip()
        if not text:
            raise ValueError("empty answer")
        screen = await self.herdr.read(pane_id, "visible")
        ch = prompts.extract(screen)
        if not ch or ch.write_in is None:
            raise Conflict("no question with a free-text answer on screen")
        keys = ch.keys_for(ch.write_in)[:-1]  # move to the option
        lv = self.live.get(pane_id)
        if self._agent_kind(lv.agent if lv else None) == "agy":
            keys.append("enter")  # agy opens a "Your answer:" field; claude types in place
        if keys:
            await self.herdr.send_keys(pane_id, keys)
            await asyncio.sleep(0.25)
        await self.herdr.send_text(pane_id, text.replace("\n", " "))
        await asyncio.sleep(0.1)
        await self.herdr.send_keys(pane_id, ["enter"])
        await asyncio.sleep(0.25)
        if lv:
            lv.choice = None
        await self.refresh()

    def _agent_kind(self, agent: str | None) -> str | None:
        if not agent:
            return None
        try:
            return self.cfg.agent(agent).get("kind", agent)
        except KeyError:
            return agent

    async def keys(self, pane_id: str, keys: list[str]) -> None:
        self.get_live_or_pane(pane_id)
        await self.herdr.send_keys(pane_id, keys)

    async def raw_input(self, pane_id: str, data: str) -> None:
        await self.herdr.send_text(pane_id, data)

    def get_live_or_pane(self, pane_id: str) -> None:
        if not re.fullmatch(r"w[0-9A-Za-z]+:p[0-9A-Za-z]+", pane_id):
            raise KeyError(pane_id)

    async def close(self, pane_id: str) -> None:
        self.get_live(pane_id)
        await self.herdr.close_pane(pane_id)
        await self.refresh()

    # ------------------------------------------------------------------ prompt box sync

    async def read_box(self, pane_id: str) -> str | None:
        """The agent's prompt box as typed (placeholders excluded); None if not recognizable."""
        return (await self.read_box_mode(pane_id))[0]

    async def read_box_mode(self, pane_id: str) -> tuple[str | None, str | None]:
        """(prompt box text, permission mode) from one read of the screen."""
        t, mode, _ = await self.read_box_status(pane_id)
        return t, mode

    async def read_box_status(self, pane_id: str) -> tuple[str | None, str | None, str | None]:
        """(prompt box text, permission mode, effort) from one read of the screen."""
        try:
            screen = await self.herdr.read(pane_id, "visible", ansi=True)
        except HerdrError:
            return None, None, None
        t = prompts.read_box(screen)
        model = self.box_model.get(pane_id)
        if t is not None and model is not None and _norm(t) == _norm(model):
            t = model  # same text: keep our exact version (wrapping / trailing spaces)
        style = self._status_style(pane_id)
        mode, effort = prompts.status_of(prompts.strip_ansi(screen), style) if style else (None, None)
        return t, mode, effort

    def _status_style(self, pane_id: str) -> str | None:
        """How this agent shows its mode/effort (its kind), or None if it has no modes."""
        lv = self.live.get(pane_id)
        if not (lv and lv.agent):
            return None
        a = self.cfg.agent(lv.agent)
        return a.get("kind", lv.agent) if a.get("modes") else None

    async def set_mode(self, pane_id: str, mode: str) -> str | None:
        """Cycle the agent's permission mode (shift+tab) until the screen shows `mode`."""
        lv = self.get_live(pane_id)
        modes = (self.cfg.agent(lv.agent).get("modes") or []) if lv.agent else []
        if mode not in modes:
            raise Conflict(f"unknown mode {mode!r}")
        lock = self.box_locks.setdefault(pane_id, asyncio.Lock())
        async with lock:
            seen = []
            for _ in range(len(modes) + 2):
                cur = (await self.read_box_mode(pane_id))[1]
                if cur == mode:
                    break
                if cur is None:
                    raise Conflict("the prompt box isn't on screen; close what's open first")
                seen.append(cur)
                await self.herdr.send_text(pane_id, "\x1b[Z")  # shift+tab
                await asyncio.sleep(0.35)
            else:
                raise Conflict(f"{mode} isn't in this session's shift+tab cycle (saw: {', '.join(dict.fromkeys(seen))})")
        self.box_last.pop(pane_id, None)  # let the box loop publish the new mode now
        return mode

    async def run_command(self, pane_id: str, command: str) -> None:
        """Run a slash command without losing what's typed in the box."""
        draft = await self.read_box(pane_id)
        if draft is None:
            raise Conflict("the prompt box isn't on screen; close what's open first")
        await self.type_into(pane_id, command)
        await self.submit(pane_id)
        if draft:
            await asyncio.sleep(0.6)
            await self.type_into(pane_id, draft)

    def box_watch(self, pane_id: str, delta: int) -> None:
        n = self.box_subs.get(pane_id, 0) + delta
        if n <= 0:
            self.box_subs.pop(pane_id, None)
            t = self.box_tasks.pop(pane_id, None)
            if t:
                t.cancel()
            self.box_last.pop(pane_id, None)
            return
        self.box_subs[pane_id] = n
        if pane_id not in self.box_tasks:
            self.box_tasks[pane_id] = asyncio.create_task(self._box_loop(pane_id))
        elif pane_id in self.box_last:
            # a new watcher joined: give it the current state right away
            t, mode, effort = self.box_last[pane_id]
            self.publish({"t": "box", "pane": pane_id, "text": t, "mode": mode, "effort": effort})

    async def _box_loop(self, pane_id: str) -> None:
        first = True
        while True:
            t, mode, effort = await self.read_box_status(pane_id)
            last = self.box_last.get(pane_id) or (None, None, None)
            if mode is None:  # box off screen (a dialog): keep the last mode we saw
                mode = last[1]
            if effort is None:
                effort = last[2]
            if first or (t, mode, effort) != last:
                first = False
                self.box_last[pane_id] = (t, mode, effort)
                self.publish({"t": "box", "pane": pane_id, "text": t, "mode": mode, "effort": effort})
            await asyncio.sleep(0.3)

    async def type_into(self, pane_id: str, new: str) -> None:
        """Make the prompt box contain `new`: backspace to the common prefix, then type
        the rest (bracketed paste when it has line breaks). Assumes the cursor is at the
        end, which is where it is unless someone moved it on the laptop."""
        lock = self.box_locks.setdefault(pane_id, asyncio.Lock())
        async with lock:
            cur = await self.read_box(pane_id)
            if cur is None:
                raise Conflict("this agent's prompt box isn't recognizable; use send instead")
            p = 0
            while p < min(len(cur), len(new)) and cur[p] == new[p]:
                p += 1
            dels = len(cur) - p
            if dels:
                await self.herdr.send_text(pane_id, "\x7f" * dels)
            ins = new[p:]
            if ins:
                await self.herdr.send_text(pane_id, f"\x1b[200~{ins}\x1b[201~" if "\n" in ins else ins)
            self.box_model[pane_id] = new

    async def submit(self, pane_id: str) -> None:
        lock = self.box_locks.setdefault(pane_id, asyncio.Lock())
        async with lock:
            await self.herdr.send_keys(pane_id, ["enter"])
            self.box_model.pop(pane_id, None)

    # ------------------------------------------------------------------ transcripts

    def _watch(self, agent: str, sid: str) -> Watch:
        key = (agent, sid)
        w = self.watches.get(key)
        if w:
            w.last_used = time.time()
            return w
        ref = self.catalog.find(agent, sid)
        path = ref.path if ref else ""
        if not path and agent == "agy":
            path = str(self.catalog.stores["agy"].transcript_path(sid))  # type: ignore[attr-defined]
        w = Watch(agent, sid, path)
        self.watches[key] = w
        self._poll(w)
        return w

    def _poll(self, w: Watch) -> list[dict]:
        if not w.path:
            ref = self.catalog.find(w.agent, w.sid)
            if not ref:
                return []
            w.path = ref.path
        store = self.catalog.stores[w.agent]
        evs, w.offset, w.line = store.read_from(w.path, w.offset, w.line)
        fresh = []
        for e in evs:
            if e["uid"] in w.seen and e["k"] != "title":
                continue
            w.seen.add(e["uid"])
            w.seq += 1
            e["seq"] = w.seq
            w.events.append(e)
            fresh.append(e)
        return fresh

    async def history(self, agent: str, sid: str, since: int = 0, limit: int = 400) -> dict:
        w = await asyncio.to_thread(self._watch, agent, sid)
        evs = [e for e in w.events if e["seq"] > since]
        truncated = len(evs) > limit
        if truncated:
            evs = evs[-limit:]
        return {"agent": agent, "sid": sid, "seq": w.seq, "events": evs, "truncated": truncated}

    def watch_ref(self, agent: str, sid: str, delta: int) -> None:
        w = self.watches.get((agent, sid))
        if w:
            w.subscribers = max(0, w.subscribers + delta)
            w.last_used = time.time()

    async def _tail_loop(self) -> None:
        interval = self.cfg.poll_ms / 1000
        while True:
            await asyncio.sleep(interval)
            now = time.time()
            for key, w in list(self.watches.items()):
                live = self.find_live(*key)
                if w.subscribers == 0 and not live:
                    if now - w.last_used > 600:
                        self.watches.pop(key, None)
                    continue
                if w.subscribers == 0:
                    continue
                try:
                    fresh = await asyncio.to_thread(self._poll, w)
                except Exception:
                    log.exception("tail %s", key)
                    continue
                if fresh:
                    self.publish({"t": "events", "agent": w.agent, "sid": w.sid, "events": fresh})


def _norm(t: str) -> str:
    return " ".join(t.split())


def _sid_from_herdr(info: Any) -> str | None:
    if not isinstance(info, dict):
        return None
    v = info.get("value")
    if not isinstance(v, str) or not v:
        return None
    if "/" in v:  # a transcript path: the id is the file stem (claude: <uuid>.jsonl)
        stem = Path(v).stem
        m = re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", stem)
        return m.group(0) if m else stem
    return v


DESKTOP_VARS = ("WAYLAND_DISPLAY", "DISPLAY", "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP")


def desktop_env() -> dict[str, str]:
    """The desktop session's display variables, for new panes. herdr (and aixd) start
    as user services before the desktop exists, so their own environment has no
    WAYLAND_DISPLAY and an agent in a pane can't read the clipboard ("no image in
    clipboard"). The user manager learns them when the desktop starts."""
    import subprocess

    out: dict[str, str] = {}
    try:
        r = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, text=True, timeout=3)
        for line in r.stdout.splitlines():
            k, _, v = line.partition("=")
            if k in DESKTOP_VARS and v and not v.startswith("$"):
                out[k] = v
    except (OSError, subprocess.SubprocessError):
        pass
    for k in DESKTOP_VARS:
        if k not in out and os.environ.get(k):
            out[k] = os.environ[k]
    return out


def _fingerprint(d: dict[str, Live]) -> list:
    return sorted((k, v.agent, v.sid, v.status, v.shown_title(), v.cwd, json.dumps(v.choice, sort_keys=True), json.dumps(v.login, sort_keys=True)) for k, v in d.items())


def _shq(s: str) -> str:
    return s if re.fullmatch(r"[A-Za-z0-9_./:=@%+-]+", s) else "'" + s.replace("'", "'\\''") + "'"
