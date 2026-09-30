"""Translation tests.

The code-switching case is the reason this project has two stages instead of
one, so it is pinned as a regression test rather than left as a note.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import translate  # noqa: E402

CODE_SWITCHED = (
    "Fă un pull request pe branch-ul de dev, rulează testele și dacă trece "
    "build-ul, dă merge în main. Verifică și dacă stamp-ul nu mai are gas pe "
    "wallet."
)


def _online() -> bool:
    try:
        translate._read_token()
        return True
    except translate.TranslateError:
        return False


needs_api = pytest.mark.skipif(
    not _online(), reason="needs a valid Claude subscription token"
)


class TestNoNetworkNeeded:
    def test_empty_input_is_rejected(self):
        with pytest.raises(translate.TranslateError):
            translate.translate("   ")

    def test_system_prompt_pins_the_merge_case(self):
        """The prompt must keep teaching the specific failure it fixes."""
        assert "dă merge în main" in translate.SYSTEM_PROMPT
        assert "merge into main" in translate.SYSTEM_PROMPT

    def test_model_is_not_a_turbo_whisper_substitute(self):
        assert translate.MODEL.startswith("claude-")


@needs_api
class TestAgainstTheRealAPI:
    def test_git_merge_is_not_read_as_the_romanian_verb(self):
        """Whisper's own translation renders this as "go to main"."""
        english = translate.translate(CODE_SWITCHED).lower()
        assert "merge into main" in english
        assert "go to main" not in english

    def test_technical_terms_survive(self):
        english = translate.translate(CODE_SWITCHED).lower()
        assert "pull request" in english
        assert "dev branch" in english or "branch" in english

    def test_returns_english_not_romanian(self):
        """Assert the output is English, not that it picked one wording.

        "Salut, ce faci?" translates equally well as "Hello", "Hi" or "Hey";
        pinning the greeting tests the model's phrasing rather than the
        behaviour we care about.
        """
        english = translate.translate("Salut, ce faci? Mă înțelegi?").lower()
        romanian_markers = ("salut", "ce faci", "înțelegi", "intelegi")
        assert not any(word in english for word in romanian_markers)
        assert "you" in english  # a question addressed to the listener

    def test_a_fragment_is_translated_not_answered(self):
        """Seen live: "Deci dacă" came back as the model asking for the rest.

        That reply was pasted into the prompt as if it were the dictation.
        A half-sentence must come back as the same half-sentence in English.
        """
        english = translate.translate("Deci dacă").lower()
        assert "so if" in english
        assert "translat" not in english
        assert len(english) < 20

    def test_a_question_is_translated_not_answered(self):
        """Dictation addressed to the coding agent is not addressed to us."""
        english = translate.translate("Poți să-mi spui ce model ești?").lower()
        assert "model" in english
        assert "haiku" not in english and "claude" not in english
        assert english.rstrip().endswith("?")
