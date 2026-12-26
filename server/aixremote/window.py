"""The window manager, as aix-remote sees it: a small plug-in interface with a do-nothing default.

aix-remote never assumes a compositor. It needs four things from whatever shows the aix window (a terminal
running the herdr client): is it there, is it in front, bring it to the front, start it. And one for the
overlay (the panel and menus): a small floating terminal that runs a command. A plug-in is a class with these
methods; point `--window` at it as `module:Class` or `/path/to/file.py:Class`.

The default, `NoWindow`, knows nothing: the controls act on whatever is focused, nothing is brought forward or
started, and with no overlay the panel falls back to desktop notifications.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
from typing import Protocol


class Window(Protocol):
    def present(self) -> bool | None:
        """Is aix running (a window with the herdr client in it)? None: cannot tell (then the controls act)."""

    def focused(self) -> bool:
        """Is the aix window in front? (The first press while it is not only brings it forward.)"""

    def focus(self) -> bool:
        """Bring the aix window to the front; True once it took."""

    def launch(self) -> str:
        """Start aix (a terminal with the herdr client) and bring it forward. Returns a short description of
        where. May raise OSError."""

    def open_overlay(self, argv: list[str], width: int, height: int) -> None:
        """Open a small floating terminal running `argv`, about `width` x `height` pixels. May raise OSError."""


class NoWindow:
    """No window manager: nothing to focus, start or float."""

    def present(self) -> bool | None:
        return None

    def focused(self) -> bool:
        return True

    def focus(self) -> bool:
        return True

    def launch(self) -> str:
        raise OSError("no window plug-in is configured (--window), so aix cannot be started from here")

    def open_overlay(self, argv: list[str], width: int, height: int) -> None:
        raise OSError("no window plug-in is configured (--window), so there is no overlay")


def load(spec: str | None) -> Window:
    """`module:Class` (importable) or `/path/to/file.py:Class`; None gives NoWindow."""
    if not spec:
        return NoWindow()
    target, _, cls = spec.rpartition(":")
    if not target or not cls:
        raise ValueError(f"--window wants module:Class or /path/file.py:Class, got {spec!r}")
    if target.endswith(".py") or os.sep in target:
        loader_spec = importlib.util.spec_from_file_location("aixremote_window_plugin", target)
        if loader_spec is None or loader_spec.loader is None:
            raise ValueError(f"cannot load {target}")
        mod = importlib.util.module_from_spec(loader_spec)
        loader_spec.loader.exec_module(mod)
    else:
        mod = importlib.import_module(target)
    return getattr(mod, cls)()
