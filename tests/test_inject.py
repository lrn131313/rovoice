import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import inject  # noqa: E402


class TestAccelConversion:
    def test_this_users_paste_binding(self):
        assert inject.accel_to_xdotool("<Primary>v") == "ctrl+v"

    def test_gnome_default_paste_binding(self):
        assert inject.accel_to_xdotool("<Primary><Shift>v") == "ctrl+shift+v"

    def test_named_keys_are_preserved(self):
        assert inject.accel_to_xdotool("<Control>Page_Down") == "ctrl+Page_Down"

    def test_disabled_binding_returns_none(self):
        assert inject.accel_to_xdotool("disabled") is None
        assert inject.accel_to_xdotool("") is None

    def test_modifier_order_is_stable_and_deduplicated(self):
        assert inject.accel_to_xdotool("<Control><Primary>t") == "ctrl+t"


class TestTitleNormalisation:
    def test_window_title_strips_the_status_glyph(self, monkeypatch):
        """Regression: comparing raw titles meant the correct tab was cycled
        past unrecognised, and nothing was ever pasted."""
        class Result:
            stdout = "✳ MAIN\n"
        monkeypatch.setattr(inject, "_run", lambda *a, **k: Result())
        assert inject.window_title("0x01") == "MAIN"

    def test_plain_title_is_unchanged(self, monkeypatch):
        class Result:
            stdout = "dev server\n"
        monkeypatch.setattr(inject, "_run", lambda *a, **k: Result())
        assert inject.window_title("0x01") == "dev server"
