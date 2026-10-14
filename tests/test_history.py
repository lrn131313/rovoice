import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import history  # noqa: E402

HOUR = 3600
DAY = 24 * HOUR


def transcript(root, folder, session_id, cwd, title=None, prompt=None,
               age_s=0):
    """Write a transcript the way Claude Code lays them out on disk."""
    directory = os.path.join(root, folder)
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, f"{session_id}.jsonl")
    lines = [{"type": "last-prompt", "sessionId": session_id}]
    if prompt:
        lines.append({"type": "last-prompt", "lastPrompt": prompt})
    lines.append({"type": "user", "cwd": cwd, "sessionId": session_id})
    if title:
        lines.append({"type": "summary", "aiTitle": title})
    with open(path, "w") as fh:
        for line in lines:
            fh.write(json.dumps(line) + "\n")
    stamp = time.time() - age_s
    os.utime(path, (stamp, stamp))
    return path


class TestReading:
    def test_reads_title_and_folder(self, tmp_path):
        root = str(tmp_path / "projects")
        cwd = str(tmp_path / "work")
        os.makedirs(cwd)
        transcript(root, "-work", "abc", cwd, title="Fix the parser")
        found = history.conversations(root=root)
        assert len(found) == 1
        assert found[0].session_id == "abc"
        assert found[0].title == "Fix the parser"
        assert found[0].cwd == cwd

    def test_falls_back_to_the_last_prompt_when_untitled(self, tmp_path):
        """9 of 338 real transcripts carry no aiTitle."""
        root = str(tmp_path / "projects")
        cwd = str(tmp_path / "work")
        os.makedirs(cwd)
        transcript(root, "-work", "abc", cwd, prompt="check the gas estimate")
        assert history.conversations(root=root)[0].title == "check the gas estimate"

    def test_untitled_and_promptless_still_appears(self, tmp_path):
        """A conversation with no label must stay resumable, not vanish."""
        root = str(tmp_path / "projects")
        cwd = str(tmp_path / "work")
        os.makedirs(cwd)
        transcript(root, "-work", "abc", cwd)
        found = history.conversations(root=root)
        assert len(found) == 1
        assert found[0].title

    def test_skips_a_folder_that_no_longer_exists(self, tmp_path):
        """claude -r needs the original directory; 4 real ones point nowhere."""
        root = str(tmp_path / "projects")
        transcript(root, "-gone", "abc", str(tmp_path / "deleted"),
                   title="Old work")
        assert history.conversations(root=root) == []

    def test_ignores_files_that_are_not_transcripts(self, tmp_path):
        root = str(tmp_path / "projects")
        cwd = str(tmp_path / "work")
        os.makedirs(cwd)
        os.makedirs(os.path.join(root, "-work", "memory"), exist_ok=True)
        with open(os.path.join(root, "-work", "sessions-index.json"), "w") as fh:
            fh.write("{}")
        transcript(root, "-work", "abc", cwd, title="Real")
        assert [c.title for c in history.conversations(root=root)] == ["Real"]

    def test_missing_root_is_not_an_error(self, tmp_path):
        assert history.conversations(root=str(tmp_path / "nothing")) == []


class TestFolderAfterAMove:
    """claude --resume must run in the folder a conversation is stored under, i.e. where it started."""

    @staticmethod
    def write(root, stored_under, cwds, session_id="moved"):
        directory = os.path.join(root, stored_under)
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, f"{session_id}.jsonl")
        with open(path, "w") as fh:
            for cwd in cwds:
                fh.write(json.dumps({"type": "user", "cwd": cwd, "sessionId": session_id}) + "\n")
            fh.write(json.dumps({"type": "summary", "aiTitle": "Moved"}) + "\n")
        return path

    def test_the_starting_folder_wins_over_a_later_one(self, tmp_path):
        start, later = tmp_path / "start", tmp_path / "later"
        start.mkdir(); later.mkdir()
        root = str(tmp_path / "projects")
        self.write(root, history.encoded(str(start)), [str(start), str(later)])
        assert [c.cwd for c in history.conversations(root=root)] == [str(start)]

    def test_a_conversation_that_never_moved_keeps_its_folder(self, tmp_path):
        start = tmp_path / "start"
        start.mkdir()
        root = str(tmp_path / "projects")
        self.write(root, history.encoded(str(start)), [str(start)])
        assert [c.cwd for c in history.conversations(root=root)] == [str(start)]

    def test_when_neither_folder_matches_the_last_one_is_kept(self, tmp_path):
        """Folders imported from another machine: no way to tell, so the old answer stands."""
        a, b = tmp_path / "a", tmp_path / "b"
        a.mkdir(); b.mkdir()
        root = str(tmp_path / "projects")
        self.write(root, "-somewhere-else", [str(a), str(b)])
        assert [c.cwd for c in history.conversations(root=root)] == [str(b)]

    def test_encoding_matches_claude_code(self):
        assert history.encoded("/Users/lrn/Proiecte/COINBASE FUNDING/funding-app") == \
            "-Users-lrn-Proiecte-COINBASE-FUNDING-funding-app"


class TestOrdering:
    def test_newest_first(self, tmp_path):
        root = str(tmp_path / "projects")
        cwd = str(tmp_path / "work")
        os.makedirs(cwd)
        transcript(root, "-work", "old", cwd, title="Old", age_s=5 * DAY)
        transcript(root, "-work", "new", cwd, title="New", age_s=HOUR)
        assert [c.title for c in history.conversations(root=root)] == ["New", "Old"]


class TestLiveMarking:
    def test_a_running_conversation_is_marked(self, tmp_path):
        root = str(tmp_path / "projects")
        cwd = str(tmp_path / "work")
        os.makedirs(cwd)
        transcript(root, "-work", "abc", cwd, title="Running")
        found = history.conversations(root=root, live_ids={"abc"})
        assert found[0].live is True

    def test_others_are_not_marked(self, tmp_path):
        root = str(tmp_path / "projects")
        cwd = str(tmp_path / "work")
        os.makedirs(cwd)
        transcript(root, "-work", "abc", cwd, title="Idle")
        assert history.conversations(root=root, live_ids={"zzz"})[0].live is False


class TestGrouping:
    def _two_projects(self, tmp_path):
        root = str(tmp_path / "projects")
        a, b = str(tmp_path / "alpha"), str(tmp_path / "bravo")
        os.makedirs(a)
        os.makedirs(b)
        transcript(root, "-alpha", "a1", a, title="A old", age_s=9 * DAY)
        transcript(root, "-bravo", "b1", b, title="B recent", age_s=HOUR)
        transcript(root, "-alpha", "a2", a, title="A older", age_s=10 * DAY)
        return root, a, b

    def test_groups_ordered_by_most_recent_activity(self, tmp_path):
        root, a, b = self._two_projects(tmp_path)
        groups = history.group_by_project(history.conversations(root=root))
        assert [g.cwd for g in groups] == [b, a]

    def test_conversations_within_a_group_are_newest_first(self, tmp_path):
        root, a, _ = self._two_projects(tmp_path)
        groups = history.group_by_project(history.conversations(root=root))
        alpha = next(g for g in groups if g.cwd == a)
        assert [c.title for c in alpha.conversations] == ["A old", "A older"]

    def test_group_label_is_the_folder_name(self, tmp_path):
        root, _, b = self._two_projects(tmp_path)
        groups = history.group_by_project(history.conversations(root=root))
        assert groups[0].label == os.path.basename(b)


class TestRelativeTime:
    """The user asked for the last time anything was written to a session."""

    def test_seconds_read_as_just_now(self):
        assert history.relative_time(100.0, now=130.0) == "just now"

    def test_minutes(self):
        assert history.relative_time(0.0, now=5 * 60) == "5 min ago"

    def test_hours(self):
        assert history.relative_time(0.0, now=3 * HOUR) == "3h ago"

    def test_yesterday_is_named_not_counted(self):
        assert history.relative_time(0.0, now=30 * HOUR) == "yesterday"

    def test_days(self):
        assert history.relative_time(0.0, now=4 * DAY) == "4 days ago"

    def test_older_than_a_week_shows_a_date(self):
        stamp = time.mktime((2026, 3, 12, 10, 0, 0, 0, 0, -1))
        assert history.relative_time(stamp, now=stamp + 30 * DAY) == "12 Mar"

    def test_a_different_year_carries_the_year(self):
        stamp = time.mktime((2025, 3, 12, 10, 0, 0, 0, 0, -1))
        assert history.relative_time(stamp, now=stamp + 400 * DAY) == "12 Mar 2025"


class TestSearch:
    def _conv(self, title, cwd="/Users/lrn/Projects/robin"):
        return history.Conversation(session_id="s", cwd=cwd, title=title,
                                    modified=0.0)

    def test_matches_the_title(self):
        assert history.matches(self._conv("Fix the gas estimate"), "gas")

    def test_is_case_insensitive(self):
        assert history.matches(self._conv("Fix the Gas estimate"), "GAS")

    def test_matches_the_folder(self):
        assert history.matches(self._conv("Anything"), "robin")

    def test_rejects_what_is_in_neither(self):
        assert not history.matches(self._conv("Anything"), "supabase")

    def test_an_empty_query_matches_everything(self):
        assert history.matches(self._conv("Anything"), "  ")


class TestCaching:
    """A rescan must not re-read transcripts that have not changed."""

    def test_unchanged_file_is_read_once(self, tmp_path):
        root = str(tmp_path / "projects")
        cwd = str(tmp_path / "work")
        os.makedirs(cwd)
        path = transcript(root, "-work", "abc", cwd, title="First")
        cache = {}
        history.conversations(root=root, cache=cache)
        # Rewrite the contents but keep the timestamp: a cached read returns
        # the old title, which is how we know the file was not opened again.
        stat = os.stat(path)
        transcript(root, "-work", "abc", cwd, title="Second")
        os.utime(path, (stat.st_atime, stat.st_mtime))
        assert history.conversations(root=root, cache=cache)[0].title == "First"

    def test_a_changed_file_is_read_again(self, tmp_path):
        root = str(tmp_path / "projects")
        cwd = str(tmp_path / "work")
        os.makedirs(cwd)
        transcript(root, "-work", "abc", cwd, title="First", age_s=DAY)
        cache = {}
        history.conversations(root=root, cache=cache)
        transcript(root, "-work", "abc", cwd, title="Second")
        assert history.conversations(root=root, cache=cache)[0].title == "Second"

    def test_a_deleted_file_leaves_the_list(self, tmp_path):
        root = str(tmp_path / "projects")
        cwd = str(tmp_path / "work")
        os.makedirs(cwd)
        path = transcript(root, "-work", "abc", cwd, title="Gone soon")
        cache = {}
        history.conversations(root=root, cache=cache)
        os.remove(path)
        assert history.conversations(root=root, cache=cache) == []


class TestFolderConversations:
    """What the folder browser shows for whichever folder is highlighted."""

    def _convs(self, tmp_path):
        root = str(tmp_path / "projects")
        parent = str(tmp_path / "Projects")
        child = os.path.join(parent, "crm")
        other = str(tmp_path / "Projects-old")
        for path in (parent, child, other):
            os.makedirs(path, exist_ok=True)
        transcript(root, "-p", "p1", parent, title="In the parent", age_s=HOUR)
        transcript(root, "-c", "c1", child, title="In the child", age_s=2 * HOUR)
        transcript(root, "-c", "c2", child, title="Also the child", age_s=3 * HOUR)
        transcript(root, "-o", "o1", other, title="Look-alike", age_s=HOUR)
        return history.conversations(root=root), parent, child, other

    def test_a_folder_shows_its_own(self, tmp_path):
        convs, _, child, _ = self._convs(tmp_path)
        titles = [c.title for c in history.folder_conversations(convs, child)]
        assert titles == ["In the child", "Also the child"]

    def test_own_conversations_win_over_nested_ones(self, tmp_path):
        convs, parent, _, _ = self._convs(tmp_path)
        titles = [c.title for c in history.folder_conversations(convs, parent)]
        assert titles == ["In the parent"]

    def test_a_folder_with_none_of_its_own_shows_what_is_inside(self, tmp_path):
        """Browsing to a parent must not look like an empty, broken pane."""
        convs, parent, _, _ = self._convs(tmp_path)
        convs = [c for c in convs if c.title != "In the parent"]
        titles = [c.title for c in history.folder_conversations(convs, parent)]
        assert titles == ["In the child", "Also the child"]

    def test_a_look_alike_sibling_is_not_swept_in(self, tmp_path):
        """Projects must not claim Projects-old."""
        convs, parent, _, _ = self._convs(tmp_path)
        convs = [c for c in convs if c.title != "In the parent"]
        titles = [c.title for c in history.folder_conversations(convs, parent)]
        assert "Look-alike" not in titles

    def test_a_trailing_separator_changes_nothing(self, tmp_path):
        convs, _, child, _ = self._convs(tmp_path)
        assert (history.folder_conversations(convs, child + "/")
                == history.folder_conversations(convs, child))

    def test_an_unrelated_folder_shows_nothing(self, tmp_path):
        convs, _, _, _ = self._convs(tmp_path)
        assert history.folder_conversations(convs, str(tmp_path)) != []
        assert history.folder_conversations(convs, "/usr/share") == []

    def test_order_is_preserved(self, tmp_path):
        convs, _, child, _ = self._convs(tmp_path)
        found = history.folder_conversations(convs, child)
        assert [c.modified for c in found] == sorted(
            [c.modified for c in found], reverse=True)
