"""The arrangement rules (aixd/layout.py): one space per folder, tabs named after the session topic."""

from types import SimpleNamespace

from aixd import layout

AGENTS = {"claude", "claude code", "codex", "agy", "antigravity", "antigravity_cli"}


def pane(pid, ws, tab, cwd, fg=None):
    return {"pane_id": pid, "workspace_id": ws, "tab_id": tab, "cwd": cwd, "foreground_cwd": fg or cwd}


def snap(*panes, numbers=None):
    wss = sorted({p["workspace_id"] for p in panes})
    return {"workspaces": [{"workspace_id": w, "number": (numbers or {}).get(w, i + 1)} for i, w in enumerate(wss)], "panes": list(panes)}


# ---------------------------------------------------------------- which space

def test_a_folder_with_no_space_gets_none():
    assert layout.space_for(snap(pane("w1:p1", "w1", "w1:t1", "/a")), "/b") is None
    assert layout.space_for({}, "/b") is None


def test_the_space_holding_the_folder_is_found_whoever_made_it():
    s = snap(pane("w1:p1", "w1", "w1:t1", "/a"), pane("w2:p1", "w2", "w2:t1", "/b"))
    assert layout.space_for(s, "/b") == "w2"


def test_trailing_slashes_and_dots_do_not_make_a_different_folder():
    s = snap(pane("w1:p1", "w1", "w1:t1", "/home/x/proj"))
    assert layout.space_for(s, "/home/x/proj/") == "w1"
    assert layout.space_for(s, "/home/x/./proj") == "w1"


def test_a_pane_that_has_moved_on_still_counts_for_where_it_was_opened_and_where_it_is():
    s = snap(pane("w1:p1", "w1", "w1:t1", "/a", fg="/b"))
    assert layout.space_for(s, "/a") == "w1" and layout.space_for(s, "/b") == "w1"


def test_the_first_space_wins_when_several_hold_the_folder():
    s = snap(pane("w1:p1", "w1", "w1:t1", "/a"), pane("w2:p1", "w2", "w2:t1", "/a"), numbers={"w1": 2, "w2": 1})
    assert layout.space_for(s, "/a") == "w2"


def test_a_space_about_only_this_folder_beats_a_mixed_one():
    s = snap(pane("w1:p1", "w1", "w1:t1", "/a"), pane("w1:p2", "w1", "w1:t2", "/other"), pane("w2:p1", "w2", "w2:t1", "/a"))
    assert layout.space_for(s, "/a") == "w2"


def test_panes_of_spaces_herdr_does_not_list_are_ignored():
    s = snap(pane("w9:p1", "w9", "w9:t1", "/a"))
    s["workspaces"] = []
    assert layout.space_for(s, "/a") is None


# ---------------------------------------------------------------- merging

def test_same_folder_spaces_fold_into_the_first():
    s = snap(pane("w1:p1", "w1", "w1:t1", "/a"), pane("w2:p1", "w2", "w2:t1", "/a"), pane("w2:p2", "w2", "w2:t2", "/a"),
             pane("w3:p1", "w3", "w3:t1", "/a"))
    assert layout.merge_plan(s) == [("w2:p1", "w1"), ("w2:p2", "w1"), ("w3:p1", "w1")]


def test_different_folders_and_mixed_spaces_are_left_alone():
    s = snap(pane("w1:p1", "w1", "w1:t1", "/a"), pane("w2:p1", "w2", "w2:t1", "/b"),
             pane("w3:p1", "w3", "w3:t1", "/a"), pane("w3:p2", "w3", "w3:t2", "/b"))
    assert layout.merge_plan(s) == []


def test_nothing_to_merge_is_an_empty_plan():
    assert layout.merge_plan(snap(pane("w1:p1", "w1", "w1:t1", "/a"))) == []
    assert layout.merge_plan({}) == []


# ---------------------------------------------------------------- titles

def test_a_title_is_one_bounded_line():
    assert layout.clean_title("  Privacy   review\nfor aix \t repo ") == "Privacy review for aix repo"
    long = layout.clean_title("x" * 100)
    assert len(long) == layout.TITLE_MAX and long.endswith("…")


def test_titles_that_say_nothing_are_not_topics():
    for t in (None, "", "   ", "zsh", "Claude Code", "codex", "HERDR"):
        assert layout.clean_title(t) is None


def test_what_a_shell_leaves_on_its_terminal_is_not_a_topic():
    for t in ("me@box:/home/me/proj", "me@box:~/proj", "me@box ~/proj", "/home/me/proj", "~/proj"):
        assert layout.is_shell_title(t) and layout.clean_title(t) is None, t
    for t in ("Fix the build", "Reply to me@box about it", "Review ~/proj layout", "foo@bar.com bounced"):
        assert not layout.is_shell_title(t), t


def test_only_herdrs_number_the_agents_name_or_our_own_label_is_ours_to_change():
    assert layout.is_auto_label("3", AGENTS, None)
    assert layout.is_auto_label("", AGENTS, None)
    assert layout.is_auto_label("claude", AGENTS, None) and layout.is_auto_label("Claude Code", AGENTS, None)
    assert layout.is_auto_label("old topic", AGENTS, "old topic")
    assert not layout.is_auto_label("my notes", AGENTS, None)
    assert not layout.is_auto_label("my notes", AGENTS, "old topic")  # we wrote something else: someone renamed it


def lv(pid, tab, title):
    return SimpleNamespace(pane_id=pid, tab_id=tab, shown_title=lambda: title)


def tab(tid, label):
    return {"tab_id": tid, "workspace_id": tid.split(":")[0], "label": label}


def test_a_tab_takes_the_topic_of_its_one_agent():
    out = layout.tab_renames([tab("w1:t1", "1"), tab("w1:t2", "claude")], [lv("w1:p1", "w1:t1", "Fix the build"), lv("w1:p2", "w1:t2", "Plan the move")], AGENTS, {})
    assert out == {"w1:t1": "Fix the build", "w1:t2": "Plan the move"}


def test_a_name_typed_by_hand_stays():
    assert layout.tab_renames([tab("w1:t1", "my notes")], [lv("w1:p1", "w1:t1", "Fix the build")], AGENTS, {}) == {}


def test_a_topic_we_wrote_follows_the_session():
    assert layout.tab_renames([tab("w1:t1", "Fix the build")], [lv("w1:p1", "w1:t1", "Fix the tests")], AGENTS, {"w1:t1": "Fix the build"}) == {"w1:t1": "Fix the tests"}


def test_an_unchanged_title_asks_for_nothing():
    assert layout.tab_renames([tab("w1:t1", "Fix the build")], [lv("w1:p1", "w1:t1", "Fix the build")], AGENTS, {"w1:t1": "Fix the build"}) == {}


def test_tabs_with_no_agent_or_several_or_no_topic_are_left_alone():
    tabs = [tab("w1:t1", "1"), tab("w1:t2", "2"), tab("w1:t3", "3")]
    live = [lv("w1:p2", "w1:t2", "A"), lv("w1:p3", "w1:t2", "B"), lv("w1:p4", "w1:t3", "zsh")]
    assert layout.tab_renames(tabs, live, AGENTS, {}) == {}
