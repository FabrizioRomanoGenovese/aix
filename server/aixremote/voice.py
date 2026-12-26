"""Push-to-talk through the agent's own dictation (claude: hold space, agy: toggle F5; codex has none)."""

from __future__ import annotations

import logging
import re
import threading
import time

from .feedback import notify
from .herdr import HerdrError

log = logging.getLogger("aixremote.voice")


VOICE = {
    "claude": {"mode": "hold", "key": "space", "ready": r"listening|keep holding", "busy": r"listening|transcribing|keep holding"},
    "agy": {"mode": "toggle", "key": "f5", "ready": r"Recording", "busy": r"Recording|Transcrib"},
}


class Voice:
    """Drives the agent's own dictation while the device's microphone is the one recording.

    `capture(True)` asks the device to make its microphone the default source and returns whether it did;
    `capture(False)` gives the previous source back. Routing audio is the device's business, not ours."""

    MAX_HOLD_S = 90

    def __init__(self, herdr, say=notify, capture=lambda on: True):
        self.herdr, self.say, self.capture = herdr, say, capture
        self.thread: threading.Thread | None = None
        self.stop_evt = threading.Event()

    @property
    def active(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def start(self, pane: str, agent: str) -> bool:
        if self.active:
            self.say("still transcribing", "try again in a moment")
            return False
        spec = VOICE.get(agent)
        if not spec:
            self.say("no native voice", f"{agent} has no dictation key configured")
            return False
        if not self.capture(True):
            self.say("no microphone", "the device could not route its microphone")
            return False
        self.stop_evt.clear()
        self.thread = threading.Thread(target=self._run, args=(pane, spec), daemon=True)
        self.thread.start()
        return True

    def stop(self) -> None:
        self.stop_evt.set()

    def _screen(self, pane: str) -> str:
        try:
            return self.herdr.read(pane)
        except (OSError, HerdrError):
            return ""

    def _run(self, pane: str, spec: dict) -> None:
        ready, busy, key = re.compile(spec["ready"], re.I), re.compile(spec["busy"], re.I), spec["key"]
        sent = 0
        try:
            if spec["mode"] == "toggle":
                self.herdr.send_keys(pane, [key])  # start recording
                self.stop_evt.wait(self.MAX_HOLD_S)
                self.herdr.send_keys(pane, [key])  # stop: the agent types the transcript
            else:
                t0, ok = time.monotonic(), False
                # MAX_HOLD_S: if the release never arrives (device gone) do not type forever
                while not self.stop_evt.is_set() and time.monotonic() - t0 < self.MAX_HOLD_S:
                    self.herdr.send_keys(pane, [key])
                    sent += 1
                    self.stop_evt.wait(0.03)
                    if not ok and time.monotonic() - t0 > 0.3 and sent % 5 == 0:
                        ok = bool(ready.search(self._screen(pane)))
                    if not ok and time.monotonic() - t0 > 1.5:
                        self.herdr.send_keys(pane, ["backspace"] * sent)  # take back what we typed
                        self.say("voice is off in this session", "run /voice once in the agent")
                        return
                time.sleep(0.3)
            for _ in range(60):  # let the agent finish transcribing
                time.sleep(0.15)
                if not busy.search(self._screen(pane)):
                    break
        except (OSError, HerdrError) as e:
            self.say("voice failed", str(e))
        finally:
            self.capture(False)
