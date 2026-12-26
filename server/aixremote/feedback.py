"""Desktop banners (freedesktop notifications), when notify-send exists."""

from __future__ import annotations

import logging
import shutil
import subprocess

log = logging.getLogger("aixremote.feedback")


def notify(title: str, body: str = "") -> None:
    log.info("%s %s", title, body)
    if shutil.which("notify-send"):
        subprocess.Popen(
            ["notify-send", "-a", "aix remote", "-t", "2500", "-h", "string:x-canonical-private-synchronous:aix-remote", title, body],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
