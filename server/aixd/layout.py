"""How aix arranges herdr: one space per folder, one tab per agent, tabs named after the session's topic.

Pure functions over herdr's snapshot (`session.snapshot`: workspaces, tabs, panes), so the rules are testable
without a herdr. herdr calls a workspace a "space" in its UI.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from typing import Any

TITLE_MAX = 36

# what a terminal title says when it says nothing about the work
GENERIC_TITLES = {"zsh", "bash", "fish", "sh", "nu", "herdr", "claude code", "codex", "antigravity"}


def folder(path: str | None) -> str:
    return os.path.normpath(path) if path else ""


def pane_folders(pane: dict) -> set[str]:
    """Where a pane is: the folder it was opened in, and the one it is in now (they differ after a `cd`)."""
    return {f for f in (folder(pane.get("cwd")), folder(pane.get("foreground_cwd"))) if f}


def _folder_now(pane: dict) -> str:
    return folder(pane.get("foreground_cwd") or pane.get("cwd"))


def space_folder(panes: Iterable[dict]) -> str | None:
    """The one folder a space is about, or None if it is empty or its panes are in several."""
    folders = {_folder_now(p) for p in panes}
    folders.discard("")
    return next(iter(folders)) if len(folders) == 1 else None


def _spaces(snap: dict) -> dict[str, dict]:
    return {w["workspace_id"]: w for w in snap.get("workspaces") or []}


def space_for(snap: dict, cwd: str) -> str | None:
    """The space an agent started in `cwd` belongs in, or None when there is none yet.

    A space that is only about this folder wins over one that merely has a pane there; among equals the
    first (lowest-numbered) space does."""
    want = folder(cwd)
    spaces = _spaces(snap)
    by_space: dict[str, list[dict]] = {}
    for p in snap.get("panes") or []:
        if p.get("workspace_id") in spaces:
            by_space.setdefault(p["workspace_id"], []).append(p)
    best: tuple[tuple[bool, int, str], str] | None = None
    for ws, panes in by_space.items():
        if not any(want in pane_folders(p) for p in panes):
            continue
        key = (space_folder(panes) != want, spaces[ws].get("number") or 0, ws)
        if best is None or key < best[0]:
            best = (key, ws)
    return best[1] if best else None


def merge_plan(snap: dict) -> list[tuple[str, str]]:
    """(pane id, target space) moves that fold every space about the same folder into the first of them.

    Only spaces that are about exactly one folder take part; a space that mixes folders is left alone."""
    spaces = _spaces(snap)
    panes_of: dict[str, list[dict]] = {}
    for p in snap.get("panes") or []:
        if p.get("workspace_id") in spaces:
            panes_of.setdefault(p["workspace_id"], []).append(p)
    groups: dict[str, list[str]] = {}
    for ws, panes in panes_of.items():
        f = space_folder(panes)
        if f:
            groups.setdefault(f, []).append(ws)
    plan: list[tuple[str, str]] = []
    for members in groups.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda w: (spaces[w].get("number") or 0, w))
        target = members[0]
        for ws in members[1:]:
            plan += [(p["pane_id"], target) for p in panes_of[ws]]
    return plan


def is_shell_title(title: str | None) -> bool:
    """The title a shell leaves on its terminal (`user@host:/path`, or just a path): where it is, not what is
    being worked on."""
    t = (title or "").strip()
    return bool(re.match(r"^[\w.+-]+@[\w.-]+(:| [~/])", t)) or t.startswith(("/", "~"))


def clean_title(raw: str | None) -> str | None:
    """A session title as a tab label: one line, bounded, and never a generic or a shell title."""
    t = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", raw or "")).strip()
    if not t or t.lower() in GENERIC_TITLES or is_shell_title(t):
        return None
    return t if len(t) <= TITLE_MAX else t[: TITLE_MAX - 1].rstrip() + "…"


def is_auto_label(label: str | None, agent_names: set[str], last_set: str | None) -> bool:
    """Is this tab's label aix's to change? Yes when it is still herdr's number, the agent's own name, or
    what aix wrote last time. A label somebody typed is theirs."""
    t = (label or "").strip()
    return not t or t.isdigit() or t.lower() in agent_names or (last_set is not None and label == last_set)


def tab_renames(tabs: Iterable[dict], live: Iterable[Any], agent_names: set[str], last_set: dict[str, str]) -> dict[str, str]:
    """tab id -> the label it should have: the topic of the one agent session in it.

    `live` are session objects (pane_id, tab_id, shown_title()). A tab with no agent or several is left alone."""
    by_tab: dict[str, list[Any]] = {}
    for lv in live:
        by_tab.setdefault(lv.tab_id, []).append(lv)
    out: dict[str, str] = {}
    for t in tabs:
        here = by_tab.get(t["tab_id"], [])
        if len(here) != 1:
            continue
        title = clean_title(here[0].shown_title())
        if title and title != t.get("label") and is_auto_label(t.get("label"), agent_names, last_set.get(t["tab_id"])):
            out[t["tab_id"]] = title
    return out
