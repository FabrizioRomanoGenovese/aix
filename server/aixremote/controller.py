"""Turns control events into actions. Events are queued and handled by one thread."""

from __future__ import annotations

import http.client
import json
import logging
import os
import queue
import threading
import time

from .aixd import AixError
from .feedback import notify
from .herdr import HerdrError
from .models import (
    APPROVE_RE,
    DEFAULT_LABELS,
    DENY_RE,
    ActionMenu,
    Menu,
    Panel,
    leds_for,
    pick_option,
)

log = logging.getLogger("aixremote.controller")


class Controller:
    """Turns control events into actions. Events are queued and handled by one thread."""

    def __init__(self, win, herdr, aix, voice, picker, say=notify, schedule=None,
                 detent_frames: int = 2, scroll_lines: int = 3, long_press_s: float = 0.6,
                 double_click_s: float = 0.4):
        self.win, self.herdr, self.aix, self.voice, self.picker, self.say = win, herdr, aix, voice, picker, say
        self.schedule = schedule or (lambda delay, fn: _start_timer(delay, fn))
        self.detent_frames, self.scroll_lines, self.long_press_s = detent_frames, scroll_lines, long_press_s
        self.double_click_s = double_click_s
        self.labels: dict[str, str] = {}  # what the connected device's controls are called (its profile's words)
        self.pending_click = False  # a first click is waiting to see whether a second follows
        self.click_at = 0.0
        self.click_token = 0
        self.pending_approve = False  # a first press of approve is waiting to see whether a second follows
        self.approve_at = 0.0
        self.approve_pane = ""
        self.approve_token = 0
        self.ctx: ActionMenu | None = None
        self.menu_from = "session"  # where the picker / right-click menu returns to: the session or the panel
        self.mode = "session"
        self.live: list[dict] | None = None
        self.snap: dict | None = None
        self.panel: Panel | None = None
        self.menu: Menu | None = None
        self.force_sid = ""  # a resume aixd asked us to confirm: picking it again forces it
        self.scrolled: dict[str, int] = {}
        self.consumed: set[str] = set()
        self.acc = 0
        self.last_turn = 0.0
        self.dial_down = False
        self.dial_token = 0
        self._last_refresh = 0.0
        self.aix_up: bool | None = None  # is the aix window there? (None: not known yet)
        self.launch_until = 0.0
        self.last_hint = 0.0
        self.lock = threading.Lock()
        self.q: queue.Queue = queue.Queue()

    # -- plumbing

    def post(self, kind: str, name: str = "") -> None:
        self.q.put((kind, name))

    def button(self, role: str, down: bool) -> None:
        """A device button (`talk`, `approve`, `deny`, or the dial's press) went down or up."""
        self.post("down" if down else "up", role)

    def turn(self, ticks: int) -> None:
        """The dial turned by this many ticks (signed; + is clockwise). A tick is the device's finest step:
        scrolling follows every tick, lists move once per `detent_frames` of them."""
        for _ in range(abs(ticks)):
            self.post("down", "dial_right" if ticks > 0 else "dial_left")  # a turn has no release

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                ev = self.q.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                self.handle(*ev)
            except (OSError, HerdrError, AixError) as e:
                self.say("aix remote", str(e))
            except Exception:
                log.exception("event %s", ev)

    def device_lost(self) -> None:
        """The device went away (or let go): forget everything that waits for a release."""
        self.voice.stop()
        self.consumed.clear()
        self.dial_down = False
        self.dial_token += 1
        self.pending_click = False
        self.click_token += 1
        self.pending_approve = False
        self.approve_token += 1
        if self.mode != "session":
            self.picker.close()
        self.mode, self.panel, self.menu, self.ctx = "session", None, None, None

    def refresh(self, max_age: float = 0.0) -> None:
        if time.monotonic() - self._last_refresh < max_age:
            return
        self._last_refresh = time.monotonic()
        try:
            live = self.aix.live()
        except (OSError, AixError, http.client.HTTPException, KeyError) as e:
            if self.live is not None:
                log.warning("aixd unreachable: %s", e)
            live = None
        try:
            snap = self.herdr.snapshot()
        except (OSError, HerdrError, KeyError, ValueError):
            snap = self.snap
        up = self.win.present()
        with self.lock:
            self.live, self.snap, self.aix_up = live, snap, up

    @property
    def focused(self) -> str | None:
        return (self.snap or {}).get("focused_pane_id")

    def session(self, pane: str | None = None) -> dict | None:
        pane = pane or self.focused
        return next((s for s in self.live or [] if s["pane_id"] == pane), None)

    def leds(self) -> dict[str, str]:
        """The effect wanted on each role's light: `approve`, `deny`, `dial` -> off / solid / breathe."""
        with self.lock:
            return leds_for(self.mode, self.live, self.focused, self.voice.active, self.aix_up is not False)

    # -- dispatch

    def handle(self, kind: str, name: str) -> None:
        if kind == "menu_closed":  # the overlay window was closed by hand
            if self.mode in ("menu", "ctx"):
                self._return_from_overlay(window_open=False)
            elif self.mode == "panel":
                self._leave_panel(window_open=False)
            return
        if kind == "resize":
            {"panel": self._panel_draw, "menu": self._menu_draw, "ctx": self._ctx_draw}.get(self.mode, lambda: None)()
            return
        if kind == "approve":  # the approve button's double-press window ran out: it was a single press
            if self.pending_approve and name == str(self.approve_token):
                self.pending_approve = False
                self._approve_single(self.approve_pane)
            return
        if kind == "click":  # the single-click timer ran out: nobody clicked again
            if self.pending_click and name == str(self.click_token):
                self.pending_click = False
                self._single_click()
            return
        if kind == "long":
            if self.mode in ("session", "panel") and self.dial_down and name == str(self.dial_token):
                self.dial_down = False
                self.pending_click = False
                self.click_token += 1
                self.consumed.add("dial")  # the release that follows must not count as a click
                self._open_ctx()
            return
        pressed = kind == "down"
        overlay = self.mode in ("menu", "ctx")
        if pressed and not overlay:
            # a spin is ~100 frames/s: look at the window and herdr at most 4 times a second then
            self.refresh(max_age=0.25 if name in ("dial_left", "dial_right") else 0.0)
            if self.aix_up is False:
                self._aix_absent(name)
                return
        if pressed and not overlay and not self.win.focused():
            self.win.focus()  # the first press only brings aix to the front
            self.consumed.add(name)
            return
        if not pressed:
            if name in self.consumed:
                self.consumed.discard(name)
                return
            self._release(name)
            return
        self.consumed.discard(name)
        if overlay:
            self.refresh(max_age=0.25 if name in ("dial_left", "dial_right") else 0.0)
        self._press(name)

    def _aix_absent(self, name: str) -> None:
        """aix is not running. A wheel click starts it; the other controls would act on sessions
        nobody can see, so they only say so."""
        self.consumed.add(name)  # the release that follows is not a click
        now = time.monotonic()
        starting = now < self.launch_until
        if name == "dial" and not starting:
            self.launch_until = now + 15  # a second click while it starts must not start another
            try:
                workspace = self.win.launch()
            except (OSError, json.JSONDecodeError, KeyError) as e:
                self.launch_until = 0.0
                self.say("cannot start aix", str(e))
                return
            self.say("starting aix", f"workspace {workspace}")
        elif name not in ("dial_left", "dial_right") or now - self.last_hint > 3:
            self.last_hint = now
            self.say("aix is starting" if starting else "aix is not running", "" if starting else f"click the {self.label('dial')} to start it")

    def label(self, role: str) -> str:
        """What the connected device calls this control (its profile's word)."""
        return {**DEFAULT_LABELS, **self.labels}.get(role, role)

    def _turn_steps(self, name: str) -> int:
        """Wheel frames -> whole detents (signed). The unit sends about two frames per click."""
        now = time.monotonic()
        d = 1 if name == "dial_right" else -1
        if now - self.last_turn > 0.4 or (self.acc and (self.acc > 0) != (d > 0)):
            self.acc = 0
        self.last_turn = now
        self.acc += d
        steps = int(self.acc / self.detent_frames)
        self.acc -= steps * self.detent_frames
        return steps

    def _press(self, name: str) -> None:
        turning = name in ("dial_left", "dial_right")
        if self.mode == "session":
            if turning:
                self._scroll(1 if name == "dial_right" else -1)
            elif name == "talk":
                self._voice_down()
            elif name == "approve":
                self._approve()
            elif name == "deny":
                self._deny()
            else:
                self._dial_press()
        elif self.mode == "panel":
            if turning:
                steps = self._turn_steps(name)
                if steps:
                    self._panel_move(steps)
            elif name == "talk":
                self.panel.next_group()
                self._panel_draw()
            elif name == "approve":
                self._panel_enter()
            elif name == "deny":
                self._panel_back()
            else:
                self._dial_press()
        elif self.mode == "menu":
            if turning:
                steps = self._turn_steps(name)
                if steps:
                    self.menu.move(steps)
                    self._menu_draw()
            elif name == "approve":
                self._menu_enter()
            elif name == "deny":
                if not self.menu.back():
                    self._close_menu()
                else:
                    self._menu_draw()
            elif name == "dial":
                self._dial_press(long_press=False)
        elif self.mode == "ctx":
            if turning:
                steps = self._turn_steps(name)
                if steps:
                    self.ctx.move(steps)
                    self._ctx_draw()
            elif name == "approve":
                self._ctx_enter()
            elif name == "deny":
                if self.ctx.back():
                    self._ctx_draw()
                else:
                    self._return_from_overlay()
            elif name == "dial":
                self._dial_press(long_press=False)

    def _dial_press(self, long_press: bool = True) -> None:
        """Wheel down: it is a click on release, or (session, panel) a long press if held."""
        self.dial_down = True
        self.dial_token += 1
        if long_press:
            token = str(self.dial_token)
            self.schedule(self.long_press_s, lambda: self.post("long", token))

    def _wheel_click(self) -> None:
        """The wheel is a mouse. Click: panel <-> session. Double click: the model / effort / mode picker.
        Hold: the pane's right-click menu. Inside a menu a click selects at once."""
        if self.mode == "menu":
            self._menu_enter()
            return
        if self.mode == "ctx":
            self._ctx_enter()
            return
        now = time.monotonic()
        if self.pending_click and now - self.click_at < self.double_click_s:
            self.pending_click = False
            self.click_token += 1  # the waiting single click is cancelled
            self._open_menu()
            return
        # a single click has to wait out the double-click window before it is one
        self.pending_click, self.click_at = True, now
        self.click_token += 1
        token = str(self.click_token)
        self.schedule(self.double_click_s, lambda: self.post("click", token))

    def _single_click(self) -> None:
        if self.mode == "session":
            self._enter_panel()
        elif self.mode == "panel":
            self._leave_panel()  # back to the session, keeping the place the panel moved to

    def _release(self, name: str) -> None:
        if name == "talk" and self.voice.active:
            self.voice.stop()
        elif name == "dial" and self.dial_down:
            self.dial_down = False
            self.dial_token += 1  # cancels a pending long-press
            self._wheel_click()

    # -- SESSION

    def _scroll(self, direction: int) -> None:
        pane = self.focused
        if not pane:
            return
        info = self._pane_scroll(pane)
        if info.get("max_offset_from_bottom", 0) > 0 or self.scrolled.get(pane):
            # herdr keeps scrollback for this pane (agy, inline agents): move its viewport.
            # wheel right = down = towards the newest output
            top = info.get("max_offset_from_bottom") or 100000
            cur = self.scrolled.get(pane, info.get("offset_from_bottom", 0))
            off = min(top, max(0, cur - direction * self.scroll_lines))
            self.scrolled[pane] = off
            self.herdr.scroll(pane, off)
        else:
            # a full-screen app (claude) has no scrollback for herdr to scroll: it scrolls itself, on the
            # mouse wheel. Send it wheel events, which move its view one row each.
            col, row = self._pane_centre(pane, info)
            button = 65 if direction > 0 else 64  # SGR mouse report: 64 wheel up, 65 wheel down
            self.herdr.send_text(pane, f"\x1b[<{button};{col};{row}M" * self.scroll_lines)

    def _pane_scroll(self, pane: str) -> dict:
        for p in (self.snap or {}).get("panes", []):
            if p.get("pane_id") == pane:
                return p.get("scroll") or {}
        return {}

    def _pane_centre(self, pane: str, info: dict) -> tuple[int, int]:
        """Column and row (1-based) in the middle of the pane, where a wheel event lands in its content."""
        width = 80
        for lay in (self.snap or {}).get("layouts", []):
            for p in lay.get("panes", []):
                if p.get("pane_id") == pane:
                    width = (p.get("rect") or {}).get("width") or width
        return max(1, width // 2), max(1, (info.get("viewport_rows") or 24) // 2)

    def _voice_down(self) -> None:
        pane = self.focused
        s = self.session(pane)
        if not s:
            return
        if s["status"] == "blocked":
            self.say("answer the dialog first", "dictation is off while a question is open")
            self.consumed.add("talk")
            return
        if self.voice.start(pane, s["agent"]):
            self.note("listening…", s["agent"])
        else:
            self.consumed.add("talk")

    def _approve(self) -> None:
        s = self.session()
        if not s:
            return
        if s["status"] == "blocked":
            i = pick_option(s.get("choice"), APPROVE_RE)
            if i is None:
                self.say("unknown dialog", "decide this one yourself")
                return
            self.aix.choose(s["pane_id"], i)
            self.note("approved")
            return
        # Nothing to approve: the approve button submits what is typed. Pressed twice it submits it *now*
        # (ctrl+enter) instead of waiting its turn, so a single press has to wait out the double-press window.
        now = time.monotonic()
        if self.pending_approve and now - self.approve_at < self.double_click_s and self.approve_pane == s["pane_id"]:
            self.pending_approve = False
            self.approve_token += 1  # the waiting single press is cancelled
            self.herdr.send_keys(s["pane_id"], ["ctrl+enter"])
            self.note("send now")
            return
        self.pending_approve, self.approve_at, self.approve_pane = True, now, s["pane_id"]
        self.approve_token += 1
        token = str(self.approve_token)
        self.schedule(self.double_click_s, lambda: self.post("approve", token))

    def _approve_single(self, pane: str) -> None:
        self.refresh()
        s = self.session(pane)
        # re-check: a dialog may have opened meanwhile, and Enter would answer it with its default
        if s and s["status"] in ("idle", "done"):
            self.herdr.send_keys(pane, ["enter"])

    def _deny(self) -> None:
        s = self.session()
        if not s:
            return
        if s["status"] == "blocked":
            i = pick_option(s.get("choice"), DENY_RE)
            if i is None:
                self.herdr.send_keys(s["pane_id"], ["esc"])
            else:
                self.aix.choose(s["pane_id"], i)
            self.note("denied")
        else:
            self._clear_or_interrupt(s["pane_id"])

    def _clear_or_interrupt(self, pane: str) -> None:
        """Nothing to deny. Text typed or dictated in the prompt box goes first; only an empty box is interrupted."""
        try:
            typed = self.aix.typed_text(pane)
        except (OSError, AixError):
            typed = None  # can't tell: behave as before
        if typed:
            try:
                cleared = self.aix.clear_box(pane)
            except (OSError, AixError) as e:
                self.say("could not clear the text", str(e))
                return
            if cleared is not False:
                self.note("text cleared")
            else:
                self.say("text not cleared", "it is still there")
            return
        self.herdr.send_keys(pane, ["esc"])
        self.note("interrupt")

    # -- PANEL

    def _enter_panel(self) -> None:
        if not self.snap:
            return
        snap = self.snap
        origin = {"workspace": snap.get("focused_workspace_id"), "tab": snap.get("focused_tab_id"), "pane": snap.get("focused_pane_id")}
        agents = [a for a, v in (self.aix_agents() or {}).items() if v.get("installed")] or ["claude"]
        cwd = (self.session(origin["pane"]) or {}).get("cwd") \
            or next((p.get("cwd") for p in snap.get("panes", []) if p.get("pane_id") == origin["pane"]), None) or ""
        self.panel = Panel(snap, agents, origin, cwd)
        self.force_sid = ""
        self.mode = "panel"
        if self._open_window():
            self._panel_draw()
        else:
            self._panel_say()  # no overlay: fall back to notifications

    def _open_window(self) -> bool:
        """Show the overlay. It takes the keyboard when it appears, so hand that straight back to aix."""
        was_open = self.picker.is_open
        if not self.picker.open():
            return False
        if not was_open:
            self.win.focus()
        return True

    def _panel_draw(self) -> None:
        if self.picker.is_open:
            self.picker.show(self.panel.render(self.picker.rows, self.picker.cols, self.labels))
        else:
            self._panel_say()

    def aix_agents(self) -> dict:
        try:
            return self.aix.info().get("agents", {})
        except (OSError, AixError, http.client.HTTPException):
            return {}

    def note(self, title: str, body: str = "") -> None:
        """Confirm something that is already on screen in aix: silent while aix is in front.

        The controls only act on aix once it is in front, so a banner would just repeat what the
        window shows. Refusals, errors and anything that is not visible there still go through
        self.say, and so does a confirmation when aix is not in front."""
        if self.win.focused():
            log.info("%s %s", title, body)
        else:
            self.say(title, body)

    def _panel_say(self) -> None:
        self.say("panel · " + self.panel.name, self.panel.describe())

    def _panel_focus(self, target: tuple[str, str]) -> None:
        kind, ident = target
        {"workspace": self.herdr.focus_workspace, "tab": self.herdr.focus_tab, "pane": self.herdr.focus_pane}.get(kind, lambda _: None)(ident)

    def _panel_move(self, steps: int) -> None:
        target = self.panel.move(steps)
        if target:
            self._panel_focus(target)
        self._panel_draw()

    def _leave_panel(self, window_open: bool = True) -> None:
        if window_open:
            self.picker.close()
        self.mode, self.panel = "session", None
        self.refresh()
        s = self.session()
        self.note("session", (s.get("name") or s.get("title") or s["pane_id"]) if s else "")

    def _panel_enter(self) -> None:
        cur = self.panel.current()
        if cur and cur[1][0] == "newtab":
            self.panel.pick_agent_for_tab(cur[1][1])
            self._panel_draw()
            return  # which agent is asked next
        elif cur and cur[1][0] == "history":
            self._list_history(cur[1][1])
            return  # which session is asked next
        elif cur and cur[1][0] == "resume":
            if not self._resume(cur[1][1]):
                return
        elif cur and cur[1][0] in ("newhere", "newfolder", "dir", "usefolder"):
            self._new_step(cur[1])
            return  # the walk goes on in the panel
        elif cur and cur[1][0] == "new":
            folder = self.panel.folder
            try:
                started = self.aix.new_session(cur[1][1], folder)
                self.note("new session", f"{cur[1][1]} in {folder}")
            except AixError as e:
                self.say("could not start it", str(e))
                return
            if isinstance(started, dict) and started.get("pane_id"):
                self._focus_new(started["pane_id"])
        self._leave_panel()

    def _list_history(self, agent: str) -> None:
        try:
            past = self.aix.history(agent)
        except (OSError, AixError, http.client.HTTPException, KeyError) as e:
            self.say("could not list sessions", str(e))
            return
        self.panel.show_history(agent, past)
        self._panel_draw()

    def _resume(self, sid: str) -> bool:
        """Go to a past session: the pane it already runs in, else resume it. False: stay in the list."""
        entry = next((s for s in self.panel.past if s["id"] == sid), {})
        live = entry.get("live")
        if not live:
            try:
                live = self.aix.resume(self.panel.past_agent, sid, force=sid == self.force_sid)
            except AixError as e:
                if e.status == 409 and "resume anyway" in str(e):
                    self.force_sid = sid
                    self.say("active elsewhere just now", f"{self.label('approve')} again to resume anyway")
                else:
                    self.say("could not resume it", str(e))
                return False
            self.note("resumed", entry.get("title") or sid[:8])
        if live.get("pane_id"):
            self._focus_new(live["pane_id"])
        return True

    def _new_step(self, target: tuple[str, str]) -> None:
        """One step of the 'new' walk: this folder -> agent, another folder -> browse (open a folder,
        start here) -> agent. The session itself starts when an agent is picked."""
        kind, value = target
        p = self.panel
        if kind == "newhere":
            p.pick_folder(value, "here")
        elif kind == "usefolder":
            p.pick_folder(value, "browse")
        elif kind == "dir":
            if not self._browse(value):
                return
        else:  # newfolder: start next to where you are (a sibling is the likely goal), else in it, else at the roots
            here = p.here
            if not (self._browse(os.path.dirname(here), select=here, quiet=True)
                    or self._browse(here, quiet=True) or self._browse(None)):
                return
        self._panel_draw()

    def _browse(self, path: str | None, select: str | None = None, quiet: bool = False) -> bool:
        """Show a folder of aixd's listing in the panel. False (and a banner unless quiet) if aixd would not list it."""
        try:
            listing = self.aix.fs(path)
        except (OSError, AixError, http.client.HTTPException, ValueError) as e:
            if not quiet:
                self.say("could not list folders", str(e))
            return False
        self.panel.show_listing(listing, select)
        return True

    def _new_back(self) -> bool:
        """Back inside the 'new' walk: agent -> where you chose the folder, folder -> its parent, roots -> the first
        question. False when there is no earlier step (the panel's own back applies)."""
        p = self.panel
        if p.name != "new" or p.stage == "where":
            return False
        if p.stage == "agent":
            p.back_from_agent()
        else:
            here = (p.listing or {}).get("path")
            if not here:
                p.back_to_where()
            elif not self._browse((p.listing or {}).get("parent"), select=here):
                return True  # aixd would not say; stay put (it has told you)
        self._panel_draw()
        return True

    NEW_PANE_WAIT_S = 2.0

    def _focus_new(self, pane: str) -> None:
        """Put the session that was just started in front (herdr leaves the old one focused)."""
        deadline = time.monotonic() + self.NEW_PANE_WAIT_S
        while True:
            try:
                info = next((p for p in self.herdr.snapshot().get("panes", []) if p.get("pane_id") == pane), None)
            except (OSError, HerdrError, KeyError, ValueError):
                info = None
            if info or time.monotonic() >= deadline:
                break
            time.sleep(0.2)  # herdr has not listed the pane yet
        ids = ((info or {}).get("workspace_id"), (info or {}).get("tab_id"), pane)
        for fn, ident in zip((self.herdr.focus_workspace, self.herdr.focus_tab, self.herdr.focus_pane), ids):
            if ident:
                try:
                    fn(ident)
                except (HerdrError, OSError) as e:
                    log.warning("could not focus the new session (%s): %s", ident, e)

    def _panel_back(self) -> None:
        if self._new_back():
            return
        if self.panel.name == "history" and self.panel.past_agent:
            self.panel.back_from_history()
            self._panel_draw()
            return
        o = self.panel.origin
        try:
            for fn, ident in ((self.herdr.focus_workspace, o["workspace"]), (self.herdr.focus_tab, o["tab"]), (self.herdr.focus_pane, o["pane"])):
                if ident:
                    try:
                        fn(ident)
                    except (HerdrError, OSError):
                        pass
        finally:
            self._leave_panel()  # back always leaves the panel, whatever herdr said

    # -- MENU

    def _open_menu(self) -> None:
        """The model / effort / mode picker of the focused pane (in the panel: of the highlighted one)."""
        origin = self.mode
        s = self.session()
        if not s or not s.get("agent"):
            self.say("no agent here")
            return
        info = self.aix_agents().get(s["agent"], {})
        options = {k: info.get(k) or [] for k in ("models", "efforts", "modes")}
        current = {"model": (s.get("ctx") or {}).get("model"), **self._current_box(s["pane_id"])}
        self.menu = Menu(s["pane_id"], s["agent"], options, current)
        if not self.menu.groups:
            self.say("nothing to pick", f"{s['agent']} exposes no model, effort or mode")
            self.menu = None
            return
        if not self._open_window():
            self.say("picker window did not open")
            self.menu = None
            return
        self.menu_from, self.mode = origin, "menu"
        self._menu_draw()

    def _menu_draw(self) -> None:
        self.picker.show(self.menu.render(self.picker.rows, self.picker.cols, self.labels))

    def _current_box(self, pane: str) -> dict:
        """The agent's permission mode and effort, as aixd reads them off the screen."""
        try:
            got = self.aix.ws_do([{"op": "box", "pane": pane, "on": True}],
                                 lambda m: m.get("t") == "box" and m.get("pane") == pane, timeout=2)
        except (OSError, AixError):
            return {}
        box = next((m for m in got if m.get("t") == "box"), {})
        return {"mode": box.get("mode"), "effort": box.get("effort")}

    def _close_menu(self) -> None:
        self._return_from_overlay()

    def _return_from_overlay(self, window_open: bool = True, to_origin: bool = True) -> None:
        """Leave the picker or the right-click menu: back to the panel it was opened from (the window stays
        and shows the panel again) or to the session (the window closes)."""
        self.menu = self.ctx = None
        if to_origin and self.menu_from == "panel" and self.panel and window_open:
            self.mode = "panel"
            self._panel_draw()
            return
        if window_open:
            self.picker.close()
        self.mode, self.panel = "session", None

    # -- RIGHT CLICK

    def _open_ctx(self) -> None:
        """Hold: herdr's own pane menu for the focused pane (in the panel: the highlighted one)."""
        pane = self.focused
        if not pane:
            self.say("no pane here")
            return
        s = self.session(pane)
        label = (s or {}).get("name") or (s or {}).get("agent") or ""
        origin = self.mode
        self.ctx = ActionMenu(pane, f"pane {pane}  {label}".rstrip(), agent=s is not None)
        if not self._open_window():
            self.say("menu window did not open")
            self.ctx = None
            return
        self.menu_from, self.mode = origin, "ctx"
        self._ctx_draw()

    def _ctx_draw(self) -> None:
        self.picker.show(self.ctx.render(self.picker.rows, self.picker.cols, self.labels))

    def _ctx_enter(self) -> None:
        act = self.ctx.enter()
        if act is None:
            self._ctx_draw()  # a level change, or "No"
            return
        pane = self.ctx.pane
        self._return_from_overlay(to_origin=False)  # the layout is about to change: end up in the session
        try:
            if act[0] == "split":
                self.herdr.split(act[1])
                self.note("split", act[1])
            elif act[0] == "zoom":
                self.herdr.zoom(pane)
                self.note("zoom", pane)
            elif act[0] == "clear":
                self.aix.prompt(pane, "/clear")  # the agent's own command; aixd also tracks the new conversation
                self.note("chat cleared", pane)
            elif act[0] == "close":
                self.herdr.close_pane(pane)
                self.note("pane closed", pane)
        except (HerdrError, OSError) as e:
            self.say("herdr refused", str(e))
        except AixError as e:
            self.say("could not clear the chat", str(e))

    def _menu_enter(self) -> None:
        pick = self.menu.enter()
        if pick is None:
            self._menu_draw()
            return
        kind, value = pick
        pane = self.menu.pane
        self._close_menu()
        try:
            if kind == "model":
                self.aix.prompt(pane, f"/model {value}")
                self.note("model", value)
            else:
                op = {"mode": {"op": "mode", "pane": pane, "mode": value}, "effort": {"op": "effort", "pane": pane, "level": value}}[kind]
                got = self.aix.ws_do([{"op": "box", "pane": pane, "on": True}, op],
                                     lambda m: m.get("t") == "error" or (m.get("t") == "box" and m.get(kind) == value), timeout=8)
                err = next((m for m in got if m.get("t") == "error"), None)
                if err:
                    self.say(f"{kind} not changed", err["message"])
                else:
                    self.note(f"{kind} → {value}")
        except (OSError, AixError) as e:
            self.say("could not apply", str(e))


def _start_timer(delay: float, fn) -> None:
    t = threading.Timer(delay, fn)
    t.daemon = True
    t.start()
