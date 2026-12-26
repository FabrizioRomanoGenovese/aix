"""Slash commands each CLI offers, for the phone's "/" menu.

* claude: built-ins are read from the installed claude binary itself (its command
  table carries name, aliases and description), so the list always matches the
  version you run. Plus skills / custom commands / plugin skills found on disk.
* agy, codex: no machine-readable table; a short list of common commands plus
  skills / custom prompts found on disk.
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

HOME = Path.home()

_NAME = re.compile(rb'name:"([a-z][a-z0-9-]*)"')
_TYPE = re.compile(rb'type:"(?:local|local-jsx|prompt)"')
# description:"…"  or  get description(){return"…"}  or  …return c?"a":"b"}  (take the last literal)
_DESC = re.compile(rb'description:"([^"]{3,200})"|get description\(\)\{return([^{}]{0,400}?)\}')
_LIT = re.compile(rb'"([^"]{3,200})"')
_ALIASES = re.compile(rb'aliases:\[([^\]]*)\]')
_SKIP_DESC = re.compile(r"^\(removed\)|^Renamed to|^Options shown when", re.I)

_STATIC = {
    # fallback when the claude binary's command table can't be read (newer builds pack it)
    "claude": [
        ("clear", "Start a new conversation"),
        ("compact", "Summarize the conversation to free context"),
        ("model", "Choose the model"),
        ("effort", "Set the effort level: low, medium, high, xhigh, max, auto"),
        ("context", "Show context usage"),
        ("cost", "Show token usage and cost"),
        ("resume", "Resume a previous conversation"),
        ("rewind", "Rewind the conversation or code"),
        ("init", "Create a CLAUDE.md file with instructions"),
        ("memory", "Edit memory files"),
        ("review", "Review a pull request"),
        ("agents", "Manage subagents"),
        ("mcp", "Manage MCP servers"),
        ("permissions", "Manage tool permissions"),
        ("config", "Open settings"),
        ("status", "Show version, model and account"),
        ("voice", "Toggle voice mode"),
        ("help", "Show help"),
    ],
    "codex": [
        ("model", "Choose the model and reasoning effort"),
        ("approvals", "Choose what Codex may do without asking"),
        ("new", "Start a new chat"),
        ("init", "Create an AGENTS.md file with instructions"),
        ("compact", "Summarize the conversation to free context"),
        ("diff", "Show the git diff, including untracked files"),
        ("mention", "Mention a file"),
        ("status", "Show session configuration and token usage"),
        ("mcp", "List configured MCP tools"),
        ("quit", "Exit Codex"),
    ],
    "agy": [
        ("help", "Show help and available commands"),
        ("model", "Choose the model"),
        ("clear", "Start a new conversation"),
        ("quit", "Exit"),
    ],
}

_cache: dict[tuple[str, float], list[dict]] = {}


def _real_binary(cmd: str) -> Path | None:
    p = shutil.which(cmd)
    if not p:
        return None
    path = Path(os.path.realpath(p))
    # nix wrappers are shell scripts that exec the real binary
    try:
        with open(path, "rb") as f:
            head = f.read(64 * 1024)
        if head.startswith(b"#!"):
            m = re.findall(rb'exec[^\n]*?"(/nix/store/[^"]+)"', head)
            if m:
                return Path(m[-1].decode())
    except OSError:
        return None
    return path


def claude_builtins(cmd: str = "claude") -> list[dict]:
    path = _real_binary(cmd)
    if not path:
        return []
    try:
        st = path.stat()
    except OSError:
        return []
    key = (str(path), st.st_mtime)
    if key in _cache:
        return _cache[key]
    out: dict[str, dict] = {}
    try:
        data = path.read_bytes()
    except OSError:
        return []
    for m in _NAME.finditer(data):
        name = m.group(1).decode()
        if name in out:
            continue
        lo, hi = max(0, m.start() - 300), m.end() + 500
        win = data[lo:hi]
        rel = m.start() - lo
        # must be a slash-command object: a command `type` close to the name
        def same_obj(a: int, b: int) -> bool:
            seg = win[min(a, b) : max(a, b)]
            return b"}," not in seg and b"={" not in seg and b"}var" not in seg and b"};" not in seg

        if not any(abs(t.start() - rel) < 200 and same_obj(t.start(), rel) for t in _TYPE.finditer(win)):
            continue
        best = None
        for d in _DESC.finditer(win):
            dist = abs(d.start() - rel)
            if dist < 350 and same_obj(d.start(), rel) and (best is None or dist < best[0]):
                best = (dist, d)
        d = best[1] if best else None
        if d is None:
            desc = ""  # description computed at runtime; still a real command
        elif d.group(1):
            desc = d.group(1).decode("utf-8", "replace")
        else:
            lits = _LIT.findall(d.group(2) or b"")
            desc = lits[-1].decode("utf-8", "replace") if lits else ""
        if _SKIP_DESC.search(desc):
            continue
        tail = data[m.end() : m.end() + 200]
        stop = min([i for i in (tail.find(b"},"), tail.find(b"}var"), tail.find(b"name:")) if i >= 0] or [len(tail)])
        am = _ALIASES.search(tail[:stop])
        aliases = [a.strip().strip('"') for a in (am.group(1) if am else b"").decode(errors="replace").split(",") if a.strip().strip('"')]
        out[name] = {"name": name, "description": desc, "aliases": aliases[:6], "source": "built-in"}
    res = sorted(out.values(), key=lambda c: c["name"])
    _cache[key] = res
    return res


def _frontmatter(path: Path) -> dict:
    try:
        text = path.read_text(errors="replace")[:4000]
    except OSError:
        return {}
    m = re.match(r"^---\s*\n(.*?)\n---", text, re.S)
    meta = {}
    if m:
        for line in m.group(1).splitlines():
            k, sep, v = line.partition(":")
            if sep and k.strip() in ("name", "description"):
                meta[k.strip()] = v.strip().strip('"').strip("'")
    return meta


def _skills(root: Path, source: str, prefix: str = "") -> list[dict]:
    out = []
    if not root.is_dir():
        return out
    for sk in sorted(root.glob("*/SKILL.md")) + sorted(root.glob("*/*/SKILL.md")):
        if any(part.startswith(".") for part in sk.relative_to(root).parts):
            continue
        meta = _frontmatter(sk)
        name = meta.get("name") or sk.parent.name
        out.append({"name": prefix + name, "description": meta.get("description", "")[:200], "source": source})
    return out


def _md_commands(root: Path, source: str) -> list[dict]:
    out = []
    if not root.is_dir():
        return out
    for f in sorted(root.rglob("*.md")):
        rel = f.relative_to(root).with_suffix("")
        if any(part.startswith(".") for part in rel.parts):
            continue
        meta = _frontmatter(f)
        out.append({"name": ":".join(rel.parts), "description": meta.get("description", "")[:200], "source": source})
    return out


def _claude_plugins() -> list[dict]:
    out = []
    base = HOME / ".claude" / "plugins"
    for sub in ("marketplaces", "cache"):
        d = base / sub
        if not d.is_dir():
            continue
        for skills_dir in d.rglob("skills"):
            rel = skills_dir.relative_to(d)
            if any(p.startswith(".") for p in rel.parts) or not skills_dir.is_dir():
                continue
            plugin_dir = skills_dir.parent
            while re.fullmatch(r"v?\d+(\.\d+)*([-+].*)?|[0-9a-f]{7,40}", plugin_dir.name) and plugin_dir != d:
                plugin_dir = plugin_dir.parent  # cache/<market>/<plugin>/<version>/skills
            plugin = plugin_dir.name
            out += _skills(skills_dir, "plugin", prefix=f"{plugin}:")
    return out


def for_agent(agent: str, cmd: str, cwd: str | None) -> list[dict]:
    items: list[dict] = []
    if agent == "claude":
        items += claude_builtins(cmd) or [{"name": n, "description": d, "source": "built-in"} for n, d in _STATIC["claude"]]
        items += _skills(HOME / ".claude" / "skills", "skill")
        items += _md_commands(HOME / ".claude" / "commands", "command")
        if cwd:
            items += _skills(Path(cwd) / ".claude" / "skills", "project skill")
            items += _md_commands(Path(cwd) / ".claude" / "commands", "project command")
        items += _claude_plugins()
    else:
        items += [{"name": n, "description": d, "source": "common"} for n, d in _STATIC.get(agent, [])]
        if agent == "codex":
            items += [dict(c, name="prompts:" + c["name"]) for c in _md_commands(HOME / ".codex" / "prompts", "prompt")]
        if agent == "agy":
            items += _skills(HOME / ".gemini" / "antigravity-cli" / "builtin" / "skills", "skill")
    seen, uniq = set(), []
    for c in items:
        if c["name"] not in seen:
            seen.add(c["name"])
            uniq.append(c)
    return uniq
