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
