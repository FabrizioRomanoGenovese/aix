"""Turn an agent's on-screen choice dialog into structured options.

herdr tells us *that* a pane is blocked on an approval/question UI; this module reads
the visible screen and extracts *what* the choices are, so the phone can show real
buttons. Choosing sends navigation keys (Up/Down to the option, then Enter), which
works for every TUI we've seen (claude, codex, agy) whether or not options are numbered.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

CURSORS = "❯›>▶►→"
_OPT_RE = re.compile(rf"^(?P<indent>\s*)(?P<cur>[{re.escape(CURSORS)}])?\s*(?P<num>\d{{1,2}}[.)])?\s*(?P<label>\S.*?)\s*$")
_RULE_RE = re.compile(r"^[\s─━—\-═_╌┄┈]{8,}$|^\s*[─━═╌]{3,}.*[─━═╌]\s*$")
# the option that opens a free-text answer: agy "Write-in...", claude "Type something else"
_WRITE_IN_RE = re.compile(r"(?i)^(write[- ]in\b|type something|other\b|something else|enter (your own|a custom))")
_HINT_RE = re.compile(r"(?i)(enter to (confirm|select)|esc to (cancel|exit)|↑/?↓|arrow keys|navigate|tab to amend|ctrl\+)")
# a multi-select row ("❯ 1. [✔] Shadows") and the row under the list that leaves the question
_BOX_RE = re.compile(rf"^\s*(?P<cur>[{re.escape(CURSORS)}])?\s*\d{{1,2}}[.)]\s*\[(?P<mark>[^\]])\]\s*(?P<label>.*?)\s*$")
_NEXT_RE = re.compile(rf"^\s*(?P<cur>[{re.escape(CURSORS)}])?\s*(?P<label>Next|Submit)\s*$")


@dataclass
class Choice:
    question: str
    options: list[str]
    selected: int
    numbered: bool
    hints: list[str] = field(default_factory=list)

    def keys_for(self, index: int) -> list[str]:
        if not 0 <= index < len(self.options):
            raise IndexError(index)
        delta = index - self.selected
        keys = ["down"] * delta if delta > 0 else ["up"] * (-delta)
        return keys + ["enter"]

    @property
    def write_in(self) -> int | None:
        """Index of the option that takes a typed answer, if the dialog has one."""
        return next((i for i, o in enumerate(self.options) if _WRITE_IN_RE.match(o.lstrip("☐☑ "))), None)

    def public(self) -> dict:
        return {
            "question": self.question,
            "options": self.options,
            "selected": self.selected,
            "hints": self.hints,
            "write_in": self.write_in,
        }


def extract(screen: str) -> Choice | None:
    lines = [ln.rstrip() for ln in screen.splitlines()]
    multi = _extract_checkboxes(lines)
    if multi:
        return multi
    # bottom-most cursor-marked line that looks like a list item
    cur_idx = None
    for i in range(len(lines) - 1, -1, -1):
        m = _OPT_RE.match(lines[i])
        if m and m.group("cur") and not _RULE_RE.match(lines[i]):
            # an input prompt line ("❯ " + free text) sits between two rules; skip those
            above = lines[i - 1] if i > 0 else ""
            below = lines[i + 1] if i + 1 < len(lines) else ""
            if _RULE_RE.match(above) and _RULE_RE.match(below):
                continue
            cur_idx = i
            break
    if cur_idx is None:
        return None
    m0 = _OPT_RE.match(lines[cur_idx])
    assert m0
    col = _label_col(lines[cur_idx], m0)

    def is_option(i: int) -> bool:
        if not 0 <= i < len(lines) or not lines[i].strip() or _RULE_RE.match(lines[i]) or _HINT_RE.search(lines[i]):
            return False
        m = _OPT_RE.match(lines[i])
        return bool(m) and abs(_label_col(lines[i], m) - col) <= 1

    start = cur_idx
    while is_option(start - 1):
        start -= 1
    end = cur_idx
    while is_option(end + 1):
        end += 1
    block = list(range(start, end + 1))
    if len(block) < 2:
        return None
    numbered = bool(m0.group("num"))
    options: list[str] = []
    rows: list[int] = []  # line index where each option starts
    for i in block:
        m = _OPT_RE.match(lines[i])
        assert m
        if numbered and not m.group("num") and options:
            options[-1] += " " + m.group("label")  # wrapped continuation of the previous option
            continue
        options.append(m.group("label"))
        rows.append(i)
    if len(options) < 2 or cur_idx not in rows:
        return None
    question = _question_above(lines, start)
    hints = [ln.strip() for ln in lines[end + 1 : end + 5] if _HINT_RE.search(ln)]
    if not hints and not numbered:
        return None  # a bulleted transcript, not a dialog
    return Choice(question=question, options=options, selected=rows.index(cur_idx), numbered=numbered, hints=hints)


def _question_above(lines: list[str], start: int) -> str:
    """Up to 8 non-empty lines above the options, stopping at a rule."""
    q: list[str] = []
    i = start - 1
    while i >= 0 and len(q) < 8:
        ln = lines[i]
        if _RULE_RE.match(ln):
            break
        if ln.strip():
            q.append(ln.strip())
        elif q and len(q) >= 3:
            break
        i -= 1
    return "\n".join(reversed(q))


def _extract_checkboxes(lines: list[str]) -> Choice | None:
    """claude's multi-select question. Enter on a row ticks it; the "Next" / "Submit"
    row below the list moves on, so it is offered as one more option."""
    for end in range(len(lines) - 1, 0, -1):
        last = _NEXT_RE.match(lines[end])
        if not last:
            continue
        hints = [ln.strip() for ln in lines[end + 1 : end + 5] if _HINT_RE.search(ln)]
        rows: list[tuple[int, re.Match]] = []
        descs: dict[int, str] = {}
        desc: list[str] = []
        i = end - 1
        while i >= 0 and lines[i].strip() and not _RULE_RE.match(lines[i]):
            m = _BOX_RE.match(lines[i])
            if m:
                rows.insert(0, (i, m))
                descs[i], desc = " ".join(desc), []
            else:
                desc.insert(0, lines[i].strip())  # the description under a row
            i -= 1
        cursors = [n for n, m in enumerate([m for _, m in rows] + [last]) if m.group("cur")]
        if not hints or not rows or len(cursors) != 1:
            continue
        options = [
            " ".join(filter(None, ["☐" if m.group("mark") == " " else "☑", m.group("label"), descs[i]]))
            for i, m in rows
        ]
        return Choice(
            question=_question_above(lines, rows[0][0]),
            options=options + [f"{last.group('label')} →"],
            selected=cursors[0],
            numbered=True,
            hints=hints,
        )
    return None


def _label_col(line: str, m: re.Match) -> int:
    return m.start("label")


_CURSOR_GLYPHS = "▁▂▃▄▅▆▇█▏▎▍▌▋▊▉"
_RULE_CHARS = "─━═╌┄┈—"
_SGR = re.compile(r"\x1b\[([0-9;:]*)m")
_OTHER_ESC = re.compile(r"\x1b(\[[0-9;?:]*[A-Za-ln-z@`]|\][^\x07\x1b]*(\x07|\x1b\\)|[()][A-Z0-9]|[=>])")
_MARKER = re.compile(r"^(\s*)([❯>›])(\s|$)")


def is_rule(line: str) -> bool:
    """A horizontal border. It may carry a label (claude prints the session name in it)."""
    t = line.strip()
    if len(t) < 8 or t[0] not in _RULE_CHARS or t[-1] not in _RULE_CHARS:
        return False
    return sum(c in _RULE_CHARS for c in t) >= max(8, len(t) // 2)


def strip_ansi(ansi: str) -> str:
    return _SGR.sub("", _OTHER_ESC.sub("", ansi))


def strip_dim(ansi: str) -> str:
    """Plain text of an ANSI screen with *dim* (SGR 2) runs removed: TUIs draw
    placeholders and inline suggestions dimmed, typed text normally."""
    out = []
    for line in ansi.splitlines():
        line = _OTHER_ESC.sub("", line)
        dim = False
        buf = []
        pos = 0
        for m in _SGR.finditer(line):
            if not dim:
                buf.append(line[pos : m.start()])
            pos = m.end()
            codes = [c for c in re.split(r"[;:]", m.group(1)) if c != ""] or ["0"]
            i = 0
            while i < len(codes):
                c = codes[i]
                if c in ("38", "48", "58"):  # extended colour: skip its arguments
                    i += 5 if i + 1 < len(codes) and codes[i + 1] == "2" else 3
                    continue
                if c == "0":
                    dim = False
                elif c == "2":
                    dim = True
                elif c == "22":
                    dim = False
                i += 1
        if not dim:
            buf.append(line[pos:])
        out.append("".join(buf))
    return "\n".join(out)


def _is_box_top(lines: list[str], i: int) -> bool:
    """The prompt box's top border is as wide as any border on screen, and the box is
    closed below. agy
    draws each earlier message of yours the same way ("────" over "> text") but with a
    shorter rule and no border underneath."""
    if not is_rule(lines[i]):
        return False
    widest = max((len(ln.strip()) for ln in lines if is_rule(ln)), default=0)
    if len(lines[i].strip()) < widest * 0.8:
        return False
    return any(is_rule(ln) for ln in lines[i + 2 : i + 30])


def box_text(screen: str) -> str | None:
    """Text in the agent's prompt box: the lines between two borders, starting with a
    prompt marker (claude "❯", agy ">"). Keeps line breaks; drops cursor glyphs.
    None when there is no recognizable box on screen."""
    lines = screen.splitlines()
    for i in range(len(lines) - 1, 0, -1):
        m = _MARKER.match(lines[i])
        if not m or not _is_box_top(lines, i - 1):
            continue
        indent = len(m.group(0))
        avail = len(lines[i - 1].rstrip()) - indent  # box width minus the marker column
        body = [lines[i][m.end(2) :].lstrip(" \xa0").rstrip()]
        for ln in lines[i + 1 :]:
            if is_rule(ln):
                break
            cur = (ln[indent:] if ln[:indent].strip() == "" else ln.lstrip()).rstrip()
            first = cur.split(" ", 1)[0]
            prev = body[-1]
            if prev and first and len(prev) + 1 + len(first) > avail - 2:
                body[-1] = prev + " " + cur  # the TUI wrapped here: the word didn't fit
            else:
                body.append(cur)
        text = "\n".join(body).rstrip("\n")
        text = re.sub(f"[{_CURSOR_GLYPHS}]", "", text).replace("\xa0", " ")
        return text.rstrip()
    return None


def input_text(screen: str) -> str:
    """Prompt-box text on one line (used to show dictation progress)."""
    t = box_text(screen)
    return re.sub(r"\s+", " ", t).strip() if t else ""


# Claude Code's permission-mode line under the prompt box ("⏸ plan mode on (shift+tab to cycle)")
_MODES = [
    ("plan", re.compile(r"plan mode on", re.I)),
    ("acceptEdits", re.compile(r"accept edits on", re.I)),
    ("auto", re.compile(r"auto mode on", re.I)),
    ("bypassPermissions", re.compile(r"bypass permissions on", re.I)),
    ("dontAsk", re.compile(r"don.t ask (mode )?on", re.I)),
]
_AGY_MODES = ("auto", "plan", "accept-edits")
_AGY_EFFORTS = ("none", "low", "medium", "high", "xhigh", "max")


def _under_box(screen: str) -> list[str] | None:
    """The few lines under the prompt box's bottom border; None when there is no box."""
    lines = screen.splitlines()
    for i in range(len(lines) - 1, 0, -1):
        if not (_MARKER.match(lines[i]) and _is_box_top(lines, i - 1)):
            continue
        j = i + 1
        while j < len(lines) and not is_rule(lines[j]):
            j += 1
        return lines[j + 1 : j + 4]
    return None


def status_of(screen: str, style: str = "claude") -> tuple[str | None, str | None]:
    """(permission mode, effort) as the CLI shows them around its prompt box.

    claude: a mode line under the box; no line = "manual"; effort isn't shown.
    agy: a status line "[mode · ]Model · effort · AI: …"; no mode token = "default".
    It stays on screen under dialogs, where shift+tab still switches the mode.
    (None, None) when it can't be read (claude: a dialog or picker is up).
    """
    if style == "agy":
        # agy's status line is the screen's last line, there under dialogs too
        for ln in [x for x in screen.splitlines() if x.strip()][-3:]:
            segs = [x.strip() for x in re.split(r"\s{2,}", ln.strip())[-1].split(" · ")]
            if len(segs) < 2:
                continue
            effort = next((x for x in segs if x in _AGY_EFFORTS), None)
            if segs[0] in _AGY_MODES:
                return segs[0], effort
            if effort:
                return "default", effort
        return None, None
    under = _under_box(screen)
    if under is None:
        return None, None
    for ln in under:
        for name, rx in _MODES:
            if rx.search(ln):
                return name, None
    return "manual", None


def mode_of(screen: str, style: str = "claude") -> str | None:
    return status_of(screen, style)[0]


# agy writes its mode hint into the empty box as normal (not dim) text
_MODE_HINT = re.compile(r"^[A-Z][\w-]* mode: .*\(shift\+tab to cycle\)$")


def read_box(ansi_screen: str) -> str | None:
    """What the user has actually typed in the prompt box (placeholders excluded)."""
    t = box_text(strip_dim(ansi_screen))
    return "" if t is not None and _MODE_HINT.match(t) else t


# ------------------------------------------------------------------ sign-in screens

_URL_START = re.compile(r"https?://\S+")
_URL_PIECE = re.compile(r"^[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+$")
_CODE_ASK = re.compile(r"(?i)(authori[sz]ation code|paste (the |your )?code|enter (the |your )?code|code here)")
_DEVICE_CODE = re.compile(r"\b[A-Z0-9]{4}-[A-Z0-9]{4,5}\b")
_LOGIN_URL = re.compile(r"(?i)oauth|/authorize|/device|/login|/signin|sign[-_]?in")
_SIGNIN_WORDS = re.compile(r"(?i)\b(sign in|log ?in|authenticat\w*|authori[sz]\w*|your browser|open (this|the) (url|link))\b")
_LOCAL_REDIRECT = re.compile(r"(?i)redirect_uri=https?(%3A|:)(%2F|/){2}(localhost|127\.0\.0\.1)")


def login_of(screen: str) -> dict | None:
    """An agent's sign-in screen: the OAuth URL (re-joined across the lines the TUI
    wrapped it over), whether it asks for a pasted code, and a device code if one is
    shown. None when the screen isn't a sign-in screen."""
    lines = [ln.rstrip() for ln in screen.splitlines()]
    width = max((len(ln) for ln in lines), default=0)
    for i, ln in enumerate(lines):
        m = _URL_START.search(ln)
        if not m:
            continue
        url, j, last = m.group(0), i + 1, ln
        # a wrapped URL fills its line, and the next line holds nothing but more URL
        while j < len(lines) and len(last) >= width * 0.6 and m.end() >= len(last) - 1:
            nxt = lines[j].strip()
            if not nxt or not _URL_PIECE.match(nxt):
                break
            url += nxt
            last, j = lines[j], j + 1
            m = re.search(r"\S+$", last)
        if not _LOGIN_URL.search(url):
            continue
        rest = "\n".join(lines[i:])
        around = _URL_START.sub("", "\n".join(lines[max(0, i - 4) : j + 6]))
        if not (_CODE_ASK.search(rest) or _SIGNIN_WORDS.search(around)):
            continue  # a link in the conversation, not a sign-in screen
        dev = _DEVICE_CODE.search(_URL_START.sub("", "\n".join(lines[i : j + 8])))
        return {
            "url": url,
            "code": bool(_CODE_ASK.search(rest)),
            "device_code": dev.group(0) if dev else None,
            "local": bool(_LOCAL_REDIRECT.search(url)),
        }
    return None
