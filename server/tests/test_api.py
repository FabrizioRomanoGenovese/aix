import asyncio
import json
import shutil
import tempfile
from pathlib import Path

import pytest
import aiohttp
from aiohttp import web

from aixd.auth import Devices
from aixd.config import load
from aixd.transcripts import AgyStore, BlobStore, Catalog, ClaudeStore, CodexStore
from aixd.web import Api

from fake_herdr import FakeHerdr
from fixture_screens import screen

FIX = Path(__file__).parent / "fixtures"
PERM = (FIX / "screens" / "claude-perm.txt").read_text()
LOGIN = "me@example.com"


@pytest.fixture
async def env(monkeypatch):
    # unix socket paths must be short: use /tmp directly rather than pytest's tmp_path
    tmp = Path(tempfile.mkdtemp(prefix="aixt"))
    root = tmp / "code"
    (root / "proj").mkdir(parents=True)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp / "state"))
    import aixd.config as c

    monkeypatch.setattr(c, "STATE_DIR", tmp / "state" / "aix")
    monkeypatch.setattr(c, "CONFIG_DIR", tmp / "config" / "aix")
    cfg = load(tmp / "none.toml", {"roots": [str(root)], "allowed_logins": [LOGIN], "allowed_tags": ["tag:mobile"], "poll_ms": 30})
    cfg.state_dir = tmp / "state"
    cfg.config_dir = tmp / "config"
    cfg.data_dir = tmp / "data"  # never touch the real ~/.local/share/aix
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    cfg.config_dir.mkdir(parents=True, exist_ok=True)
    fake = FakeHerdr(tmp / "h.sock")
    await fake.start()
    blobs = BlobStore(tmp / "blobs")
    projects = tmp / "claude-projects"
    catalog = Catalog(
        blobs,
        {
            "claude": ClaudeStore(blobs, projects),
            "codex": CodexStore(blobs, tmp / "codex"),
            "agy": AgyStore(blobs, tmp / "agy"),
        },
    )
    from aixd.herdr import Herdr

    async def fake_whois(ip):
        return {"100.83.9.108": {"tags": ["tag:mobile"], "name": "phone"}, "100.64.0.9": {"tags": ["tag:server"], "name": "box"}}.get(ip)

    async def fake_claude():
        return {"groups": [{"name": "", "bars": [{"window": "5h", "label": "5-hour", "used": 24.0, "resets_at": None, "disabled": False}]}], "credits": None}

    async def fake_agy():
        from aixd.usage import UsageError

        raise UsageError("agy not installed")

    api = Api(cfg, Herdr(tmp / "h.sock"), catalog, whois=fake_whois, usage_fetchers={"claude": fake_claude, "agy": fake_agy})
    token = Devices(cfg.devices_file).create("test-phone")
    # same wiring as `aixd serve`: one app on a TCP port and on a unix socket
    runner = web.AppRunner(api.app())
    await runner.setup()
    tcp = web.TCPSite(runner, "127.0.0.1", 0)
    await tcp.start()
    port = tcp._server.sockets[0].getsockname()[1]
    sock = tmp / "aixd.sock"
    await web.UnixSite(runner, str(sock)).start()
    client = aiohttp.ClientSession(base_url=f"http://127.0.0.1:{port}")
    local = aiohttp.ClientSession(base_url="http://aixd", connector=aiohttp.UnixConnector(path=str(sock)))
    for _ in range(100):
        if api.mgr.herdr_ok:
            break
        await asyncio.sleep(0.02)
    yield {"api": api, "client": client, "local": local, "fake": fake, "token": token, "root": root, "projects": projects, "tmp": tmp}
    await client.close()
    await local.close()
    await runner.cleanup()
    await fake.stop()
    shutil.rmtree(tmp, ignore_errors=True)


def H(env, login=LOGIN, token=None):
    h = {"Authorization": f"Bearer {token or env['token']}"}
    if login:
        h["Tailscale-User-Login"] = login
    return h


async def until(cond, timeout=3.0):
    for _ in range(int(timeout / 0.02)):
        if cond():
            return True
        await asyncio.sleep(0.02)
    raise AssertionError("condition not reached")


# ---------------------------------------------------------------- auth


async def test_healthz_is_open(env):
    r = await env["client"].get("/healthz")
    assert r.status == 200


async def test_requires_token(env):
    r = await env["client"].get("/api/info", headers={"Tailscale-User-Login": LOGIN})
    assert r.status == 401
    r = await env["client"].get("/api/info", headers=H(env, token="aix_wrong"))
    assert r.status == 401


async def test_rejects_other_tailnet_user(env):
    r = await env["client"].get("/api/info", headers=H(env, login="eve@example.com"))
    assert r.status == 403


async def test_tcp_without_login_is_refused_even_with_token(env):
    # tagged tailnet devices get no Tailscale-User-Login from `tailscale serve`
    r = await env["client"].get("/api/info", headers=H(env, login=None))
    assert r.status == 403
    r = await env["client"].get("/app.apk")
    assert r.status == 403
    r = await env["client"].get("/api/info", headers=H(env, login=""))
    assert r.status == 403


def T(env, ip, token=None):  # a tagged device: no login header, tailnet IP in X-Forwarded-For
    return {"Authorization": f"Bearer {token or env['token']}", "X-Forwarded-For": ip}


async def test_tagged_device_with_allowed_tag(env):
    r = await env["client"].get("/api/info", headers=T(env, "100.83.9.108"))
    assert r.status == 200
    r = await env["client"].get("/app.apk", headers={"X-Forwarded-For": "100.83.9.108"})
    assert r.status == 404  # passed auth; no APK built in the test env
    r = await env["client"].get("/api/info", headers=T(env, "100.83.9.108", token="aix_wrong"))
    assert r.status == 401  # tag alone is not enough


async def test_tagged_device_with_other_tag_or_unknown_ip(env):
    for ip in ("100.64.0.9", "100.70.1.1", "192.168.1.5", "127.0.0.1", "100.83.9.108x"):
        r = await env["client"].get("/api/info", headers=T(env, ip))
        assert r.status == 403, ip


async def test_tagged_device_refused_when_no_tags_configured(env):
    env["api"].cfg.raw["allowed_tags"] = []
    c = aiohttp.ClientSession()
    try:
        from aixd import auth

        app = web.Application(middlewares=[auth.middleware(env["api"].devices, [LOGIN], [], env["api"]._whois)])
        app.router.add_get("/x", lambda r: web.Response(text="ok"))
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        r = await c.get(f"http://127.0.0.1:{port}/x", headers=T(env, "100.83.9.108"))
        assert r.status == 403
        await runner.cleanup()
    finally:
        await c.close()


async def test_tcp_with_login_and_token_ok(env):
    r = await env["client"].get("/api/info", headers=H(env))
    assert r.status == 200
    info = await r.json()
    assert info["herdr"]["ok"] and "claude" in info["agents"]


async def test_unix_socket_needs_no_header_or_token(env):
    r = await env["local"].get("/api/info")
    assert r.status == 200
    assert (await r.json())["device"] == "local-cli"
    r = await env["local"].post("/api/sessions", json={"agent": "claude", "cwd": str(env["root"] / "proj")})
    assert r.status == 200, await r.text()


async def test_unix_socket_rejects_other_uid(env, monkeypatch):
    import aixd.auth as a

    monkeypatch.setattr(a.os, "getuid", lambda: 4242)
    r = await env["local"].get("/api/info")
    assert r.status == 403


async def test_revoked_token(env):
    Devices(env["api"].cfg.devices_file).revoke("test-phone")
    r = await env["client"].get("/api/info", headers=H(env))
    assert r.status == 401


# ---------------------------------------------------------------- fs


async def test_fs_listing_and_denial(env):
    c = env["client"]
    r = await c.get("/api/fs", headers=H(env))
    top = await r.json()
    assert top["entries"][0]["path"] == str(env["root"].resolve())
    r = await c.get("/api/fs", params={"path": str(env["root"])}, headers=H(env))
    assert [e["name"] for e in (await r.json())["entries"]] == ["proj"]
    r = await c.get("/api/fs", params={"path": "/etc"}, headers=H(env))
    assert r.status == 403


async def test_new_session_outside_roots_refused(env):
    r = await env["client"].post("/api/sessions", json={"agent": "claude", "cwd": "/tmp"}, headers=H(env))
    assert r.status == 403
    assert not [m for m, _ in env["fake"].calls if m == "workspace.create"]


# ---------------------------------------------------------------- sessions


async def test_new_claude_session_preassigns_id(env):
    c, fake = env["client"], env["fake"]
    cwd = str(env["root"] / "proj")
    r = await c.post("/api/sessions", json={"agent": "claude", "cwd": cwd, "model": "haiku"}, headers=H(env))
    assert r.status == 200, await r.text()
    live = await r.json()
    assert live["agent"] == "claude" and live["sid"] and live["cwd"] == cwd
    start = [p for m, p in fake.calls if m == "agent.start"][0]
    assert start["kind"] == "claude"
    assert start["args"] == ["--model", "haiku", "--session-id", live["sid"]]
    assert start["name"].startswith("claude-proj")
    ws = [p for m, p in fake.calls if m == "workspace.create"][0]
    assert ws["env"]["AIX"] == "1"
    # a second session in the same folder goes into the same workspace as a new tab
    r = await c.post("/api/sessions", json={"agent": "claude", "cwd": cwd}, headers=H(env))
    assert r.status == 200
    assert [m for m, _ in fake.calls].count("tab.create") == 1


async def test_bad_model_rejected(env):
    r = await env["client"].post(
        "/api/sessions", json={"agent": "claude", "cwd": str(env["root"]), "model": "x; rm -rf /"}, headers=H(env)
    )
    assert r.status == 400


async def test_resume_from_catalog(env):
    c, fake = env["client"], env["fake"]
    cwd = env["root"] / "proj"
    proj = env["projects"] / "-x"
    proj.mkdir(parents=True)
    sid = "11111111-2222-3333-4444-555555555555"
    line = {"type": "user", "uuid": "u1", "cwd": str(cwd), "message": {"role": "user", "content": "old work"}}
    (proj / f"{sid}.jsonl").write_text(json.dumps(line) + "\n")
    import os, time

    old = time.time() - 3600
    os.utime(proj / f"{sid}.jsonl", (old, old))
    r = await c.get("/api/sessions", headers=H(env))
    hist = (await r.json())["history"]
    assert hist[0]["id"] == sid and hist[0]["live"] is None
    r = await c.post("/api/sessions/resume", json={"agent": "claude", "sid": sid}, headers=H(env))
    assert r.status == 200, await r.text()
    start = [p for m, p in fake.calls if m == "agent.start"][-1]
    assert start["args"] == ["--resume", sid]
    # resuming again returns the live pane instead of starting a second copy
    n = len([1 for m, _ in fake.calls if m == "agent.start"])
    r = await c.post("/api/sessions/resume", json={"agent": "claude", "sid": sid}, headers=H(env))
    assert (await r.json())["pane_id"] == start["pane_id"]
    assert len([1 for m, _ in fake.calls if m == "agent.start"]) == n
    r = await c.get("/api/sessions", headers=H(env))
    assert (await r.json())["history"][0]["live"]["pane_id"] == start["pane_id"]


async def test_resume_recently_active_needs_force(env):
    c = env["client"]
    proj = env["projects"] / "-y"
    proj.mkdir(parents=True)
    sid = "21111111-2222-3333-4444-555555555555"
    (proj / f"{sid}.jsonl").write_text(json.dumps({"type": "user", "uuid": "u", "cwd": str(env["root"]), "message": {"role": "user", "content": "hi"}}) + "\n")
    r = await c.post("/api/sessions/resume", json={"agent": "claude", "sid": sid}, headers=H(env))
    assert r.status == 409
    r = await c.post("/api/sessions/resume", json={"agent": "claude", "sid": sid, "force": True}, headers=H(env))
    assert r.status == 200


async def test_prompt_choose_and_attention(env):
    c, fake, api = env["client"], env["fake"], env["api"]
    pid = fake.add_pane(str(env["root"]), agent="claude", status="idle", session="31111111-2222-3333-4444-555555555555")
    await api.mgr.refresh()
    ws = await c.ws_connect("/api/ws", headers=H(env))
    first = await ws.receive_json()
    assert first["t"] == "live" and first["sessions"][0]["pane_id"] == pid
    r = await c.post(f"/api/panes/{pid}/prompt", json={"text": "do it"}, headers=H(env))
    assert r.status == 200
    assert fake.panes[pid]["prompts"] == ["do it"]
    await fake.set_status(pid, "blocked", PERM)
    msgs = []
    while not any(m["t"] == "attention" for m in msgs):
        msgs.append(await asyncio.wait_for(ws.receive_json(), 3))
    att = [m for m in msgs if m["t"] == "attention"][0]["session"]
    assert att["status"] == "blocked"
    assert att["choice"]["options"][0] == "Yes" and len(att["choice"]["options"]) == 4
    # prompting while blocked is refused
    r = await c.post(f"/api/panes/{pid}/prompt", json={"text": "x"}, headers=H(env))
    assert r.status == 409
    r = await c.post(f"/api/panes/{pid}/choose", json={"index": 3}, headers=H(env))
    assert r.status == 200
    assert fake.panes[pid]["input"][-1] == ["down", "down", "down", "enter"]
    await ws.close()


async def test_free_text_answer(env):
    c, fake, api = env["client"], env["fake"], env["api"]
    q = screen("agy-question.txt")
    pid = fake.add_pane(str(env["root"]), agent="agy", status="idle", session="51111111-2222-3333-4444-555555555555")
    await api.mgr.refresh()
    await fake.set_status(pid, "blocked", q)
    await api.mgr.refresh()
    assert api.mgr.live[pid].choice["write_in"] == 3
    r = await c.post(f"/api/panes/{pid}/answer", json={"text": "purple"}, headers=H(env))
    assert r.status == 200
    # agy: move to "Write-in...", Enter opens its field, then the text and Enter
    assert fake.panes[pid]["input"][-3:] == [["down", "down", "down", "enter"], "purple", ["enter"]]
    # the normal input bar answers the same way while the question is up
    await fake.set_status(pid, "blocked", q)
    await api.mgr.refresh()
    r = await c.post(f"/api/panes/{pid}/prompt", json={"text": "teal"}, headers=H(env))
    assert r.status == 200 and fake.panes[pid]["input"][-2] == "teal"


async def test_agy_clear_drops_the_old_conversation(env):
    c, fake, api = env["client"], env["fake"], env["api"]
    old = "61111111-2222-3333-4444-555555555555"
    pid = fake.add_pane(str(env["root"]), agent="agy", status="idle", session=old)
    await api.mgr.refresh()
    assert api.mgr.live[pid].sid == old
    r = await c.post(f"/api/panes/{pid}/prompt", json={"text": "/clear"}, headers=H(env))
    assert r.status == 200
    await api.mgr.refresh()
    assert api.mgr.live[pid].sid is None  # herdr still says `old`, but that conversation is gone
    new = "71111111-2222-3333-4444-555555555555"
    fake.panes[pid]["agent_session"]["value"] = new
    await api.mgr.refresh()
    assert api.mgr.live[pid].sid == new


async def test_history_watch_streams_new_events(env):
    c, fake, api = env["client"], env["fake"], env["api"]
    sid = "41111111-2222-3333-4444-555555555555"
    proj = env["projects"] / "-z"
    proj.mkdir(parents=True)
    f = proj / f"{sid}.jsonl"
    f.write_text(json.dumps({"type": "user", "uuid": "u1", "cwd": str(env["root"]), "message": {"role": "user", "content": "first"}}) + "\n")
    fake.add_pane(str(env["root"]), agent="claude", status="working", session=sid)
    await api.mgr.refresh()
    ws = await c.ws_connect("/api/ws", headers=H(env))
    await ws.receive_json()  # live
    await ws.send_json({"op": "watch", "agent": "claude", "sid": sid})
    h = await asyncio.wait_for(ws.receive_json(), 3)
    while h["t"] != "history":
        h = await asyncio.wait_for(ws.receive_json(), 3)
    assert [e["text"] for e in h["events"]] == ["first"]
    with open(f, "a") as fh:
        fh.write(json.dumps({"type": "assistant", "uuid": "a1", "message": {"role": "assistant", "content": [{"type": "text", "text": "second"}]}}) + "\n")
    m = await asyncio.wait_for(ws.receive_json(), 3)
    while m["t"] != "events":
        m = await asyncio.wait_for(ws.receive_json(), 3)
    assert m["sid"] == sid and m["events"][0]["text"] == "second" and m["events"][0]["seq"] == 2
    # reconnect with `since` returns only what was missed
    r = await c.get(f"/api/history/claude/{sid}", params={"since": "1"}, headers=H(env))
    assert [e["text"] for e in (await r.json())["events"]] == ["second"]
    await ws.close()


async def test_upload_into_session_folder(env):
    c, fake, api = env["client"], env["fake"], env["api"]
    pid = fake.add_pane(str(env["root"] / "proj"), agent="claude", session="51111111-2222-3333-4444-555555555555")
    await api.mgr.refresh()
    r = await c.post(f"/api/panes/{pid}/upload", data=b"\x89PNGxx", headers={**H(env), "Content-Type": "image/png"})
    assert r.status == 200, await r.text()
    p = Path((await r.json())["path"])
    assert p.read_bytes() == b"\x89PNGxx"
    assert p.parent == (env["root"] / "proj" / ".aix" / "uploads").resolve()
    assert (p.parent.parent / ".gitignore").read_text() == "*\n"
    r = await c.post(f"/api/panes/{pid}/upload", data=b"#!/bin/sh", headers={**H(env), "Content-Type": "application/x-sh"})
    assert r.status == 415


async def test_close_pane(env):
    c, fake, api = env["client"], env["fake"], env["api"]
    pid = fake.add_pane(str(env["root"]), agent="agy", session="61111111-2222-3333-4444-555555555555")
    await api.mgr.refresh()
    assert api.mgr.live[pid].agent == "agy"
    r = await c.post(f"/api/panes/{pid}/close", headers=H(env))
    assert r.status == 200
    await until(lambda: pid not in api.mgr.live)


async def test_bad_pane_ids(env):
    r = await env["client"].post("/api/panes/../../x/prompt", json={"text": "x"}, headers=H(env))
    assert r.status in (400, 404)
    r = await env["client"].post("/api/panes/w1:p999/prompt", json={"text": "x"}, headers=H(env))
    assert r.status == 404


async def test_box_sync_types_diff_into_pane(env):
    c, fake, api = env["client"], env["fake"], env["api"]
    pid = fake.add_pane(str(env["root"]), agent="claude", session="71111111-2222-3333-4444-555555555555")
    rule = "─" * 60
    fake.screens[pid] = "\n".join([rule, "❯\xa0hello wor", rule])
    await api.mgr.refresh()
    ws = await c.ws_connect("/api/ws", headers=H(env))
    await ws.receive_json()
    await ws.send_json({"op": "box", "pane": pid})
    m = await asyncio.wait_for(ws.receive_json(), 3)
    while m["t"] != "box":
        m = await asyncio.wait_for(ws.receive_json(), 3)
    assert m == {"t": "box", "pane": pid, "text": "hello wor", "mode": "manual", "effort": None}
    await ws.send_json({"op": "type", "pane": pid, "text": "hello there"})
    await ws.send_json({"op": "submit", "pane": pid})
    await until(lambda: len(fake.panes[pid].get("input", [])) >= 3)
    # common prefix "hello " kept: 3 backspaces, then "there", then Enter
    assert fake.panes[pid]["input"][:3] == ["\x7f" * 3, "there", ["enter"]]
    await ws.close()


async def test_session_switch_inside_pane_follows_herdr(env):
    """/clear (or /resume) inside a pane starts a new conversation: follow herdr's live id."""
    c, fake, api = env["client"], env["fake"], env["api"]
    r = await c.post("/api/sessions", json={"agent": "claude", "cwd": str(env["root"] / "proj")}, headers=H(env))
    first = (await r.json())
    pid, old_sid = first["pane_id"], first["sid"]
    new_sid = "81111111-2222-3333-4444-555555555555"
    fake.panes[pid]["agent_session"] = {"agent": "claude", "kind": "id", "source": "herdr:claude", "value": new_sid}
    await api.mgr.refresh()
    assert api.mgr.live[pid].sid == new_sid != old_sid
    r = await c.get("/api/sessions", headers=H(env))
    assert [l["sid"] for l in (await r.json())["live"] if l["pane_id"] == pid] == [new_sid]


def test_pane_ids_accept_letters():
    """herdr numbers workspaces past 9 with letters (wA:p1): those are valid pane ids."""
    from aixd.web import PANE_RE
    assert PANE_RE.match("wA:p1") and PANE_RE.match("w12:pB") and PANE_RE.match("w1:p1")
    assert not PANE_RE.match("wA:p1/../x") and not PANE_RE.match("A:p1")


async def test_usage_endpoint_and_herdr_sidebar(env):
    """Usage is served to the phone and written as tokens on herdr's last space only."""
    c, fake, api = env["client"], env["fake"], env["api"]
    fake.add_pane(str(env["root"]), agent="claude", status="idle")
    fake.add_pane(str(env["root"]), agent=None)
    await api.mgr.refresh()
    r = await c.get("/api/usage?refresh=1", headers=H(env))
    d = await r.json()
    by = {a["agent"]: a for a in d["agents"]}
    assert by["claude"]["ok"] and by["claude"]["groups"][0]["bars"][0]["used"] == 24.0
    assert not by["agy"]["ok"] and "not installed" in by["agy"]["error"]
    assert "codex" not in by  # no fetcher configured
    assert d["sidebar"] is True
    assert fake.ws_tokens.get("w2", {}).get("aix_u0", "").startswith("Claude 5h")
    assert not fake.ws_tokens.get("w1")
    # hiding clears the rows; showing brings them back
    r = await env["local"].post("/api/usage/sidebar", json={"on": False})
    assert (await r.json())["sidebar"] is False and not fake.ws_tokens.get("w2")
    r = await env["local"].post("/api/usage/sidebar")  # no body: toggle
    assert (await r.json())["sidebar"] is True and fake.ws_tokens["w2"]["aix_u0"]
    # a new last space takes the rows over
    fake.add_pane(str(env["root"]), agent=None)
    await api.mgr.refresh()
    await api.sidebar.tick()
    assert not fake.ws_tokens.get("w2") and fake.ws_tokens["w3"]["aix_u0"]


async def test_live_session_carries_context_fill(env):
    api, fake = env["api"], env["fake"]
    sid = "71111111-2222-3333-4444-555555555555"
    proj = env["projects"] / "-code"
    proj.mkdir(parents=True)
    msg = {"type": "assistant", "message": {"model": "claude-haiku-5-5", "usage": {"input_tokens": 10, "cache_read_input_tokens": 49990, "cache_creation_input_tokens": 0}}}
    (proj / f"{sid}.jsonl").write_text(json.dumps(msg) + "\n")
    pid = fake.add_pane(str(env["root"]), agent="claude", session=sid)
    await api.mgr.refresh()
    await api.mgr.update_ctx()
    assert api.mgr.live[pid].public()["ctx"] == {"used": 50000, "max": 200000, "pct": 25.0, "model": "claude-haiku-5-5"}
    assert fake.pane_tokens[pid]["aix_ctx"] == "ctx 25%"


async def test_login_screen_reaches_the_phone_and_takes_the_code(env):
    api, fake = env["api"], env["fake"]
    pid = fake.add_pane(str(env["root"]), agent="agy")
    fake.screens[pid] = (Path(__file__).parent / "fixtures/screens/agy-login.txt").read_text()
    await api.mgr.refresh()
    await api.mgr.update_ctx()
    login = api.mgr.live[pid].public()["login"]
    assert login["code"] and login["url"].startswith("https://accounts.google.com/")
    # the code typed in the ordinary input bar goes in as keystrokes, not as a prompt
    r = await env["client"].post(f"/api/panes/{pid}/prompt", json={"text": "4/0Abc-def"}, headers=H(env))
    assert r.status == 200
    assert fake.panes[pid]["input"][-2:] == ["4/0Abc-def", ["enter"]]
    assert api.mgr.live[pid].login is None
    r = await env["client"].post(f"/api/panes/{pid}/login", json={"code": "https://evil.example/x"}, headers=H(env))
    assert r.status == 409


async def test_login_local_redirect_is_opened_on_the_laptop(env):
    hits = []

    async def cb(request):
        hits.append(request.query_string)
        return web.Response(text="ok")

    app = web.Application()
    app.router.add_get("/auth/callback", cb)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    pid = env["fake"].add_pane(str(env["root"]), agent="codex")
    await env["api"].mgr.refresh()
    r = await env["client"].post(
        f"/api/panes/{pid}/login", json={"code": f"http://localhost:{port}/auth/callback?code=xyz&state=s"}, headers=H(env)
    )
    assert r.status == 200
    assert hits == ["code=xyz&state=s"]
    await runner.cleanup()


async def test_live_agy_session_shows_its_history_title(env):
    api, fake = env["api"], env["fake"]
    sid = "0a21bc80-921c-4703-a607-92101f535402"
    shutil.copytree(Path(__file__).parent / "fixtures/transcripts/agy", env["tmp"] / "agy", dirs_exist_ok=True)
    pid = fake.add_pane(str(env["root"]), agent="agy", session=sid)
    fake.panes[pid]["terminal_title_stripped"] = f"agy --conversation {sid}"
    await api.mgr.refresh()
    await api.mgr.update_ctx()
    assert api.mgr.live[pid].public()["title"].startswith("Write a tiny Python script")
    # a real terminal title (claude's) is kept
    cid = fake.add_pane(str(env["root"]), agent="claude")
    fake.panes[cid]["terminal_title_stripped"] = "Obsidian mobile git sync"
    await api.mgr.refresh()
    assert api.mgr.live[cid].public()["title"] == "Obsidian mobile git sync"


# ---------------------------------------------------------------- one space per folder, tabs named after the topic


async def test_a_session_joins_a_space_somebody_made_by_hand(env):
    fake = env["fake"]
    cwd = str(env["root"] / "proj")
    fake.add_pane(cwd)  # a space opened in herdr itself: aixd never saw it being made
    await env["api"].mgr.refresh()
    r = await env["client"].post("/api/sessions", json={"agent": "claude", "cwd": cwd}, headers=H(env))
    assert r.status == 200, await r.text()
    methods = [m for m, _ in fake.calls]
    assert "workspace.create" not in methods
    assert [p["workspace_id"] for m, p in fake.calls if m == "tab.create"] == ["w1"]


async def test_a_space_that_was_closed_is_not_remembered(env):
    fake, c = env["fake"], env["client"]
    cwd = str(env["root"] / "proj")
    first = (await (await c.post("/api/sessions", json={"agent": "claude", "cwd": cwd}, headers=H(env))).json())["pane_id"]
    await c.post(f"/api/panes/{first}/close", headers=H(env))
    await until(lambda: first not in fake.panes)
    r = await c.post("/api/sessions", json={"agent": "claude", "cwd": cwd}, headers=H(env))
    assert r.status == 200
    assert [m for m, _ in fake.calls].count("workspace.create") == 2  # the old space is gone: a fresh one, not a tab in nothing


async def test_two_sessions_started_together_share_one_new_space(env):
    cwd = str(env["root"] / "proj")
    post = lambda: env["client"].post("/api/sessions", json={"agent": "claude", "cwd": cwd}, headers=H(env))  # noqa: E731
    a, b = await asyncio.gather(post(), post())
    assert (a.status, b.status) == (200, 200)
    methods = [m for m, _ in env["fake"].calls]
    assert methods.count("workspace.create") == 1 and methods.count("tab.create") == 1


async def test_tabs_are_named_after_the_session_topic_and_a_typed_name_stays(env):
    fake, mgr = env["fake"], env["api"].mgr
    cwd = str(env["root"] / "proj")
    a = fake.add_pane(cwd, agent="claude", session="s-a")
    b = fake.add_pane(cwd, agent="claude", session="s-b")
    fake.tab_labels[fake.panes[b]["tab_id"]] = "my notes"
    fake.panes[a]["terminal_title_stripped"] = "Privacy review for aix"
    fake.panes[b]["terminal_title_stripped"] = "Fix the build"
    await mgr.refresh()
    await mgr.sync_tab_titles()
    assert fake.tab_labels[fake.panes[a]["tab_id"]] == "Privacy review for aix"
    assert fake.tab_labels[fake.panes[b]["tab_id"]] == "my notes"
    # the topic moves on, the tab follows
    fake.panes[a]["terminal_title_stripped"] = "Merge the spaces"
    await mgr.refresh()
    await mgr.sync_tab_titles()
    assert fake.tab_labels[fake.panes[a]["tab_id"]] == "Merge the spaces"
    # and it is remembered across restarts, so the topic we wrote is still ours to change
    saved = json.loads((env["api"].cfg.state_dir / "tab_titles.json").read_text())
    assert saved == {fake.panes[a]["tab_id"]: "Merge the spaces"}


async def test_a_name_typed_after_ours_is_respected(env):
    fake, mgr = env["fake"], env["api"].mgr
    a = fake.add_pane(str(env["root"] / "proj"), agent="claude", session="s-a")
    tab = fake.panes[a]["tab_id"]
    fake.panes[a]["terminal_title_stripped"] = "First topic"
    await mgr.refresh()
    await mgr.sync_tab_titles()
    fake.tab_labels[tab] = "renamed by me"
    fake.panes[a]["terminal_title_stripped"] = "Second topic"
    await mgr.refresh()
    await mgr.sync_tab_titles()
    assert fake.tab_labels[tab] == "renamed by me"


async def test_tidy_folds_spaces_about_one_folder_into_one_and_keeps_session_ids(env):
    fake, mgr = env["fake"], env["api"].mgr
    cwd, other = str(env["root"] / "proj"), str(env["root"] / "elsewhere")
    a = fake.add_pane(cwd, agent="claude", session="s-a")
    b = fake.add_pane(cwd, agent="claude", session="s-b")
    c = fake.add_pane(other, agent="claude", session="s-c")
    mgr.registry[b] = {"agent": "claude", "sid": "s-b", "cwd": cwd, "started": 0, "terminal_id": fake.panes[b]["terminal_id"]}
    await mgr.refresh()
    r = await env["client"].post("/api/tidy", json={}, headers=H(env))
    assert r.status == 200, await r.text()
    moved = (await r.json())["moved"]
    assert [m["from"] for m in moved] == [b] and moved[0]["space"] == fake.panes[a]["workspace_id"]
    new = moved[0]["to"]
    assert new != b and fake.panes[new]["workspace_id"] == fake.panes[a]["workspace_id"] and b not in fake.panes
    assert mgr.registry[new]["sid"] == "s-b" and b not in mgr.registry  # the session id followed the pane to its new id
    assert fake.panes[c]["workspace_id"] != fake.panes[a]["workspace_id"]  # another folder stays where it was
    again = await (await env["client"].post("/api/tidy", json={}, headers=H(env))).json()
    assert again == {"moved": []}


async def test_an_agent_that_leaves_the_shells_title_gets_its_history_title_not_the_path(env):
    fake, mgr = env["fake"], env["api"].mgr
    a = fake.add_pane(str(env["root"] / "proj"), agent="claude", session="s-a")
    fake.panes[a]["terminal_title_stripped"] = "me@box:/home/me/proj"
    await mgr.refresh()
    await mgr.sync_tab_titles()
    assert fake.tab_labels[fake.panes[a]["tab_id"]] == "1"  # nothing worth naming it yet
    mgr.live[a].ref_title = "Plan the move"  # the history title arrives (aixd looks it up every ~30 s)
    await mgr.sync_tab_titles()
    assert fake.tab_labels[fake.panes[a]["tab_id"]] == "Plan the move"
