"""What the overlay shows and what the lights say: pure state, no I/O. Panel (spaces / tabs / agents / new),
Menu (model / effort / mode), ActionMenu (a pane's right-click menu), and `leds_for`."""

from __future__ import annotations

import logging
import os
import re
import time

log = logging.getLogger("aixremote.models")


ATTENTION = ("blocked", "done")
APPROVE_RE = re.compile(r"^[\s\d.)\-]*\W*(yes|allow|approve|accept|proceed|continue|ok|okay|run|confirm)\b", re.I)
DENY_RE = re.compile(r"^[\s\d.)\-]*\W*(no|deny|reject|cancel|decline|stop|abort)\b", re.I)

# how each agent's own dictation is driven: hold a key, or toggle it on and off


def pick_option(choice: dict | None, rx: re.Pattern) -> int | None:
    for i, opt in enumerate((choice or {}).get("options") or []):
        if rx.match(opt or ""):
            return i
    return None


def visible_slice(n: int, cursor: int, height: int) -> tuple[int, int]:
    """The rows [lo, hi) to draw so that `cursor` stays inside a window of `height` rows."""
    if n <= height:
        return 0, n
    lo = min(max(0, cursor - height // 2), n - height)
    return lo, lo + height


def clip(text: str, width: int) -> str:
    """Shorten to `width`, keeping a trailing [status] tag: it is the part you read at a glance."""
    if len(text) <= width:
        return text
    m = re.search(r"\s*\[\w+\]$", text)
    if m and width > len(m.group(0)) + 4:
        return text[: width - len(m.group(0)) - 1] + "…" + m.group(0)
    return text[: max(0, width - 1)] + "…"


# what the overlay calls each role's control; a device's profile supplies its own words
DEFAULT_LABELS = {"talk": "key1", "approve": "key2", "deny": "key3", "dial": "wheel"}


def hint(labels: dict[str, str] | None, kind: str) -> str:
    """The key line under an overlay: what each control does there."""
    w = {**DEFAULT_LABELS, **(labels or {})}
    return {
        "panel": f"{w['dial']} move · {w['talk']} group · {w['approve']}/click enter · {w['deny']} back",
        "walk": f"{w['dial']} move · {w['approve']} select · {w['deny']} back",
        "menu": f"{w['dial']}: move   {w['approve']} / click: select   {w['deny']}: back",
    }[kind]


STATUS_COLOUR = {"idle": "2", "working": "33", "blocked": "1;31", "done": "32"}


def paint_status(label: str) -> str:
    """Colour a trailing [status] tag."""
    m = re.search(r"\[(\w+)\]$", label)
    if not m or m.group(1) not in STATUS_COLOUR:
        return label
    return f"{label[:m.start()]}\x1b[{STATUS_COLOUR[m.group(1)]}m{m.group(0)}\x1b[0m"


def tilde(path: str) -> str:
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path == home or path.startswith(home + "/") else path


def past_label(s: dict) -> str:
    """One past session: when, folder, title; a live one ends in its [status]."""
    title = " ".join("".join(c if c.isprintable() else " " for c in s.get("title") or "").split())
    when = time.strftime("%d %b", time.localtime(s.get("updated") or 0))
    folder = os.path.basename((s.get("cwd") or "").rstrip("/")) or "?"
    live = s.get("live")
    return f"{when}  {folder}: {title or s['id'][:8]}" + (f"  [{live.get('status', '')}]" if live else "")


class Panel:
    """A cursor over herdr's spaces, tabs and agents (plus 'new' and 'history'), built from a snapshot.

    'history' is every past session, one list per agent: which agent -> which session. The lists come
    from aixd, so the controller fetches them.

    'new' is a short walk: where (this folder / another folder) -> [browse] -> which agent. The
    walk's state is here; the folder listings come from aixd, so the controller fetches them."""

    GROUPS = ("spaces", "tabs", "agents", "new", "history")

    def __init__(self, snap: dict, new_agents: list[str], origin: dict, cwd: str = ""):
        self.snap, self.new_agents, self.origin, self.cwd = snap, new_agents, origin, cwd
        self.here = cwd or os.path.expanduser("~/Documents")  # the folder you are in; "this folder" means it
        self.group = 0
        self.cursor = 0
        self._reset_new()
        self._reset_history()
        self._reset_cursor()

    def _reset_history(self) -> None:
        self.past_agent = ""  # whose sessions are listed ("" = still choosing the agent)
        self.past: list[dict] = []  # aixd's catalog entries for that agent, newest first

    def show_history(self, agent: str, sessions: list[dict]) -> None:
        self.past_agent, self.past, self.cursor = agent, sessions, 0

    def back_from_history(self) -> None:
        """Out of an agent's sessions, to the agent list, on the agent you came from."""
        agent = self.past_agent
        self._reset_history()
        self.cursor = self.new_agents.index(agent) if agent in self.new_agents else 0

    def _reset_new(self) -> None:
        self.stage = "where"  # where | browse | agent
        self.listing: dict | None = None  # aixd's answer for the folder being browsed
        self.folder = ""  # the folder the session will start in (once chosen)
        self.via = "here"  # how the folder was chosen: here | browse | tabs (back goes the same way)

    @property
    def name(self) -> str:
        return self.GROUPS[self.group]

    def items(self) -> list[tuple[str, tuple[str, str]]]:
        s = self.snap
        labels = {w["workspace_id"]: w["label"] for w in s.get("workspaces", [])}
        if self.name == "spaces":
            return [(f"{w['number']}. {w['label']}  [{w.get('agent_status', '')}]", ("workspace", w["workspace_id"]))
                    for w in sorted(s.get("workspaces", []), key=lambda w: w["number"])]
        if self.name == "agents":
            out = []
            for p in s.get("panes", []):
                if p.get("agent"):
                    title = p.get("terminal_title_stripped") or labels.get(p["workspace_id"], "")
                    out.append((f"{p['agent']}: {labels.get(p['workspace_id'], '?')} / {title}  [{p.get('agent_status', '')}]",
                                ("pane", p["pane_id"])))
            return out
        if self.name == "tabs":
            ws = s.get("focused_workspace_id")
            tabs = [(f"{t['number']}. {t['label']}  [{t.get('agent_status', '')}]", ("tab", t["tab_id"]))
                    for t in sorted(s.get("tabs", []), key=lambda t: t["number"]) if t["workspace_id"] == ws]
            if ws:
                tabs.append((f"+ new tab in {labels.get(ws, 'this space')}", ("newtab", ws)))
            return tabs
        if self.name == "history":
            if not self.past_agent:
                return [(f"{a} sessions", ("history", a)) for a in self.new_agents]
            return [(past_label(s), ("resume", s["id"])) for s in self.past]
        if self.stage == "where":
            where = os.path.basename(self.here.rstrip("/")) or self.here
            return [(f"new session in {where}  (this folder)", ("newhere", self.here)),
                    ("new session in another folder…", ("newfolder", ""))]
        if self.stage == "browse":
            ls = self.listing or {}
            here = ls.get("path")
            rows = [(f"✓ start here  ({os.path.basename(here.rstrip('/')) or here})", ("usefolder", here))] if here else []
            for e in ls.get("entries", []):
                name = tilde(e["name"]) if not here else e["name"]  # the roots list shows whole paths
                rows.append((f"{name}/" + ("  ·git" if e.get("git") else ""), ("dir", e["path"])))
            return rows
        return [(f"start {a}", ("new", a)) for a in self.new_agents]

    def subtitle(self) -> str:
        """The line under the group names: where the 'new' or 'history' walk stands."""
        if self.name == "history":
            return f"{self.past_agent}, newest first" if self.past_agent else ""
        if self.name != "new" or self.stage == "where":
            return ""
        if self.stage == "agent":
            return f"in {tilde(self.folder)}"
        path = (self.listing or {}).get("path")
        return tilde(path) if path else "choose a folder"

    def show_listing(self, listing: dict, select: str | None = None) -> None:
        """Browse this folder. The cursor goes to `select` (the folder you came from or are in), else the first row."""
        self.stage, self.listing = "browse", listing
        self.cursor = next((i for i, (_, tgt) in enumerate(self.items()) if select and tgt[1] == select), 0)

    def pick_folder(self, path: str, via: str) -> None:
        self.stage, self.folder, self.via, self.cursor = "agent", path, via, 0

    def pick_agent_for_tab(self, workspace: str) -> None:
        """'+ new tab' asks which agent to start there: a bare shell is no use without a keyboard. The folder
        is that space's: the pane you came from, else the one in its active tab."""
        active = next((w.get("active_tab_id") for w in self.snap.get("workspaces", []) if w["workspace_id"] == workspace), None)
        panes = sorted((p for p in self.snap.get("panes", []) if p.get("workspace_id") == workspace and p.get("cwd")),
                       key=lambda p: (p["pane_id"] != self.origin.get("pane"), p.get("tab_id") != active))
        self.group = self.GROUPS.index("new")
        self.pick_folder(panes[0]["cwd"] if panes else os.path.expanduser("~/Documents"), "tabs")

    def back_from_agent(self) -> None:
        """Out of the agent list: back to where you came from (the '+ new tab' entry, the folder listing, or
        the first question)."""
        if self.via == "tabs":
            self.group = self.GROUPS.index("tabs")
            self._reset_new()
            self.cursor = len(self.items()) - 1  # "+ new tab" ends the list
            return
        self.stage, self.cursor = ("browse" if self.via == "browse" and self.listing else "where"), 0

    def back_to_where(self) -> None:
        self.stage, self.cursor, self.listing = "where", 0, None

    def _reset_cursor(self) -> None:
        current = {"spaces": ("workspace", self.snap.get("focused_workspace_id")),
                   "agents": ("pane", self.snap.get("focused_pane_id")),
                   "tabs": ("tab", self.snap.get("focused_tab_id"))}.get(self.name)
        self.cursor = next((i for i, (_, tgt) in enumerate(self.items()) if tgt == current), 0)

    def next_group(self) -> None:
        self.group = (self.group + 1) % len(self.GROUPS)
        self._reset_new()  # leaving 'new' abandons a walk half done
        self._reset_history()
        self._reset_cursor()

    def move(self, step: int) -> tuple[str, str] | None:
        items = self.items()
        if not items:
            return None
        new = max(0, min(len(items) - 1, self.cursor + step))
        if new == self.cursor:
            return None
        self.cursor = new
        return items[new][1]

    def current(self) -> tuple[str, tuple[str, str]] | None:
        items = self.items()
        return items[self.cursor] if items else None

    def describe(self) -> str:
        cur = self.current()
        n = len(self.items())
        return f"{self.name} {self.cursor + 1}/{n}: {cur[0]}" if cur else f"{self.name}: empty"

    def render(self, rows: int = 14, cols: int = 60, labels: dict[str, str] | None = None) -> str:
        """The overlay: the four groups on top (the active one lit), the items below, the cursor on a bar."""
        items = self.items()
        heads = " ".join(f"\x1b[7;1m {g.upper()} \x1b[0m" if i == self.group else f"\x1b[2m {g} \x1b[0m"
                         for i, g in enumerate(self.GROUPS))
        lo, hi = visible_slice(len(items), self.cursor, max(3, rows - 5))
        sub_line = self.subtitle()
        out = ["\x1b[2J\x1b[H\x1b[?25l", heads, f"\x1b[2m {clip(sub_line, cols - 2)}\x1b[0m" if sub_line else ""]
        if not items:
            out.append("   \x1b[2m(nothing here)\x1b[0m")
        for i in range(lo, hi):
            label = clip(items[i][0], cols - 5)
            out.append(f"\x1b[7m ▶ {label.ljust(cols - 4)}\x1b[0m" if i == self.cursor else "   " + paint_status(label))
        more = ("↑" if lo else " ") + ("↓" if hi < len(items) else " ")
        pos = f"{self.cursor + 1}/{len(items)}" if items else "0/0"
        keys = hint(labels, "walk" if (self.name == "new" and self.stage != "where") or self.past_agent else "panel")
        out += ["", clip(f"\x1b[2m{pos} {more}  {keys}\x1b[0m", cols + 8)]
        return "\r\n".join(out)


class Menu:
    """Model / effort / mode picker for one agent pane. Pure: returns what to apply."""

    TITLES = (("model", "Model"), ("effort", "Effort"), ("mode", "Mode"))

    def __init__(self, pane: str, agent: str, options: dict[str, list[str]], current: dict[str, str | None]):
        self.pane, self.agent, self.current = pane, agent, current
        self.groups = [(k, t, options.get(k + "s") or []) for k, t in self.TITLES if options.get(k + "s")]
        self.level = 0
        self.cursor = 0
        self.group = 0

    def rows(self) -> list[str]:
        if self.level == 0:
            return [title for _, title, _ in self.groups]
        return list(self.groups[self.group][2])

    def move(self, step: int) -> None:
        self.cursor = max(0, min(len(self.rows()) - 1, self.cursor + step))

    def enter(self) -> tuple[str, str] | None:
        rows = self.rows()
        if not rows:
            return None
        if self.level == 0:
            self.group, self.level = self.cursor, 1
            key, _, vals = self.groups[self.group]
            cur = self.current.get(key)
            self.cursor = next((i for i, v in enumerate(vals) if cur and v.lower() in cur.lower()), 0)
            return None
        return self.groups[self.group][0], rows[self.cursor]

    def back(self) -> bool:
        """One level up; False means the menu should close."""
        if self.level == 0:
            return False
        self.level, self.cursor = 0, self.group
        return True

    def render(self, rows: int = 14, cols: int = 60, labels: dict[str, str] | None = None) -> str:
        key = self.groups[self.group][0] if self.level else None
        head = f"\x1b[1m{self.agent}  {self.pane}\x1b[0m" + (f"  ›  {self.groups[self.group][1]}" if key else "")
        lines = ["\x1b[2J\x1b[H\x1b[?25l", head, ""]
        lo, hi = visible_slice(len(self.rows()), self.cursor, max(3, rows - 5))  # agy has 20+ models
        for i, row in enumerate(self.rows()):
            if not lo <= i < hi:
                continue
            if key:  # a value list: mark the one in force
                now = (self.current.get(key) or "").lower()
                mark = "●" if now and row.lower() in now else " "
                extra = ""
            else:  # the top list: show what each setting is now
                mark = " "
                now = self.current.get(self.groups[i][0])
                extra = f"   \x1b[2m{now}\x1b[0m" if now else ""
            pointer = "\x1b[7m ▶" if i == self.cursor else "   "
            lines.append(f"{pointer} {mark} {clip(row, cols - 8)}{extra}\x1b[0m")
        lines += ["", f"\x1b[2m{hint(labels, 'menu')}\x1b[0m"]
        return "\r\n".join(lines)


class ActionMenu:
    """The pane's right-click menu, as herdr offers it with a mouse (split, zoom, close), plus "Clear chat"
    (the agent's /clear) for a pane that holds an agent session.
    Rename and 'send right-clicks to pane' are left out: the first needs text, the second is a mouse setting."""

    ITEMS = (("Split right", ("split", "right")), ("Split down", ("split", "down")),
             ("Zoom", ("zoom",)), ("Clear chat", ("clear",)), ("Close pane", ("confirm",)))
    SURE = (("No, keep it", None), ("Yes, close the pane", ("close",)))

    def __init__(self, pane: str, title: str, agent: bool = False):
        self.pane, self.title = pane, title
        # /clear typed into a plain shell would run `clear`-the-wrong-thing: only offered next to an agent
        self.items = tuple(i for i in self.ITEMS if agent or i[1] != ("clear",))
        self.confirm = False
        self.cursor = 0

    def rows(self) -> tuple:
        return self.SURE if self.confirm else self.items

    def _on_close(self) -> int:
        return len(self.items) - 1  # "Close pane" is last: back from its confirmation the cursor returns to it

    def move(self, step: int) -> None:
        self.cursor = max(0, min(len(self.rows()) - 1, self.cursor + step))

    def enter(self) -> tuple | None:
        """The action to run, or None (the menu changed level or was dismissed)."""
        action = self.rows()[self.cursor][1]
        if action == ("confirm",):
            self.confirm, self.cursor = True, 0  # the safe answer is under the cursor
            return None
        if self.confirm:
            self.confirm, self.cursor = False, self._on_close()
        return action

    def back(self) -> bool:
        """One level up; False means the menu should close."""
        if not self.confirm:
            return False
        self.confirm, self.cursor = False, self._on_close()
        return True

    def render(self, rows: int = 14, cols: int = 60, labels: dict[str, str] | None = None) -> str:
        head = f"\x1b[1m{clip(self.title, cols - 4)}\x1b[0m" + ("  ›  really close it?" if self.confirm else "")
        lines = ["\x1b[2J\x1b[H\x1b[?25l", head, ""]
        for i, (label, _) in enumerate(self.rows()):
            lines.append(f"\x1b[7m ▶ {label.ljust(cols - 4)}\x1b[0m" if i == self.cursor else f"   {label}")
        lines += ["", f"\x1b[2m{hint(labels, 'menu')}\x1b[0m"]
        return "\r\n".join(lines)


def leds_for(mode: str, live: list[dict] | None, focused: str | None, recording: bool,
             aix_up: bool = True) -> dict[str, str]:
    """The effect for each light role: "approve", "deny", "dial" -> off / solid / breathe."""
    def lights(approve_deny: str, dial: str) -> dict[str, str]:
        return {"approve": approve_deny, "deny": approve_deny, "dial": dial}

    if not aix_up:
        return lights("off", "breathe")  # nothing to drive: the wheel click starts aix
    if live is None:
        return lights("off", "off")  # aixd unreachable
    if recording:
        return lights("solid", "solid")
    # Outside the session the keys are lit solid (in a session they are dark or pulsing, never solid),
    # and the wheel tells panel (pulsing) from picker (solid) apart.
    if mode == "panel":
        return lights("solid", "breathe")
    if mode in ("menu", "ctx"):
        return lights("solid", "solid")
    if any(s["pane_id"] == focused and s["status"] == "blocked" for s in live):
        return lights("breathe", "solid")  # approve / deny are waiting under your fingers
    if any(s["status"] == "blocked" for s in live):
        return lights("off", "breathe")  # something elsewhere needs you: click the wheel
    return lights("off", "solid")