# aix

Drive **Claude Code**, **Codex** and **Antigravity (`agy`)** from your phone, over Tailscale, using the
*same* live sessions you use on the laptop.

```
Phone: aix app (Kotlin) ──HTTPS/WSS──▶ tailscale serve (tailnet only, real cert)
                                            │
                                  127.0.0.1:7878  aixd
                                    ├─ herdr socket API: sessions, agent state, keys, prompts
                                    ├─ transcript tailers: claude / codex / agy → chat view + images
                                    ├─ catalog: every past session of all three CLIs → resume
                                    ├─ folder allowlist
                                    └─ voice: phone mic → PipeWire virtual mic → the CLI's own /voice
Laptop: herdr (tmux-like, agent-aware) + `aix` helper. Same herdr server, so the phone's sessions are just there.
```

Every agent runs in a [herdr](https://github.com/herdrdev/herdr) pane. herdr is a terminal multiplexer that
recognizes coding agents: it knows whether each pane is `working`, `blocked` on an approval, `done` or
`idle`. The laptop keeps the real TUI. The phone gets:

- **Inbox.** Sessions waiting on you come first. Notifications have **Allow / Deny** buttons for approval
  prompts and an inline **Reply** when a turn finishes, so you can answer without opening the app.
- **Chat view.** Rendered from the transcript each CLI already writes: markdown, collapsible tool calls,
  diffs, and the **images the agent looked at or produced** (screenshots, plots), with pinch-zoom.
- **Native buttons for approval dialogs.** aixd reads the dialog off the screen.
- **Voice, using the CLI's own `/voice`.** Hold the mic button: the phone streams audio to a PipeWire
  virtual microphone on the laptop, and aixd holds the CLI's push-to-talk key. Claude's dictation then
  types into the prompt. A local whisper.cpp transcription is the fallback.
- **Raw terminal tab** (xterm.js), with an Esc / Tab / Ctrl / arrows key row, for anything else.
- **Resume any session** of any of the three CLIs, including ones started outside aix. It runs
  `claude --resume`, `codex resume` or `agy --conversation` in a new pane in that session's folder.
- **New session**: pick the agent, browse to a folder (allowed roots only), pick a model.
  You can also switch model mid-session (`/model`).
- **Usage bars.** The 5-hour and weekly windows of all three CLIs, plus Claude's extra credits,
  in a collapsible card at the top of the Inbox. Inside a session, a bar shows how full its
  context window is, and a model chip sits next to the mode and effort chips.
- **Sign in from the phone.** When an agent shows a sign-in screen (agy's Google login, Claude's
  `/login`), the session shows a card: open the sign-in page in the phone's browser, then paste
  back the code the page shows. If the flow ends on a `http://localhost…` page (it listens on the
  laptop), paste that address instead; aixd opens it on the laptop to finish.
- **Step list.** The agent's to-do list (claude's todos, codex's plan, agy's steps) is pinned
  above the input: "2/5 steps · <current step>", tap for the whole list.

## Install (Nix)

aix runs entirely as your user; nothing needs root. Pick one of two modules. They define the
same services and the same `services.aix` options.

**home-manager** (also writes `~/.config/aix/config.toml`):

```nix
# flake.nix of your system
inputs.aix.url = "github:FabrizioRomanoGenovese/aix";   # or path:/home/you/Downloads/aix
# …
home-manager.users.you = {
  imports = [ aix.homeManagerModules.default ];
  services.aix = {
    enable = true;
    roots = [ "~/Documents" "~/Downloads" ];
    allowedLogins = [ "you@gmail.com" ];   # user-owned devices (optional)
    allowedTags = [ "tag:mobile" ];        # tagged devices, e.g. your phone
  };
};
```

**NixOS only** (no home-manager; the units are installed for `user`):

```nix
modules = [
  aix.nixosModules.default
  { services.aix = { enable = true; user = "you"; allowedTags = [ "tag:mobile" ]; }; }
];
```

`tailscale serve` runs as your user, so that user must be the Tailscale operator. The NixOS module
sets that for you when `services.tailscale.enable` is on (`tailscaleOperator = false` to opt out). With
home-manager, set it yourself: `services.tailscale.extraSetFlags = [ "--operator=you" ];`, or run
`sudo tailscale set --operator=$USER`.

This gives you:

- user services `herdr-server` and `aixd`
- user service `aix-tailscale-serve` (`tailscale serve --bg --https=443 http://127.0.0.1:7878`), which waits for Tailscale to be connected instead of failing when it is down
- `aix`, `aixd`, `sox` and `pactl` installed for the user
- the settings above: home-manager writes them to `~/.config/aix/config.toml`; the NixOS module
  passes them to `aixd` in its environment, so edit `services.aix` rather than that file

Without the module, use `nix run .#aix -- daemon` and run the `tailscale serve` line yourself.

One-time setup:

1. **Tailscale HTTPS certificates.** Enable them in the admin console (DNS → HTTPS certificates), so
   `tailscale serve` can use a real certificate.
2. **Optional: agent integrations.** Run `aix setup --integrations` to install herdr's integrations for
   claude, codex and agy. These report session ids reliably and let herdr restore sessions after a
   restart. They add hooks to those CLIs' own config files. Without them, aix still works: it assigns
   Claude's session id itself and finds codex/agy ids from their transcripts.
3. **Build the app.** Run `nix run .#build-apk`. The first run downloads the Android SDK, about 1 GB.
   The APK is written to `android/dist/aix.apk`, and aixd serves it at
   `https://<laptop>.<tailnet>.ts.net/app.apk`.
4. **Install it.** On the phone, with Tailscale on, open that URL, install the APK, then run
   `aix pair` on the laptop and scan the QR code.
5. **Check everything** with `aix doctor`.

Codex must be logged in (`codex login`) before it shows up with sessions.

## Use

Laptop:

| command | what it does |
|---|---|
| `aix` | picker: jump to a live session, start one, or resume a past one |
| `aix new claude ~/code/x -m opus` | start an agent in a folder |
| `aix resume [query]` | fuzzy-pick any past session of any CLI and resume it |
| `herdr` | the multiplexer itself; phone-started sessions are here too |
| `aix pair` / `aix devices` / `aix unpair <name>` | manage phones |
| `aix tidy` | fold herdr spaces about the same folder into one (see below) |

Phone: Inbox → tap a session. Type or hold the mic. Tap images to zoom. The terminal icon opens the
raw pane.

### How sessions are arranged in herdr

One space per folder, one tab per agent, each tab named after what its session is about.

- **A session you start through aix** (laptop, phone, or the remote controls) opens as a tab in the space that
  already holds that folder, or in a new space named after the folder. Two started at once still share one
  space. The space is looked up in herdr itself, so one you made by hand counts.
- **Tabs are named after the session's topic** (what the agents list shows: the terminal title, or the history
  title when the agent doesn't set one), and follow it as it changes. A tab still carrying herdr's number or the
  agent's name is renamed; a name you typed is yours and is left alone (rename it back to its number to hand it
  back).
- **An agent you start by hand in a new herdr space** is not moved: aix does not rearrange what you are working
  in. `aix tidy` folds such spaces into the first space for that folder (each agent becomes a tab; the processes
  keep running, only their pane ids change). Spaces that mix folders are never touched.

## Physical controls

`aix-remote` drives aix from a keypad, a dial or a stream deck (approve, deny, talk, scroll, spaces, new
session) through a small socket protocol, with no window manager or device assumed. See
[docs/REMOTE.md](docs/REMOTE.md).

## Usage bars

aixd polls every 5 minutes (`[usage] poll_s`):

| agent | 5-hour / weekly | credits | context per session |
|---|---|---|---|
| claude | Claude Code's own usage endpoint, with its OAuth token (read only, never refreshed by aix) | extra usage | last assistant message's tokens; 1M window for Opus/Sonnet 5, else 200k (`[agents.claude] context_window` overrides) |
| codex | the `rate_limits` Codex writes into its rollouts, so as fresh as your last Codex turn | if the plan has them | last `token_count` vs `model_context_window` |
| agy | `agy usage --json`, per model group (Gemini, Claude/GPT) | Google AI credits (`agy -p /credits`) | last generation record in `conversations/<id>.db` |

**In herdr's sidebar.** herdr has no custom sidebar sections, but its Space rows can show tokens
set from outside, and a row with no value is hidden. aixd sets the usage rows only on the
*last* space, so they show at the bottom of Spaces, right above Agents. Each agent row shows its
context fill (`claude · ctx 31%`). Rows turn red at 90% (context at 80%). To set it up, run once:

```
aix setup --herdr-sidebar     # adds a marked block to ~/.config/herdr/config.toml (backup kept)
```

Keys: `prefix+u` hides or shows the usage rows, and `prefix+shift+u` opens the full report in a
popup. In a terminal, run `aix usage` (add `--refresh` to fetch now) or `aix usage --line` for one
line, e.g. for herdr's `tab_bar_right`. Set `[usage] herdr_sidebar = false` to never write to herdr.

## Security model

- **No open ports.** aixd binds to 127.0.0.1 only, and refuses to start on anything else. It is reachable
  solely through `tailscale serve`, i.e. by devices on your tailnet.
- **Two listeners, two rules.**
  - **TCP 127.0.0.1:7878**, which is what `tailscale serve` proxies to. Two things must hold:
    1. **Tailscale identifies the caller.** A user-owned device carries a `Tailscale-User-Login`
       header, which must be in `allowed_logins` (any login if that list is empty). A tagged device
       gets no login from `tailscale serve`, so aixd looks up its tailnet IP (from `X-Forwarded-For`)
       with `tailscale whois`, and it must carry one of `allowed_tags`, e.g. `tag:mobile`.
    2. **A paired device token.** `aix pair` shows it once, only a SHA-256 is stored, and
       `aix unpair` revokes it.

    Anything else gets 403, including local processes hitting the port directly.
  - **Unix socket `~/.local/state/aix/aixd.sock`** (directory and socket mode 0700), used by the
    laptop's `aix` CLI. The peer's uid is checked with `SO_PEERCRED` and must be yours. No header or
    token is needed.
- **Folders.** New sessions can only start inside `roots`. Paths are fully resolved, so symlinks and
  `..` can't escape. Dot-directories (`~/.ssh`, `~/.config`, …) and the `deny` list are always
  refused, and the phone can only `mkdir` inside roots. Resuming an existing session works wherever
  that session lived, since you already ran it there.
- **Approvals.** aix never auto-approves anything. It only forwards your taps to the CLI's own dialog.
  Each CLI's permission mode is whatever you configured for it.
- **Uploads.** Images you attach go to `<session folder>/.aix/uploads/` (git-ignored), and their path
  is pasted into the prompt.
- **Images.** The agent's images are served from a content-addressed cache that aixd fills only from
  transcripts. There is no arbitrary-file endpoint.

## Configuration

`~/.config/aix/config.toml` (created by `aix setup`). The NixOS module passes its options as
`AIX_CONFIG_JSON`, which takes precedence over the file.

```toml
roots = ["~/Documents", "~/Downloads"]
allowed_logins = ["you@gmail.com"]
allowed_tags = ["tag:mobile"]
# port = 7878
# herdr_session = ""              # "" = default herdr session
# whisper_model = "~/.local/share/aix/models/ggml-large-v3-turbo.bin"   # `aix setup-whisper`

[agents.codex]
models = ["gpt-5.5-codex"]        # offered in the phone's model menu

[agents.agy.voice]
mode = "whisper"                  # "hold" = drive the CLI's own hold-to-talk /voice
```

## How it was verified

- `cd server && pytest`: 228 tests, also run inside `nix build`. They cover:
  - dialog parsing on real captured screens (Claude permission and trust dialogs, agy trust dialog)
  - transcript parsing of real Claude and agy transcripts, including images, plus a synthetic Codex
    rollout
  - folder-guard escapes (`..`, symlink out of root, dot-dirs)
  - auth (missing or wrong token, wrong Tailscale login, revoked device, tagged devices allowed or
    refused by tag, unix-socket peer uid)
  - the full API against a fake herdr: new / resume / prompt / choose / attention / transcript
    streaming / upload
- End-to-end against the real herdr and real Claude:
  - start a session from the API
  - answer the "trust this folder?" dialog via buttons
  - prompt it to make and view a PNG: the image event arrives and the PNG is served
  - resume an old session; a second resume of the same session returns the existing pane
  - terminal stream
- Voice end-to-end: synthetic speech streamed through `/api/voice` landed in Claude's prompt box as
  "Please list the files in this folder." (Claude's own `/voice`), and the laptop's default mic was
  restored afterwards. The whisper fallback transcribed the same audio.

## Known limits

- **Terminal tab latency.** Keystroke→echo measures about 110–120 ms p50 on the laptop itself. That is
  herdr's frame pacing in `terminal session observe` (a plain shell pane measures the same). The chat
  view doesn't go through this path.
- **Codex** isn't logged in on this machine, so its transcript parser is tested only against a
  synthetic rollout, and its `/voice` trigger is unverified. Codex voice defaults to whisper.
- **agy's `/voice`** trigger is unverified; agy voice also defaults to whisper.
- **CLI voice runs one dictation at a time,** because it briefly switches the default input to
  `aix-mic`.
- **Claude's `/voice` needs SoX on PATH.** The module installs it.
- **The Android app is built but not yet run on a device.** Expect a first round of UI polish.

## Layout

```
aix                 laptop helper (bash)
flake.nix           packages (aix, aixd, aix-remote), apps.build-apk, devShell, nixosModules.default
nix/module.nix      NixOS module
server/aixd/        daemon: herdr client, sessions, layout, transcripts, prompts, fsguard, auth, voice, web
server/aixremote/   physical controls: protocol server, controller, device profiles, window plug-in
server/tests/       pytest suite, fake herdr, real captured fixtures
android/            Kotlin + Compose app, build-nix.sh
```

## License

MIT, see [LICENSE](LICENSE).
