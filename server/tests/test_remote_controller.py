"""The aix remote controller, offline: control roles in, actions on fake herdr / aixd / window out.

Run:  cd server && python -m pytest tests/test_remote_controller.py
The real herdr, aixd and window manager are exercised by the live checks in docs/REMOTE.md.
"""

import os
import re
import socket
import struct
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from aixremote import aixd, controller, herdr, models, picker

# the names the tests use, whichever module they live in
br = SimpleNamespace(
    **{n: getattr(m, n) for m, ns in (
        (aixd, ("AixError", "_ws_frame", "_ws_read")), (controller, ("Controller",)), (herdr, ("HerdrError",)),
        (models, ("APPROVE_RE", "DENY_RE", "Menu", "Panel", "clip", "leds_for", "paint_status", "pick_option", "visible_slice")),
        (picker, ("Picker",))) for n in ns},
    os=os, time=time)


class FakeWindow:
    """What Picker asks of a window plug-in."""

    def __init__(self):
        self.overlays, self.fail = [], None

    def open_overlay(self, argv, width, height):
        if self.fail:
            raise self.fail
        self.overlays.append((argv, width, height))


class Websocket(unittest.TestCase):
    def test_client_frames_are_masked_and_roundtrip(self):
        for n in (5, 200, 70000):
            payload = bytes(range(256)) * (n // 256 + 1)
            payload = payload[:n]
            frame = br._ws_frame(payload)
            self.assertTrue(frame[1] & 0x80)  # masked, as RFC 6455 requires of clients
            a, b = socket.socketpair()
            with a, b:
                a.sendall(frame)
                self.assertEqual(br._ws_read(b), (1, payload))

    def test_server_frames_unmasked(self):
        a, b = socket.socketpair()
        with a, b:
            a.sendall(bytes([0x81, 0x05]) + b"hello" + bytes([0x89, 0x00]))
            self.assertEqual(br._ws_read(b), (1, b"hello"))
            self.assertEqual(br._ws_read(b), (9, b""))
            a.sendall(bytes([0x81, 126]) + struct.pack(">H", 300) + b"x" * 300)
            self.assertEqual(br._ws_read(b), (1, b"x" * 300))


# --------------------------------------------------------------------------- fakes for the controller

SNAP = {
    "focused_workspace_id": "w1", "focused_tab_id": "w1:t1", "focused_pane_id": "w1:p1",
    "workspaces": [
        {"workspace_id": "w1", "label": "aix", "number": 1, "agent_status": "idle"},
        {"workspace_id": "w2", "label": "lean", "number": 2, "agent_status": "working"},
        {"workspace_id": "w3", "label": "sm64", "number": 3, "agent_status": "idle"},
    ],
    "tabs": [
        {"tab_id": "w1:t1", "workspace_id": "w1", "label": "1", "number": 1},
        {"tab_id": "w1:t2", "workspace_id": "w1", "label": "agy", "number": 2},
        {"tab_id": "w2:t1", "workspace_id": "w2", "label": "1", "number": 1},
    ],
    "panes": [
        {"pane_id": "w1:p1", "workspace_id": "w1", "tab_id": "w1:t1", "agent": "claude", "agent_status": "idle", "cwd": "/home/x",
         "scroll": {"offset_from_bottom": 0, "max_offset_from_bottom": 500, "viewport_rows": 44}},
        {"pane_id": "w2:p1", "workspace_id": "w2", "tab_id": "w2:t1", "agent": "agy", "agent_status": "working",
         "scroll": {"offset_from_bottom": 0, "max_offset_from_bottom": 0, "viewport_rows": 40}},
        {"pane_id": "w3:p1", "workspace_id": "w3", "tab_id": "w3:t1", "agent": "codex", "agent_status": "idle"},
    ],
    "layouts": [{"workspace_id": "w2", "tab_id": "w2:t1", "panes": [{"pane_id": "w2:p1", "rect": {"x": 0, "y": 0, "width": 100, "height": 40}}]}],
}
CLAUDE_DIALOG = {"question": "Proceed?", "selected": 0,
                 "options": ["Yes", "Yes, and don't ask again for ls", "No, and tell Claude what to do differently"]}


def sess(pane, status, agent="claude", choice=None):
    return {"pane_id": pane, "status": status, "agent": agent, "choice": choice, "cwd": "/home/x", "name": pane, "ctx": {"model": "claude-opus-5-5"}}


class FakeWin:
    def __init__(self):
        self.is_focused, self.focus_calls = True, 0
        self.up, self.launches, self.launch_error = True, [], None

    def present(self):
        return self.up

    def launch(self):
        if self.launch_error:
            raise self.launch_error
        self.launches.append("6")
        return "6"

    def focused(self):
        return self.is_focused

    def focus(self):
        self.focus_calls += 1
        self.is_focused = True
        return True


class FakeHerdr:
    def __init__(self, snap):
        self.snap, self.calls = snap, []

    def snapshot(self):
        return self.snap

    def send_keys(self, pane, keys):
        self.calls.append(("keys", pane, keys))

    def send_text(self, pane, text):
        self.calls.append(("text", pane, text))

    def scroll(self, pane, off):
        self.calls.append(("scroll", pane, off))

    def focus_workspace(self, i):
        self.calls.append(("workspace", i))

    def focus_tab(self, i):
        self.calls.append(("tab", i))

    def focus_pane(self, i):
        self.calls.append(("pane", i))

    def split(self, direction):
        self.calls.append(("split", direction))

    def zoom(self, pane):
        self.calls.append(("zoom", pane))

    def close_pane(self, pane):
        self.calls.append(("close", pane))


def _dirs(path, parent, *names, git=()):
    return {"path": path, "parent": parent,
            "entries": [{"name": n, "path": f"{path}/{n}", "dir": True, "git": n in git} for n in names]}


# what aixd lists: two roots, /home/x and /data. Nothing above a root is allowed.
FS_TREE = {
    None: {"path": None, "parent": None, "entries": [{"name": "/home/x", "path": "/home/x", "dir": True},
                                                       {"name": "/data", "path": "/data", "dir": True}]},
    "/home/x": _dirs("/home/x", None, "aix", "lean", "notes", git=("aix",)),
    "/home/x/aix": _dirs("/home/x/aix", "/home/x", "android", "server"),
    "/home/x/lean": _dirs("/home/x/lean", "/home/x"),
    "/home/x/notes": _dirs("/home/x/notes", "/home/x"),
    "/data": _dirs("/data", None, "models"),
}


class FakeAix:
    def __init__(self, live):
        self.sessions, self.calls, self.ws_reply = live, [], []
        self.tree = FS_TREE
        self.typed, self.cleared = "", True  # the prompt box is empty; clearing it works
        self.started = {"pane_id": "w9:p1"}  # what aixd answers to "start a session"

    def live(self):
        return self.sessions

    def info(self):
        return {"agents": {
            "claude": {"installed": True, "models": ["opus", "sonnet", "haiku"], "efforts": ["low", "high"], "modes": ["manual", "plan"]},
            "codex": {"installed": True, "models": [], "efforts": [], "modes": []},
            "agy": {"installed": True, "models": ["flash"], "efforts": [], "modes": []}}}

    def choose(self, pane, i):
        self.calls.append(("choose", pane, i))

    def prompt(self, pane, text):
        self.calls.append(("prompt", pane, text))

    def new_session(self, agent, cwd):
        self.calls.append(("new", agent, cwd))
        return self.started

    past, resume_error = [], None

    def history(self, agent):
        self.calls.append(("history", agent))
        return self.past

    def resume(self, agent, sid, force=False):
        self.calls.append(("resume", agent, sid, force))
        if self.resume_error and not force:
            raise self.resume_error
        return self.started

    def fs(self, path):
        self.calls.append(("fs", path))
        if isinstance(self.tree, Exception):
            raise self.tree
        if path not in self.tree:
            raise br.AixError(403, {"message": "outside the allowed roots"})
        return self.tree[path]

    def typed_text(self, pane):
        self.calls.append(("typed?", pane))
        if isinstance(self.typed, Exception):
            raise self.typed
        return self.typed

    def clear_box(self, pane):
        self.calls.append(("clear", pane))
        if isinstance(self.cleared, Exception):
            raise self.cleared
        return self.cleared

    def ws_do(self, messages, until, timeout=10):
        acts = [m for m in messages if m["op"] != "box"]  # watching the box is read-only: not an action
        if acts:
            self.calls.append(("ws", acts))
        return self.ws_reply


class FakeVoice:
    def __init__(self):
        self.active, self.calls = False, []

    def start(self, pane, agent):
        self.calls.append(("start", pane, agent))
        self.active = True
        return True

    def stop(self):
        self.calls.append(("stop",))
        self.active = False


class FakePicker:
    def __init__(self):
        self.shown, self.opened, self.closed = [], 0, 0
        self.is_open, self.rows, self.cols = False, 14, 60

    def open(self):
        if not self.is_open:
            self.opened += 1
        self.is_open = True
        return True

    def show(self, text):
        self.shown.append(text)

    def close(self):
        self.closed += 1
        self.is_open = False


class ControllerCase(unittest.TestCase):
    def setUp(self):
        self.win, self.herdr, self.voice, self.picker = FakeWin(), FakeHerdr(dict(SNAP)), FakeVoice(), FakePicker()
        self.aix = FakeAix([sess("w1:p1", "idle"), sess("w2:p1", "working", "agy"), sess("w3:p1", "idle", "codex")])
        self.said, self.timers = [], []
        self.ctl = br.Controller(self.win, self.herdr, self.aix, self.voice, self.picker,
                                 say=lambda *a: self.said.append(a), schedule=lambda d, fn: self.timers.append((d, fn)),
                                 detent_frames=2, scroll_lines=3)
        self.ctl.refresh()

    def press(self, name, release=True):
        self.ctl.handle("down", name)
        if release and name not in ("dial_left", "dial_right"):
            self.ctl.handle("up", name)

    def fire(self, delay):
        """Run the timer the controller scheduled with this delay (the others stay)."""
        for i in range(len(self.timers) - 1, -1, -1):  # the latest one: earlier presses leave stale timers
            d, fn = self.timers[i]
            if d == delay:
                del self.timers[i]
                fn()
                self.drain()
                return
        self.fail(f"no timer with delay {delay}: {[d for d, _ in self.timers]}")

    def click(self):
        """A single click, once the double-click window has run out."""
        self.press("dial")
        self.fire(self.ctl.double_click_s)

    def double_click(self):
        self.press("dial")
        self.press("dial")

    def hold(self):
        """A long press, release included."""
        self.ctl.handle("down", "dial")
        self.fire(self.ctl.long_press_s)
        self.ctl.handle("up", "dial")

    def enter_panel(self):
        self.click()
        self.assertEqual(self.ctl.mode, "panel")

    def drain(self):  # run what the worker thread would have run
        while not self.ctl.q.empty():
            self.ctl.handle(*self.ctl.q.get_nowait())

    def set_state(self, *sessions):
        self.aix.sessions = list(sessions)
        self.ctl.refresh()


class FocusRule(ControllerCase):
    def test_first_press_only_brings_aix_to_the_front(self):
        self.set_state(sess("w1:p1", "blocked", choice=CLAUDE_DIALOG))
        self.win.is_focused = False
        self.press("approve")
        self.assertEqual((self.win.focus_calls, self.aix.calls), (1, []))  # focused, nothing approved
        self.press("approve")
        self.assertEqual(self.aix.calls, [("choose", "w1:p1", 0)])  # the second press acts

    def test_release_of_a_consumed_press_is_ignored(self):
        self.win.is_focused = False
        self.ctl.handle("down", "talk")
        self.ctl.handle("up", "talk")
        self.assertEqual(self.voice.calls, [])


class AixNotRunning(ControllerCase):
    def setUp(self):
        super().setUp()
        self.win.up = False
        self.ctl.refresh()

    def test_wheel_click_starts_aix_once(self):
        self.press("dial")
        self.assertEqual(self.win.launches, ["6"])
        self.assertEqual(self.said[-1][0], "starting aix")
        self.press("dial")  # impatient second click while it starts
        self.assertEqual(self.win.launches, ["6"])
        self.assertEqual(self.ctl.mode, "session")  # not a click on the panel either

    def test_a_click_that_fails_to_start_can_be_retried(self):
        self.win.launch_error = OSError("hyprland is gone")
        self.press("dial")
        self.assertEqual((self.win.launches, self.said[-1][0]), ([], "cannot start aix"))
        self.win.launch_error = None
        self.press("dial")
        self.assertEqual(self.win.launches, ["6"])

    def test_everything_else_only_says_why(self):
        self.set_state(sess("w1:p1", "blocked", choice=CLAUDE_DIALOG))
        for name in ("talk", "approve", "deny"):
            self.press(name)
        self.press("dial_right")
        self.assertEqual((self.aix.calls, self.herdr.calls, self.voice.calls, self.win.launches), ([], [], [], []))
        self.assertEqual(self.said[0], ("aix is not running", "click the wheel to start it"))

    def test_spinning_the_wheel_does_not_spam_notifications(self):
        for _ in range(40):
            self.press("dial_left")
        self.assertEqual(len(self.said), 1)

    def test_normal_service_resumes_when_it_is_up(self):
        self.press("dial")
        self.win.up = True
        self.ctl.refresh()
        self.press("deny")
        self.assertEqual(self.herdr.calls, [("keys", "w1:p1", ["esc"])])

    def test_wheel_invites_the_click(self):
        self.assertEqual(self.ctl.leds(), {"approve": "off", "deny": "off", "dial": "breathe"})


class SessionMode(ControllerCase):
    def test_approve_and_deny_a_dialog(self):
        self.set_state(sess("w1:p1", "blocked", choice=CLAUDE_DIALOG))
        self.press("approve")
        self.press("deny")
        self.assertEqual(self.aix.calls, [("choose", "w1:p1", 0), ("choose", "w1:p1", 2)])

    def test_unknown_dialog_is_never_answered(self):
        self.set_state(sess("w1:p1", "blocked", choice={"options": ["Option A", "Option B"]}))
        self.press("approve")
        self.assertEqual((self.aix.calls, self.herdr.calls), ([], []))

    def test_deny_with_nothing_to_deny_and_an_empty_box_interrupts(self):
        self.press("deny")
        self.assertEqual(self.herdr.calls, [("keys", "w1:p1", ["esc"])])
        self.assertEqual(self.aix.calls, [("typed?", "w1:p1")])

    def test_deny_clears_text_in_the_box_instead_of_interrupting(self):
        self.aix.typed = "please refactor the parser"
        self.press("deny")
        self.assertEqual(self.aix.calls, [("typed?", "w1:p1"), ("clear", "w1:p1")])
        self.assertEqual(self.herdr.calls, [])  # no interrupt

    def test_deny_again_after_clearing_interrupts(self):
        self.aix.typed = "dictated text"
        self.press("deny")
        self.aix.typed = ""
        self.press("deny")
        self.assertEqual(self.herdr.calls, [("keys", "w1:p1", ["esc"])])

    def test_deny_clears_text_while_the_agent_is_working_too(self):
        self.set_state(sess("w1:p1", "working"))
        self.aix.typed = "queued thought"
        self.press("deny")
        self.assertEqual((self.aix.calls[-1], self.herdr.calls), (("clear", "w1:p1"), []))

    def test_deny_interrupts_when_the_box_cannot_be_read(self):
        for unreadable in (None, OSError("aixd gone")):
            self.herdr.calls.clear()
            self.aix.typed = unreadable
            self.press("deny")
            self.assertEqual(self.herdr.calls, [("keys", "w1:p1", ["esc"])], unreadable)

    def test_deny_does_not_interrupt_when_clearing_fails(self):
        self.aix.typed, self.aix.cleared = "something", OSError("timed out")
        self.press("deny")
        self.assertEqual(self.herdr.calls, [])

    def test_deny_never_reads_the_box_for_a_dialog(self):
        self.set_state(sess("w1:p1", "blocked", choice=CLAUDE_DIALOG))
        self.aix.typed = "text"
        self.press("deny")
        self.assertNotIn(("clear", "w1:p1"), self.aix.calls)
        self.assertNotIn(("typed?", "w1:p1"), self.aix.calls)

    def test_deny_a_dialog_without_a_no_option_sends_escape(self):
        self.set_state(sess("w1:p1", "blocked", choice={"options": ["Option A"]}))
        self.press("deny")
        self.assertEqual(self.herdr.calls, [("keys", "w1:p1", ["esc"])])

    def test_approve_on_idle_is_enter_and_on_working_is_nothing(self):
        self.press("approve")
        self.fire(self.ctl.double_click_s)
        self.set_state(sess("w1:p1", "working"))
        self.press("approve")
        self.fire(self.ctl.double_click_s)
        self.assertEqual(self.herdr.calls, [("keys", "w1:p1", ["enter"])])

    def test_a_single_press_waits_for_a_possible_second_one(self):
        self.press("approve")
        self.assertEqual(self.herdr.calls, [])  # Enter is held back
        self.fire(self.ctl.double_click_s)
        self.assertEqual(self.herdr.calls, [("keys", "w1:p1", ["enter"])])

    def test_double_press_submits_now_with_ctrl_enter_and_not_enter(self):
        self.press("approve")
        self.press("approve")
        self.fire(self.ctl.double_click_s)  # the first press's timer is stale
        self.assertEqual(self.herdr.calls, [("keys", "w1:p1", ["ctrl+enter"])])

    def test_double_press_works_while_the_agent_is_working_too(self):
        self.set_state(sess("w1:p1", "working"))
        self.press("approve")
        self.press("approve")
        self.assertEqual(self.herdr.calls, [("keys", "w1:p1", ["ctrl+enter"])])

    def test_a_dialog_that_opens_while_waiting_is_never_answered_by_the_held_back_enter(self):
        self.press("approve")
        self.set_state(sess("w1:p1", "blocked", choice=CLAUDE_DIALOG))
        self.fire(self.ctl.double_click_s)
        self.assertEqual((self.herdr.calls, self.aix.calls), ([], []))

    def test_approving_a_dialog_is_immediate(self):
        self.set_state(sess("w1:p1", "blocked", choice=CLAUDE_DIALOG))
        self.press("approve")
        self.assertEqual(self.aix.calls, [("choose", "w1:p1", 0)])

    def test_three_presses_are_a_submit_now_and_a_fresh_single(self):
        for _ in range(3):
            self.press("approve")
        self.fire(self.ctl.double_click_s)
        self.assertEqual(self.herdr.calls, [("keys", "w1:p1", ["ctrl+enter"]), ("keys", "w1:p1", ["enter"])])

    def test_wheel_scrolls_a_full_screen_app_with_wheel_events(self):
        self.herdr.snap = dict(SNAP, focused_pane_id="w2:p1")
        self.ctl.refresh()
        self.press("dial_left")
        self.press("dial_right")
        up, down = "\x1b[<64;50;20M" * 3, "\x1b[<65;50;20M" * 3  # the pane's middle: 100 wide, 40 rows
        self.assertEqual(self.herdr.calls, [("text", "w2:p1", up), ("text", "w2:p1", down)])
        self.assertFalse(any(c[0] == "scroll" for c in self.herdr.calls))

    def test_a_pane_with_scrollback_is_scrolled_by_herdr(self):
        self.press("dial_left")
        self.assertEqual(self.herdr.calls, [("scroll", "w1:p1", 3)])  # not the app

    def test_scrolling_stops_at_the_end_of_the_scrollback(self):
        for _ in range(400):
            self.press("dial_left")
        self.assertEqual(self.herdr.calls[-1], ("scroll", "w1:p1", 500))

    def test_wheel_scrolls_the_focused_pane(self):
        for _ in range(2):
            self.press("dial_left")  # up: older output
        self.press("dial_right")
        for _ in range(5):
            self.press("dial_right")  # past the bottom stays at the bottom
        offsets = [c[2] for c in self.herdr.calls if c[0] == "scroll"]
        self.assertEqual(offsets[:3], [3, 6, 3])
        self.assertEqual(offsets[-1], 0)

    def test_voice_hold_starts_on_press_and_stops_on_release(self):
        self.press("talk", release=False)
        self.assertEqual(self.voice.calls, [("start", "w1:p1", "claude")])
        self.ctl.handle("up", "talk")
        self.assertEqual(self.voice.calls[-1], ("stop",))

    def test_voice_is_refused_while_a_dialog_is_open(self):
        self.set_state(sess("w1:p1", "blocked", choice=CLAUDE_DIALOG))
        self.press("talk")
        self.assertEqual(self.voice.calls, [])

    def test_device_lost_lets_go_of_a_held_voice_key(self):
        self.press("talk", release=False)
        self.ctl.device_lost()
        self.assertEqual(self.voice.calls[-1], ("stop",))


class WheelGestures(ControllerCase):
    def test_a_single_click_waits_out_the_double_click_window_then_opens_the_panel(self):
        self.press("dial")
        self.assertEqual((self.ctl.mode, self.picker.opened), ("session", 0))  # could still be a double click
        self.fire(self.ctl.double_click_s)
        self.assertEqual((self.ctl.mode, self.picker.opened), ("panel", 1))

    def test_a_single_click_in_the_panel_returns_to_the_session_where_you_are(self):
        self.enter_panel()
        for _ in range(2):
            self.press("dial_right")
        self.herdr.calls.clear()
        self.click()
        self.assertEqual((self.ctl.mode, self.herdr.calls, self.picker.is_open), ("session", [], False))

    def test_a_double_click_opens_the_model_picker_and_not_the_panel(self):
        self.double_click()
        self.assertEqual((self.ctl.mode, self.ctl.menu.agent, self.ctl.panel), ("menu", "claude", None))
        self.fire(self.ctl.double_click_s)  # the first click's timer is stale now
        self.assertEqual(self.ctl.mode, "menu")

    def test_clicks_further_apart_than_the_window_are_two_single_clicks(self):
        self.click()
        self.assertEqual(self.ctl.mode, "panel")
        self.click()
        self.assertEqual(self.ctl.mode, "session")

    def test_a_double_click_in_the_panel_picks_for_the_highlighted_item_and_returns_to_the_panel(self):
        self.enter_panel()
        self.double_click()
        self.assertEqual((self.ctl.mode, self.picker.opened), ("menu", 1))  # the window is reused
        self.press("deny")
        self.assertEqual((self.ctl.mode, self.picker.is_open), ("panel", True))

    def test_holding_opens_herdrs_pane_menu_and_the_release_is_not_a_click(self):
        self.hold()
        self.assertEqual((self.ctl.mode, self.picker.opened), ("ctx", 1))
        self.assertEqual([label for label, _ in self.ctl.ctx.rows()], ["Split right", "Split down", "Zoom", "Clear chat", "Close pane"])
        self.assertEqual(self.ctl.mode, "ctx")

    def test_holding_cancels_a_click_that_was_still_waiting(self):
        self.press("dial")
        self.hold()
        self.fire(self.ctl.double_click_s)  # the stale single click
        self.assertEqual(self.ctl.mode, "ctx")

    def test_the_menu_acts_on_the_pane_in_focus_and_ends_in_the_session(self):
        self.hold()
        self.press("approve")  # Split right
        self.assertEqual((self.herdr.calls, self.ctl.mode, self.picker.is_open), ([("split", "right")], "session", False))

    def test_split_down_and_zoom(self):
        self.hold()
        self.press("dial_right")
        self.press("dial_right")  # Split down
        self.press("approve")
        self.hold()
        for _ in range(2):
            self.press("dial_right")
            self.press("dial_right")
        self.press("approve")
        self.assertEqual(self.herdr.calls[0], ("split", "down"))
        self.assertEqual(self.herdr.calls[1], ("zoom", "w1:p1"))

    def test_closing_a_pane_asks_first(self):
        self.hold()
        for _ in range(4):
            self.press("dial_right")
            self.press("dial_right")
        self.press("approve")  # Close pane -> are you sure
        self.assertEqual((self.herdr.calls, self.ctl.mode, self.ctl.ctx.confirm), ([], "ctx", True))
        self.press("approve")  # the cursor starts on "No"
        self.assertEqual((self.herdr.calls, self.ctl.ctx.confirm), ([], False))
        self.press("approve")  # Close pane again
        self.press("dial_right")
        self.press("dial_right")
        self.press("approve")  # Yes
        self.assertEqual(self.herdr.calls, [("close", "w1:p1")])
        self.assertEqual((self.ctl.mode, self.picker.is_open), ("session", False))

    def test_clear_chat_sends_the_agents_own_slash_clear_and_ends_in_the_session(self):
        self.hold()
        for _ in range(3):  # Split right, Split down, Zoom, then Clear chat
            self.press("dial_right")
            self.press("dial_right")
        self.press("approve")
        self.assertEqual((self.aix.calls, self.herdr.calls), ([("prompt", "w1:p1", "/clear")], []))
        self.assertEqual((self.ctl.mode, self.picker.is_open), ("session", False))

    def test_clear_chat_is_only_offered_next_to_an_agent(self):
        self.aix.sessions = []  # the focused pane runs no agent: /clear would land in a shell
        self.ctl.refresh()
        self.hold()
        self.assertEqual([label for label, _ in self.ctl.ctx.rows()], ["Split right", "Split down", "Zoom", "Close pane"])

    def test_close_pane_still_asks_when_there_is_no_clear_chat_item(self):
        self.aix.sessions = []
        self.ctl.refresh()
        self.hold()
        for _ in range(3):
            self.press("dial_right")
            self.press("dial_right")
        self.press("approve")  # Close pane -> are you sure
        self.assertEqual((self.herdr.calls, self.ctl.ctx.confirm), ([], True))
        self.press("deny")  # back: the cursor is on Close pane again
        self.assertEqual((self.ctl.ctx.confirm, self.ctl.ctx.cursor), (False, 3))

    def test_clear_chat_says_why_when_aixd_refuses(self):
        def refuse(pane, text):
            raise br.AixError(409, {"message": "the agent is waiting on a dialog; answer it first"})
        self.aix.prompt = refuse
        self.hold()
        for _ in range(3):
            self.press("dial_right")
            self.press("dial_right")
        self.press("approve")
        self.assertIn("could not clear the chat", [a[0] for a in self.said])
        self.assertEqual(self.ctl.mode, "session")

    def test_back_in_the_menu_goes_up_a_level_then_closes_it(self):
        self.hold()
        for _ in range(8):
            self.press("dial_right")
        self.press("approve")
        self.press("deny")
        self.assertEqual((self.ctl.mode, self.ctl.ctx.confirm), ("ctx", False))
        self.press("deny")
        self.assertEqual((self.ctl.mode, self.picker.is_open, self.herdr.calls), ("session", False, []))

    def test_a_wheel_click_selects_in_the_menu(self):
        self.hold()
        self.press("dial")
        self.assertEqual(self.herdr.calls, [("split", "right")])

    def test_holding_in_the_panel_is_a_right_click_on_the_highlighted_pane(self):
        self.enter_panel()
        self.press("talk")  # tabs
        self.press("talk")  # agents
        self.press("dial_right")
        self.press("dial_right")
        self.herdr.snap = dict(SNAP, focused_pane_id="w2:p1")  # what herdr now says is focused
        self.hold()
        self.assertEqual((self.ctl.mode, self.ctl.ctx.pane, self.picker.opened), ("ctx", "w2:p1", 1))
        self.press("deny")  # nothing chosen: back to the panel, window kept
        self.assertEqual((self.ctl.mode, self.picker.is_open), ("panel", True))

    def test_an_action_from_the_panel_ends_in_the_session(self):
        self.enter_panel()
        self.hold()
        self.press("approve")
        self.assertEqual((self.ctl.mode, self.picker.is_open, self.herdr.calls), ("session", False, [("split", "right")]))

    def test_closing_the_menu_window_by_hand_leaves_it(self):
        self.hold()
        self.picker.is_open = False
        self.ctl.handle("menu_closed", "")
        self.assertEqual((self.ctl.mode, self.picker.closed), ("session", 0))

    def test_herdr_refusing_an_action_is_reported_not_raised(self):
        def refuse(_):
            raise br.HerdrError("pane_not_found", "gone")
        self.herdr.split = refuse
        self.hold()
        self.press("approve")
        self.assertEqual((self.ctl.mode, self.said[-1][0]), ("session", "herdr refused"))


class PanelMode(ControllerCase):
    def test_the_panel_is_an_overlay_that_opens_and_closes_with_it(self):
        focus_before = self.win.focus_calls
        self.enter_panel()
        self.assertEqual((self.picker.opened, self.picker.closed), (1, 0))
        self.assertEqual(self.win.focus_calls, focus_before + 1)  # the overlay gave the keyboard back
        self.assertIn("SPACES", self.picker.shown[-1])
        self.press("deny")
        self.assertEqual((self.ctl.mode, self.picker.closed, self.picker.is_open), ("session", 1, False))

    def test_the_overlay_highlights_where_you_are(self):
        self.enter_panel()
        for _ in range(2):
            self.press("dial_right")
        self.assertIn("\x1b[7m ▶ 2. lean", self.picker.shown[-1])  # the cursor is on a bar
        self.press("talk")
        self.assertIn("TABS", self.picker.shown[-1])  # the active group is the lit one
        self.assertNotIn("SPACES", self.picker.shown[-1])

    def test_wheel_moves_focus_live(self):
        self.enter_panel()
        self.press("dial_right")
        self.assertEqual(self.herdr.calls, [])  # one frame is half a click
        self.press("dial_right")
        self.assertEqual(self.herdr.calls, [("workspace", "w2")])
        for _ in range(8):
            self.press("dial_right")  # clamps at the last space
        self.assertEqual(self.herdr.calls[-1], ("workspace", "w3"))

    def test_key1_jumps_between_groups(self):
        self.enter_panel()
        groups = []
        for _ in range(5):
            self.press("talk")
            groups.append(self.ctl.panel.name)
        self.assertEqual(groups, ["tabs", "agents", "new", "history", "spaces"])  # tabs come right after spaces

    def test_back_returns_to_where_you_were_and_closes_the_overlay(self):
        self.enter_panel()
        self.press("dial_right")
        self.press("dial_right")
        self.herdr.calls.clear()
        self.press("deny")
        self.assertEqual(self.herdr.calls, [("workspace", "w1"), ("tab", "w1:t1"), ("pane", "w1:p1")])
        self.assertEqual((self.ctl.mode, self.picker.is_open), ("session", False))

    def test_back_leaves_the_panel_even_if_herdr_fails(self):
        self.enter_panel()

        def boom(_):
            raise OSError("herdr is gone")
        self.herdr.focus_workspace = boom
        self.press("deny")
        self.assertEqual((self.ctl.mode, self.picker.is_open), ("session", False))

    def test_enter_keeps_the_new_place(self):
        self.enter_panel()
        self.herdr.calls.clear()
        self.press("approve")
        self.assertEqual((self.ctl.mode, self.herdr.calls, self.picker.is_open), ("session", [], False))

    def test_new_session_starts_where_you_are(self):
        self.ctl.NEW_PANE_WAIT_S = 0
        self.enter_panel()
        for _ in range(3):
            self.press("talk")  # spaces -> tabs -> agents -> new
        self.assertIn("new session in x  (this folder)", self.picker.shown[-1])  # named after w1:p1's cwd, /home/x
        self.assertIn("new session in another folder", self.picker.shown[-1])
        self.press("approve")  # this folder: which agent?
        self.assertEqual((self.ctl.mode, self.aix.calls), ("panel", []))  # nothing started yet
        self.assertEqual([label for label, _ in self.ctl.panel.items()], ["start claude", "start codex", "start agy"])
        self.assertIn("in /home/x", self.picker.shown[-1])
        self.press("approve")
        self.assertEqual(self.aix.calls, [("new", "claude", "/home/x")])
        self.assertEqual(self.ctl.mode, "session")

    def test_the_agent_is_picked_with_the_wheel(self):
        self.new_group()
        self.press("approve")
        for _ in range(2 * 2):
            self.press("dial_right")  # two clicks: claude -> codex -> agy
        self.press("approve")
        self.assertEqual(self.aix.calls, [("new", "agy", "/home/x")])

    PAST = [{"id": "aaaaaaaa-1", "title": "fix the\nbuild", "cwd": "/home/x/aix", "updated": 0, "live": None},
            {"id": "bbbbbbbb-2", "title": "running", "cwd": "/home/x/lean", "updated": 0,
             "live": {"pane_id": "w2:p1", "status": "working"}}]

    def history_group(self, agent_clicks=0):
        self.ctl.NEW_PANE_WAIT_S = 0
        self.aix.past = self.PAST
        self.enter_panel()
        for _ in range(4):
            self.press("talk")
        self.click_down(agent_clicks)
        self.press("approve")

    def test_history_lists_an_agents_sessions_and_back_returns_to_the_agents(self):
        self.history_group(agent_clicks=2)
        self.assertEqual(self.aix.calls, [("history", "agy")])
        self.assertEqual(len(self.rows()), 2)
        self.assertIn("aix: fix the build", self.rows()[0])
        self.assertTrue(self.rows()[1].endswith("[working]"))
        self.press("deny")
        self.assertEqual(self.rows(), ["claude sessions", "codex sessions", "agy sessions"])
        self.assertEqual(self.ctl.panel.cursor, 2)

    def test_history_resumes_a_past_session(self):
        self.history_group()
        self.press("approve")
        self.assertEqual(self.aix.calls[-1], ("resume", "claude", "aaaaaaaa-1", False))
        self.assertIn(("pane", "w9:p1"), self.herdr.calls)
        self.assertEqual(self.ctl.mode, "session")

    def test_history_goes_to_a_running_session_without_resuming(self):
        self.history_group()
        self.click_down(1)
        self.press("approve")
        self.assertEqual(self.aix.calls, [("history", "claude")])
        self.assertIn(("pane", "w2:p1"), self.herdr.calls)
        self.assertEqual(self.ctl.mode, "session")

    def test_history_asks_before_resuming_a_session_active_elsewhere(self):
        self.history_group()
        self.aix.resume_error = br.AixError(409, {"message": "active just now; resume anyway?"})
        self.press("approve")
        self.assertEqual(self.ctl.mode, "panel")
        self.press("approve")
        self.assertEqual(self.aix.calls[-1], ("resume", "claude", "aaaaaaaa-1", True))
        self.assertEqual(self.ctl.mode, "session")

    def new_group(self):
        self.ctl.NEW_PANE_WAIT_S = 0  # these tests never list the new pane: don't wait for it
        self.enter_panel()
        for _ in range(3):
            self.press("talk")

    def click_down(self, n):
        for _ in range(n * 2):
            self.press("dial_right")

    def rows(self):
        return [label for label, _ in self.ctl.panel.items()]

    def test_another_folder_opens_the_folder_browser_next_to_where_you_are(self):
        self.new_group()
        self.click_down(1)
        self.press("approve")  # another folder
        # /home is above the roots: aixd refuses it, so the browser opens in /home/x itself
        self.assertEqual(self.aix.calls, [("fs", "/home"), ("fs", "/home/x")])
        self.assertEqual(self.rows(), ["✓ start here  (x)", "aix/  ·git", "lean/", "notes/"])
        self.assertIn("/home/x", self.picker.shown[-1].split("\r\n")[2])  # the path sits under the group names
        self.assertEqual((self.ctl.mode, self.ctl.panel.cursor), ("panel", 0))

    def test_the_browser_opens_on_the_parent_with_the_cursor_on_the_folder_you_are_in(self):
        self.herdr.snap = dict(SNAP, panes=[dict(p, cwd="/home/x/aix") if p["pane_id"] == "w1:p1" else p for p in SNAP["panes"]])
        self.aix.sessions = [dict(s, cwd="/home/x/aix") if s["pane_id"] == "w1:p1" else s for s in self.aix.sessions]
        self.ctl.refresh()
        self.new_group()
        self.click_down(1)
        self.press("approve")
        self.assertEqual(self.aix.calls, [("fs", "/home/x")])
        self.assertEqual(self.ctl.panel.current()[0], "aix/  ·git")  # siblings are the likely goal

    def browse_to(self, *names):
        """Open the folder browser and walk into these folders by name."""
        self.new_group()
        self.click_down(1)
        self.press("approve")
        for name in names:
            for _ in range(10):  # the wheel clamps at the last row: a name that is not there ends the loop
                if self.ctl.panel.current()[1][1].endswith("/" + name):
                    break
                self.click_down(1)
            self.press("approve")

    def test_walking_into_a_folder_and_starting_there(self):
        self.browse_to("aix")
        self.assertEqual(self.rows(), ["✓ start here  (aix)", "android/", "server/"])
        self.assertEqual(self.ctl.panel.cursor, 0)  # on "start here": one more key 2 picks the folder
        self.press("approve")
        self.assertEqual([label for label, _ in self.ctl.panel.items()], ["start claude", "start codex", "start agy"])
        self.assertIn("in /home/x/aix", self.picker.shown[-1])
        self.click_down(1)
        self.press("approve")
        self.assertEqual(self.aix.calls[-1], ("new", "codex", "/home/x/aix"))
        self.assertEqual((self.ctl.mode, self.picker.is_open), ("session", False))

    def test_the_wheel_in_the_browser_changes_nothing_in_herdr(self):
        self.browse_to("aix")
        self.assertEqual([c for c in self.herdr.calls if c[0] in ("workspace", "tab", "pane")], [])

    def test_back_in_the_browser_walks_up_then_to_the_first_question_then_leaves(self):
        self.browse_to("aix")
        self.press("deny")  # up to /home/x, cursor on aix
        self.assertEqual((self.ctl.panel.listing["path"], self.ctl.panel.current()[0]), ("/home/x", "aix/  ·git"))
        self.press("deny")  # a root has no parent: the list of roots
        self.assertEqual(self.rows(), ["/home/x/", "/data/"])
        self.assertIn("choose a folder", self.picker.shown[-1])
        self.press("deny")  # the first question
        self.assertEqual((self.ctl.mode, self.ctl.panel.stage), ("panel", "where"))
        self.press("deny")  # and only now the panel's own back
        self.assertEqual((self.ctl.mode, self.picker.is_open), ("session", False))

    def test_the_roots_list_leads_to_the_other_root(self):
        self.browse_to()
        self.press("deny")  # up from /home/x: the roots
        self.click_down(1)
        self.press("approve")
        self.assertEqual(self.rows(), ["✓ start here  (data)", "models/"])

    def test_back_from_the_agents_returns_to_where_the_folder_was_chosen(self):
        self.new_group()
        self.press("approve")  # this folder
        self.press("deny")
        self.assertEqual((self.ctl.mode, self.ctl.panel.stage, self.ctl.panel.cursor), ("panel", "where", 0))
        self.click_down(1)
        self.press("approve")  # browse
        self.press("approve")  # start here
        self.assertEqual(self.ctl.panel.stage, "agent")
        self.press("deny")
        self.assertEqual((self.ctl.panel.stage, self.ctl.panel.listing["path"]), ("browse", "/home/x"))
        self.assertEqual(self.aix.calls[-1][0], "fs")  # nothing was started

    def test_leaving_the_new_group_forgets_a_walk_half_done(self):
        self.browse_to("aix")
        for _ in range(5):
            self.press("talk")  # the groups wrap around to new again
        self.assertEqual((self.ctl.panel.name, self.ctl.panel.stage), ("new", "where"))

    def test_a_folder_listing_aixd_refuses_says_so_and_stays_put(self):
        self.new_group()
        self.click_down(1)
        self.aix.tree = br.AixError(403, {"message": "permission denied"})
        self.press("approve")
        self.assertEqual(self.said[-1], ("could not list folders", "permission denied"))
        self.assertEqual((self.ctl.mode, self.ctl.panel.stage), ("panel", "where"))

    def test_a_folder_that_vanishes_while_browsing_keeps_the_listing(self):
        self.browse_to()
        del self.aix.tree["/home/x/lean"]
        self.click_down(2)  # start here -> aix -> lean
        self.press("approve")
        self.assertEqual(self.said[-1][0], "could not list folders")
        self.assertEqual((self.ctl.panel.stage, self.ctl.panel.listing["path"]), ("browse", "/home/x"))

    def test_the_folder_of_a_plain_shell_is_the_one_you_are_in(self):
        self.aix.sessions = []  # w1:p1 holds no agent session: its folder is herdr's
        self.ctl.refresh()
        self.new_group()
        self.press("approve")
        self.press("approve")
        self.assertEqual(self.aix.calls, [("new", "claude", "/home/x")])

    def test_without_any_folder_known_it_is_documents(self):
        self.aix.sessions, self.herdr.snap = [], dict(SNAP, panes=[dict(p, cwd=None) for p in SNAP["panes"]])
        self.ctl.refresh()
        self.new_group()
        self.press("approve")
        self.press("approve")
        self.assertEqual(self.aix.calls, [("new", "claude", os.path.expanduser("~/Documents"))])

    def test_a_session_aixd_refuses_to_start_keeps_the_agent_list(self):
        def refuse(agent, cwd):
            raise br.AixError(403, {"message": "outside the allowed roots"})
        self.aix.new_session = refuse
        self.new_group()
        self.press("approve")
        self.press("approve")
        self.assertEqual(self.said[-1], ("could not start it", "outside the allowed roots"))
        self.assertEqual((self.ctl.mode, self.ctl.panel.stage), ("panel", "agent"))

    def test_wheel_click_leaves_the_panel_from_any_step(self):
        self.browse_to("aix")
        self.click()
        self.assertEqual((self.ctl.mode, self.picker.is_open, self.aix.calls[-1][0]), ("session", False, "fs"))

    def tabs_new_entry(self):
        self.enter_panel()
        self.press("talk")  # tabs
        for _ in range(2 * 2):
            self.press("dial_right")  # two clicks (two frames each): past tab 1 and tab 2 to the entry that ends the list
        self.herdr.calls.clear()

    def test_the_tabs_list_ends_with_a_new_tab_entry(self):
        self.enter_panel()
        self.press("talk")  # tabs
        rows = [label for label, _ in self.ctl.panel.items()]
        self.assertEqual(rows[-1], "+ new tab in aix")

    def test_moving_onto_the_new_tab_entry_changes_nothing_in_herdr(self):
        self.tabs_new_entry()
        self.assertEqual(self.herdr.calls, [])
        self.assertIn("+ new tab in aix", self.picker.shown[-1])

    def test_enter_on_it_asks_which_agent(self):
        self.tabs_new_entry()
        self.press("approve")
        self.assertEqual([label for label, _ in self.ctl.panel.items()], ["start claude", "start codex", "start agy"])
        self.assertEqual((self.ctl.mode, self.herdr.calls, self.aix.calls), ("panel", [], []))

    def test_picking_the_agent_starts_it_in_that_folder_and_leaves_the_panel(self):
        self.tabs_new_entry()
        self.press("approve")
        self.press("approve")
        self.assertIn(("new", "claude", "/home/x"), self.aix.calls)
        self.assertEqual((self.ctl.mode, self.picker.is_open), ("session", False))

    def test_back_from_the_agents_returns_to_the_new_tab_entry(self):
        self.tabs_new_entry()
        self.press("approve")
        self.press("deny")
        self.assertEqual((self.ctl.panel.name, self.ctl.panel.current()[0]), ("tabs", "+ new tab in aix"))

    def test_a_new_tab_without_a_known_directory_starts_in_documents(self):
        self.herdr.snap = dict(SNAP, panes=[dict(p, cwd=None) for p in SNAP["panes"]])
        self.ctl.refresh()
        self.tabs_new_entry()
        self.press("approve")
        self.assertEqual(self.ctl.panel.folder, os.path.expanduser("~/Documents"))

    def new_session_in_the_panel(self):
        self.enter_panel()
        for _ in range(3):
            self.press("talk")
        self.press("approve")  # this folder
        self.herdr.calls.clear()
        self.press("approve")  # claude

    def test_the_new_session_is_put_in_front(self):
        self.herdr.snap = dict(SNAP, panes=SNAP["panes"] + [
            {"pane_id": "w9:p1", "workspace_id": "w9", "tab_id": "w9:t1", "agent": "claude", "agent_status": "idle"}])
        self.new_session_in_the_panel()
        self.assertEqual([c for c in self.herdr.calls if c[0] in ("workspace", "tab", "pane")],
                         [("workspace", "w9"), ("tab", "w9:t1"), ("pane", "w9:p1")])
        self.assertEqual(self.ctl.mode, "session")

    def test_a_pane_herdr_has_not_listed_yet_is_waited_for(self):
        listed = dict(SNAP, panes=SNAP["panes"] + [
            {"pane_id": "w9:p1", "workspace_id": "w9", "tab_id": "w9:t1", "agent": "claude", "agent_status": "idle"}])
        answers = iter([SNAP, SNAP, listed])
        self.herdr.snapshot = lambda: next(answers, listed)
        self.new_session_in_the_panel()
        self.assertIn(("pane", "w9:p1"), self.herdr.calls)

    def test_a_pane_that_never_shows_up_still_leaves_the_panel_and_focuses_what_it_can(self):
        self.ctl.NEW_PANE_WAIT_S = 0.3
        self.new_session_in_the_panel()
        self.assertEqual(self.ctl.mode, "session")
        self.assertIn(("pane", "w9:p1"), self.herdr.calls)  # tried by id; herdr will say if it is not there

    def test_no_pane_in_aixds_answer_means_no_focus_change(self):
        self.aix.started = None
        self.new_session_in_the_panel()
        self.assertEqual([c for c in self.herdr.calls if c[0] in ("workspace", "tab", "pane")], [])
        self.assertEqual(self.ctl.mode, "session")

    def test_closing_the_overlay_by_hand_leaves_the_panel_where_it_is(self):
        self.enter_panel()
        self.press("dial_right")
        self.press("dial_right")
        self.herdr.calls.clear()
        self.picker.is_open = False
        self.ctl.handle("menu_closed", "")
        self.assertEqual((self.ctl.mode, self.herdr.calls, self.picker.closed), ("session", [], 0))

    def test_resize_redraws(self):
        self.enter_panel()
        n = len(self.picker.shown)
        self.picker.rows = 30
        self.ctl.handle("resize", "")
        self.assertEqual(len(self.picker.shown), n + 1)

    def test_first_press_in_panel_still_focuses_aix(self):
        self.enter_panel()
        before = self.win.focus_calls
        self.win.is_focused = False
        self.press("approve")
        self.assertEqual((self.win.focus_calls, self.ctl.mode), (before + 1, "panel"))

    def test_leaving_the_panel_is_silent_while_aix_is_in_front(self):
        self.enter_panel()
        self.press("dial_right")
        self.press("deny")
        self.assertEqual((self.ctl.mode, self.said), ("session", []))

    def test_leaving_the_panel_says_where_you_are_when_aix_is_not_in_front(self):
        self.enter_panel()
        self.win.is_focused = False  # e.g. the window was moved away while the overlay was open
        self.ctl._leave_panel()
        self.assertEqual([s[0] for s in self.said], ["session"])

    def test_falls_back_to_notifications_without_an_overlay(self):
        self.picker.open = lambda: False
        self.enter_panel()
        self.assertTrue(any(s[0].startswith("panel") for s in self.said))


class MenuMode(ControllerCase):
    def open_menu(self):
        self.double_click()
        self.assertEqual(self.ctl.mode, "menu")

    def test_pick_a_model(self):
        self.open_menu()
        self.press("approve")  # Model
        for _ in range(2):
            self.press("dial_right")
        self.press("approve")  # one click down: sonnet
        self.assertEqual(self.aix.calls, [("prompt", "w1:p1", "/model sonnet")])
        self.assertEqual((self.ctl.mode, self.picker.closed), ("session", 1))

    def test_pick_a_mode_and_an_effort_over_the_websocket(self):
        self.open_menu()
        for _ in range(4):
            self.press("dial_right")  # Model -> Effort -> Mode
        self.press("approve")
        self.press("dial_right")
        self.press("dial_right")
        self.press("approve")
        self.assertEqual(self.aix.calls[-1], ("ws", [{"op": "mode", "pane": "w1:p1", "mode": "plan"}]))

    def test_back_goes_up_a_level_then_closes(self):
        self.open_menu()
        self.press("approve")
        self.press("deny")
        self.assertEqual(self.ctl.mode, "menu")
        self.press("deny")
        self.assertEqual((self.ctl.mode, self.picker.closed), ("session", 1))

    def test_wheel_click_selects(self):
        self.open_menu()
        self.press("dial")  # Model
        self.assertEqual(self.ctl.menu.level, 1)

    def test_closing_the_window_by_hand_leaves_the_menu(self):
        self.open_menu()
        self.ctl.handle("menu_closed", "")
        self.assertEqual(self.ctl.mode, "session")

    def test_applying_a_setting_from_the_panel_returns_to_the_panel(self):
        self.enter_panel()
        self.double_click()
        self.press("approve")  # Model
        self.press("approve")  # opus (current)
        self.assertEqual(self.ctl.mode, "panel")
        self.assertEqual(self.aix.calls[-1], ("prompt", "w1:p1", "/model opus"))

    def test_agent_with_nothing_to_pick(self):
        self.herdr.snap = dict(SNAP, focused_pane_id="w3:p1")
        self.ctl.refresh()
        self.double_click()
        self.assertEqual((self.ctl.mode, self.picker.opened), ("session", 0))


class OverlayWindow(unittest.TestCase):
    def test_close_hangs_up_on_a_reader_that_is_blocked_on_the_socket(self):
        """The bug that left windows behind: close() alone never woke the watching thread, so the
        window's program never saw the hang-up and kitty stayed (asking 'close this window?')."""
        daemon_end, window_end = socket.socketpair()
        p = br.Picker(FakeWindow(), lambda: None, [])
        p.conn = daemon_end
        watcher = threading.Thread(target=p._watch, args=(daemon_end,), daemon=True)
        watcher.start()
        time.sleep(0.2)  # let it block in recv
        p.close()
        window_end.settimeout(3)
        try:
            self.assertEqual(window_end.recv(10), b"")  # EOF: the program would exit now
        finally:
            window_end.close()
        watcher.join(2)
        self.assertFalse(watcher.is_alive())

    def test_reap_only_terminates_our_own_window(self):
        with mock.patch.object(br.time, "sleep"), mock.patch.object(br.os, "kill") as kill:
            br.Picker._reap(os.getpid(), "/nowhere/aix-remote-picker.sock")  # this process was not started with our socket
            kill.assert_not_called()
            br.Picker._reap(2 ** 22 + 12345, "/nowhere/aix-remote-picker.sock")  # no such process: no error
            kill.assert_not_called()

    def test_the_window_reports_its_terminal_pid(self):
        p = br.Picker(FakeWindow(), lambda: None, [])
        p.conn = conn = object()
        p._line(conn, [b"S", b"20", b"80", b"4242"])
        self.assertEqual((p.rows, p.cols, p.pid), (20, 80, 4242))


class Models(unittest.TestCase):
    def test_menu_marks_the_value_in_force(self):
        m = br.Menu("w1:p1", "claude", {"models": ["opus", "sonnet"], "modes": ["manual", "plan"]}, {"model": "claude-opus-5-5", "mode": "plan"})
        self.assertEqual([k for k, _, _ in m.groups], ["model", "mode"])  # no efforts offered
        m.enter()
        self.assertEqual(m.cursor, 0)  # starts on the current model
        self.assertIn("●", m.render().splitlines()[3])

    def test_option_matching(self):
        self.assertEqual(br.pick_option(CLAUDE_DIALOG, br.APPROVE_RE), 0)
        self.assertEqual(br.pick_option(CLAUDE_DIALOG, br.DENY_RE), 2)
        self.assertEqual(br.pick_option({"options": ["1. Yes", "2. No"]}, br.DENY_RE), 1)
        self.assertIsNone(br.pick_option({"options": ["Yes, don't ask again"]}, br.DENY_RE))  # never a denial
        self.assertIsNone(br.pick_option(None, br.APPROVE_RE))

    def test_panel_render_scrolls_and_clips(self):
        snap = dict(SNAP, panes=[{"pane_id": f"w1:p{i}", "workspace_id": "w1", "tab_id": "w1:t1", "agent": "claude",
                                  "agent_status": "idle", "terminal_title_stripped": "x" * 90} for i in range(30)])
        p = br.Panel(snap, ["claude"], {}, "/a/b")
        p.next_group()  # tabs
        p.next_group()  # agents
        p.cursor = 17
        out = p.render(rows=12, cols=50).split("\r\n")
        self.assertEqual(sum("▶" in line for line in out), 1)
        self.assertLessEqual(len([line for line in out if line.startswith(("   ", "\x1b[7m ▶"))]), 12 - 5)
        self.assertTrue(all(len(line) < 120 for line in out))
        self.assertIn("18/30 ↑↓", out[-1])

    def test_visible_slice(self):
        self.assertEqual(br.visible_slice(5, 4, 9), (0, 5))
        self.assertEqual(br.visible_slice(30, 0, 9), (0, 9))
        self.assertEqual(br.visible_slice(30, 29, 9), (21, 30))
        lo, hi = br.visible_slice(30, 15, 9)
        self.assertTrue(lo <= 15 < hi and hi - lo == 9)

    def test_menu_with_many_models_scrolls(self):
        m = br.Menu("p", "agy", {"models": [f"m{i}" for i in range(25)]}, {})
        m.enter()
        m.cursor = 20
        shown = [line for line in m.render(rows=12).split("\r\n") if re.search(r"\bm\d+\b", line)]
        self.assertLessEqual(len(shown), 7)
        self.assertTrue(any("m20" in line for line in shown))

    def test_long_rows_keep_their_status_tag(self):
        row = "claude: NixOS-Config / " + "x" * 80 + "  [working]"
        out = br.clip(row, 50)
        self.assertEqual(len(out), 50)
        self.assertTrue(out.endswith("…  [working]"))
        self.assertEqual(br.clip("short [idle]", 50), "short [idle]")

    def test_status_tags_are_coloured(self):
        self.assertIn("\x1b[1;31m[blocked]", br.paint_status("claude: x  [blocked]"))
        self.assertEqual(br.paint_status("plain"), "plain")

    def test_picker_learns_its_window_size(self):
        resized = []
        p = br.Picker(FakeWindow(), lambda: None, [], on_resize=lambda: resized.append(True))
        p.conn = conn = object()
        p._line(conn, [b"S", b"20", b"80"])
        self.assertEqual((p.rows, p.cols, resized), (20, 80, []))  # the first report is not a resize
        p._line(conn, [b"S", b"20", b"80"])
        p._line(conn, [b"junk"])
        self.assertEqual(resized, [])
        p._line(conn, [b"S", b"30", b"90"])
        self.assertEqual((p.rows, p.cols, resized), (30, 90, [True]))

    def test_leds(self):
        def lights(approve_deny, dial):
            return {"approve": approve_deny, "deny": approve_deny, "dial": dial}
        idle, blocked = sess("a", "idle"), sess("b", "blocked")
        self.assertEqual(br.leds_for("session", None, None, False), lights("off", "off"))
        self.assertEqual(br.leds_for("session", [idle, blocked], "b", False), lights("breathe", "solid"))
        self.assertEqual(br.leds_for("session", [idle, blocked], "a", False), lights("off", "breathe"))
        self.assertEqual(br.leds_for("session", [idle], "a", False), lights("off", "solid"))
        self.assertEqual(br.leds_for("session", [idle], "a", True), lights("solid", "solid"))
        self.assertEqual(br.leds_for("panel", [idle], "a", False), lights("solid", "breathe"))
        self.assertEqual(br.leds_for("menu", [idle], "a", False), lights("solid", "solid"))
        # outside a session the keys are lit solid; in one they are never solid unless recording
        for live, focus in (([idle], "a"), ([idle, blocked], "a"), ([idle, blocked], "b")):
            keys = br.leds_for("session", live, focus, False)
            self.assertNotIn("solid", (keys["approve"], keys["deny"]))
        self.assertEqual(br.leds_for("session", [idle, blocked], "b", False, aix_up=False), lights("off", "breathe"))


if __name__ == "__main__":
    unittest.main(verbosity=1)
