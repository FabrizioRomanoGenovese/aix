"""--dry-run: reads pass through, the named actions are only logged."""

from __future__ import annotations

import logging

log = logging.getLogger("aixremote.dryrun")


class DryRun:
    def __init__(self, inner, actions, name):
        self._inner, self._actions, self._name = inner, set(actions), name

    def __getattr__(self, attr):
        if attr in self._actions:
            return lambda *a, **k: log.info("dry-run: %s.%s%s", self._name, attr, a)
        return getattr(self._inner, attr)


class DryAix(DryRun):
    def ws_do(self, messages, until, timeout=10):
        acts = [m for m in messages if m.get("op") != "box"]  # watching a pane's box is a read
        if acts:
            log.info("dry-run: aix.ws_do%s", acts)
            return []
        return self._inner.ws_do(messages, until, timeout)


HERDR_ACTIONS = ("send_keys", "scroll", "focus_workspace", "focus_tab", "focus_pane", "split", "zoom", "close_pane",
                 "send_text", "create_tab")
AIX_ACTIONS = ("choose", "prompt", "new_session", "clear_box")
