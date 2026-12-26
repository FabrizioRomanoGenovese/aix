"""Async client for herdr's socket API (newline-delimited JSON over a unix socket).

Each request uses its own short-lived connection (that's how the herdr CLI works too);
event subscriptions hold a dedicated long-lived connection.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
from pathlib import Path
from typing import Any, AsyncIterator

log = logging.getLogger("aixd.herdr")

_ids = itertools.count(1)


class HerdrError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class HerdrUnavailable(HerdrError):
    def __init__(self, message: str):
        super().__init__("herdr_unavailable", message)


# Global events (no per-pane parameter needed).
TOPOLOGY_EVENTS = [
    "pane.created",
    "pane.closed",
    "pane.exited",
    "pane.updated",
    "pane.agent_detected",
    "tab.created",
    "tab.closed",
    "workspace.created",
    "workspace.closed",
]


def status_subscriptions(pane_ids) -> list[dict]:
    """`pane.agent_status_changed` must be subscribed per pane."""
    return [{"type": "pane.agent_status_changed", "pane_id": p} for p in pane_ids]


class Herdr:
    def __init__(self, socket_path: Path, timeout: float = 30.0):
        self.socket_path = Path(socket_path)
        self.timeout = timeout

    @property
    def available(self) -> bool:
        return self.socket_path.exists()

    async def _open(self):
        try:
            return await asyncio.open_unix_connection(str(self.socket_path), limit=64 * 1024 * 1024)
        except (FileNotFoundError, ConnectionRefusedError) as e:
            raise HerdrUnavailable(f"herdr server not reachable at {self.socket_path}: {e}") from e

    async def call(self, method: str, params: dict | None = None, timeout: float | None = None) -> Any:
        reader, writer = await self._open()
        rid = f"aixd:{next(_ids)}"
        try:
            writer.write((json.dumps({"id": rid, "method": method, "params": params or {}}) + "\n").encode())
            await writer.drain()
            line = await asyncio.wait_for(reader.readline(), timeout or self.timeout)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
        if not line:
            raise HerdrError("closed", f"herdr closed the connection during {method}")
        msg = json.loads(line)
        if "error" in msg:
            err = msg["error"] or {}
            raise HerdrError(err.get("code", "error"), err.get("message", str(err)))
        return msg.get("result")

    async def subscribe(self, subs: list[str | dict]) -> AsyncIterator[dict]:
        """Yields event dicts ({"event": ..., "data": ...}) until the connection drops."""
        reader, writer = await self._open()
        rid = f"aixd:sub:{next(_ids)}"
        writer.write(
            (
                json.dumps(
                    {
                        "id": rid,
                        "method": "events.subscribe",
                        "params": {"subscriptions": [s if isinstance(s, dict) else {"type": s} for s in subs]},
                    }
                )
                + "\n"
            ).encode()
        )
        await writer.drain()
        try:
            while True:
                line = await reader.readline()
                if not line:
                    return
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if msg.get("id") == rid:
                    if "error" in msg:
                        err = msg["error"] or {}
                        raise HerdrError(err.get("code", "error"), err.get("message", ""))
                    continue  # subscription ack
                yield msg
        finally:
            writer.close()

    # ---- convenience wrappers -------------------------------------------------

    async def snapshot(self) -> dict:
        r = await self.call("session.snapshot")
        return r["snapshot"]

    async def read(self, pane_id: str, source: str = "visible", lines: int | None = None, ansi: bool = False) -> str:
        p: dict[str, Any] = {
            "pane_id": pane_id,
            "source": source,
            "format": "ansi" if ansi else "text",
            "strip_ansi": not ansi,
        }
        if lines:
            p["lines"] = lines
        r = await self.call("pane.read", p)
        return r["read"]["text"]

    async def send_keys(self, pane_id: str, keys: list[str]) -> None:
        await self.call("pane.send_keys", {"pane_id": pane_id, "keys": keys})

    async def send_text(self, pane_id: str, text: str) -> None:
        await self.call("pane.send_text", {"pane_id": pane_id, "text": text})

    async def prompt(self, target: str, text: str) -> dict:
        """Bracketed-paste-aware submit (text + Enter) via herdr's agent surface."""
        return await self.call("agent.prompt", {"target": target, "text": text})

    async def create_workspace(self, cwd: str, label: str, env: dict[str, str]) -> dict:
        return await self.call("workspace.create", {"cwd": cwd, "label": label, "focus": False, "env": env})

    async def create_tab(self, workspace_id: str, cwd: str, label: str, env: dict[str, str]) -> dict:
        return await self.call(
            "tab.create", {"workspace_id": workspace_id, "cwd": cwd, "label": label, "focus": False, "env": env}
        )

    async def rename_tab(self, tab_id: str, label: str) -> None:
        await self.call("tab.rename", {"tab_id": tab_id, "label": label})

    async def move_pane_to_space(self, pane_id: str, workspace_id: str) -> dict:
        """Move a pane, with its running process, into a new tab of another space (herdr closes the space it
        leaves when that empties). The pane gets a new id: the result's `move_result.pane.pane_id`."""
        return await self.call(
            "pane.move", {"pane_id": pane_id, "destination": {"type": "new_tab", "workspace_id": workspace_id}}
        )

    async def start_agent(self, pane_id: str, kind: str, name: str, args: list[str], timeout_ms: int = 60000) -> dict:
        return await self.call(
            "agent.start",
            {"pane_id": pane_id, "kind": kind, "name": name, "args": args, "timeout_ms": timeout_ms},
            timeout=timeout_ms / 1000 + 10,
        )

    async def close_pane(self, pane_id: str) -> None:
        await self.call("pane.close", {"pane_id": pane_id})

    async def install_integration(self, target: str) -> list[str]:
        r = await self.call("integration.install", {"target": target})
        return r.get("messages", []) if isinstance(r, dict) else []
