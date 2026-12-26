"""A small in-process imitation of herdr's socket API, for tests.

Implements the subset aixd uses, with the same envelope as the real server
(protocol 22): {"id","method","params"} → {"id","result"} | {"id","error":{code,message}}.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path


class FakeHerdr:
    def __init__(self, sock: Path):
        self.sock = sock
        self.server: asyncio.AbstractServer | None = None
        self.calls: list[tuple[str, dict]] = []
        self.panes: dict[str, dict] = {}
        self.screens: dict[str, str] = {}
        self.subscribers: list[asyncio.StreamWriter] = []
        self._w = 0
        self._p = 0
        self.pane_tokens: dict[str, dict] = {}
        self.ws_tokens: dict[str, dict] = {}
        self.moves: list[tuple[str, str]] = []
        self.tab_labels: dict[str, str] = {}  # tab id -> label (herdr's own number until someone renames it)
        self.ws_labels: dict[str, str] = {}

    async def start(self):
        self.server = await asyncio.start_unix_server(self._handle, path=str(self.sock))

    async def stop(self):
        for w in self.subscribers:
            w.close()
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    # ---- state helpers used by tests
    def add_pane(self, cwd: str, agent: str | None = None, status: str = "idle", session: str | None = None,
                 label: str | None = None) -> str:
        self._w += 1
        self._p += 1
        pid = f"w{self._w}:p{self._p}"
        self.tab_labels[f"w{self._w}:t1"] = "1"
        self.ws_labels[f"w{self._w}"] = label or cwd.rstrip("/").rsplit("/", 1)[-1]
        self.panes[pid] = {
            "pane_id": pid,
            "workspace_id": f"w{self._w}",
            "tab_id": f"w{self._w}:t1",
            "terminal_id": f"term_{self._p}",
            "cwd": cwd,
            "foreground_cwd": cwd,
            "agent": agent,
            "agent_status": status if agent else "unknown",
            "agent_session": {"agent": agent, "kind": "id", "source": "test", "value": session} if session else None,
            "terminal_title_stripped": agent or "zsh",
            "name": None,
        }
        return pid

    async def set_status(self, pid: str, status: str, screen: str | None = None):
        self.panes[pid]["agent_status"] = status
        if screen is not None:
            self.screens[pid] = screen
        await self._emit("pane.agent_status_changed", {"pane_id": pid, "agent_status": status})

    async def _emit(self, event: str, data: dict):
        line = (json.dumps({"event": event, "data": data}) + "\n").encode()
        for w in list(self.subscribers):
            try:
                w.write(line)
                await w.drain()
            except Exception:
                self.subscribers.remove(w)

    # ---- protocol
    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        line = await reader.readline()
        if not line:
            writer.close()
            return
        req = json.loads(line)
        method, params, rid = req["method"], req.get("params") or {}, req["id"]
        self.calls.append((method, params))
        if method == "events.subscribe":
            writer.write((json.dumps({"id": rid, "result": {"type": "subscription_started"}}) + "\n").encode())
            await writer.drain()
            self.subscribers.append(writer)
            return  # keep open
        try:
            result = await self._dispatch(method, params)
            resp = {"id": rid, "result": result}
        except KeyError as e:
            resp = {"id": rid, "error": {"code": "not_found", "message": str(e)}}
        except ValueError as e:
            code, _, msg = str(e).partition(":")
            resp = {"id": rid, "error": {"code": code, "message": msg}}
        writer.write((json.dumps(resp) + "\n").encode())
        await writer.drain()
        writer.close()

    async def _dispatch(self, method: str, p: dict):
        if method == "session.snapshot":
            agents = [
                {"pane_id": v["pane_id"], "agent": v["agent"], "agent_status": v["agent_status"], "name": v["name"], "agent_session": v["agent_session"]}
                for v in self.panes.values()
                if v["agent"]
            ]
            ws = sorted({v["workspace_id"] for v in self.panes.values()}, key=lambda w: int(w[1:]))
            used = {v["tab_id"] for v in self.panes.values()}
            tabs = [
                {"tab_id": t, "workspace_id": t.split(":")[0], "label": lbl, "number": int(t.split(":t")[1])}
                for t, lbl in self.tab_labels.items()
                if t in used
            ]
            return {
                "type": "session_snapshot",
                "snapshot": {
                    "agents": agents,
                    "panes": list(self.panes.values()),
                    "workspaces": [
                        {"workspace_id": w, "number": i + 1, "label": self.ws_labels.get(w, w), "tokens": self.ws_tokens.get(w, {})}
                        for i, w in enumerate(ws)
                    ],
                    "tabs": tabs,
                    "layouts": [],
                    "protocol": 22,
                    "version": "fake",
                },
            }
        if method == "workspace.create":
            pid = self.add_pane(p["cwd"], label=p.get("label"))
            self.panes[pid]["env"] = p.get("env")
            await self._emit("pane.created", {"pane_id": pid})
            pane = self.panes[pid]
            return {"type": "workspace_created", "workspace": {"workspace_id": pane["workspace_id"]}, "root_pane": pane}
        if method == "tab.create":
            self._p += 1
            pid = f"{p['workspace_id']}:p{self._p}"
            tab = self._new_tab(p["workspace_id"], p.get("label") or "")
            self.panes[pid] = {**self.add_pane_template(p["workspace_id"], pid, p["cwd"], tab), "env": p.get("env")}
            return {"type": "tab_created", "root_pane": self.panes[pid]}
        if method == "tab.rename":
            if p["tab_id"] not in self.tab_labels:
                raise ValueError("tab_not_found:" + p["tab_id"])
            self.tab_labels[p["tab_id"]] = p["label"]
            return {"type": "tab_info"}
        if method == "pane.move":
            old = self.panes.pop(p["pane_id"])
            dest = p["destination"]
            assert dest["type"] == "new_tab", dest
            self._p += 1
            pid = f"{dest['workspace_id']}:p{self._p}"
            tab = self._new_tab(dest["workspace_id"], str(len([t for t in self.tab_labels if t.startswith(dest["workspace_id"] + ":")]) + 1))
            self.panes[pid] = {**old, "pane_id": pid, "workspace_id": dest["workspace_id"], "tab_id": tab}
            self.moves.append((p["pane_id"], pid))
            await self._emit("pane.closed", {"pane_id": p["pane_id"]})
            return {"type": "pane_move", "move_result": {"changed": True, "previous_pane_id": p["pane_id"], "pane": self.panes[pid]}}
        if method == "agent.start":
            pane = self.panes[p["pane_id"]]
            pane["agent"] = p["kind"]
            pane["agent_status"] = "idle"
            pane["name"] = p["name"]
            pane["argv"] = p["args"]
            await self._emit("pane.agent_status_changed", {"pane_id": p["pane_id"]})
            return {"type": "agent_started", "agent": pane, "argv": [p["kind"], *p["args"]]}
        if method == "agent.prompt":
            pane = self.panes[p["target"]]
            if pane["agent_status"] == "blocked":
                raise ValueError("agent_blocked:blocked")
            pane.setdefault("prompts", []).append(p["text"])
            return {"type": "agent_prompted"}
        if method == "pane.read":
            return {"type": "pane_read", "read": {"pane_id": p["pane_id"], "text": self.screens.get(p["pane_id"], ""), "revision": 0}}
        if method in ("pane.send_keys", "pane.send_text"):
            self.panes[p["pane_id"]].setdefault("input", []).append(p.get("keys") or p.get("text"))
            return {"type": "ok"}
        if method in ("pane.report_metadata", "workspace.report_metadata"):
            store, key = (self.pane_tokens, p["pane_id"]) if method == "pane.report_metadata" else (self.ws_tokens, p["workspace_id"])
            cur = store.setdefault(key, {})
            for k, v in (p.get("tokens") or {}).items():
                if v is None:
                    cur.pop(k, None)
                else:
                    cur[k] = v
            return {"type": "ok"}
        if method == "pane.close":
            self.panes.pop(p["pane_id"])
            await self._emit("pane.closed", {"pane_id": p["pane_id"]})
            return {"type": "ok"}
        raise ValueError(f"unknown_method:{method}")

    def _new_tab(self, ws: str, label: str) -> str:
        n = 1 + max([int(t.split(":t")[1]) for t in self.tab_labels if t.startswith(ws + ":")] or [0])
        self.tab_labels[f"{ws}:t{n}"] = label
        return f"{ws}:t{n}"

    def add_pane_template(self, ws: str, pid: str, cwd: str, tab: str | None = None) -> dict:
        return {
            "pane_id": pid,
            "workspace_id": ws,
            "tab_id": tab or f"{ws}:t9",
            "terminal_id": f"term_{pid}",
            "cwd": cwd,
            "foreground_cwd": cwd,
            "agent": None,
            "agent_status": "unknown",
            "agent_session": None,
            "terminal_title_stripped": "zsh",
            "name": None,
        }
