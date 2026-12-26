import json
import sqlite3
import time

from aixd import usage as u

CLAUDE = {
    "five_hour": {"utilization": 24.0, "utilization_precise": 23.8, "resets_at": "2026-12-20T19:20:00+00:00"},
    "seven_day": {"utilization": 32.0, "resets_at": "2026-12-24T06:00:00+00:00"},
    "seven_day_opus": None,
    "extra_usage": {"is_enabled": False, "monthly_limit": 1500, "used_credits": 751.0, "currency": "EUR", "decimal_places": 2, "disabled_reason": "out_of_credits"},
}

AGY = {
    "status": "SUCCESS",
    "command": {"name": "usage", "data": {"groups": [
        {"name": "Gemini Models", "buckets": [
            {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0, "reset_time": "2026-12-21T09:15:40Z"},
            {"id": "gemini-5h", "window": "5h", "disabled": True, "remaining_fraction": 1},
        ]},
        {"name": "Claude and GPT models", "buckets": [
            {"id": "3p-weekly", "window": "weekly", "remaining_fraction": 0.75},
            {"id": "3p-5h", "window": "5h", "remaining_fraction": 1},
        ]},
    ]}},
}


def test_parse_claude():
    d = u.parse_claude(CLAUDE)
    bars = d["groups"][0]["bars"]
    assert [(b["window"], b["used"]) for b in bars] == [("5h", 23.8), ("7d", 32.0)]
    from datetime import datetime, timezone

    assert bars[0]["resets_at"] == datetime(2026, 12, 20, 19, 20, tzinfo=timezone.utc).timestamp()
    assert d["credits"]["text"] == "€7.51 / €15.00" and d["credits"]["note"] == "out of credits"


def test_parse_agy():
    d = u.parse_agy(AGY)
    assert [g["name"] for g in d["groups"]] == ["Gemini", "Claude/GPT"]
    gem = d["groups"][0]["bars"]
    assert [(b["window"], b["used"], b["disabled"]) for b in gem] == [("5h", 0.0, True), ("7d", 100.0, False)]
    assert d["groups"][1]["bars"][1]["used"] == 25.0


def test_codex_rate_limits_and_context():
    lines = [
        json.dumps({"timestamp": "2026-12-20T09:59:00Z", "type": "turn_context", "payload": {"model": "gpt-5.5-codex", "cwd": "/x"}}),
        json.dumps({"timestamp": "2026-12-20T10:00:00Z", "type": "event_msg", "payload": {"type": "token_count", "info": None, "rate_limits": None}}),
        json.dumps({"timestamp": "2026-12-20T10:05:00Z", "type": "event_msg", "payload": {
            "type": "token_count",
            "info": {"last_token_usage": {"input_tokens": 50000, "output_tokens": 4400, "total_tokens": 54400}, "model_context_window": 272000},
            "rate_limits": {"primary": {"used_percent": 12.5, "window_minutes": 300, "resets_at": 1798840000},
                            "secondary": {"used_percent": 40.0, "window_minutes": 10080, "resets_in_seconds": 3600},
                            "credits": {"has_credits": True, "unlimited": False, "balance": "120"}}}}),
    ]
    rl, ts = u.codex_rate_limits(lines)
    d = u.parse_codex(rl)
    assert [(b["window"], b["used"]) for b in d["groups"][0]["bars"]] == [("5h", 12.5), ("7d", 40.0)]
    assert d["credits"]["text"] == "120 left"
    assert u.codex_context(lines) == {"used": 54400, "max": 272000, "pct": 20.0, "model": "gpt-5.5-codex"}


def test_claude_context_skips_sidechains_and_picks_window():
    main = {"type": "assistant", "message": {"model": "claude-opus-5-5", "usage": {"input_tokens": 5, "cache_read_input_tokens": 250000, "cache_creation_input_tokens": 1000}}}
    side = {"type": "assistant", "isSidechain": True, "message": {"model": "claude-haiku-5-5", "usage": {"input_tokens": 9}}}
    ctx = u.claude_context([json.dumps(main), json.dumps(side)])
    assert ctx["used"] == 251005 and ctx["max"] == 1_000_000 and ctx["model"] == "claude-opus-5-5"
    assert u.claude_window("claude-haiku-5-5", 1000) == 200_000
    assert u.claude_window("claude-haiku-5-5", 1000, override=400_000) == 400_000


def _pb_varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _pb(field, payload):
    if isinstance(payload, int):
        return _pb_varint(field << 3) + _pb_varint(payload)
    return _pb_varint(field << 3 | 2) + _pb_varint(len(payload)) + payload


def test_agy_context_from_conversation_db(tmp_path):
    # same nesting as real agy records: gen_metadata.data -> 1 -> 9 -> 10 -> {1: used, 4: window}
    rec = _pb(1, 42202) + _pb(4, 512000)
    data = _pb(4, b"a78a09a5") + _pb(1, _pb(3, 1532) + _pb(9, _pb(2, 7) + _pb(10, rec)) + _pb(19, b"gemini-4-neon") + _pb(21, b"Gemini Neon (High)"))
    db = tmp_path / "c.db"
    con = sqlite3.connect(db)
    con.execute("create table gen_metadata (idx integer primary key, data blob, size integer)")
    con.execute("insert into gen_metadata values (0, ?, 0)", (_pb(5, b"error, no usage"),))
    con.execute("insert into gen_metadata values (1, ?, 0)", (data,))
    con.execute("insert into gen_metadata values (2, ?, 0)", (_pb(5, b"429"),))
    con.commit()
    con.close()
    assert u.agy_context(db) == {"used": 42202, "max": 512000, "pct": 8.2, "model": "Gemini Neon (High)"}


def test_agy_credits(tmp_path):
    d = {"status": "SUCCESS", "command": {"name": "credits", "data": {"remaining_credits": 17, "upgrade_uri": "https://x"}}}
    s = tmp_path / "settings.json"
    s.write_text('{"useG1Credits": true}')
    c = u.parse_agy_credits(d, s)
    assert c["text"] == "17 AI credits" and c["enabled"] and c["note"] == "used when quota runs out"
    s.write_text('{"useG1Credits": false}')
    assert not u.parse_agy_credits(d, s)["enabled"]
    assert u.parse_agy_credits({"command": {"data": {}}}, s) is None


def test_text_rendering():
    now = 1_000_000.0
    snap = {"agents": [
        {"agent": "claude", "label": "Claude", "ok": True, "updated": now, **u.parse_claude(CLAUDE)},
        {"agent": "codex", "label": "Codex", "ok": False, "error": "not logged in"},
        {"agent": "agy", "label": "Antigravity", "ok": True, "updated": now, **u.parse_agy(AGY)},
    ]}
    rows = u.sidebar_lines(snap, now=now)
    assert rows[0] == "Claude 5h █▎░░░  24%"
    assert rows[1].startswith("Claude 7d ")
    assert rows[2] == "Claude +€7.51/€15.00"
    assert rows[3].startswith("agy G  7d↻") and rows[3].endswith(" 100%")
    assert all(len(r) <= 20 for r in rows), rows
    assert u.ctx_text({"used": 850_000, "max": 1_000_000, "pct": 85.0}) == "ctx! 85%"
    assert u.ctx_text({"used": 50_000, "max": 200_000, "pct": 25.0}) == "ctx 25%"
    agy = {"agent": "agy", "label": "Antigravity", "ok": True, **u.parse_agy(AGY), "credits": {"text": "17 AI credits"}}
    assert u.sidebar_lines({"agents": [agy]}, now=now)[-1] == "agy    +17 credits"
    assert u.one_line(snap) == "Claude 24%/32% · agy G 100% · agy CG 0%/25%"
    assert u.bar(50, 8) == "████░░░░" and u.bar(0, 4) == "░░░░" and u.bar(100, 4) == "████"
    assert "Codex: not logged in" in u.report(snap, now=now)


def test_setup_herdr_sidebar_adds_then_upgrades(tmp_path, monkeypatch):
    import tomllib

    import aixd.__main__ as m
    import aixd.config as c

    monkeypatch.setattr(c, "XDG_CONFIG", tmp_path)
    cfg_path = tmp_path / "herdr" / "config.toml"
    cfg_path.parent.mkdir()
    cfg_path.write_text('onboarding = false\n\n[theme]\nname = "dracula"\n')

    class Cfg:
        herdr_bin = "true"  # no herdr in the test: `config check` / reload are no-ops

    assert m.setup_herdr_sidebar(Cfg()) == 0
    first = cfg_path.read_text()
    assert first.count("# --- aix:") == 1 and (tmp_path / "herdr" / "config.toml.aix-backup").exists()
    # an older block (e.g. ctx on its own row) is swapped for the current one
    cfg_path.write_text(first.replace('["agent", {', '["agent"],\n  [{'))
    assert m.setup_herdr_sidebar(Cfg()) == 0
    assert cfg_path.read_text() == first
    d = tomllib.loads(first)
    assert d["theme"]["name"] == "dracula" and len(d["ui"]["sidebar"]["agents"]["rows"]) == 2
    assert m.setup_herdr_sidebar(Cfg()) == 0 and cfg_path.read_text() == first


def test_sidebar_moves_on_when_old_space_is_gone(tmp_path):
    """The space holding the rows was closed: clearing it fails, the new last space still gets them."""
    import asyncio

    from aixd.usage import SidebarReporter

    class Herdr:
        def __init__(self):
            self.sent = []

        async def call(self, method, params):
            if params["workspace_id"] == "wV":
                raise RuntimeError("workspace not found")
            self.sent.append(params["workspace_id"])

    class Mon:
        def snapshot(self):
            return {"agents": []}

    h = Herdr()
    r = SidebarReporter(h, Mon(), lambda: [{"workspace_id": "wS", "number": 5}], tmp_path / "hidden")
    r._sent = ("wV", ("x",), 0.0)
    asyncio.run(r.tick())
    assert h.sent == ["wS"]
    assert r._sent[0] == "wS"
