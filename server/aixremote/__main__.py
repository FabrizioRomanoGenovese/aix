"""aix-remote: the aix side of the remote-control protocol (docs/REMOTE.md).

  aix-remote serve [--window SPEC] [--socket PATH]   run the service devices connect to
  aix-remote picker PATH                              (internal) the overlay window's program
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading

from . import __version__
from .aixd import Aix
from .controller import Controller
from .dryrun import AIX_ACTIONS, HERDR_ACTIONS, DryAix, DryRun
from .herdr import Herdr
from .picker import Picker, picker_command, run_picker
from .profiles import PROFILES
from .server import RemoteServer, default_socket_path
from .voice import Voice
from .window import load

log = logging.getLogger("aixremote")


def cmd_picker(args) -> int:
    return run_picker(args.path)


def cmd_devices(args) -> int:
    for kind, p in sorted(PROFILES.items()):
        print(f"{kind:<14} {p.name}: buttons {', '.join(p.buttons)}; dial {p.dial}; lights {', '.join(p.lights.values())}")
    return 0


def cmd_serve(args) -> int:
    window = load(args.window)
    herdr, aix = Herdr(), Aix()
    remote: RemoteServer
    voice = Voice(herdr, capture=lambda on: remote.capture(on))
    if args.dry_run:
        herdr, aix = DryRun(herdr, HERDR_ACTIONS, "herdr"), DryAix(aix, AIX_ACTIONS, "aix")
        voice = DryRun(voice, ("start",), "voice")
        log.info("dry run: windows and lights are real, everything sent to agents is only logged")
    ctl: Controller
    picker = Picker(window, lambda: ctl.post("menu_closed"), picker_command(), on_resize=lambda: ctl.post("resize"))
    ctl = Controller(window, herdr, aix, voice, picker, scroll_lines=args.scroll_lines, double_click_s=args.double_click)
    remote = RemoteServer(ctl, args.socket)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())

    def poller():
        while not stop.is_set():
            ctl.refresh()
            stop.wait(1.0)

    threading.Thread(target=poller, daemon=True).start()
    threading.Thread(target=ctl.run, args=(stop,), daemon=True).start()
    remote.start()
    try:
        stop.wait()
    finally:
        remote.stop()
        picker.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="aix-remote", description="physical controls for aix")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="run the service devices connect to")
    s.add_argument("--socket", default=None, metavar="PATH", help=f"default: {default_socket_path()}")
    s.add_argument("--window", default=None, metavar="SPEC",
                   help="window-manager plug-in, module:Class or /path/file.py:Class (default: none, see docs/REMOTE.md)")
    s.add_argument("--scroll-lines", type=int, default=3, help="lines scrolled per wheel tick")
    s.add_argument("--double-click", type=float, default=0.35, metavar="SECONDS", help="max gap of a double click")
    s.add_argument("--dry-run", action="store_true", help="log what would be sent to agents instead of sending it")
    s.set_defaults(fn=cmd_serve)
    pk = sub.add_parser("picker", help="(internal) the overlay window's program")
    pk.add_argument("path")
    pk.set_defaults(fn=cmd_picker)
    sub.add_parser("devices", help="the device kinds this build knows").set_defaults(fn=cmd_devices)
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(message)s")
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
