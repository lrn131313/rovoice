import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import sessions  # noqa: E402
from sessions import Session, Window  # noqa: E402


def make(name="MAIN", cwd="/home/lrn/Projects/CRM/dealership-companion", ai=None):
    return Session(pid=1, session_id="s", name=name, cwd=cwd, status="busy", ai_title=ai)


class TestStripGlyph:
    def test_removes_status_glyphs_seen_in_the_wild(self):
        assert sessions.strip_glyph("◑ MAIN") == "MAIN"
        assert sessions.strip_glyph("✳ Ubuntu ISO download") == "Ubuntu ISO download"

    def test_leaves_plain_titles_alone(self):
        assert sessions.strip_glyph("MAIN") == "MAIN"

    def test_does_not_eat_leading_letters(self):
        assert sessions.strip_glyph("dev server") == "dev server"

    def test_keeps_inner_punctuation(self):
        assert sessions.strip_glyph("◑ fix: the * thing") == "fix: the * thing"


class TestProjectLabel:
    def test_uses_directory_name(self):
        assert make().project == "dealership-companion"

    def test_home_renders_as_tilde(self):
        assert make(cwd="/home/lrn").project == "~"

    def test_trailing_slash_is_ignored(self):
        assert make(cwd="/home/lrn/Projects/CRM/").project == "CRM"


class TestFindWindow:
    def test_matches_on_session_name(self):
        s = make(name="MAIN")
        wins = [Window("0x01", "✳ MAIN")]
        assert sessions.find_window(s, wins).wid == "0x01"

    def test_matches_on_ai_title(self):
        s = make(name="lrn-6c", ai="Ubuntu ISO download")
        wins = [Window("0x02", "◑ Ubuntu ISO download")]
        assert sessions.find_window(s, wins).wid == "0x02"

    def test_background_tab_returns_none(self):
        """The decisive case: session is alive but another tab is in front.

        Returning None is what stops a paste landing in the wrong project.
        """
        s = make(name="dev server", ai="dev server")
        wins = [Window("0x01", "✳ MAIN"), Window("0x03", "Brave")]
        assert sessions.find_window(s, wins) is None

    def test_no_titles_never_matches(self):
        s = Session(pid=1, session_id="s", name="", cwd="/tmp", status="busy")
        assert sessions.find_window(s, [Window("0x01", "")]) is None

    def test_unrelated_windows_are_ignored(self):
        s = make(name="MAIN")
        wins = [Window("0x01", "MAIN - Brave"), Window("0x02", "Rabby Desktop")]
        assert sessions.find_window(s, wins) is None


class TestDisplayTitleMatchesTheTab:
    """The app's label must equal what the terminal tab shows.

    Claude Code titles the terminal with the user's session name when they
    named it, and with the transcript's aiTitle when the name was auto-derived.
    Preferring aiTitle unconditionally made the list impossible to match
    against the tab bar.
    """

    def test_user_named_session_shows_its_name(self):
        s = Session(pid=1, session_id="s", name="MAIN", cwd="/tmp", status="busy",
                    ai_title="form-validation-fuel-type-rules", name_source=None)
        assert s.display_title == "MAIN"

    def test_derived_name_falls_back_to_ai_title(self):
        s = Session(pid=1, session_id="s", name="lrn-6c", cwd="/tmp", status="busy",
                    ai_title="Ubuntu ISO download", name_source="derived")
        assert s.display_title == "Ubuntu ISO download"

    def test_derived_name_with_no_ai_title_keeps_the_name(self):
        s = Session(pid=1, session_id="s", name="lrn-d3", cwd="/tmp", status="busy",
                    ai_title=None, name_source="derived")
        assert s.display_title == "lrn-d3"

    def test_titles_include_every_form_the_tab_might_show(self):
        s = Session(pid=1, session_id="s", name="MAIN", cwd="/tmp", status="busy",
                    ai_title="form-validation", name_source=None)
        assert s.titles == ["MAIN", "form-validation"]


class TestHistoryRetention:
    """Transcripts are pruned by age; 0 days disables the log entirely."""

    def _write(self, tmp_path, monkeypatch, ages_days):
        import json as _json
        from datetime import datetime, timedelta, timezone
        import app as _app

        path = tmp_path / "history.jsonl"
        now = datetime.now(timezone.utc)
        with open(path, "w") as fh:
            for age in ages_days:
                stamp = (now - timedelta(days=age)).isoformat()
                fh.write(_json.dumps({"at": stamp, "ro": "x", "en": "y"}) + "\n")
        monkeypatch.setattr(_app, "HISTORY", str(path))
        return path, _app

    def test_old_entries_are_dropped(self, tmp_path, monkeypatch):
        path, _app = self._write(tmp_path, monkeypatch, [0, 3, 10, 30])
        _app._prune(7)
        assert len(open(path).read().strip().splitlines()) == 2

    def test_nothing_dropped_when_all_recent(self, tmp_path, monkeypatch):
        path, _app = self._write(tmp_path, monkeypatch, [0, 1, 2])
        _app._prune(7)
        assert len(open(path).read().strip().splitlines()) == 3

    def test_zero_days_means_do_not_log(self, tmp_path, monkeypatch):
        import app as _app
        path = tmp_path / "history.jsonl"
        monkeypatch.setattr(_app, "HISTORY", str(path))
        monkeypatch.setattr(_app, "history_days", lambda: 0)
        _app._log("salut", "hello", "sess", None)
        assert not path.exists()

    def test_corrupt_lines_are_discarded(self, tmp_path, monkeypatch):
        path, _app = self._write(tmp_path, monkeypatch, [0])
        with open(path, "a") as fh:
            fh.write("not json at all\n")
        _app._prune(7)
        assert len(open(path).read().strip().splitlines()) == 1
