"""Configuration: ~/.config/aix/config.toml merged over built-in defaults."""

from __future__ import annotations

import copy
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

XDG_CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
CONFIG_DIR = Path(os.environ["AIX_CONFIG_DIR"]) if os.environ.get("AIX_CONFIG_DIR") else XDG_CONFIG / "aix"
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "aix"
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "aix"

# Per-agent launch recipes. "{id}" and "{model}" are substituted.
# kind = the herdr agent kind used for `agent.start` (herdr validates the agent appears).
DEFAULT_AGENTS: dict[str, dict[str, Any]] = {
    "claude": {
        "label": "Claude Code",
        "kind": "claude",
        "cmd": ["claude"],
        "new_args": ["--session-id", "{id}"],  # we pre-assign the id so we always know it
        "resume_args": ["--resume", "{id}"],
        "model_args": ["--model", "{model}"],
        "models": ["opus", "sonnet", "haiku"],
        # voice: how to drive the CLI's own dictation. "hold" = hold-to-talk key.
        "voice": {"mode": "hold", "key": "space", "enable": "/voice"},
        # permission modes reachable with shift+tab (read back from the line under the box)
        "modes": ["manual", "acceptEdits", "plan", "auto"],
        # `/effort <level>`
        "efforts": ["low", "medium", "high", "xhigh", "max", "auto"],
    },
    "codex": {
        "label": "Codex",
        "kind": "codex",
        "cmd": ["codex"],
        "new_args": [],
        "resume_args": ["resume", "{id}"],
        "model_args": ["--model", "{model}"],
        "models": [],
        "voice": {"mode": "whisper"},
    },
    "agy": {
        "label": "Antigravity",
        "kind": "agy",
        "cmd": ["agy"],
        "new_args": [],
        "resume_args": ["--conversation", "{id}"],
        "model_args": ["--model", "{model}"],
        "models": [],  # filled from `agy models` at runtime when empty
        # agy's own dictation: F5 starts recording, F5 again types the transcript into the box
        "voice": {"mode": "toggle", "key": "f5", "ready": r"Recording", "busy": r"Recording|Transcrib"},
        "modes": ["default", "accept-edits", "plan", "auto"],
        "efforts": ["none", "low", "medium", "high", "xhigh", "max"],
    },
}

DEFAULTS: dict[str, Any] = {
    "bind": "127.0.0.1",
    "port": 7878,
    # herdr named session to use; "" = the default session (the one `herdr` attaches to)
    "herdr_session": "",
    "herdr_bin": "herdr",
    # Folders the phone may browse and start sessions in. Everything else is refused.
    "roots": ["~/Documents", "~/Downloads"],
    # Path components refused anywhere below a root (in addition to all dot-dirs).
    "deny": ["node_modules"],
    "allow_hidden": False,
    # Tailscale logins allowed through `tailscale serve` (Tailscale-User-Login header).
    # Empty = any login on the tailnet (the device token is still required).
    "allowed_logins": [],
    # Tagged devices (tailscale serve sends them without a login): allowed if they
    # carry one of these tags, checked with `tailscale whois`. e.g. ["tag:mobile"]
    "allowed_tags": [],
    # The laptop's own CLI talks to aixd over this unix socket (0600, peer uid checked).
    # "" = <state dir>/aixd.sock
    "socket": "",
    "public_url": "",  # e.g. https://laptop.tailnet.ts.net ; detected when empty
    "apk_path": "",  # served at /app.apk when set (defaults to DATA_DIR/aix.apk)
    "whisper_model": "",  # path to a ggml model; defaults to DATA_DIR/models/ggml-large-v3-turbo.bin
    "whisper_bin": "whisper-cli",
    "voice_source": "aix-mic",
    "poll_ms": 150,
    # plan usage bars (5-hour / weekly / credits) on the phone and in herdr's sidebar
    "usage": {"poll_s": 300, "herdr_sidebar": True},
    "agents": DEFAULT_AGENTS,
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


@dataclass
class Config:
    raw: dict[str, Any]
    path: Path | None = None
    state_dir: Path = field(default_factory=lambda: STATE_DIR)
    data_dir: Path = field(default_factory=lambda: DATA_DIR)
    config_dir: Path = field(default_factory=lambda: CONFIG_DIR)

    def __getattr__(self, name: str) -> Any:
        try:
            return self.raw[name]
        except KeyError as e:
            raise AttributeError(name) from e

    @property
    def roots_resolved(self) -> list[Path]:
        out = []
        for r in self.raw["roots"]:
            p = Path(os.path.expanduser(r)).resolve()
            if p.is_dir():
                out.append(p)
        return out

    @property
    def herdr_socket(self) -> Path:
        base = XDG_CONFIG / "herdr"  # same lookup herdr itself does
        # an explicitly configured session wins over the env herdr sets inside its panes
        if not self.raw["herdr_session"] and os.environ.get("HERDR_SOCKET_PATH"):
            return Path(os.environ["HERDR_SOCKET_PATH"])
        if self.raw["herdr_session"]:
            return base / "sessions" / self.raw["herdr_session"] / "herdr.sock"
        return base / "herdr.sock"

    @property
    def socket_path(self) -> Path:
        if self.raw["socket"]:
            return Path(os.path.expanduser(self.raw["socket"]))
        return self.state_dir / "aixd.sock"

    @property
    def devices_file(self) -> Path:
        return self.config_dir / "devices.json"

    @property
    def blob_dir(self) -> Path:
        return self.state_dir / "blobs"

    @property
    def apk(self) -> Path:
        return Path(os.path.expanduser(self.raw["apk_path"])) if self.raw["apk_path"] else self.data_dir / "aix.apk"

    @property
    def whisper_model_path(self) -> Path:
        if self.raw["whisper_model"]:
            return Path(os.path.expanduser(self.raw["whisper_model"]))
        return self.data_dir / "models" / "ggml-large-v3-turbo.bin"

    def agent(self, name: str) -> dict[str, Any]:
        try:
            return self.raw["agents"][name]
        except KeyError as e:
            raise KeyError(f"unknown agent {name!r}") from e


def load(path: str | Path | None = None, overrides: dict | None = None) -> Config:
    p = Path(path) if path else CONFIG_DIR / "config.toml"
    data: dict[str, Any] = {}
    if p.exists():
        with open(p, "rb") as f:
            data = tomllib.load(f)
    extra = os.environ.get("AIX_CONFIG_JSON")
    if extra:
        import json

        data = _merge(data, json.loads(extra))
    raw = _merge(DEFAULTS, data)
    if overrides:
        raw = _merge(raw, overrides)
    cfg = Config(raw=raw, path=p if p.exists() else None)
    for d in (cfg.state_dir, cfg.blob_dir, cfg.config_dir):
        d.mkdir(parents=True, exist_ok=True)
    return cfg


SAMPLE = """\
# aix configuration. Only keys you set override the defaults.

# Folders the phone may browse and open sessions in (symlinks are resolved;
# dot-directories are always refused).
roots = ["~/Documents", "~/Downloads"]

# Tailscale logins allowed (header set by `tailscale serve`). Empty = any.
allowed_logins = [{login}]

# Tagged devices (e.g. a phone tagged tag:mobile) carry no login; allow them by tag.
# allowed_tags = ["tag:mobile"]

# port = 7878
# herdr_session = ""        # "" = your default herdr session

# Per-agent overrides, e.g. models offered in the phone's model picker:
# [agents.codex]
# models = ["gpt-5.5-codex", "gpt-5.5"]
"""
