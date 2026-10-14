import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import app  # noqa: E402
from sessions import Session  # noqa: E402
from terminals import TerminalWindow  # noqa: E402


def sess(pid, name, ai=None, source="derived", cwd="/Users/lrn"):
    return Session(pid=pid, session_id=f"s{pid}", name=name, cwd=cwd,
                   status="idle", ai_title=ai, name_source=source)


class TestResolveTabs:
    def test_maps_each_session_to_its_tab_index(self):
        live = [sess(1, "a", "alpha"), sess(2, "b", "bravo")]
        layout = [TerminalWindow(title="alpha", tabs=["alpha", "bravo"], wid="0x1")]
        assert app.resolve_tabs(live, layout) == {1: ("0x1", 0), 2: ("0x1", 1)}

    def test_duplicate_titles_are_separated_by_position(self):
        """Two sessions can genuinely share an aiTitle.

        Mapping a title to a single session dropped the second one out of its
        terminal group entirely and left it unreachable.
        """
        live = [sess(1, "x", "Ubuntu ISO download"),
                sess(2, "y", "Ubuntu ISO download")]
        layout = [TerminalWindow(
            title="Ubuntu ISO download",
            tabs=["Ubuntu ISO download", "Ubuntu ISO download"], wid="0x1")]
        assert app.resolve_tabs(live, layout) == {1: ("0x1", 0), 2: ("0x1", 1)}

    def test_sessions_split_across_two_windows(self):
        live = [sess(1, "a", "alpha"), sess(2, "b", "bravo")]
        layout = [TerminalWindow(title="alpha", tabs=["alpha"], wid="0x1"),
                  TerminalWindow(title="bravo", tabs=["bravo"], wid="0x2")]
        assert app.resolve_tabs(live, layout) == {1: ("0x1", 0), 2: ("0x2", 0)}

    def test_window_without_an_id_is_skipped(self):
        live = [sess(1, "a", "alpha")]
        layout = [TerminalWindow(title="alpha", tabs=["alpha"], wid=None)]
        assert app.resolve_tabs(live, layout) == {}

    def test_unmatched_session_is_not_placed(self):
        live = [sess(1, "a", "alpha"), sess(2, "b", "bravo")]
        layout = [TerminalWindow(title="alpha", tabs=["alpha"], wid="0x1")]
        assert 2 not in app.resolve_tabs(live, layout)


class TestBuildGroups:
    def test_groups_follow_tab_order(self):
        live = [sess(2, "b", "bravo"), sess(1, "a", "alpha")]
        layout = [TerminalWindow(title="alpha", tabs=["alpha", "bravo"], wid="0x1")]
        groups = app.build_groups(live, layout)
        assert [s.pid for s in groups[0][2]] == [1, 2]

    def test_unplaced_sessions_still_appear(self):
        """A session with no visible tab must stay selectable, not vanish."""
        live = [sess(1, "a", "alpha"), sess(9, "ghost", "nowhere")]
        layout = [TerminalWindow(title="alpha", tabs=["alpha"], wid="0x1")]
        groups = app.build_groups(live, layout)
        assert groups[-1][0] == "Not located"
        assert [s.pid for s in groups[-1][2]] == [9]

    def test_no_leftover_group_when_all_placed(self):
        live = [sess(1, "a", "alpha")]
        layout = [TerminalWindow(title="alpha", tabs=["alpha"], wid="0x1")]
        assert all(g[0] != "Not located" for g in app.build_groups(live, layout))


class TestTrustFolder:
    """Pre-accepting the trust prompt, so a new tab is ready to dictate into."""

    def _config(self, tmp_path, monkeypatch, payload):
        import json
        path = tmp_path / "claude.json"
        path.write_text(json.dumps(payload))
        monkeypatch.setattr(app, "CLAUDE_CONFIG", str(path))
        return path

    def test_marks_a_new_folder_trusted(self, tmp_path, monkeypatch):
        import json
        path = self._config(tmp_path, monkeypatch, {"projects": {}})
        assert app.trust_folder("/tmp") is True
        saved = json.loads(path.read_text())
        assert saved["projects"]["/tmp"]["hasTrustDialogAccepted"] is True

    def test_preserves_everything_else(self, tmp_path, monkeypatch):
        import json
        path = self._config(tmp_path, monkeypatch, {
            "projects": {"/other": {"hasTrustDialogAccepted": True, "n": 5}},
            "unrelatedTopLevelKey": "keep me",
        })
        app.trust_folder("/tmp")
        saved = json.loads(path.read_text())
        assert saved["unrelatedTopLevelKey"] == "keep me"
        assert saved["projects"]["/other"] == {"hasTrustDialogAccepted": True, "n": 5}

    def test_keeps_existing_project_settings(self, tmp_path, monkeypatch):
        import json
        path = self._config(tmp_path, monkeypatch,
                            {"projects": {"/tmp": {"someSetting": 42}}})
        app.trust_folder("/tmp")
        saved = json.loads(path.read_text())
        assert saved["projects"]["/tmp"]["someSetting"] == 42
        assert saved["projects"]["/tmp"]["hasTrustDialogAccepted"] is True

    def test_unreadable_config_is_reported_not_overwritten(self, tmp_path, monkeypatch):
        path = tmp_path / "claude.json"
        path.write_text("{ this is not json")
        monkeypatch.setattr(app, "CLAUDE_CONFIG", str(path))
        assert app.trust_folder("/tmp") is False
        assert path.read_text() == "{ this is not json"


class TestFreshSessionPlacement:
    def test_new_session_is_placed_in_its_terminal_group(self):
        """Was landing in "Not located" despite sitting in a visible tab."""
        live = [sess(1, "lrn-37"), sess(2, "b", "bravo")]
        layout = [TerminalWindow(title="bravo",
                                 tabs=["bravo", "Claude Code"], wid="0x1")]
        assert app.resolve_tabs(live, layout) == {2: ("0x1", 0), 1: ("0x1", 1)}

    def test_two_new_sessions_pair_oldest_to_leftmost_tab(self):
        """live_sessions() is newest first; tabs are appended left to right."""
        newest, oldest = sess(2, "lrn-b2"), sess(1, "lrn-a1")
        layout = [TerminalWindow(title="Claude Code",
                                 tabs=["Claude Code", "Claude Code"], wid="0x1")]
        placed = app.resolve_tabs([newest, oldest], layout)
        assert placed == {1: ("0x1", 0), 2: ("0x1", 1)}

    def test_titled_session_does_not_steal_a_new_tab(self):
        live = [sess(1, "a", "alpha")]
        layout = [TerminalWindow(title="alpha",
                                 tabs=["alpha", "Claude Code"], wid="0x1")]
        assert app.resolve_tabs(live, layout) == {1: ("0x1", 0)}


class TestNewlyArrived:
    """After +, the session just started is the one to talk to."""

    def test_finds_the_session_started_in_that_folder(self):
        live = [sess(2, "new", cwd="/Users/lrn/Desktop"),
                sess(1, "old", cwd="/Users/lrn")]
        assert app.newly_arrived(live, "/Users/lrn/Desktop", {1}).pid == 2

    def test_ignores_a_session_that_was_already_there(self):
        """Pressing + on a folder that already has a session must not grab it."""
        live = [sess(1, "old", cwd="/Users/lrn/Desktop")]
        assert app.newly_arrived(live, "/Users/lrn/Desktop", {1}) is None

    def test_ignores_a_new_session_in_a_different_folder(self):
        live = [sess(2, "elsewhere", cwd="/Users/lrn/Projects")]
        assert app.newly_arrived(live, "/Users/lrn/Desktop", {1}) is None

    def test_none_until_the_session_registers(self):
        assert app.newly_arrived([], "/Users/lrn/Desktop", {1}) is None

    def test_second_press_on_the_same_folder_picks_the_second_session(self):
        live = [sess(3, "second", cwd="/Users/lrn/Desktop"),
                sess(2, "first", cwd="/Users/lrn/Desktop")]
        assert app.newly_arrived(live, "/Users/lrn/Desktop", {1, 2}).pid == 3


class TestResumedSessionIsIdentifiedById:
    """A resumed conversation keeps its session id — verified on a real resume."""

    def _s(self, pid, sid, cwd="/Users/lrn"):
        return Session(pid=pid, session_id=sid, name=f"n{pid}", cwd=cwd,
                       status="idle", ai_title=None, name_source="derived")

    def test_matches_the_resumed_conversation_exactly(self):
        live = [self._s(3, "wanted"), self._s(2, "other")]
        assert app.newly_arrived(live, "/Users/lrn", {1},
                                 session_id="wanted").pid == 3

    def test_ignores_an_unrelated_new_session_in_the_same_folder(self):
        """Starting something else meanwhile must not steal the selection."""
        live = [self._s(2, "unrelated")]
        assert app.newly_arrived(live, "/Users/lrn", {1},
                                 session_id="wanted") is None

    def test_a_session_already_running_is_not_reclaimed(self):
        live = [self._s(1, "wanted")]
        assert app.newly_arrived(live, "/Users/lrn", {1},
                                 session_id="wanted") is None


class TestTerminalCommand:
    """How a session is launched, including into a window of its own."""

    def test_attaches_as_a_tab_by_default(self):
        assert "--tab" in app.terminal_command("/Users/lrn")

    def test_a_window_of_its_own_leaves_out_the_tab_flag(self):
        """--tab attaches to whichever window is in front."""
        assert "--tab" not in app.terminal_command("/Users/lrn", new_window=True)

    def test_carries_the_folder(self):
        assert ("--working-directory=/Users/lrn"
                in app.terminal_command("/Users/lrn"))

    def test_resume_passes_the_session_id_to_claude(self):
        command = app.terminal_command("/Users/lrn", resume_id="abc")
        assert command[command.index("-r") + 1] == "abc"

    def test_resume_flags_come_after_the_separator(self):
        """Everything past -- belongs to claude, not to the terminal."""
        command = app.terminal_command("/Users/lrn", resume_id="abc")
        assert command.index("--") < command.index("-r")

    def test_a_new_session_carries_no_resume_flag(self):
        assert "-r" not in app.terminal_command("/Users/lrn")

    def test_a_new_window_can_also_resume(self):
        command = app.terminal_command("/Users/lrn", resume_id="abc",
                                       new_window=True)
        assert "--tab" not in command and "abc" in command


class TestShellCommand:
    """What gets typed into a freshly opened tab."""

    def test_changes_into_the_folder_first(self):
        """A new tab starts in the home directory, not the chosen folder."""
        assert app.shell_command("/Users/lrn/x").startswith("cd /Users/lrn/x &&")

    def test_quotes_a_folder_containing_spaces(self):
        """Real folders here have them: BASE o1 sniper."""
        made = app.shell_command("/Users/lrn/BASE o1 sniper")
        assert "'/Users/lrn/BASE o1 sniper'" in made

    def test_starts_claude(self):
        assert "claude --dangerously-skip-permissions" in app.shell_command("/x")

    def test_resume_passes_the_session_id(self):
        assert app.shell_command("/x", resume_id="abc").endswith("-r abc")

    def test_a_new_session_carries_no_resume_flag(self):
        assert " -r " not in app.shell_command("/x")

    def test_a_hostile_folder_name_cannot_run_a_second_command(self):
        made = app.shell_command("/tmp/x; rm -rf ~")
        assert "'/tmp/x; rm -rf ~'" in made
