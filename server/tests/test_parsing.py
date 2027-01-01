import json
import os
import shutil
from pathlib import Path

import pytest

from aixd import prompts
from aixd.fsguard import Denied, FsGuard
from aixd.transcripts import AgyStore, BlobStore, ClaudeStore, CodexStore
from fixture_screens import FIX, screen


# ---------------------------------------------------------------- dialogs


def test_claude_permission_prompt():
    c = prompts.extract(screen("claude-perm.txt"))
    assert c is not None
    assert c.question == "Do you want to proceed?"
    assert len(c.options) == 4  # the wrapped option 2 is one option
    assert c.options[0] == "Yes" and c.options[-1] == "No"
    assert "always allow access" in c.options[1] and "from this project" in c.options[1]
    assert c.selected == 0
    assert c.keys_for(3) == ["down", "down", "down", "enter"]


def test_claude_trust_dialog():
    c = prompts.extract(screen("claude-trust.txt"))
    assert c and c.options == ["No, exit", "Yes, I trust this folder"]
    assert c.keys_for(1) == ["down", "enter"]
    assert c.keys_for(0) == ["enter"]


def test_agy_trust_dialog():
    c = prompts.extract(screen("agy-start.txt"))
    assert c and c.options == ["Yes, I trust this folder", "No, exit"]
    assert "trust the contents" in c.question


def test_question_write_in_option():
    a = prompts.extract(screen("agy-question.txt"))
    assert a and a.options == ["red", "green", "blue", "Write-in..."] and a.write_in == 3
    assert "Which color" in a.question and a.public()["write_in"] == 3
    c = prompts.extract(screen("claude-question.txt"))
    assert c and c.options[-1] == "Type something else" and c.write_in == 3
    assert prompts.extract(screen("claude-perm.txt")).write_in is None


def test_claude_multiselect():
    c = prompts.extract(screen("claude-multiselect.txt"))
    assert c.question.endswith("Which extras do you want included?")
    assert c.options[0] == "☑ Shadows Adds soft drop shadows for depth."
    assert c.options[1].startswith("☐ Animations")
    assert c.options[3:] == ["☐ Type something else", "Next →"]
    assert (c.selected, c.write_in) == (0, 3)
    assert c.keys_for(2) == ["down", "down", "enter"]
    n = prompts.extract(screen("claude-multiselect-next.txt"))
    assert n.selected == 4 and n.options[3] == "☑ glitter"


def test_idle_transcript_is_not_a_dialog():
    assert prompts.extract(screen("agy-after.txt")) is None


def test_selected_not_first():
    s = "Pick one\n  1. alpha\n❯ 2. beta\n  3. gamma\n\nEnter to confirm"
    c = prompts.extract(s)
    assert c and c.selected == 1
    assert c.keys_for(0) == ["up", "enter"]
    with pytest.raises(IndexError):
        c.keys_for(5)


# ---------------------------------------------------------------- transcripts


def test_claude_transcript_with_image(tmp_path):
    blobs = BlobStore(tmp_path / "blobs")
    proj = tmp_path / "projects" / "-work-probe"
    proj.mkdir(parents=True)
    shutil.copy(FIX / "transcripts" / "claude-image.jsonl", proj / "9c89fafe-4b7f-4257-a9bf-978e259645b3.jsonl")
    st = ClaudeStore(blobs, tmp_path / "projects")
    [ref] = st.list()
    assert ref.id == "9c89fafe-4b7f-4257-a9bf-978e259645b3"
    assert ref.cwd == "/work/probe"
    assert ref.title == "Red PNG generator script"
    evs, off, _ = st.read_from(ref.path)
    kinds = [e["k"] for e in evs]
    assert kinds[0] == "user"
    assert "tool_call" in kinds and "tool_result" in kinds and "turn_end" in kinds
    imgs = [e for e in evs if e["k"] == "image"]
    assert len(imgs) == 1 and imgs[0]["img"]["mime"] == "image/png"
    name = imgs[0]["img"]["url"].rsplit("/", 1)[1]
    data = blobs.path_for(name).read_bytes()
    assert data.startswith(b"\x89PNG")
    # incremental: nothing new on a second read from the returned offset
    assert st.read_from(ref.path, off)[0] == []
    assert st.find(ref.id).id == ref.id


def test_agy_transcript_with_media(tmp_path):
    root = tmp_path / "agy"
    shutil.copytree(FIX / "transcripts" / "agy", root)
    tp = next(root.glob("brain/*/.system_generated/logs/transcript.jsonl"))
    tp.write_text(tp.read_text().replace("file://AGYROOT/", f"file://{root}/"))
    st = AgyStore(BlobStore(tmp_path / "blobs"), root)
    refs = st.list()  # no summaries db: falls back to the brain dir
    assert len(refs) == 1 and refs[0].title.startswith("Write a tiny Python script")
    evs, _, _ = st.read_from(refs[0].path)
    assert [e["k"] for e in evs if e["k"] == "user"] == ["user"]
    assert any(e["k"] == "thinking" for e in evs)
    assert any(e["k"] == "tool_call" and e["name"] == "write_file" and "diff" in e for e in evs)
    imgs = [e for e in evs if e["k"] == "image"]
    assert len(imgs) == 1
    assert any(e["k"] == "assistant" and "blue" in e["text"] for e in evs)


def test_agy_media_outside_root_is_ignored(tmp_path):
    root = tmp_path / "agy"
    shutil.copytree(FIX / "transcripts" / "agy", root)
    tp = next(root.glob("brain/*/.system_generated/logs/transcript.jsonl"))
    secret = tmp_path / "secret.png"
    secret.write_bytes(b"\x89PNG not yours")
    tp.write_text(tp.read_text().replace("file://AGYROOT/brain", f"file://{tmp_path}/x").replace("step_8_media_0.png", "../../../../../secret.png"))
    st = AgyStore(BlobStore(tmp_path / "blobs"), root)
    evs, _, _ = st.read_from(str(tp))
    assert not [e for e in evs if e["k"] == "image"]


def test_codex_rollout(tmp_path):
    d = tmp_path / ".codex" / "sessions" / "2026" / "12" / "19"
    d.mkdir(parents=True)
    sid = "0193aaaa-bbbb-7ccc-8ddd-eeeeffff0000"
    png = tmp_path / "shot.png"
    png.write_bytes(b"\x89PNGfake")
    lines = [
        {"timestamp": "t0", "type": "session_meta", "payload": {"id": sid, "cwd": "/work/x"}},
        {"timestamp": "t1", "type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<environment_context>x</environment_context>"}]}},
        {"timestamp": "t1", "type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "fix the bug"}]}},
        {"timestamp": "t2", "type": "response_item", "payload": {"type": "reasoning", "summary": [{"type": "summary_text", "text": "thinking hard"}]}},
        {"timestamp": "t3", "type": "response_item", "payload": {"type": "function_call", "name": "shell", "arguments": json.dumps({"command": ["bash", "-lc", "ls"]}), "call_id": "c1"}},
        {"timestamp": "t4", "type": "response_item", "payload": {"type": "function_call_output", "call_id": "c1", "output": json.dumps({"output": "a b", "metadata": {"exit_code": 0}})}},
        {"timestamp": "t5", "type": "response_item", "payload": {"type": "custom_tool_call", "name": "apply_patch", "input": "*** Begin Patch\n+x\n*** End Patch", "call_id": "c2"}},
        {"timestamp": "t6", "type": "event_msg", "payload": {"type": "view_image_tool_call", "path": str(png)}},
        {"timestamp": "t7", "type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "done"}]}},
        {"timestamp": "t8", "type": "event_msg", "payload": {"type": "task_complete"}},
    ]
    f = d / f"rollout-2026-12-19T10-00-00-{sid}.jsonl"
    f.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    st = CodexStore(BlobStore(tmp_path / "blobs"), tmp_path / ".codex")
    [ref] = st.list()
    assert ref.id == sid and ref.cwd == "/work/x" and ref.title == "fix the bug"
    evs, _, _ = st.read_from(ref.path)
    assert [e["k"] for e in evs] == ["user", "thinking", "tool_call", "tool_result", "tool_call", "image", "assistant", "turn_end"]
    assert evs[2]["input"] == "bash -lc ls"
    assert evs[3]["ok"] and evs[3]["text"] == "a b"
    assert "Begin Patch" in evs[4]["diff"]
    assert st.find(sid).cwd == "/work/x"


def test_partial_line_is_not_consumed(tmp_path):
    st = ClaudeStore(BlobStore(tmp_path / "b"), tmp_path)
    f = tmp_path / "s.jsonl"
    full = json.dumps({"type": "user", "uuid": "u1", "message": {"role": "user", "content": "hello"}})
    f.write_text(full + "\n" + full[:10])
    evs, off, li = st.read_from(str(f))
    assert len(evs) == 1 and off == len(full) + 1 and li == 1


# ---------------------------------------------------------------- fsguard


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "root"
    (root / "proj" / "sub").mkdir(parents=True)
    (root / ".hidden").mkdir()
    (root / "node_modules").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "escape").symlink_to(outside)
    (root / "inner-link").symlink_to(root / "proj")
    return root, outside


def test_fsguard_allows_inside(tree):
    root, _ = tree
    g = FsGuard([root], ["node_modules"])
    assert g.check_dir(str(root / "proj" / "sub")) == (root / "proj" / "sub").resolve()
    assert g.check_dir(str(root / "inner-link")) == (root / "proj").resolve()


@pytest.mark.parametrize(
    "rel",
    ["../outside", "escape", "proj/../../outside", ".hidden", "node_modules", "proj/sub/../../../outside"],
)
def test_fsguard_refuses_escapes(tree, rel):
    root, _ = tree
    g = FsGuard([root], ["node_modules"])
    with pytest.raises(Denied):
        g.check_dir(os.path.join(root, rel))


def test_fsguard_refuses_relative_and_unrelated(tree):
    root, _ = tree
    g = FsGuard([root])
    for p in ("proj", "/etc", str(Path.home() / ".ssh")):
        with pytest.raises(Denied):
            g.check(p)


def test_fsguard_listing_hides_escapes(tree):
    root, _ = tree
    g = FsGuard([root], ["node_modules"])
    names = {e["name"] for e in g.list_dir(str(root))["entries"]}
    assert names == {"proj", "inner-link"}
    top = g.list_dir(None)
    assert top["entries"][0]["path"] == str(root.resolve())


def test_fsguard_mkdir(tree):
    root, _ = tree
    g = FsGuard([root])
    assert g.mkdir(str(root / "proj"), "new").is_dir()
    for bad in ("..", "a/b", ".dot", ""):
        with pytest.raises(Denied):
            g.mkdir(str(root / "proj"), bad)


def test_claude_slash_command_and_output(tmp_path):
    st = ClaudeStore(BlobStore(tmp_path / "b"), tmp_path)
    f = tmp_path / "s.jsonl"
    lines = [
        {"type": "user", "uuid": "c1", "message": {"role": "user", "content": "<command-name>/context</command-name>\n<command-args></command-args>"}},
        {"type": "user", "uuid": "c2", "message": {"role": "user", "content": "<local-command-stdout>\x1b[1mContext\x1b[0m 12k/200k</local-command-stdout>"}},
    ]
    f.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    evs, _, _ = st.read_from(str(f))
    assert evs[0] == {"k": "command", "uid": "c1", "ts": None, "text": "/context"}
    assert evs[1]["k"] == "command_output" and evs[1]["text"] == "Context 12k/200k"


def test_input_text_reads_prompt_box():
    s = "out\n" + "─" * 40 + "\n❯   Please list the files▆\n" + "─" * 40 + "\n  footer"
    assert prompts.input_text(s) == "Please list the files"
    assert prompts.input_text("no box here") == ""
    multi = "─" * 40 + "\n❯ first line\n  second line\n" + "─" * 40
    assert prompts.input_text(multi) == "first line second line"


def test_claude_commands_from_binary_shape(tmp_path, monkeypatch):
    from aixd import commands

    fake = tmp_path / "claude"
    fake.write_bytes(
        b'xx var a={type:"local-jsx",name:"usage",aliases:["cost"],description:"Show usage"},'
        b'b={description:"Restore things",name:"rewind",aliases:["undo"],type:"local",x:!0},'
        b'c={type:"local-jsx",name:"login",get description(){return q()?"Switch":"Sign in"},isEnabled:z},'
        b'd={type:"local",name:"agents",description:"(removed) gone"},'
        b'e={name:"init",type:"boolean",description:"Initializes a TypeScript project"}'
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    commands._cache.clear()
    got = {c["name"]: c for c in commands.claude_builtins("claude")}
    assert set(got) == {"usage", "rewind", "login"}
    assert got["usage"]["aliases"] == ["cost"] and got["rewind"]["description"] == "Restore things"
    assert got["login"]["description"] == "Sign in"


# ---------------------------------------------------------------- prompt box (real ANSI shapes)

LABELLED = "\x1b[0m\x1b[38;2;136;136;136m" + "─" * 100 + " aix-herdr-agent-sessions ─\x1b[0m"
RULE = "\x1b[0m\x1b[38;2;136;136;136m" + "─" * 128 + "\x1b[0m"


def test_box_with_labelled_border_and_placeholder():
    empty = "\n".join([LABELLED, "❯\xa0\x1b[0m\x1b[2mTry \"refactor <filepath>\"\x1b[0m", RULE, "  footer"])
    assert prompts.read_box(empty) == ""  # dim placeholder is not typed text
    typed = "\n".join([LABELLED, "❯\xa0hello typed", RULE])
    assert prompts.read_box(typed) == "hello typed"
    assert prompts.read_box("no box at all") is None


def test_box_keeps_real_newlines_and_joins_wraps():
    width = 40
    rule = "─" * width
    wrapped = "\n".join([rule, "❯ " + "word " * 7 + "word", "  word END", rule])  # wrapped: "word" didn't fit
    assert prompts.read_box(wrapped) == "word " * 8 + "word END"
    newline = "\n".join([rule, "❯ short line", "  second line", rule])
    assert prompts.read_box(newline) == "short line\nsecond line"


def test_strip_dim_handles_extended_colours():
    s = "\x1b[38;2;2;2;2mkeep\x1b[0m \x1b[2mdrop\x1b[22m back"
    assert prompts.strip_dim(s) == "keep  back"


def test_theme_from_herdr_config(tmp_path):
    from aixd import theme

    cfg = tmp_path / "config.toml"
    cfg.write_text('[theme]\nname = "dracula"\nauto_switch = false\n[theme.custom]\naccent = "rgb(255, 0, 128)"\npanel_bg = "reset"\n')
    t = theme.resolve(cfg)
    assert t["dark"]["bg"] == "#282a36" and t["light"] == t["dark"]  # one theme when not auto-switching
    assert t["dark"]["accent"] == "#ff0080"
    cfg.write_text('[theme]\nauto_switch = true\ndark_name = "nord"\nlight_name = "catppuccin-latte"\n[theme.custom.light]\ntext = "#111111"\n')
    t = theme.resolve(cfg)
    assert t["dark"]["bg"] == "#2e3440" and t["light"]["bg"] == "#eff1f5" and t["light"]["text"] == "#111111"
    assert theme.resolve(tmp_path / "missing.toml")["dark"]["bg"] == "#1e1e2e"


def test_mode_of_reads_the_line_under_the_box():
    from aixd import prompts

    box = "out\n" + "─" * 40 + "\n❯ hi\n" + "─" * 40 + "\n"
    assert prompts.mode_of(box + "  ⏵⏵ auto mode on (shift+tab to cycle) · esc to interrupt") == "auto"
    assert prompts.mode_of(box + "  ⏸ plan mode on (shift+tab to cycle)") == "plan"
    assert prompts.mode_of(box + "  ⏵⏵ accept edits on (shift+tab to cycle)") == "acceptEdits"
    assert prompts.mode_of(box + "  ? for shortcuts") == "manual"
    assert prompts.mode_of("no box here\n") is None


def test_status_of_agy_status_line():
    from aixd import prompts

    box = "out\n" + "─" * 40 + "\n> \n" + "─" * 40 + "\n"
    tail = " · Gemini Neon · high · AI: 47 (/credits to add more)"
    assert prompts.status_of(box + "? for shortcuts      auto" + tail, "agy") == ("auto", "high")
    assert prompts.status_of(box + "? for shortcuts      accept-edits" + tail, "agy") == ("accept-edits", "high")
    assert prompts.status_of(box + "? for shortcuts      Gemini Neon · low · AI: 47", "agy") == ("default", "low")
    assert prompts.status_of("no box", "agy") == (None, None)


def test_agy_mode_hint_is_not_typed_text():
    from aixd import prompts

    rule = "─" * 40
    assert prompts.read_box(f"{rule}\n> Plan mode: research & plan only (shift+tab to cycle)\n{rule}\n") == ""


def test_claude_compaction_is_not_a_user_message(tmp_path):
    st = ClaudeStore(BlobStore(tmp_path / "blobs"), tmp_path / "projects")
    lines = [
        json.dumps({"type": "system", "subtype": "compact_boundary", "uuid": "b1", "content": "Conversation compacted",
                    "compactMetadata": {"trigger": "auto", "preTokens": 209293, "postTokens": 17203}}),
        json.dumps({"type": "user", "uuid": "s1", "isCompactSummary": True, "isVisibleInTranscriptOnly": True,
                    "message": {"role": "user", "content": "This session is being continued.\n\n<system-reminder>\nx\n</system-reminder>\nSummary:\n1. stuff"}}),
        json.dumps({"type": "user", "uuid": "u1", "message": {"role": "user", "content": "real prompt"}}),
    ]
    evs = st.parse_lines(lines, 0)
    assert [e["k"] for e in evs] == ["compact", "compact_summary", "user"]
    assert evs[0]["text"] == "Conversation compacted · auto · 209k → 17k tokens"
    assert "system-reminder" not in evs[1]["text"] and evs[1]["text"].endswith("1. stuff")


def test_login_screen_agy():
    d = prompts.login_of((FIX / "screens" / "agy-login.txt").read_text())
    assert d and d["code"] and not d["local"]
    assert d["url"].startswith("https://accounts.google.com/o/oauth2/auth?")
    assert ".apps.googleusercontent.com&code_challenge=" in d["url"]  # joined across the wrap
    assert d["url"].endswith("&state=STATE0123456789abcd")


def test_login_screen_soft_wrapped_and_local():
    url = "https://auth.example.com/oauth/authorize?client_id=abc&redirect_uri=http%3A%2F%2Flocalhost%3A1455%2Fcb&state=" + "x" * 60
    w = 50
    screen = "Sign in with your browser:\n\n" + "\n".join(url[i : i + w] for i in range(0, len(url), w)) + "\n\nWaiting…\n"
    d = prompts.login_of(screen)
    assert d == {"url": url, "code": False, "device_code": None, "local": True}


def test_login_ignores_links_in_conversation():
    assert prompts.login_of("● see https://example.com/login for the docs\n\n> \n") is None
    assert prompts.login_of("Open https://github.com/device and enter ABCD-1234 to sign in\n")["device_code"] == "ABCD-1234"


def test_agy_mode_readable_under_a_dialog():
    # shift+tab switches agy's mode while a permission dialog is open: the phone must see it
    s = screen("agy-dialog.txt")
    assert prompts.status_of(s, "agy") == ("auto", "low")
    # an earlier message ("────" over "> text") is not the prompt box
    assert prompts.box_text(s) is None
    assert prompts.extract(s).options[0] == "1. Yes, run command" or prompts.extract(s).options[0].endswith("Yes, run command")


def test_step_lists_of_all_three_agents():
    from aixd.transcripts import plan_line, plan_of

    agy = plan_of("update_steps", {"steps": '[{"status":"done","title":"Build"},{"status":"in_progress","title":"Fix"},{"status":"pending","title":"Docs"}]'})
    assert agy == [{"title": "Build", "status": "done"}, {"title": "Fix", "status": "active"}, {"title": "Docs", "status": "pending"}]
    assert plan_line(agy) == "1/3 steps · Fix"
    claude = plan_of("TodoWrite", {"todos": [{"content": "Fix", "status": "in_progress", "activeForm": "Fixing"}]})
    assert claude == [{"title": "Fixing", "status": "active"}]
    assert plan_of("update_plan", {"plan": [{"step": "a", "status": "completed"}]}) == [{"title": "a", "status": "done"}]
    assert plan_of("Bash", {"command": "ls"}) is None


def test_desktop_env_takes_display_from_the_user_manager(monkeypatch):
    import subprocess

    from aixd import sessions

    out = "HOME=/h\nWAYLAND_DISPLAY=wayland-1\nDISPLAY=:0\nPATH=/x\n"
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, out, ""))
    for k in sessions.DESKTOP_VARS:
        monkeypatch.delenv(k, raising=False)
    assert sessions.desktop_env() == {"WAYLAND_DISPLAY": "wayland-1", "DISPLAY": ":0"}


def test_doc_of_markdown_writes_and_plans():
    from aixd.transcripts import doc_of

    plan = "# Plan\n\n## Context\nlong line " + "x" * 300
    assert doc_of("Write", {"file_path": "/home/u/.claude/plans/a.md", "content": plan}) == plan
    assert doc_of("ExitPlanMode", {"plan": plan}) == plan
    assert doc_of("ExitPlanMode", {}) is None
    assert doc_of("Write", {"file_path": "/x/a.py", "content": "print(1)"}) is None
    assert doc_of("Edit", {"file_path": "/x/a.md", "old_string": "a", "new_string": "b"}) is None
