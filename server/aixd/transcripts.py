"""Session catalogs and transcript parsers for claude / codex / agy.

Every CLI already writes a structured transcript while it runs. We read those
(never write them) to (1) list every past session, for resume, and (2) render a
rich chat view on the phone, with images, while the session itself keeps running
in its herdr pane.

Normalized event (a dict):
  k     user | assistant | thinking | tool_call | tool_result | image | title | turn_end | command
  uid   stable id within the transcript (used to de-duplicate on re-reads)
  ts    ISO timestamp when known
  text  markdown / plain text
  name  tool name (tool_call)
  input short human summary of tool input (tool_call)
  diff  unified-ish diff text (tool_call, edits)
  doc   markdown to show rendered (tool_call): a written .md file, or the plan of ExitPlanMode
  plan  the agent's step list (tool_call of TodoWrite / update_plan / update_steps):
        [{"title", "status": done|active|pending}]
  ok    bool (tool_result)
  img   {"url": "/api/blob/<sha>.<ext>", "mime": ...}
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sqlite3
import time
import urllib.parse
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

HOME = Path.home()
MAX_TEXT = 20_000
MAX_TOOL_TEXT = 4_000
MAX_IMAGE_BYTES = 25 * 1024 * 1024


@dataclass
class SessionRef:
    agent: str
    id: str
    cwd: str | None
    title: str
    updated: float  # epoch seconds
    path: str  # transcript path (jsonl)
    preview: str = ""
    extra: dict = field(default_factory=dict)

    def public(self) -> dict:
        d = asdict(self)
        d.pop("path", None)
        d.pop("extra", None)
        return d


# --------------------------------------------------------------------------- blobs


class BlobStore:
    """Content-addressed image store. Events reference images by URL, never inline."""

    EXT = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp", "image/svg+xml": "svg"}

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def put(self, data: bytes, mime: str) -> dict:
        ext = self.EXT.get(mime, "bin")
        sha = hashlib.sha256(data).hexdigest()[:40]
        p = self.root / f"{sha}.{ext}"
        if not p.exists():
            tmp = p.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(p)
        return {"url": f"/api/blob/{sha}.{ext}", "mime": mime}

    def put_b64(self, b64: str, mime: str) -> dict | None:
        try:
            return self.put(base64.b64decode(b64), mime)
        except Exception:
            return None

    def put_file(self, path: Path, mime: str | None = None) -> dict | None:
        try:
            st = path.stat()
            if not path.is_file() or st.st_size > MAX_IMAGE_BYTES:
                return None
            mime = mime or guess_image_mime(path)
            if not mime:
                return None
            return self.put(path.read_bytes(), mime)
        except OSError:
            return None

    def path_for(self, name: str) -> Path | None:
        if not re.fullmatch(r"[0-9a-f]{40}\.(png|jpg|gif|webp|svg|bin)", name):
            return None
        p = self.root / name
        return p if p.exists() else None


def guess_image_mime(path: Path) -> str | None:
    return {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif": "image/gif",
        ".webp": "image/webp",
    }.get(path.suffix.lower())


def _clip(s: str, n: int) -> str:
    return s if len(s) <= n else s[:n] + f"\n… ({len(s) - n} more characters)"


def _summarize_input(name: str, inp: Any) -> tuple[str, str | None]:
    """(one-line summary, optional diff) for a tool call's input."""
    if not isinstance(inp, dict):
        return _clip(str(inp), 300), None
    lname = name.lower()
    for key in ("command", "CommandLine", "cmd"):
        if key in inp:
            v = inp[key]
            v = " ".join(v) if isinstance(v, list) else str(v)
            return _clip(v, 600), None
    path = inp.get("file_path") or inp.get("path") or inp.get("Path") or inp.get("TargetFile") or inp.get("AbsolutePath")
    diff = None
    if "old_string" in inp and "new_string" in inp:
        diff = _mini_diff(str(inp["old_string"]), str(inp["new_string"]))
    elif lname in ("write", "write_file") and isinstance(inp.get("content") or inp.get("Content"), str):
        diff = _mini_diff("", inp.get("content") or inp.get("Content"))
    elif "edits" in inp and isinstance(inp["edits"], list):
        diff = "\n".join(
            _mini_diff(str(e.get("old_string", "")), str(e.get("new_string", ""))) for e in inp["edits"] if isinstance(e, dict)
        )
    if path:
        return str(path), diff
    for key in ("pattern", "query", "url", "prompt", "description"):
        if key in inp:
            return _clip(str(inp[key]), 300), diff
    return _clip(json.dumps(inp, ensure_ascii=False), 300), diff


_STEP_STATUS = {"completed": "done", "complete": "done", "done": "done", "in_progress": "active", "active": "active", "running": "active"}


def plan_of(name: str, inp: Any) -> list[dict] | None:
    """The agent's step list when this call writes one: [{"title", "status"}], status
    done | active | pending. claude TodoWrite {todos:[{content,status,activeForm}]},
    codex update_plan {plan:[{step,status}]}, agy update_steps {steps:[{title,status}]}."""
    if not isinstance(inp, dict):
        return None
    items = None
    lname = (name or "").lower()
    if lname == "todowrite":
        items = [(t.get("activeForm") if t.get("status") == "in_progress" and t.get("activeForm") else t.get("content"), t.get("status")) for t in inp.get("todos") or [] if isinstance(t, dict)]
    elif lname == "update_plan":
        items = [(t.get("step"), t.get("status")) for t in inp.get("plan") or [] if isinstance(t, dict)]
    elif lname == "update_steps":
        steps = inp.get("steps")
        if isinstance(steps, str):
            try:
                steps = json.loads(steps)
            except (json.JSONDecodeError, ValueError):
                steps = None
        items = [(t.get("title"), t.get("status")) for t in steps or [] if isinstance(t, dict)]
    if not items:
        return None
    return [{"title": _clip(str(t), 200), "status": _STEP_STATUS.get(str(st).lower(), "pending")} for t, st in items if t]


def plan_line(plan: list[dict]) -> str:
    """"2/5 steps · <the active one>" """
    done = sum(st["status"] == "done" for st in plan)
    cur = next((st["title"] for st in plan if st["status"] == "active"), None)
    return f"{done}/{len(plan)} steps" + (f" · {cur}" if cur else "")


MAX_DOC_TEXT = 40_000


def doc_of(name: str, inp: Any) -> str | None:
    """Markdown worth reading rendered rather than as a diff: the whole content of a
    newly written .md file (claude's plan-mode draft is one), or ExitPlanMode's plan."""
    if not isinstance(inp, dict):
        return None
    lname = (name or "").lower()
    if lname == "exitplanmode" and isinstance(inp.get("plan"), str) and inp["plan"].strip():
        return _clip(inp["plan"], MAX_DOC_TEXT)
    if lname in ("write", "write_file", "write_to_file"):
        path = str(inp.get("file_path") or inp.get("path") or inp.get("TargetFile") or "")
        body = inp.get("content") or inp.get("Content") or inp.get("CodeContent")
        if path.lower().endswith((".md", ".markdown")) and isinstance(body, str) and body.strip():
            return _clip(body, MAX_DOC_TEXT)
    return None


def _mini_diff(old: str, new: str) -> str:
    out = [f"- {line}" for line in old.splitlines()] + [f"+ {line}" for line in new.splitlines()]
    return _clip("\n".join(out), MAX_TOOL_TEXT)


# --------------------------------------------------------------------------- base


class Store:
    agent = ""

    def __init__(self, blobs: BlobStore):
        self.blobs = blobs
        self._meta_cache: dict[str, tuple[tuple[float, int], SessionRef | None]] = {}

    def list(self) -> list[SessionRef]:
        raise NotImplementedError

    def find(self, sid: str) -> SessionRef | None:
        for s in self.list():
            if s.id == sid:
                return s
        return None

    def parse_lines(self, lines: Iterable[str], start_index: int) -> list[dict]:
        raise NotImplementedError

    # Incremental reader: returns (events, new_offset, new_line_index)
    def read_from(self, path: str, offset: int = 0, line_index: int = 0) -> tuple[list[dict], int, int]:
        try:
            with open(path, "rb") as f:
                f.seek(offset)
                data = f.read()
        except OSError:
            return [], offset, line_index
        end = data.rfind(b"\n")
        if end < 0:
            return [], offset, line_index
        chunk = data[: end + 1]
        lines = chunk.decode("utf-8", "replace").splitlines()
        events = self.parse_lines(lines, line_index)
        return events, offset + len(chunk), line_index + len(lines)

    def _cached(self, path: Path, build: Callable[[Path], SessionRef | None]) -> SessionRef | None:
        try:
            st = path.stat()
        except OSError:
            return None
        key = (st.st_mtime, st.st_size)
        hit = self._meta_cache.get(str(path))
        if hit and hit[0] == key:
            return hit[1]
        ref = build(path)
        if ref:
            ref.updated = st.st_mtime
        self._meta_cache[str(path)] = (key, ref)
        return ref


def _read_head_tail(path: Path, head: int = 256 * 1024, tail: int = 512 * 1024) -> tuple[list[str], list[str]]:
    with open(path, "rb") as f:
        h = f.read(head)
        size = f.seek(0, 2)
        t = b""
        if size > head:
            f.seek(max(head, size - tail))
            t = f.read()
    hl = h.decode("utf-8", "replace").splitlines()
    if size > head and hl:
        hl = hl[:-1]  # last head line may be cut
    tl = t.decode("utf-8", "replace").splitlines()[1:] if t else []
    return hl, tl


def _jl(line: str) -> dict | None:
    try:
        o = json.loads(line)
        return o if isinstance(o, dict) else None
    except (json.JSONDecodeError, ValueError):
        return None


# --------------------------------------------------------------------------- claude

_CMD_RE = re.compile(r"<command-name>(.*?)</command-name>", re.S)
_CMD_ARGS_RE = re.compile(r"<command-args>(.*?)</command-args>", re.S)


def _compact_label(meta: dict) -> str:
    """ "Conversation compacted · auto · 209k → 17k tokens" """
    parts = ["Conversation compacted"]
    if meta.get("trigger"):
        parts.append(str(meta["trigger"]))
    pre, post = meta.get("preTokens"), meta.get("postTokens")
    if isinstance(pre, int) and isinstance(post, int):
        parts.append(f"{round(pre / 1000)}k → {round(post / 1000)}k tokens")
    return " · ".join(parts)


class ClaudeStore(Store):
    agent = "claude"

    def __init__(self, blobs: BlobStore, root: Path | None = None):
        super().__init__(blobs)
        self.root = root or HOME / ".claude" / "projects"

    def list(self) -> list[SessionRef]:
        out = []
        if not self.root.is_dir():
            return out
        for proj in self.root.iterdir():
            if not proj.is_dir():
                continue
            for f in proj.glob("*.jsonl"):
                ref = self._cached(f, self._meta)
                if ref:
                    out.append(ref)
        return out

    def find(self, sid: str) -> SessionRef | None:
        if not re.fullmatch(r"[0-9a-fA-F-]{8,64}", sid):
            return None
        for f in self.root.glob(f"*/{sid}.jsonl"):
            return self._cached(f, self._meta)
        return None

    def _meta(self, path: Path) -> SessionRef | None:
        try:
            head, tail = _read_head_tail(path)
        except OSError:
            return None
        cwd = None
        first = ""
        title = ""
        for line in head:
            o = _jl(line)
            if not o:
                continue
            if not cwd and o.get("cwd"):
                cwd = o["cwd"]
            if o.get("type") == "ai-title" and o.get("aiTitle"):
                title = o["aiTitle"]
            if o.get("type") == "summary" and o.get("summary") and not title:
                title = o["summary"]
            if not first and o.get("type") == "user" and not o.get("isMeta") and not o.get("isSidechain"):
                c = (o.get("message") or {}).get("content")
                if isinstance(c, str) and not c.startswith("<"):
                    first = c
                elif isinstance(c, list):
                    for b in c:
                        if isinstance(b, dict) and b.get("type") == "text" and not b.get("text", "").startswith("<"):
                            first = b["text"]
                            break
        for line in tail:
            if '"ai-title"' in line:
                o = _jl(line)
                if o and o.get("aiTitle"):
                    title = o["aiTitle"]
            if not cwd and '"cwd"' in line:
                o = _jl(line)
                if o and o.get("cwd"):
                    cwd = o["cwd"]
        if not first and not title:
            return None  # empty / metadata-only file
        return SessionRef(
            agent="claude",
            id=path.stem,
            cwd=cwd,
            title=title or _clip(first.strip().splitlines()[0] if first.strip() else "(untitled)", 80),
            updated=0,
            path=str(path),
            preview=_clip(first.strip(), 200),
        )

    def parse_lines(self, lines: Iterable[str], start_index: int) -> list[dict]:
        out: list[dict] = []
        for i, line in enumerate(lines, start_index):
            o = _jl(line)
            if not o or o.get("isSidechain"):
                continue
            t = o.get("type")
            uid = o.get("uuid") or f"L{i}"
            ts = o.get("timestamp")
            if t == "ai-title" and o.get("aiTitle"):
                out.append({"k": "title", "uid": f"title{i}", "text": o["aiTitle"]})
            elif t == "system" and o.get("subtype") == "turn_duration":
                out.append({"k": "turn_end", "uid": uid, "ts": ts, "ms": o.get("durationMs")})
            elif t == "system" and o.get("subtype") == "compact_boundary":
                out.append({"k": "compact", "uid": uid, "ts": ts, "text": _compact_label(o.get("compactMetadata") or {})})
            elif t == "user" and o.get("isCompactSummary"):
                # written as a user message, but it's the CLI's own summary of the earlier conversation
                c = (o.get("message") or {}).get("content")
                if isinstance(c, list):
                    c = "\n".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text")
                text = re.sub(r"<system-reminder>.*?</system-reminder>\s*", "", c or "", flags=re.S).strip()
                if text:
                    out.append({"k": "compact_summary", "uid": uid, "ts": ts, "text": _clip(text, MAX_TEXT)})
            elif t == "user" and not o.get("isMeta"):
                self._user(o, uid, ts, out)
            elif t == "assistant":
                content = (o.get("message") or {}).get("content") or []
                for j, b in enumerate(content if isinstance(content, list) else []):
                    if not isinstance(b, dict):
                        continue
                    bt = b.get("type")
                    if bt == "text" and b.get("text", "").strip():
                        out.append({"k": "assistant", "uid": f"{uid}:{j}", "ts": ts, "text": _clip(b["text"], MAX_TEXT)})
                    elif bt == "thinking" and b.get("thinking", "").strip():
                        out.append({"k": "thinking", "uid": f"{uid}:{j}", "ts": ts, "text": _clip(b["thinking"], MAX_TEXT)})
                    elif bt == "tool_use":
                        summary, diff = _summarize_input(b.get("name", ""), b.get("input"))
                        ev = {"k": "tool_call", "uid": f"{uid}:{j}", "ts": ts, "id": b.get("id"), "name": b.get("name"), "input": summary}
                        if diff:
                            ev["diff"] = diff
                        doc = doc_of(b.get("name", ""), b.get("input"))
                        if doc:
                            ev["doc"] = doc
                            ev.pop("diff", None)
                        plan = plan_of(b.get("name", ""), b.get("input"))
                        if plan:
                            ev["plan"], ev["input"] = plan, plan_line(plan)
                        out.append(ev)
        return out

    def _user(self, o: dict, uid: str, ts: str | None, out: list[dict]) -> None:
        content = (o.get("message") or {}).get("content")
        if isinstance(content, str):
            m = _CMD_RE.search(content)
            if m:
                args = _CMD_ARGS_RE.search(content)
                out.append({"k": "command", "uid": uid, "ts": ts, "text": (m.group(1) + " " + (args.group(1) if args else "")).strip()})
            elif content.startswith("<local-command-stdout>") or content.startswith("<local-command-stderr>"):
                body = re.sub(r"</?local-command-std(out|err)>", "", content)
                body = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", body).strip()
                if body:
                    out.append({"k": "command_output", "uid": uid, "ts": ts, "text": _clip(body, MAX_TOOL_TEXT)})
            elif content.startswith("<"):
                return
            elif content.strip():
                out.append({"k": "user", "uid": uid, "ts": ts, "text": _clip(content, MAX_TEXT)})
            return
        if not isinstance(content, list):
            return
        for j, b in enumerate(content):
            if not isinstance(b, dict):
                continue
            bt = b.get("type")
            if bt == "text" and b.get("text", "").strip() and not b["text"].startswith("<"):
                out.append({"k": "user", "uid": f"{uid}:{j}", "ts": ts, "text": _clip(b["text"], MAX_TEXT)})
            elif bt == "image":
                img = self._image(b)
                if img:
                    out.append({"k": "image", "uid": f"{uid}:{j}", "ts": ts, "img": img, "from": "user"})
            elif bt == "tool_result":
                inner = b.get("content")
                texts = []
                if isinstance(inner, str):
                    texts.append(inner)
                elif isinstance(inner, list):
                    for x, ib in enumerate(inner):
                        if not isinstance(ib, dict):
                            continue
                        if ib.get("type") == "text":
                            texts.append(ib.get("text", ""))
                        elif ib.get("type") == "image":
                            img = self._image(ib)
                            if img:
                                out.append({"k": "image", "uid": f"{uid}:{j}:{x}", "ts": ts, "img": img, "from": "tool", "tool_id": b.get("tool_use_id")})
                out.append(
                    {
                        "k": "tool_result",
                        "uid": f"{uid}:{j}",
                        "ts": ts,
                        "id": b.get("tool_use_id"),
                        "ok": not b.get("is_error", False),
                        "text": _clip("\n".join(texts), MAX_TOOL_TEXT),
                    }
                )

    def _image(self, b: dict) -> dict | None:
        src = b.get("source") or {}
        if src.get("type") == "base64" or "data" in src:
            return self.blobs.put_b64(src.get("data", ""), src.get("media_type", "image/png"))
        return None


# --------------------------------------------------------------------------- codex


class CodexStore(Store):
    agent = "codex"

    def __init__(self, blobs: BlobStore, root: Path | None = None):
        super().__init__(blobs)
        self.root = root or HOME / ".codex"

    def _files(self) -> Iterable[Path]:
        for sub in ("sessions", "archived_sessions"):
            d = self.root / sub
            if d.is_dir():
                yield from d.rglob("rollout-*.jsonl")

    def list(self) -> list[SessionRef]:
        out = []
        for f in self._files():
            ref = self._cached(f, self._meta)
            if ref:
                out.append(ref)
        return out

    def find(self, sid: str) -> SessionRef | None:
        if not re.fullmatch(r"[0-9a-zA-Z-]{8,64}", sid):
            return None
        for f in self._files():
            if f.stem.endswith(sid):
                return self._cached(f, self._meta)
        for s in self.list():
            if s.id == sid:
                return s
        return None

    def _meta(self, path: Path) -> SessionRef | None:
        try:
            head, _ = _read_head_tail(path, head=128 * 1024, tail=0)
        except OSError:
            return None
        sid = cwd = None
        first = ""
        for line in head:
            o = _jl(line)
            if not o:
                continue
            p = o.get("payload") or {}
            if o.get("type") == "session_meta":
                sid = p.get("id") or sid
                cwd = p.get("cwd") or cwd
            elif not first and o.get("type") == "response_item" and p.get("type") == "message" and p.get("role") == "user":
                for c in p.get("content") or []:
                    tx = c.get("text", "") if isinstance(c, dict) else ""
                    if tx.strip() and not tx.lstrip().startswith("<"):
                        first = tx
                        break
            elif not first and o.get("type") == "event_msg" and p.get("type") == "user_message":
                first = p.get("message", "") or first
        if not sid:
            m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$", path.stem)
            sid = m.group(1) if m else None
        if not sid:
            return None
        title = first.strip().splitlines()[0] if first.strip() else "(untitled)"
        return SessionRef("codex", sid, cwd, _clip(title, 80), 0, str(path), _clip(first.strip(), 200))

    def parse_lines(self, lines: Iterable[str], start_index: int) -> list[dict]:
        out: list[dict] = []
        for i, line in enumerate(lines, start_index):
            o = _jl(line)
            if not o:
                continue
            ts = o.get("timestamp")
            p = o.get("payload") or {}
            uid = f"L{i}"
            t, pt = o.get("type"), p.get("type")
            if t == "response_item":
                if pt == "message":
                    role = p.get("role")
                    for j, c in enumerate(p.get("content") or []):
                        if not isinstance(c, dict):
                            continue
                        ct = c.get("type")
                        if ct in ("input_text", "output_text", "text"):
                            tx = c.get("text", "")
                            if not tx.strip() or (role == "user" and tx.lstrip().startswith("<")):
                                continue
                            out.append({"k": "user" if role == "user" else "assistant", "uid": f"{uid}:{j}", "ts": ts, "text": _clip(tx, MAX_TEXT)})
                        elif ct == "input_image":
                            img = self._data_url(c.get("image_url", ""))
                            if img:
                                out.append({"k": "image", "uid": f"{uid}:{j}", "ts": ts, "img": img, "from": role})
                elif pt == "reasoning":
                    parts = [s.get("text", "") for s in p.get("summary") or [] if isinstance(s, dict)]
                    if any(x.strip() for x in parts):
                        out.append({"k": "thinking", "uid": uid, "ts": ts, "text": _clip("\n\n".join(parts), MAX_TEXT)})
                elif pt in ("function_call", "custom_tool_call", "local_shell_call"):
                    name = p.get("name") or ("shell" if pt == "local_shell_call" else "tool")
                    raw = p.get("arguments") if pt == "function_call" else p.get("input") if pt == "custom_tool_call" else (p.get("action") or {})
                    args: Any = raw
                    if isinstance(raw, str):
                        try:
                            args = json.loads(raw)
                        except (json.JSONDecodeError, ValueError):
                            args = raw
                    diff = None
                    if name == "apply_patch" and isinstance(args, str):
                        summary, diff = "apply_patch", _clip(args, MAX_TOOL_TEXT)
                    else:
                        summary, diff = _summarize_input(name, args)
                    ev = {"k": "tool_call", "uid": uid, "ts": ts, "id": p.get("call_id"), "name": name, "input": summary}
                    if diff:
                        ev["diff"] = diff
                    doc = doc_of(name, args)
                    if doc:
                        ev["doc"] = doc
                        ev.pop("diff", None)
                    plan = plan_of(name, args)
                    if plan:
                        ev["plan"], ev["input"] = plan, plan_line(plan)
                    out.append(ev)
                elif pt in ("function_call_output", "custom_tool_call_output"):
                    outp = p.get("output")
                    ok = True
                    if isinstance(outp, str):
                        try:
                            j = json.loads(outp)
                            if isinstance(j, dict):
                                ok = (j.get("metadata") or {}).get("exit_code", 0) == 0
                                outp = j.get("output", outp)
                        except (json.JSONDecodeError, ValueError):
                            pass
                    elif isinstance(outp, dict):
                        ok = outp.get("success", True) is not False
                        outp = outp.get("content", "")
                    out.append({"k": "tool_result", "uid": uid, "ts": ts, "id": p.get("call_id"), "ok": ok, "text": _clip(str(outp), MAX_TOOL_TEXT)})
            elif t == "event_msg":
                if pt in ("task_complete", "turn_complete"):
                    out.append({"k": "turn_end", "uid": uid, "ts": ts})
                elif pt == "view_image_tool_call" and p.get("path"):
                    img = self.blobs.put_file(Path(p["path"]))
                    if img:
                        out.append({"k": "image", "uid": uid, "ts": ts, "img": img, "from": "tool"})
                elif pt == "user_message":
                    for j, im in enumerate(p.get("images") or []):
                        img = self._data_url(im) if isinstance(im, str) else None
                        if img:
                            out.append({"k": "image", "uid": f"{uid}:{j}", "ts": ts, "img": img, "from": "user"})
        return out

    def _data_url(self, url: str) -> dict | None:
        m = re.match(r"data:(image/[a-z+]+);base64,(.*)", url or "", re.S)
        if not m:
            return None
        return self.blobs.put_b64(m.group(2), m.group(1))


# --------------------------------------------------------------------------- agy

_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
_TS_LINE = re.compile(r"^(Created At|Completed At): .*$", re.M)


class AgyStore(Store):
    agent = "agy"

    def __init__(self, blobs: BlobStore, root: Path | None = None):
        super().__init__(blobs)
        self.root = root or HOME / ".gemini" / "antigravity-cli"
        self._list_cache: tuple[float, list[SessionRef]] | None = None

    def transcript_path(self, sid: str) -> Path:
        return self.root / "brain" / sid / ".system_generated" / "logs" / "transcript.jsonl"

    def list(self) -> list[SessionRef]:
        db = self.root / "conversation_summaries.db"
        now = time.time()
        if self._list_cache and now - self._list_cache[0] < 2:
            return self._list_cache[1]
        out: list[SessionRef] = []
        rows = []
        if db.exists():
            try:
                con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
                try:
                    rows = con.execute(
                        "select conversation_id, title, preview, last_modified_time, workspace_uris, nesting_depth "
                        "from conversation_summaries"
                    ).fetchall()
                finally:
                    con.close()
            except sqlite3.Error:
                rows = []
        seen = set()
        for cid, title, preview, mtime, uris, depth in rows:
            if depth:  # sub-agent conversations
                continue
            tp = self.transcript_path(cid)
            seen.add(cid)
            out.append(
                SessionRef(
                    "agy",
                    cid,
                    _first_dir_uri(uris),
                    title or _clip(preview or "(untitled)", 80),
                    _parse_time(mtime) or (tp.stat().st_mtime if tp.exists() else 0),
                    str(tp),
                    _clip(preview or "", 200),
                )
            )
        # Conversations not (yet) summarized: fall back to the brain dir.
        brain = self.root / "brain"
        if brain.is_dir():
            for d in brain.iterdir():
                if d.name in seen or not re.fullmatch(r"[0-9a-f-]{36}", d.name):
                    continue
                tp = self.transcript_path(d.name)
                if tp.exists():
                    ref = self._cached(tp, lambda p, cid=d.name: self._meta_from_transcript(cid, p))
                    if ref:
                        out.append(ref)
        self._list_cache = (now, out)
        return out

    def _meta_from_transcript(self, cid: str, path: Path) -> SessionRef | None:
        first = ""
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    o = _jl(line)
                    if o and o.get("type") == "USER_INPUT":
                        m = _REQ_RE.search(o.get("content", ""))
                        first = (m.group(1) if m else o.get("content", "")).strip()
                        break
        except OSError:
            return None
        cwd = _agy_cwd_from_db(self.root / "conversations" / f"{cid}.db")
        return SessionRef("agy", cid, cwd, _clip(first.splitlines()[0] if first else "(untitled)", 80), 0, str(path), _clip(first, 200))

    def find(self, sid: str) -> SessionRef | None:
        for s in self.list():
            if s.id == sid:
                return s
        return None

    def parse_lines(self, lines: Iterable[str], start_index: int) -> list[dict]:
        out: list[dict] = []
        for i, line in enumerate(lines, start_index):
            o = _jl(line)
            if not o:
                continue
            t = o.get("type")
            ts = o.get("created_at")
            uid = f"S{o.get('step_index', i)}"
            if t == "USER_INPUT":
                c = o.get("content", "")
                m = _REQ_RE.search(c)
                text = (m.group(1) if m else c).strip()
                if text:
                    out.append({"k": "user", "uid": uid, "ts": ts, "text": _clip(text, MAX_TEXT)})
            elif t == "PLANNER_RESPONSE":
                if (o.get("thinking") or "").strip():
                    out.append({"k": "thinking", "uid": uid + ":t", "ts": ts, "text": _clip(o["thinking"], MAX_TEXT)})
                if (o.get("content") or "").strip():
                    out.append({"k": "assistant", "uid": uid + ":c", "ts": ts, "text": _clip(_agy_links(o["content"]), MAX_TEXT)})
                for j, tc in enumerate(o.get("tool_calls") or []):
                    args = {}
                    for k, v in (tc.get("args") or {}).items():
                        try:
                            args[k] = json.loads(v) if isinstance(v, str) else v
                        except (json.JSONDecodeError, ValueError):
                            args[k] = v
                    summary, diff = _summarize_input(tc.get("name", ""), args)
                    ev = {"k": "tool_call", "uid": f"{uid}:tc{j}", "ts": ts, "name": tc.get("name"), "input": summary}
                    if diff:
                        ev["diff"] = diff
                    doc = doc_of(tc.get("name", ""), args)
                    if doc:
                        ev["doc"] = doc
                        ev.pop("diff", None)
                    plan = plan_of(tc.get("name", ""), args)
                    if plan:
                        ev["plan"], ev["input"] = plan, plan_line(plan)
                    out.append(ev)
            elif t in ("GENERIC", "TOOL_RESULT", "COMMAND_STATUS"):
                c = _TS_LINE.sub("", o.get("content") or "").strip()
                failed = bool(re.search(r"(?i)\b(failed|error)\b", c[:200])) and "exited with code 0" not in c
                if c:
                    out.append({"k": "tool_result", "uid": uid, "ts": ts, "ok": not failed, "text": _clip(c, MAX_TOOL_TEXT)})
                for j, m in enumerate(o.get("media") or []):
                    uri = m.get("uri", "")
                    if uri.startswith("file://"):
                        p = Path(urllib.parse.unquote(uri[7:]))
                        # only files inside agy's own data dir (its media captures)
                        if _is_within(p, self.root):
                            img = self.blobs.put_file(p, m.get("mime_type"))
                            if img:
                                out.append({"k": "image", "uid": f"{uid}:m{j}", "ts": ts, "img": img, "from": "tool"})
        return out


def _agy_links(s: str) -> str:
    # agy writes [name](file:///abs/path); keep the name, show path relative-looking
    return re.sub(r"\]\(file://([^)]+)\)", lambda m: "](" + urllib.parse.unquote(m.group(1)) + ")", s)


def _first_dir_uri(uris: str) -> str | None:
    try:
        lst = json.loads(uris or "[]")
    except (json.JSONDecodeError, ValueError):
        return None
    for u in lst:
        if isinstance(u, str) and u.startswith("file://"):
            return urllib.parse.unquote(u[7:])
    return None


def _agy_cwd_from_db(db: Path) -> str | None:
    """Workspace URI is a length-prefixed protobuf string inside trajectory_metadata_blob."""
    if not db.exists():
        return None
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
        try:
            rows = con.execute("select data from trajectory_metadata_blob").fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    for (blob,) in rows:
        if not blob:
            continue
        i = blob.find(b"file://")
        while i >= 0:
            for n_len in (1, 2):
                if i - n_len < 0:
                    continue
                lb = blob[i - n_len : i]
                if n_len == 1 and lb[0] < 0x80:
                    ln = lb[0]
                elif n_len == 2 and lb[0] & 0x80 and lb[1] < 0x80:
                    ln = (lb[0] & 0x7F) | (lb[1] << 7)
                else:
                    continue
                cand = blob[i : i + ln]
                try:
                    path = urllib.parse.unquote(cand.decode("utf-8")[7:])
                except UnicodeDecodeError:
                    continue
                if os.path.isdir(path):
                    return path
            i = blob.find(b"file://", i + 1)
    return None


def _parse_time(s: Any) -> float | None:
    if not isinstance(s, str):
        return None
    from datetime import datetime

    m = re.match(r"(\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d)(\.\d+)?([+-]\d\d:\d\d|Z)?", s)
    if not m:
        return None
    frac = (m.group(2) or "")[:7]
    tz = m.group(3) or "+00:00"
    tz = "+00:00" if tz == "Z" else tz
    try:
        return datetime.fromisoformat(m.group(1).replace(" ", "T") + frac + tz).timestamp()
    except ValueError:
        return None


def _is_within(p: Path, root: Path) -> bool:
    try:
        p.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


# --------------------------------------------------------------------------- catalog


class Catalog:
    def __init__(self, blobs: BlobStore, stores: dict[str, Store] | None = None):
        self.stores: dict[str, Store] = stores or {
            "claude": ClaudeStore(blobs),
            "codex": CodexStore(blobs),
            "agy": AgyStore(blobs),
        }

    def list(self, agent: str | None = None) -> list[SessionRef]:
        out: list[SessionRef] = []
        for name, st in self.stores.items():
            if agent and agent != name:
                continue
            try:
                out.extend(st.list())
            except Exception:  # a broken store must not take the others down
                import logging

                logging.getLogger("aixd.catalog").exception("listing %s failed", name)
        out.sort(key=lambda s: s.updated, reverse=True)
        return out

    def find(self, agent: str, sid: str) -> SessionRef | None:
        st = self.stores.get(agent)
        return st.find(sid) if st else None

    def newest_in(self, agent: str, cwd: str, since: float) -> SessionRef | None:
        """The most recent session of `agent` in `cwd` touched after `since` (for id discovery)."""
        best = None
        rcwd = os.path.realpath(cwd)
        for s in self.list(agent):
            if s.updated < since or not s.cwd:
                continue
            if os.path.realpath(s.cwd) != rcwd:
                continue
            if best is None or s.updated > best.updated:
                best = s
        return best
