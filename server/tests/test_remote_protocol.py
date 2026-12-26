"""The aix remote protocol over a real unix socket, against a fake controller.

Run:  cd server && python -m pytest tests/test_remote_protocol.py
"""

import json
import os
import socket
import tempfile
import threading
import time
import unittest
from unittest import mock

from test_remote_controller import (  # noqa: E402
    SNAP,
    FakeAix,
    FakeHerdr,
    FakePicker,
    FakeVoice,
    FakeWin,
    sess,
)

from aixremote import voice as voice_mod
from aixremote import window
from aixremote.controller import Controller
from aixremote.picker import Picker
from aixremote.profiles import PROFILES, Profile
from aixremote.server import PROTOCOL, RemoteServer
from aixremote.voice import Voice


class FakeCtl:
    def __init__(self):
        self.calls, self.detent_frames, self.labels = [], 2, {}
        self.effects = {"approve": "off", "deny": "off", "dial": "solid"}

    def button(self, role, down):
        self.calls.append(("button", role, down))

    def turn(self, ticks):
        self.calls.append(("turn", ticks))

    def device_lost(self):
        self.calls.append(("lost",))

    def leds(self):
        return dict(self.effects)


class Device:
    """A client, as a piece of glue would be."""

    def __init__(self, path):
        self.s = socket.socket(socket.AF_UNIX)
        self.s.settimeout(3)
        self.s.connect(path)
        self.buf = b""

    def send(self, **msg):
        self.s.sendall((json.dumps(msg) + "\n").encode())

    def raw(self, data: bytes):
        self.s.sendall(data)

    def recv(self):
        while b"\n" not in self.buf:
            data = self.s.recv(4096)
            if not data:
                return None
            self.buf += data
        line, self.buf = self.buf.split(b"\n", 1)
        return json.loads(line)

    def hello(self, device="ulanzi-au05", **extra):
        self.send(t="hello", protocol=PROTOCOL, device=device, **extra)
        return self.recv()

    def close(self):
        self.s.close()


def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


class ServerCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="aixr")
        self.path = os.path.join(self.dir, "sub", "remote.sock")
        self.ctl = FakeCtl()
        self.srv = RemoteServer(self.ctl, self.path, lights_every=0.02, capture_timeout=0.5)
        self.srv.start()
        self.devices = []

    def tearDown(self):
        for d in self.devices:
            d.close()
        self.srv.stop()

    def device(self, **hello):
        d = Device(self.path)
        self.devices.append(d)
        if hello is not None:
            self.welcome = d.hello(**hello)
        return d


class Handshake(ServerCase):
    def test_welcome_names_the_lights_and_the_controller_learns_the_device(self):
        self.device(ticks_per_detent=3)
        self.assertEqual(self.welcome, {"t": "welcome", "protocol": 1, "device": "ulanzi-au05", "lights": ["key2", "key3", "knob"]})
        self.assertEqual((self.ctl.detent_frames, self.ctl.labels["approve"]), (3, "key2"))

    def test_the_socket_is_private_and_made_where_asked(self):
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(os.path.dirname(self.path)).st_mode & 0o777, 0o700)

    def test_an_unknown_device_is_told_what_is_known_and_dropped(self):
        d = self.device(device="mystery-pad")
        self.assertEqual(self.welcome["t"], "error")
        self.assertIn("ulanzi-au05", self.welcome["message"])
        self.assertIsNone(d.recv())  # closed

    def test_another_protocol_version_is_refused(self):
        d = Device(self.path)
        self.devices.append(d)
        d.send(t="hello", protocol=99, device="ulanzi-au05")
        self.assertIn("unsupported protocol", d.recv()["message"])

    def test_the_first_message_must_be_hello(self):
        d = Device(self.path)
        self.devices.append(d)
        d.send(t="button", id="key1", down=True)
        self.assertIn("hello", d.recv()["message"])
        self.assertEqual(self.ctl.calls, [])

    def test_bad_ticks_per_detent_is_refused(self):
        self.device(ticks_per_detent=0)
        self.assertEqual(self.welcome["t"], "error")


class Events(ServerCase):
    def test_buttons_arrive_as_roles(self):
        d = self.device()
        for ident, down in (("key1", True), ("key2", True), ("key2", False), ("key3", True), ("knob", True), ("knob", False)):
            d.send(t="button", id=ident, down=down)
        self.assertTrue(wait_for(lambda: len(self.ctl.calls) == 6))
        self.assertEqual(self.ctl.calls, [("button", "talk", True), ("button", "approve", True), ("button", "approve", False),
                                          ("button", "deny", True), ("button", "dial", True), ("button", "dial", False)])

    def test_an_unknown_button_is_ignored(self):
        d = self.device()
        d.send(t="button", id="key9", down=True)
        d.send(t="button", id="key2", down=True)
        self.assertTrue(wait_for(lambda: self.ctl.calls))
        self.assertEqual(self.ctl.calls, [("button", "approve", True)])

    def test_dial_ticks_are_forwarded_and_bounded(self):
        d = self.device()
        d.send(t="dial", id="knob", ticks=-1)
        d.send(t="dial", ticks=3)  # the id may be left out: there is one dial
        d.send(t="dial", id="knob", ticks=100000)
        d.send(t="dial", id="elsewhere", ticks=1)
        d.send(t="dial", id="knob", ticks="two")
        d.send(t="dial", id="knob", ticks=True)
        self.assertTrue(wait_for(lambda: len(self.ctl.calls) == 3))
        self.assertEqual(self.ctl.calls, [("turn", -1), ("turn", 3), ("turn", 200)])

    def test_release_and_hanging_up_let_go(self):
        d = self.device()
        d.send(t="release")
        self.assertTrue(wait_for(lambda: ("lost",) in self.ctl.calls))
        self.ctl.calls.clear()
        d.close()
        self.assertTrue(wait_for(lambda: ("lost",) in self.ctl.calls))

    def test_junk_is_answered_without_hanging_up_and_unknown_types_are_ignored(self):
        d = self.device()
        d.raw(b"not json\n")
        self.assertEqual(d.recv()["t"], "error")
        d.send(t="from-the-future", x=1)
        d.send(t="button", id="key3", down=True)
        self.assertTrue(wait_for(lambda: self.ctl.calls))
        self.assertEqual(self.ctl.calls, [("button", "deny", True)])


class Lights(ServerCase):
    def lights(self, d):
        m = d.recv()
        while m and m["t"] != "lights":
            m = d.recv()
        return m["effects"]

    def test_lights_come_on_connect_in_the_devices_own_ids(self):
        d = self.device()
        self.assertEqual(self.lights(d), {"key2": "off", "key3": "off", "knob": "solid"})

    def test_a_change_is_pushed_and_no_change_is_not(self):
        d = self.device()
        self.lights(d)
        self.ctl.effects = {"approve": "breathe", "deny": "breathe", "dial": "solid"}
        self.assertEqual(self.lights(d), {"key2": "breathe", "key3": "breathe", "knob": "solid"})
        d.s.settimeout(0.3)
        with self.assertRaises(socket.timeout):
            d.recv()  # nothing more while nothing changes

    def test_roles_a_device_has_no_light_for_are_left_out(self):
        self.srv.profiles = {"two": Profile("Two", {"a": "approve", "d": "dial"}, "d", {"approve": "A"})}
        d = self.device(device="two")
        self.assertEqual(self.lights(d), {"A": "off"})


class Capture(ServerCase):
    def answer(self, d, ok=True):
        m = d.recv()
        while m["t"] != "capture":
            m = d.recv()
        if m["on"]:
            d.send(t="capture_done", n=m["n"], ok=ok)
        return m

    def run_capture(self, on, d, ok=True):
        out = []
        t = threading.Thread(target=lambda: out.append(self.srv.capture(on)))
        t.start()
        sent = self.answer(d, ok)
        t.join(3)
        return out[0], sent

    def test_the_device_that_is_talked_into_routes_its_microphone(self):
        d = self.device()
        d.send(t="button", id="key1", down=True)
        wait_for(lambda: self.ctl.calls)
        ok, sent = self.run_capture(True, d)
        self.assertTrue(ok)
        self.assertEqual((sent["on"], sent["n"]), (True, 1))

    def test_a_device_that_cannot_says_so(self):
        d = self.device()
        ok, _ = self.run_capture(True, d, ok=False)
        self.assertFalse(ok)

    def test_no_answer_is_no(self):
        self.device()
        self.assertFalse(self.srv.capture(True))  # capture_timeout is 0.5 s

    def test_nobody_connected_is_no(self):
        self.assertFalse(self.srv.capture(True))

    def test_off_goes_to_the_device_that_was_capturing(self):
        d = self.device()
        self.run_capture(True, d)
        self.srv.capture(False)
        m = d.recv()
        while m["t"] != "capture":
            m = d.recv()
        self.assertEqual(m["on"], False)

    def test_with_two_devices_the_one_that_pressed_talk_gets_it(self):
        self.device()
        b = self.device()
        b.send(t="button", id="key1", down=True)
        wait_for(lambda: self.ctl.calls)
        ok, _ = self.run_capture(True, b)
        self.assertTrue(ok)


class Lifecycle(unittest.TestCase):
    def test_a_stale_socket_is_replaced_and_a_live_one_is_respected(self):
        d = tempfile.mkdtemp(prefix="aixr")
        path = os.path.join(d, "remote.sock")
        stale = socket.socket(socket.AF_UNIX)
        stale.bind(path)
        stale.close()  # a file nobody listens on
        one = RemoteServer(FakeCtl(), path)
        one.start()
        try:
            with self.assertRaises(OSError):
                RemoteServer(FakeCtl(), path).start()
        finally:
            one.stop()
        self.assertFalse(os.path.exists(path))

    def test_profiles_are_consistent(self):
        for kind, p in PROFILES.items():
            self.assertIn(p.dial, p.buttons, kind)  # the dial's press is a button too
            self.assertEqual(p.buttons[p.dial], "dial")
            self.assertTrue(set(p.lights) <= set(p.buttons.values()), kind)
            self.assertTrue({"talk", "approve", "deny", "dial"} <= set(p.buttons.values()), kind)


class WindowPlugin(unittest.TestCase):
    def test_no_window_knows_nothing_and_blocks_nothing(self):
        w = window.load(None)
        self.assertEqual((w.present(), w.focused(), w.focus()), (None, True, True))
        with self.assertRaises(OSError):
            w.launch()
        with self.assertRaises(OSError):
            w.open_overlay(["x"], 1, 1)

    def test_a_plugin_loads_from_a_file(self):
        d = tempfile.mkdtemp(prefix="aixw")
        path = os.path.join(d, "my_wm.py")
        with open(path, "w") as fh:
            fh.write("class MyWm:\n    def present(self):\n        return True\n")
        self.assertTrue(window.load(f"{path}:MyWm").present())

    def test_a_plugin_loads_by_module_name(self):
        self.assertIsInstance(window.load("aixremote.window:NoWindow"), window.NoWindow)

    def test_a_bad_spec_says_what_it_wants(self):
        with self.assertRaises(ValueError):
            window.load("no-class-here")

    def test_without_an_overlay_the_picker_gives_up_at_once_and_leaves_nothing_behind(self):
        p = Picker(window.NoWindow(), lambda: None, [])
        p.path = os.path.join(tempfile.mkdtemp(prefix="aixp"), "p.sock")
        t0 = time.monotonic()
        self.assertFalse(p.open())
        self.assertLess(time.monotonic() - t0, 1.0)  # not the 5 s accept() timeout
        self.assertFalse(p.is_open)

    def test_the_overlay_program_quits_quietly_when_aix_drops_the_connection(self):
        import struct

        from aixremote.picker import run_picker
        d = tempfile.mkdtemp(prefix="aixp")
        path = os.path.join(d, "p.sock")
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(path)
        srv.listen(1)

        def serve():
            c, _ = srv.accept()
            c.sendall(b"shown\n")
            time.sleep(0.2)  # the window's size report is still unread: closing now resets the connection
            c.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            c.close()
        threading.Thread(target=serve, daemon=True).start()
        self.assertEqual(run_picker(path), 0)

    def test_the_overlay_command_is_short_and_runs_the_installed_entry_point(self):
        from aixremote import picker as picker_mod
        entry = os.path.join(tempfile.mkdtemp(prefix="aixe"), "aix-remote")
        with open(entry, "w") as fh:
            fh.write("#!/bin/sh\n")
        os.chmod(entry, 0o755)
        with mock.patch.object(picker_mod.sys, "argv", [entry, "serve"]):
            self.assertEqual(picker_mod.picker_command(), [os.path.realpath(entry), "picker"])
        with mock.patch.object(picker_mod.sys, "argv", ["/src/aixremote/__main__.py"]):  # python -m aixremote
            self.assertEqual(picker_mod.picker_command()[1:], ["-m", "aixremote", "picker"])

    def test_the_overlay_program_gets_the_pickers_socket_path(self):
        class W:
            def __init__(self):
                self.argv = None

            def open_overlay(self, argv, width, height):
                self.argv = argv
                raise OSError("stop here")
        w = W()
        p = Picker(w, lambda: None, ["prog", "-x"])
        p.path = os.path.join(tempfile.mkdtemp(prefix="aixp"), "p.sock")
        p.open()
        self.assertEqual(w.argv, ["prog", "-x", p.path])


class VoiceHerdr:
    def __init__(self):
        self.keys = []

    def send_keys(self, pane, keys):
        self.keys.append((pane, list(keys)))

    def read(self, pane, lines=0):
        return ""


class VoiceCapture(unittest.TestCase):
    def make(self, ok=True):
        calls, said = [], []
        v = Voice(VoiceHerdr(), say=lambda *a: said.append(a), capture=lambda on: calls.append(on) or ok)
        return v, calls, said

    def test_dictation_runs_between_a_capture_on_and_off(self):
        v, calls, said = self.make()
        self.assertTrue(v.start("w1:p1", "agy"))  # agy: toggle
        time.sleep(0.05)
        v.stop()
        v.thread.join(5)
        self.assertEqual((calls, said), ([True, False], []))
        self.assertEqual(v.herdr.keys[0][0], "w1:p1")

    def test_a_device_that_cannot_route_its_microphone_stops_it_before_any_key_is_sent(self):
        v, calls, said = self.make(ok=False)
        self.assertFalse(v.start("w1:p1", "agy"))
        self.assertEqual((calls, v.herdr.keys, said[0][0]), ([True], [], "no microphone"))

    def test_an_agent_without_dictation_never_touches_the_microphone(self):
        v, calls, said = self.make()
        self.assertFalse(v.start("w1:p1", "codex"))
        self.assertEqual((calls, said[0][0]), ([], "no native voice"))

    def test_voice_table_has_what_the_controller_needs(self):
        self.assertTrue({"claude", "agy"} <= set(voice_mod.VOICE))


class Chain(unittest.TestCase):
    """Device -> socket -> the real Controller (fake herdr / aixd / window) and the lights back."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="aixr")
        self.timers, self.said = [], []
        self.herdr, self.aix = FakeHerdr(dict(SNAP)), FakeAix([sess("w1:p1", "idle"), sess("w2:p1", "working", "agy")])
        self.ctl = Controller(FakeWin(), self.herdr, self.aix, FakeVoice(), FakePicker(), say=lambda *a: self.said.append(a),
                              schedule=lambda d, fn: self.timers.append((d, fn)), scroll_lines=3)
        self.ctl.refresh()
        self.srv = RemoteServer(self.ctl, os.path.join(self.dir, "r.sock"), lights_every=0.02)
        self.srv.start()
        self.dev = Device(self.srv.path)
        self.welcome = self.dev.hello(ticks_per_detent=2)

    def tearDown(self):
        self.dev.close()
        self.srv.stop()

    def drain(self, n=1):
        assert wait_for(lambda: self.ctl.q.qsize() >= n), "the controller got nothing"
        while not self.ctl.q.empty():
            self.ctl.handle(*self.ctl.q.get_nowait())

    def lights(self):
        m = self.dev.recv()
        while m["t"] != "lights":
            m = self.dev.recv()
        return m["effects"]

    def test_a_blocked_dialog_makes_the_keys_breathe_and_approve_answers_it(self):
        self.assertEqual(self.lights(), {"key2": "off", "key3": "off", "knob": "solid"})
        self.aix.sessions = [sess("w1:p1", "blocked", choice={"question": "Proceed?", "selected": 0, "options": ["Yes", "No"]})]
        self.ctl.refresh()
        self.assertEqual(self.lights(), {"key2": "breathe", "key3": "breathe", "knob": "solid"})
        self.dev.send(t="button", id="key2", down=True)
        self.dev.send(t="button", id="key2", down=False)
        self.drain(2)  # a dialog is answered at once: only an idle prompt waits out the double-press window
        self.assertEqual(self.aix.calls[-1], ("choose", "w1:p1", 0))

    def test_clicking_the_dial_opens_the_panel_and_turning_it_moves_through_the_spaces(self):
        self.lights()
        self.dev.send(t="button", id="knob", down=True)
        self.dev.send(t="button", id="knob", down=False)
        self.drain(2)
        for delay, fn in list(self.timers):
            if delay == self.ctl.double_click_s:
                fn()
        self.drain(1)
        self.assertEqual(self.ctl.mode, "panel")
        self.assertEqual(self.lights(), {"key2": "solid", "key3": "solid", "knob": "breathe"})
        self.dev.send(t="dial", id="knob", ticks=1)
        self.dev.send(t="dial", id="knob", ticks=1)  # two ticks per detent: one step
        self.drain(2)
        self.assertEqual(self.herdr.calls[-1], ("workspace", "w2"))

    def test_the_overlay_is_labelled_in_the_devices_words(self):
        self.assertEqual(self.ctl.labels["deny"], "key3")  # the profile's words, learnt at hello
        from aixremote.models import Panel
        panel = Panel(dict(SNAP), ["claude"], {}, "/home/x")
        self.assertIn("key3 back", panel.render(14, 60, self.ctl.labels))
        self.assertIn("B back", panel.render(14, 60, {"deny": "B"}))  # another device, other words


if __name__ == "__main__":
    unittest.main(verbosity=1)
