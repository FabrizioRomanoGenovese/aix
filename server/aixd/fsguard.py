"""Folder allowlist. The phone may only browse / start sessions inside configured roots.

Rules:
  * every path is fully resolved (symlinks, "..") before checking, so links can't escape
  * the resolved path must be a root or inside one
  * no path component below the root may start with "." (unless allow_hidden),
    or appear in the deny list
"""

from __future__ import annotations

import os
import re
from pathlib import Path

_NAME_RE = re.compile(r"^[^/\x00]{1,128}$")


class Denied(Exception):
    pass


class FsGuard:
    def __init__(self, roots: list[Path], deny: list[str] | None = None, allow_hidden: bool = False):
        self.roots = [Path(r).resolve() for r in roots]
        self.deny = set(deny or [])
        self.allow_hidden = allow_hidden

    def check(self, path: str | os.PathLike) -> Path:
        raw = os.path.expanduser(str(path))
        if not os.path.isabs(raw):
            raise Denied("path must be absolute")
        p = Path(raw).resolve()
        for root in self.roots:
            try:
                rel = p.relative_to(root)
            except ValueError:
                continue
            for part in rel.parts:
                if part.startswith(".") and not self.allow_hidden:
                    raise Denied(f"hidden path component {part!r} refused")
                if part in self.deny:
                    raise Denied(f"path component {part!r} refused")
            return p
        raise Denied("outside the allowed roots")

    def check_dir(self, path: str | os.PathLike) -> Path:
        p = self.check(path)
        if not p.is_dir():
            raise Denied("not a directory")
        return p

    def list_dir(self, path: str | None) -> dict:
        if not path:
            return {
                "path": None,
                "parent": None,
                "entries": [{"name": str(r), "path": str(r), "dir": True} for r in self.roots],
            }
        p = self.check_dir(path)
        entries = []
        try:
            with os.scandir(p) as it:
                for e in it:
                    if e.name.startswith(".") and not self.allow_hidden:
                        continue
                    if e.name in self.deny:
                        continue
                    try:
                        is_dir = e.is_dir()
                    except OSError:
                        continue
                    if not is_dir:
                        continue
                    try:
                        self.check(e.path)  # resolves symlinks: drops links that point outside
                    except Denied:
                        continue
                    entries.append({"name": e.name, "path": os.path.join(p, e.name), "dir": True, "git": os.path.isdir(os.path.join(e.path, ".git"))})
        except PermissionError as err:
            raise Denied("permission denied") from err
        entries.sort(key=lambda x: x["name"].lower())
        parent = None
        if p not in self.roots:
            try:
                parent = str(self.check_dir(p.parent))
            except Denied:
                parent = None
        return {"path": str(p), "parent": parent, "git": (p / ".git").is_dir(), "entries": entries}

    def mkdir(self, parent: str, name: str) -> Path:
        if not _NAME_RE.match(name) or name in (".", "..") or "/" in name:
            raise Denied("invalid folder name")
        base = self.check_dir(parent)
        target = base / name
        self.check(target)
        target.mkdir(exist_ok=False)
        return target
