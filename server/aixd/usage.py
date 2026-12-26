"""Plan usage (5-hour / weekly windows, extra credits) and per-session context fill.

Sources, all read-only:
  claude  GET https://api.anthropic.com/api/oauth/usage with Claude Code's own OAuth token
          (~/.claude/.credentials.json). We never refresh that token: Claude Code owns it,
          and a refresh would rotate it under Claude Code's feet. An expired token just
          means "stale until Claude Code runs again".
  codex   the `rate_limits` Codex writes into its rollout files with every token_count
          event (so it is as fresh as your last Codex turn).
  agy     `agy usage --json` (Antigravity's own quota command).

Context fill per session comes from the transcripts each CLI already writes:
  claude  usage of the last main-chain assistant message
  codex   last token_count event (last_token_usage vs model_context_window)
  agy     the last generation record in conversations/<id>.db (tokens used vs window)

Normalized usage, per agent:
  {"agent", "label", "ok", "error", "updated", "stale",
   "groups": [{"name", "bars": [{"window": "5h"|"7d"|..., "label", "used": 0-100,
                                 "resets_at": epoch|None, "disabled": bool}]}],
   "credits": {"used", "limit", "currency", "enabled", "text", "note"} | None}
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sqlite3
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterable

log = logging.getLogger("aixd.usage")

HOME = Path.home()
CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
LABELS = {"claude": "Claude", "codex": "Codex", "agy": "Antigravity"}
CURRENCY = {"EUR": "€", "USD": "$", "GBP": "£", "JPY": "¥"}


def _epoch(v: Any) -> float | None:
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return float(v) / (1000 if v > 1e12 else 1)
    try:
        from datetime import datetime

        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _window_name(minutes: Any) -> tuple[str, str]:
    try:
        m = int(minutes)
    except (TypeError, ValueError):
        return "?", "Limit"
    if m == 300:
        return "5h", "5-hour"
    if m == 10080:
        return "7d", "Weekly"
    if m % 1440 == 0:
        return f"{m // 1440}d", f"{m // 1440}-day"
    if m % 60 == 0:
        return f"{m // 60}h", f"{m // 60}-hour"
    return f"{m}m", f"{m}-min"


def _money(minor: float, places: int, currency: str) -> str:
    sym = CURRENCY.get(currency.upper(), currency.upper() + " ")
    return f"{sym}{minor / (10 ** places):.{places}f}"


# --------------------------------------------------------------------------- parsers


def parse_claude(d: dict) -> dict:
    bars = []
    for key, win, label in (
        ("five_hour", "5h", "5-hour"),
        ("seven_day", "7d", "Weekly"),
        ("seven_day_opus", "7d", "Weekly Opus"),
        ("seven_day_sonnet", "7d", "Weekly Sonnet"),
    ):
        b = d.get(key)
        if not isinstance(b, dict):
            continue
        used = b.get("utilization_precise", b.get("utilization"))
        if used is None:
            continue
        bars.append({"window": win, "label": label, "used": float(used), "resets_at": _epoch(b.get("resets_at")), "disabled": False})
    credits = None
    x = d.get("extra_usage")
    if isinstance(x, dict) and x.get("monthly_limit") is not None:
        places = int(x.get("decimal_places") or 2)
        cur = str(x.get("currency") or "USD")
        used, limit = float(x.get("used_credits") or 0), float(x.get("monthly_limit") or 0)
        reason = x.get("disabled_reason")
        credits = {
            "used": used / 10**places,
            "limit": limit / 10**places,
            "currency": cur,
            "enabled": bool(x.get("is_enabled")),
            "text": f"{_money(used, places, cur)} / {_money(limit, places, cur)}",
            "note": (str(reason).replace("_", " ") if reason else ("on" if x.get("is_enabled") else "off")),
        }
    return {"groups": [{"name": "", "bars": bars}], "credits": credits}


def parse_codex(rl: dict) -> dict:
    bars = []
    for key in ("primary", "secondary"):
        b = rl.get(key)
        if not isinstance(b, dict) or b.get("used_percent") is None:
            continue
        win, label = _window_name(b.get("window_minutes"))
        reset = _epoch(b.get("resets_at"))
        if reset is None and b.get("resets_in_seconds") is not None:
            reset = time.time() + float(b["resets_in_seconds"])
        bars.append({"window": win, "label": label, "used": float(b["used_percent"]), "resets_at": reset, "disabled": False})
    credits = None
    c = rl.get("credits")
    if isinstance(c, dict) and (c.get("has_credits") or c.get("unlimited") or c.get("balance") not in (None, "", "0")):
        bal = c.get("balance")
        text = "unlimited" if c.get("unlimited") else f"{bal} left" if bal not in (None, "") else "available"
        credits = {"used": None, "limit": None, "currency": "", "enabled": True, "text": text, "note": ""}
    return {"groups": [{"name": "", "bars": bars}], "credits": credits}


def parse_agy(d: dict) -> dict:
    data = ((d.get("command") or {}).get("data")) or d
    groups = []
    for g in data.get("groups") or []:
        bars = []
        for b in g.get("buckets") or []:
            w = str(b.get("window") or "")
            win = {"weekly": "7d", "5h": "5h"}.get(w, w or "?")
            label = {"7d": "Weekly", "5h": "5-hour"}.get(win, b.get("name") or win)
            rem = b.get("remaining_fraction")
            used = 100.0 * (1.0 - float(rem)) if rem is not None else 0.0
            bars.append({"window": win, "label": label, "used": round(used, 1), "resets_at": _epoch(b.get("reset_time")), "disabled": bool(b.get("disabled"))})
        bars.sort(key=lambda b: 0 if b["window"] == "5h" else 1)
        groups.append({"name": _agy_group_name(str(g.get("name") or "")), "bars": bars})
    return {"groups": groups, "credits": None}


def _agy_group_name(n: str) -> str:
    n = re.sub(r"\s+models?$", "", n.strip(), flags=re.I)
    return {"Claude and GPT": "Claude/GPT"}.get(n, n)


# --------------------------------------------------------------------------- context


def claude_window(model: str | None, used: int, override: int | None = None) -> int:
    if override:
        return int(override)
    m = (model or "").lower()
    win = 200_000
    if "[1m]" in m or re.search(r"claude-(opus|sonnet)-(5|[6-9])", m):
        win = 1_000_000
    return 1_000_000 if used > win else win


def claude_context(lines: Iterable[str], override: int | None = None) -> dict | None:
    last = None
    for line in lines:
        if '"usage"' not in line or '"assistant"' not in line:
            continue
        try:
            o = json.loads(line)
        except json.JSONDecodeError:
            continue
        if o.get("type") != "assistant" or o.get("isSidechain"):
            continue
        m = o.get("message") or {}
        u = m.get("usage")
        if not isinstance(u, dict) or m.get("model") == "<synthetic>":
            continue
        last = (m.get("model"), u)
    if not last:
        return None
    model, u = last
    used = int(u.get("input_tokens") or 0) + int(u.get("cache_read_input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0)
    if used <= 0:
        return None
    return _ctx(used, claude_window(model, used, override), model)


def codex_context(lines: Iterable[str]) -> dict | None:
    last = None
    model = None
    for line in lines:
        if '"token_count"' not in line and '"turn_context"' not in line:
            continue
        try:
            o = json.loads(line)
        except json.JSONDecodeError:
            continue
        p = o.get("payload") or {}
        if o.get("type") == "turn_context" and p.get("model"):
            model = p["model"]
        info = p.get("info") if p.get("type") == "token_count" else None
        if isinstance(info, dict) and info.get("model_context_window"):
            last = info
    if not last:
        return None
    lt = last.get("last_token_usage") or {}
    used = int(lt.get("total_tokens") or (int(lt.get("input_tokens") or 0) + int(lt.get("output_tokens") or 0)))
    return _ctx(used, int(last["model_context_window"]), model) if used > 0 else None


def codex_rate_limits(lines: Iterable[str]) -> tuple[dict, float | None] | None:
    found = None
    for line in lines:
        if '"rate_limits"' not in line:
            continue
        try:
            o = json.loads(line)
        except json.JSONDecodeError:
            continue
        p = o.get("payload") or {}
        rl = p.get("rate_limits")
        if p.get("type") == "token_count" and isinstance(rl, dict) and (rl.get("primary") or rl.get("secondary")):
            found = (rl, _epoch(o.get("timestamp")))
    return found


def agy_context(db: Path) -> dict | None:
    """Last generation's (used, window) from an agy conversation db.

    gen_metadata.data is a protobuf: field 1 (generation info) → field 9 → field 10 holds
    {1: tokens in the context, 4: context window}; field 1 → 21 is the model's display
    name ("Gemini Neon (High)"). Decoded by hand (no schema shipped)."""
    if not db.exists():
        return None
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1)
        try:
            rows = con.execute("select data from gen_metadata order by idx desc limit 8").fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    for (data,) in rows:
        if not data:
            continue
        info = _pb_first(bytes(data), 1)
        rec = _pb_first(_pb_first(info, 9) or b"", 10) if info else None
        if not rec:
            continue
        f = _pb_varints(rec)
        used, win = f.get(1), f.get(4)
        if used and win:
            name = _pb_first(info, 21) or _pb_first(info, 19)
            return _ctx(used, win, name.decode("utf-8", "replace") if name else None)
    return None


def _ctx(used: int, window: int, model: str | None = None) -> dict:
    d = {"used": used, "max": window, "pct": round(min(100.0, 100.0 * used / window), 1) if window else 0.0}
    if model:
        d["model"] = model  # the model the session is on now (its last turn's)
    return d


def _pb_iter(b: bytes):
    i, n = 0, len(b)
    while i < n:
        key, i = _uvarint(b, i)
        f, t = key >> 3, key & 7
        if t == 0:
            v, i = _uvarint(b, i)
        elif t == 1:
            v, i = b[i : i + 8], i + 8
        elif t == 5:
            v, i = b[i : i + 4], i + 4
        elif t == 2:
            ln, i = _uvarint(b, i)
            v, i = b[i : i + ln], i + ln
        else:
            return
        if i > n:
            return
        yield f, t, v


def _uvarint(b: bytes, i: int) -> tuple[int, int]:
    r = s = 0
    while True:
        if i >= len(b):
            raise IndexError
        c = b[i]
        i += 1
        r |= (c & 0x7F) << s
        s += 7
        if c < 0x80:
            return r, i


def _pb_first(b: bytes, field: int) -> bytes | None:
    try:
        for f, t, v in _pb_iter(b):
            if f == field and t == 2:
                return v
    except IndexError:
        pass
    return None


def _pb_varints(b: bytes) -> dict[int, int]:
    out: dict[int, int] = {}
    try:
        for f, t, v in _pb_iter(b):
            if t == 0:
                out.setdefault(f, v)
    except IndexError:
        pass
    return out


def tail_lines(path: Path, nbytes: int = 1024 * 1024) -> list[str]:
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - nbytes))
            data = f.read()
    except OSError:
        return []
    lines = data.decode("utf-8", errors="replace").splitlines()
    return lines[1:] if size > nbytes else lines


class ContextMeter:
    """Context fill for a session, recomputed only when its transcript changes."""

    def __init__(self, cfg_agents: dict[str, dict]):
        self.agents = cfg_agents
        self._cache: dict[str, tuple[tuple, dict | None]] = {}

    def measure(self, agent: str, path: str | Path | None) -> dict | None:
        if not path:
            return None
        p = Path(path)
        if agent == "agy":
            # brain/<id>/.system_generated/logs/transcript.jsonl -> conversations/<id>.db
            p = p.parents[4] / "conversations" / f"{p.parents[2].name}.db" if p.name == "transcript.jsonl" else p
            stamp_files = [p, p.with_name(p.name + "-wal")]
        else:
            stamp_files = [p]
        stamp = tuple((s.st_mtime_ns, s.st_size) if (s := _stat(f)) else None for f in stamp_files)
        hit = self._cache.get(str(p))
        if hit and hit[0] == stamp:
            return hit[1]
        if agent == "claude":
            v = claude_context(tail_lines(p), (self.agents.get("claude") or {}).get("context_window"))
        elif agent == "codex":
            v = codex_context(tail_lines(p))
        elif agent == "agy":
            v = agy_context(p)
        else:
            v = None
        self._cache[str(p)] = (stamp, v)
        return v


def _stat(p: Path):
    try:
        return p.stat()
    except OSError:
        return None


# --------------------------------------------------------------------------- fetchers


def fetch_claude(creds: Path | None = None, timeout: float = 10) -> dict:
    creds = creds or HOME / ".claude" / ".credentials.json"
    try:
        o = json.loads(creds.read_text())["claudeAiOauth"]
    except (OSError, KeyError, json.JSONDecodeError):
        raise UsageError("not logged in (no ~/.claude/.credentials.json)")
    if o.get("expiresAt") and o["expiresAt"] / 1000 < time.time():
        raise UsageError("login token expired; it refreshes the next time Claude Code runs", stale=True)
    req = urllib.request.Request(
        CLAUDE_USAGE_URL,
        headers={
            "Authorization": f"Bearer {o['accessToken']}",
            "anthropic-beta": "oauth-2025-04-20",
            "User-Agent": "aix",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return parse_claude(json.loads(r.read()))
    except urllib.error.HTTPError as e:
        raise UsageError(f"usage API: HTTP {e.code}", stale=e.code in (401, 429)) from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise UsageError(f"usage API unreachable: {e}", stale=True) from e


def fetch_codex(root: Path | None = None, max_files: int = 20) -> dict:
    root = root or HOME / ".codex"
    sessions = root / "sessions"
    files = sorted(sessions.glob("*/*/*/rollout-*.jsonl"), key=lambda p: _stat(p).st_mtime if _stat(p) else 0, reverse=True) if sessions.is_dir() else []
    for f in files[:max_files]:
        hit = codex_rate_limits(tail_lines(f, 2 * 1024 * 1024))
        if hit:
            rl, ts = hit
            out = parse_codex(rl)
            out["as_of"] = ts or (_stat(f).st_mtime if _stat(f) else None)
            return out
    if not (root / "auth.json").exists():
        raise UsageError("not logged in (codex login)")
    raise UsageError("no usage recorded yet: it appears after your next Codex turn")


async def fetch_agy(cmd: list[str], timeout: float = 30) -> dict:
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, "usage", "--json", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, stdin=asyncio.subprocess.DEVNULL
        )
    except FileNotFoundError:
        raise UsageError(f"{cmd[0]} not installed")
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        raise UsageError("agy usage timed out", stale=True)
    try:
        d = json.loads(out)
    except json.JSONDecodeError:
        msg = (err or out).decode(errors="replace").strip().splitlines()
        raise UsageError(msg[-1] if msg else "agy usage failed")
    if d.get("status") not in (None, "SUCCESS"):
        raise UsageError(str(d.get("error") or d.get("response") or d.get("status")))
    out = parse_agy(d)
    out["credits"] = await fetch_agy_credits(cmd, timeout)
    return out


async def fetch_agy_credits(cmd: list[str], timeout: float = 30, settings: Path | None = None) -> dict | None:
    """Google AI credits (spent once the plan's quota runs out): the read-only `/credits`
    slash command in print mode, which answers without starting a conversation."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, "-p", "/credits", "--output-format", "json",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, stdin=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        d = json.loads(out)
    except (OSError, asyncio.TimeoutError, json.JSONDecodeError):
        return None
    return parse_agy_credits(d, settings or HOME / ".gemini" / "antigravity-cli" / "settings.json")


def parse_agy_credits(d: dict, settings: Path | None = None) -> dict | None:
    data = (d.get("command") or {}).get("data") or {}
    n = data.get("remaining_credits")
    if n is None:
        return None
    auto = None
    try:
        auto = json.loads(settings.read_text()).get("useG1Credits") if settings else None
    except (OSError, json.JSONDecodeError):
        pass
    return {
        "used": None,
        "limit": None,
        "currency": "",
        "enabled": bool(auto),
        "text": f"{n:g} AI credits" if isinstance(n, (int, float)) else f"{n} AI credits",
        "note": "used when quota runs out" if auto else "not used (Use AI Credits is off)" if auto is False else "",
    }


class UsageError(Exception):
    def __init__(self, msg: str, stale: bool = False):
        super().__init__(msg)
        self.stale = stale


# --------------------------------------------------------------------------- monitor


class UsageMonitor:
    """Polls every agent's usage and keeps the last good value of each."""

    def __init__(self, cfg, publish: Callable[[dict], None], fetchers: dict[str, Callable[[], Any]] | None = None):
        self.cfg = cfg
        self.publish = publish
        # agent -> async () -> parsed usage; tests swap these for fakes
        self.fetchers = fetchers or {
            "claude": lambda: asyncio.to_thread(fetch_claude),
            "codex": lambda: asyncio.to_thread(fetch_codex),
            "agy": lambda: fetch_agy(self.cfg.agent("agy")["cmd"]),
        }
        u = cfg.raw.get("usage") or {}
        self.poll_s = max(60, int(u.get("poll_s", 300)))
        self.data: dict[str, dict] = {}
        self._last_fetch: dict[str, float] = {}
        self._lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self.listeners: list[Callable[[], None]] = []

    def agents(self) -> list[str]:
        return [a for a in ("claude", "codex", "agy") if a in self.cfg.agents and a in self.fetchers]

    def snapshot(self) -> dict:
        return {"agents": [self.data[a] for a in self.agents() if a in self.data], "poll_s": self.poll_s}

    async def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="usage-loop")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _loop(self) -> None:
        while True:
            try:
                await self.refresh()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("usage refresh")
            await asyncio.sleep(self.poll_s)

    async def refresh(self, force: bool = False, min_gap: float = 60) -> dict:
        """Fetch every agent; `force` still respects `min_gap` (the Claude API rate-limits)."""
        async with self._lock:
            now = time.time()
            todo = [a for a in self.agents() if now - self._last_fetch.get(a, 0) >= (min_gap if force else self.poll_s - 5)]
            if todo:
                await asyncio.gather(*(self._one(a) for a in todo))
                self.publish({"t": "usage", **self.snapshot()})
                for f in self.listeners:
                    f()
        return self.snapshot()

    async def _one(self, agent: str) -> None:
        self._last_fetch[agent] = time.time()
        prev = self.data.get(agent)
        try:
            r = dict(await self.fetchers[agent]())
            self.data[agent] = {"agent": agent, "label": LABELS.get(agent, agent), "ok": True, "error": None, "stale": False, "updated": r.pop("as_of", None) or time.time(), **r}
        except UsageError as e:
            if prev and prev.get("ok") and e.stale:
                self.data[agent] = {**prev, "stale": True, "error": str(e)}
            else:
                self.data[agent] = {"agent": agent, "label": LABELS.get(agent, agent), "ok": False, "error": str(e), "stale": False, "updated": time.time(), "groups": [], "credits": None}
        except Exception as e:  # never let one agent break the others
            log.warning("usage %s: %s", agent, e)
            self.data[agent] = {"agent": agent, "label": LABELS.get(agent, agent), "ok": False, "error": str(e), "stale": False, "updated": time.time(), "groups": [], "credits": None}


# --------------------------------------------------------------------------- text rendering


def bar(pct: float, width: int = 8) -> str:
    """Block bar with eighth-cell resolution."""
    pct = max(0.0, min(100.0, pct))
    cells = pct / 100 * width
    full = int(cells)
    part = int(round((cells - full) * 8))
    if part == 8:
        full, part = full + 1, 0
    s = "█" * full + (" ▏▎▍▌▋▊▉"[part] if part and full < width else "")
    return s + "░" * (width - len(s))


def until(ts: float | None, now: float | None = None) -> str:
    if not ts:
        return ""
    d = ts - (now or time.time())
    if d <= 0:
        return "now"
    if d < 3600:
        return f"{int(d // 60)}m"
    if d < 86400:
        return f"{int(d // 3600)}h{int(d % 3600 // 60):02d}"
    return f"{int(d // 86400)}d{int(d % 86400 // 3600)}h"


def sidebar_lines(snap: dict, now: float | None = None) -> list[str]:
    """Rows for herdr's sidebar, 20 columns each (what a default-width sidebar shows):
    'Claude 5h ██▌░░  36%'; from 90% the bar gives way to the reset time:
    'agy G  7d↻15h31 100%'. Every row carries its name: herdr strips leading spaces from
    token values. Rows at 90% or more contain '↻' (or '!' when the reset time is
    unknown), which herdr's row rules colour red."""
    out: list[str] = []
    for a in snap.get("agents", []):
        if not a.get("ok"):
            continue
        multi = len(a.get("groups") or []) > 1
        for g in a.get("groups") or []:
            name = f"{a['agent']} {_short(g['name'])}" if multi else a["label"]
            for b in g["bars"]:
                if b.get("disabled"):
                    continue
                pct = b["used"]
                r = until(b.get("resets_at"), now)
                mid = (f"↻{r:<5.5}" if r else f"!{bar(pct, 5)}") if pct >= 90 else f" {bar(pct, 5)}"
                out.append(f"{name:<6.6} {b['window']:>2}{mid} {pct:3.0f}%")
        c = a.get("credits")
        if c and c.get("text"):
            name = a["label"] if len(a.get("groups") or []) <= 1 else a["agent"]
            out.append(f"{name:<6.6} +{c['text'].replace(' / ', '/').replace(' AI credits', ' credits')}")
    return out


def _short(group: str) -> str:
    return {"Gemini": "G", "Claude/GPT": "CG"}.get(group, group[:2])


def one_line(snap: dict, now: float | None = None) -> str:
    """Compact single line (herdr tab bar): 'Claude 24%/32% · agy G 100% · …'."""
    parts = []
    for a in snap.get("agents", []):
        if not a.get("ok"):
            continue
        multi = len(a.get("groups") or []) > 1
        for g in a.get("groups") or []:
            vals = [f"{b['used']:.0f}%" for b in g["bars"] if not b.get("disabled")]
            if vals:
                name = f"{a['agent']} {_short(g['name'])}" if multi else a["label"]
                parts.append(f"{name} {'/'.join(vals)}")
    return " · ".join(parts)


def ctx_text(ctx: dict | None, width: int = 6) -> str | None:
    if not ctx:
        return None
    # sits on the agent row ("claude · ctx 31%"); 'ctx!' from 80% up, coloured red by herdr
    return f"ctx{'!' if ctx['pct'] >= 80 else ''} {ctx['pct']:.0f}%"


def _k(n: int) -> str:
    return f"{n / 1_000_000:g}M" if n >= 1_000_000 else f"{round(n / 1000):g}k"


def report(snap: dict, now: float | None = None) -> str:
    """Multi-line text for `aix usage`."""
    lines = []
    now = now or time.time()
    for a in snap.get("agents", []):
        head = a["label"]
        if not a.get("ok"):
            lines.append(f"{head}: {a.get('error') or 'unavailable'}")
            continue
        age = now - (a.get("updated") or now)
        lines.append(head + (f"  (as of {until(now + age, now)} ago)" if age > 600 else "") + ("  [stale: " + a["error"] + "]" if a.get("stale") else ""))
        for g in a.get("groups") or []:
            for b in g["bars"]:
                label = (g["name"] + " " if g["name"] else "") + b["label"]
                if b.get("disabled"):
                    lines.append(f"  {label:<20} (not in effect)")
                    continue
                r = until(b.get("resets_at"), now)
                lines.append(f"  {label:<20} {bar(b['used'], 20)} {b['used']:5.1f}%" + (f"  resets in {r}" if r else ""))
        c = a.get("credits")
        if c:
            lines.append(f"  {'Extra credits':<20} {c['text']}" + (f"  ({c['note']})" if c.get("note") else ""))
    return "\n".join(lines)


# --------------------------------------------------------------------------- herdr sidebar

RED = "#e0605a"


def herdr_config_snippet(n_rows: int = 14) -> str:
    """herdr config.toml additions: usage rows under the last space, context on agent rows,
    prefix+u to hide/show the usage rows, prefix+U for the full report."""
    warn = f'rules = [{{ contains = "↻", fg = "{RED}" }}, {{ contains = "!", fg = "{RED}" }}]'
    urows = ",\n".join(f'  [{{ token = "$aix_u{i}", {warn} }}]' for i in range(n_rows))
    return f"""
# --- aix: plan usage under the last space (right above Agents), context fill on agent rows.
# Written by `aix setup --herdr-sidebar`; delete this block to undo.
[ui.sidebar.spaces]
rows = [
  ["state_icon", "workspace"],
  ["branch", "git_status"],
{urows},
]

[ui.sidebar.agents]
rows = [
  ["state_icon", "machine", "workspace", "tab"],
  ["agent", {{ token = "$aix_ctx", dim = true, {warn} }}],
]

[[keys.command]]
key = "prefix+u"
type = "shell"
command = "aix usage --toggle"
description = "aix: hide / show usage bars"

[[keys.command]]
key = "prefix+shift+u"
type = "popup"
command = "aix usage; printf '\\n(any key)'; read -rsn1"
description = "aix: usage details"
width = 64
height = 20
# --- end aix
"""


SIDEBAR_TOKENS = [f"aix_u{i}" for i in range(14)]


class SidebarReporter:
    """Puts the usage rows into herdr's sidebar.

    herdr has no custom sidebar section, but Space rows can show workspace metadata
    tokens, and a row with no value disappears. So the usage lines are reported as tokens
    of the *last* space only: they render under it, i.e. at the bottom of the Spaces list,
    right above Agents. The herdr config needs rows for $aix_u0..$aix_u13 (`aix setup
    --herdr-sidebar` adds them). Tokens carry a TTL and are re-sent, so they vanish if
    aixd stops."""

    TTL_MS = 1_800_000

    def __init__(self, herdr, monitor: UsageMonitor, workspaces: Callable[[], list[dict]], state_file: Path, enabled: bool = True):
        self.herdr = herdr
        self.monitor = monitor
        self.workspaces = workspaces
        self.state_file = state_file
        self.enabled = enabled
        self._sent: tuple[str | None, tuple[str, ...], float] = (None, (), 0.0)
        self._lock = asyncio.Lock()

    @property
    def shown(self) -> bool:
        return self.enabled and not self.state_file.exists()

    def set_shown(self, on: bool | None) -> bool:
        on = (not self.shown) if on is None else on
        if on:
            self.state_file.unlink(missing_ok=True)
        else:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            self.state_file.touch()
        return self.shown

    def _target(self) -> str | None:
        ws = [w for w in self.workspaces() if w.get("workspace_id")]
        if not ws:
            return None
        return max(ws, key=lambda w: w.get("number") or 0)["workspace_id"]

    async def tick(self, force: bool = False) -> None:
        async with self._lock:
            target = self._target() if self.shown else None
            lines = tuple(sidebar_lines(self.monitor.snapshot())[: len(SIDEBAR_TOKENS)]) if target else ()
            old_ws, old_lines, at = self._sent
            if not force and (target, lines) == (old_ws, old_lines) and time.time() - at < 600:
                return
            try:
                if old_ws and old_ws != target:
                    try:
                        await self._send(old_ws, ())
                    except Exception as e:  # that space is gone (closed / recreated): nothing to clear
                        log.debug("sidebar clear %s: %s", old_ws, e)
                if target:
                    await self._send(target, lines)
                self._sent = (target, lines, time.time())
            except Exception as e:  # herdr down: try again next tick
                log.debug("sidebar report: %s", e)

    async def _send(self, ws_id: str, lines: tuple[str, ...]) -> None:
        tokens = {k: (lines[i] if i < len(lines) else None) for i, k in enumerate(SIDEBAR_TOKENS)}
        await self.herdr.call(
            "workspace.report_metadata", {"workspace_id": ws_id, "source": "aix-usage", "tokens": tokens, "ttl_ms": self.TTL_MS}
        )
