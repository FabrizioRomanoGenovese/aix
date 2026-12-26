"""herdr's colour theme, resolved for the phone app.

Reads [theme] from ~/.config/herdr/config.toml: `name`, `auto_switch` with
`dark_name` / `light_name`, and the `[theme.custom]` (+ `.dark` / `.light`) token
overrides. herdr doesn't publish its palettes, so the built-in names map to each
theme's published colour scheme.

Tokens sent to the app:
  bg surface selection text muted border accent red green yellow
"""

from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path

P = dict  # palette


def _p(bg, surface, selection, text, muted, border, accent, red, green, yellow) -> P:
    return dict(bg=bg, surface=surface, selection=selection, text=text, muted=muted, border=border,
                accent=accent, red=red, green=green, yellow=yellow)


PALETTES: dict[str, P] = {
    "catppuccin": _p("#1e1e2e", "#181825", "#313244", "#cdd6f4", "#a6adc8", "#45475a", "#89b4fa", "#f38ba8", "#a6e3a1", "#f9e2af"),
    "catppuccin-latte": _p("#eff1f5", "#e6e9ef", "#ccd0da", "#4c4f69", "#6c6f85", "#bcc0cc", "#1e66f5", "#d20f39", "#40a02b", "#df8e1d"),
    "dracula": _p("#282a36", "#21222c", "#44475a", "#f8f8f2", "#a2a8c8", "#6272a4", "#bd93f9", "#ff5555", "#50fa7b", "#f1fa8c"),
    "nord": _p("#2e3440", "#3b4252", "#434c5e", "#eceff4", "#a8b0bf", "#4c566a", "#88c0d0", "#bf616a", "#a3be8c", "#ebcb8b"),
    "tokyo-night": _p("#1a1b26", "#16161e", "#292e42", "#c0caf5", "#9aa5ce", "#3b4261", "#7aa2f7", "#f7768e", "#9ece6a", "#e0af68"),
    "gruvbox": _p("#282828", "#1d2021", "#3c3836", "#ebdbb2", "#a89984", "#504945", "#fe8019", "#fb4934", "#b8bb26", "#fabd2f"),
    "one-dark": _p("#282c34", "#21252b", "#2c313a", "#abb2bf", "#8b929e", "#3e4451", "#61afef", "#e06c75", "#98c379", "#e5c07b"),
    "solarized": _p("#002b36", "#00212b", "#073642", "#93a1a1", "#839496", "#586e75", "#268bd2", "#dc322f", "#859900", "#b58900"),
    "solarized-light": _p("#fdf6e3", "#eee8d5", "#e4ddc8", "#586e75", "#657b83", "#93a1a1", "#268bd2", "#dc322f", "#859900", "#b58900"),
    "kanagawa": _p("#1f1f28", "#16161d", "#2a2a37", "#dcd7ba", "#a6a69c", "#54546d", "#7e9cd8", "#e46876", "#98bb6c", "#e6c384"),
    "rose-pine": _p("#191724", "#1f1d2e", "#26233a", "#e0def4", "#908caa", "#403d52", "#c4a7e7", "#eb6f92", "#9ccfd8", "#f6c177"),
    "rose-pine-dawn": _p("#faf4ed", "#fffaf3", "#f2e9e1", "#575279", "#797593", "#dfdad9", "#907aa9", "#b4637a", "#56949f", "#ea9d34"),
    "vesper": _p("#101010", "#161616", "#232323", "#ffffff", "#a0a0a0", "#343434", "#ffc799", "#ff8080", "#99ffe4", "#ffc799"),
    # "terminal" follows the terminal's own colours in herdr; the app uses its defaults
    "terminal": _p("#101114", "#16181c", "#22252b", "#e8e8ea", "#a9adb5", "#3a3e46", "#d97757", "#e0605a", "#4caf7a", "#e5a93b"),
}
LIGHT_DEFAULT = "catppuccin-latte"

# herdr custom token -> our token
_CUSTOM = {
    "panel_bg": "bg", "content_bg": "bg", "sidebar_bg": "surface", "selection_bg": "selection",
    "active_row_bg": "selection", "text": "text", "fg": "text", "border": "border", "accent": "accent",
    "red": "red", "green": "green", "yellow": "yellow", "muted": "muted",
}
_NAMED = {
    "black": "#000000", "red": "#cd3131", "green": "#0dbc79", "yellow": "#e5e510", "blue": "#2472c8",
    "magenta": "#bc3fbc", "cyan": "#11a8cd", "white": "#e5e5e5", "gray": "#808080", "grey": "#808080",
}


def _color(v) -> str | None:
    if not isinstance(v, str):
        return None
    v = v.strip().lower()
    if re.fullmatch(r"#[0-9a-f]{6}", v):
        return v
    m = re.fullmatch(r"rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", v)
    if m:
        return "#" + "".join(f"{min(255, int(x)):02x}" for x in m.groups())
    return _NAMED.get(v)  # "reset" and unknown names: keep the base colour


def _apply(base: P, custom: dict) -> P:
    out = dict(base)
    for k, v in (custom or {}).items():
        tok = _CUSTOM.get(k)
        c = _color(v)
        if tok and c:
            out[tok] = c
    return out


def _palette(name: str | None) -> P:
    return dict(PALETTES.get((name or "").lower(), PALETTES["catppuccin"]))


def resolve(config: Path | None = None) -> dict:
    path = config or Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "herdr" / "config.toml"
    theme: dict = {}
    try:
        with open(path, "rb") as f:
            theme = tomllib.load(f).get("theme", {}) or {}
    except (OSError, tomllib.TOMLDecodeError):
        theme = {}
    name = theme.get("name") or "catppuccin"
    custom = {k: v for k, v in (theme.get("custom") or {}).items() if not isinstance(v, dict)}
    auto = bool(theme.get("auto_switch"))
    if auto:
        dark_name = theme.get("dark_name") or name
        light_name = theme.get("light_name") or LIGHT_DEFAULT
    else:
        dark_name = light_name = name  # one theme, whatever the phone's light/dark setting
    sub = theme.get("custom") or {}
    dark = _apply(_apply(_palette(dark_name), custom), sub.get("dark") if auto else {})
    light = _apply(_apply(_palette(light_name), custom), sub.get("light") if auto else {})
    return {"name": name, "auto": auto, "dark_name": dark_name, "light_name": light_name, "dark": dark, "light": light}
