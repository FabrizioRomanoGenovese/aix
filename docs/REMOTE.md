# aix remote: physical controls for aix

`aix-remote` lets a keypad, a dial or a stream deck drive aix: approve or deny a dialog, talk to an agent,
scroll a session, switch between spaces, start a new session. aix owns what the controls mean. A device needs
only a few lines of glue that say "this happened on the hardware" and "show this on the hardware".

```
 hardware ──(its own driver)──▶ glue ──(this protocol)──▶ aix-remote ──▶ herdr / aixd
                                  ◀── lights, capture ──┘
```

- Nothing here depends on a window manager. A **window plug-in** (below) is optional.
- Nothing here depends on a device. Each kind has a **profile** (`server/aixremote/profiles.py`).
- Standard library only (Python 3.11+).

## Run it

```
aix-remote serve                      # no window plug-in: controls act on whatever herdr has focused
aix-remote serve --window /path/my_wm.py:MyWm
aix-remote serve --dry-run            # log what would be sent to agents instead of sending it
aix-remote devices                    # the device kinds this build knows
```

`--socket PATH` (or `$AIX_REMOTE_SOCKET`) overrides `$XDG_RUNTIME_DIR/aix/remote.sock`. The socket is mode
0600 in a 0700 directory, and aix-remote also checks the peer's uid. `--scroll-lines N` sets lines per wheel
tick, `--double-click S` the double-click gap.

## Protocol v1

A unix stream socket. Each message is one JSON object on one line (`\n`-terminated, at most 64 KiB). One
device per connection; several devices may be connected. Unknown message types and fields are ignored, so
either side can grow.

### Device to aix

| message | meaning |
|---|---|
| `{"t":"hello","protocol":1,"device":"ulanzi-au05","ticks_per_detent":2}` | first message, required. `device` names a profile. `ticks_per_detent` (1 to 64, default 1) is how many dial ticks make one notch of a click-wheel. |
| `{"t":"button","id":"key2","down":true}` | a button went down (`true`) or up (`false`). The dial's own click is a button. |
| `{"t":"dial","id":"knob","ticks":-1}` | the dial turned by this many raw ticks (signed; + is clockwise, at most 200 per message). `id` may be left out. |
| `{"t":"release"}` | let go of everything held (a button stuck down, a dictation running). Hanging up does the same. |
| `{"t":"capture_done","n":1,"ok":true}` | the answer to `capture` number `n`. |
| `{"t":"bye"}` | polite hang-up. |

Send raw ticks, not notches. In a session the wheel scrolls on every tick, while lists and menus move once
per `ticks_per_detent` ticks; aix does the accumulating.

### aix to device

| message | meaning |
|---|---|
| `{"t":"welcome","protocol":1,"device":"ulanzi-au05","lights":["key2","key3","knob"]}` | the hello was accepted. `lights` are the light ids this profile drives. |
| `{"t":"lights","effects":{"key2":"breathe","key3":"breathe","knob":"solid"}}` | the effect to show on each light: `off`, `solid` or `breathe`. Sent on connect and whenever it changes. Show the whole map; lights it does not name stay as they are. |
| `{"t":"capture","n":1,"on":true}` | make the device's microphone the one recording (push to talk). Answer with `capture_done`. aix waits about 2 s. `on:false` gives the previous source back and needs no answer. |
| `{"t":"error","message":"…"}` | something was refused (an unknown device, a bad hello). A refused hello is followed by a hang-up. |

When aix-remote is not reachable, glue should show nothing (lights off) and reconnect with a backoff.

## Roles and profiles

The controller works with four roles:

| role | does |
|---|---|
| `talk` | hold to dictate to the focused agent |
| `approve` | answer a dialog with its yes option; with nothing to approve, submit what is typed (twice: send now) |
| `deny` | answer a dialog with no; otherwise interrupt (esc) |
| `dial` | its click opens the panel; turning scrolls a session or moves through a list |

A profile maps a device's own ids onto them:

```python
"ulanzi-au05": Profile(
    name="Ulanzi Vibe Key AU05",
    buttons={"key1": "talk", "key2": "approve", "key3": "deny", "knob": "dial"},
    dial="knob",
    lights={"approve": "key2", "deny": "key3", "dial": "knob"},   # role -> the device's light id
    labels={"talk": "key1", "approve": "key2", "deny": "key3", "dial": "wheel"},  # words in the overlay's hints
)
```

A device with more controls than four (a stream deck has many) should map what it has onto these roles and
leave the rest unused for now. To add a device kind, add a `Profile` and a test.

## What the controls do

Four roles: three buttons (`talk`, `approve`, `deny`) and the dial (turning, and its click). On the
Ulanzi Vibe Key AU05 they are key 1, key 2, key 3 and the wheel; the overlay's hints use the connected
device's own words (`labels` in its profile).

The first press of anything while the aix window is not in front only brings it
to the front and does nothing else. Nothing is ever approved blind.

The dial is a mouse: **click** = switch between the session and the panel,
**double click** = the model / effort / mode picker, **hold (0.6 s)** = the right
click (herdr's own pane menu). A single click is only recognised once the
double-click window (`--double-click`, 0.35 s) has run out.

### In a session (default)

| Control | Action |
| --- | --- |
| Dial | Scroll the focused pane. Panes with scrollback (agy) are scrolled by herdr (`pane.scroll`). Full-screen apps such as claude have none, so they get mouse-wheel events (SGR, 3 rows per tick, `--scroll-lines`) and scroll themselves. |
| Dial click | Go to the left-hand panel (below). |
| Dial double click | Model / effort / mode picker of the focused agent. |
| Dial hold | Right-click menu of the focused pane. |
| `talk` | Hold to talk: the agent's own dictation (claude: hold space, agy: toggle F5). The device's microphone is made the default source for the duration (the `capture` message). codex has no native voice, so `talk` says so. |
| `approve` | Approve a blocked dialog (first option that starts with Yes/Allow/Approve...), at once. On an idle pane: Enter, after the double-press window (0.35 s). Unknown dialogs are never answered. |
| `approve` twice | Submit now: Ctrl+Enter, which sends what is typed without waiting for the agent's turn. Works while it is busy. |
| `deny` | Deny (the "No..." option, else Escape). With nothing to deny: if text is typed or dictated in the prompt box, clear it (aixd reads the box, placeholders excluded); only with an empty box, Escape, an interrupt. So after a dictation: once clears it, twice interrupts. |

### In the panel

herdr's own focus is the cursor, driven through its socket API (it has no
"focus the sidebar" call), so the dial "teleports" and nothing is typed into an
agent. A floating overlay shows where you are: the five groups on top (the
active one lit), the items below, the cursor on a bar. It takes the keyboard
when it opens and hands it straight back to aix.

| Control | Action |
| --- | --- |
| Dial | Move through the current group (one detent = one item). |
| `talk` | Next group: spaces, tabs, agents, new, history. |
| `approve` | Enter: keep the new place and return to the session. On the last entry of `tabs` (`+ new tab`): ask which agent to start (claude / codex / agy) in the folder of the focused space, open it in a new tab and go to it, ready for dictation. `deny` returns to the list. In `new` and `history`: see below. |
| `deny` | Back: return to where you were, close the overlay. Inside the `new` walk: one step back (see below). In `history`: from a session list to the agent list. |
| Dial click | Back to the session, keeping the place the dial moved to. |
| Dial double click | Picker for the highlighted agent; closing it returns to the panel. |
| Dial hold | Right-click menu of the highlighted pane; closing it returns to the panel. |

herdr's `menu` button has no API, so it is not a group.

### New session (the `new` group)

The same choice as the phone's "new session": a folder, then an agent. Nothing starts until the agent is picked.

1. **Where**: *this folder* (the folder of the pane you came from; a plain shell tab counts) or *another folder*.
2. **Folder browser** (only for another folder): aixd's own listing (`/api/fs`), so the allowlisted roots apply and
   hidden folders are not shown. It opens on the parent of the current folder with the cursor on it, so a
   sibling is two clicks away; if aixd refuses that (a root has no allowed parent) it opens in the folder
   itself, else on the list of roots. The dial moves, **`approve` on a folder opens it**, **`approve` on `✓ start here`**
   (always the first row, where the cursor lands) takes the folder shown. Git repositories carry `·git`.
3. **Agent**: `start claude / codex / agy` (the installed ones). `approve` starts it in the folder, puts it in front
   and closes the panel.

`deny` steps back: agent list -> where you chose the folder, folder -> its parent (the cursor lands on the folder you
left), roots -> step 1, step 1 -> the panel's own back (to where you were). `talk` (next group) and the dial click
abandon the walk. No folder can be created from here (it needs typing); the phone can. If aixd refuses a folder or
the session (outside the roots, say), a banner says why and you stay where you were.

### Past sessions (the `history` group)

Every past session of the installed agents, including ones started outside aix (the phone's list).

1. **Agent**: `claude / codex / agy sessions`. `approve` lists them.
2. **Session**: newest first (the latest 200), shown as date, folder, title; a running one ends in its status.
   `approve` goes to it: its pane if it is running, else it is resumed in its folder. A session active elsewhere
   in the last 20 seconds asks first: `approve` again resumes it anyway.

`deny` steps back from the sessions to the agents.

### The right-click menu (hold)

herdr's pane menu, through its API: Split right, Split down, Zoom, Close pane
(asks first; the cursor starts on "No"). Plus **Clear chat** for a pane that
holds an agent: it sends the agent's own `/clear` through aixd (no question
asked: the old conversation stays in the history). A plain shell pane doesn't
get the item. "Rename pane" needs text and "Send
right-clicks to pane" is a mouse setting, so both are left out. After an action
you are back in the session. The dial moves, `approve` / click selects, `deny` backs out.
herdr's menus for spaces and tabs were not seen, so the pane menu is used for
whatever is highlighted.

### In the picker

Shown in the same overlay window; all input is the device's. Model, then effort,
then mode (the lists come from aixd, per agent; long lists scroll).

| Control | Action |
| --- | --- |
| Dial | Move. |
| `approve` / dial click | Select. |
| `deny` | Back one level; at the top level, close. |

Mode and effort go through aixd's websocket (`mode`, `effort` ops). aixd has no
model op, so a model change is typed as `/model <name>`.

### When aix is not running

A dial click starts it, through the window plug-in's `launch()` (the Hyprland plug-in in the NixOS config
opens a kitty with the herdr client on the first empty workspace of the laptop panel, then focuses it).
With no window plug-in there is nothing to start. The other controls only say "aix is not running":
they would act on sessions nobody can see. The dial's light breathes to invite the click.

### Notifications

Desktop banners are for what you cannot see: refusals ("unknown dialog", "answer the dialog first"),
errors, "aix is not running", and a fallback for the panel when its overlay cannot open (always, with no window plug-in). A confirmation of
something aix already shows (leaving the panel, new tab / session, approved, denied, split, zoom, model,
mode, effort, interrupt) is only logged while the aix window is in front, which it is whenever the
controls act. If aix is not in front, those banners come back.

### LEDs

Three lights: `approve`, `deny` and `dial` (`talk` is never lit). Each is off, solid or breathing; the mode is
shown by pattern. `approve` and `deny` are the tell: in a session they are dark or pulsing, outside it they
are solid. Sent to the device as `lights` (see above).

| State | `approve` | `deny` | Dial |
| --- | --- | --- | --- |
| Session, nothing waiting | dark | dark | solid |
| Session, focused pane is blocked | pulse | pulse | solid |
| Session, another pane is blocked | dark | dark | pulse |
| Panel | solid | solid | pulse |
| Picker / right-click menu | solid | solid | solid |
| Holding `talk` (dictating) | solid | solid | solid |
| aix not running | dark | dark | pulse |
| aixd unreachable | dark | dark | dark |

## Window plug-in

The overlay (panel, menus, folder browser) is a small floating terminal; "bring aix forward" and "start aix"
mean a window. aix-remote does not know any window manager. It asks a plug-in, chosen with
`--window module:Class` or `--window /path/file.py:Class`:

```python
class MyWm:
    def present(self) -> bool | None: ...        # is aix (a window running the herdr client) up? None: cannot tell
    def focused(self) -> bool: ...               # is it in front? (the first press only brings it forward)
    def focus(self) -> bool: ...                 # bring it to the front; True once it took
    def launch(self) -> str: ...                 # start aix and bring it forward; say where; may raise OSError
    def open_overlay(self, argv: list[str], width: int, height: int) -> None: ...   # a floating terminal running argv
```

`open_overlay` receives an argv that runs the overlay program and works from a bare environment (as a child of
the compositor, which passes none of ours); it is short because some compositors cut long commands. Its last
element is the overlay's socket path. Start a terminal with that argv and float it. It may raise `OSError`.

The default plug-in, `NoWindow`, reports nothing present, everything focused, refuses to start aix, and has
no overlay: the controls act on whatever herdr has focused, and the panel falls back to desktop
notifications.

## Writing glue for a device

1. Connect to the socket; send `hello`.
2. On each hardware event, send `button` / `dial` (raw ticks).
3. On `lights`, set the hardware lights.
4. On `capture`, route the microphone and answer `capture_done`.
5. On losing the device, send `release` (or hang up). Reconnect when aix-remote comes back.
