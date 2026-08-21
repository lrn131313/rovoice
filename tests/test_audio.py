import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import audio  # noqa: E402

# Real output from this machine.
LISTING = """**** List of CAPTURE Hardware Devices ****
card 1: III [HyperX Cloud III], device 0: USB Audio [USB Audio]
  Subdevices: 1/1
  Subdevice #0: subdevice #0
card 3: Generic_1 [HD-Audio Generic], device 0: ALC1220 Analog [ALC1220 Analog]
  Subdevices: 1/1
  Subdevice #0: subdevice #0
"""


class TestParsing:
    def test_finds_every_card(self):
        assert len(audio.parse_cards(LISTING)) == 2

    def test_device_id_is_what_arecord_takes(self):
        """plughw, so a 48kHz-only device still yields the 16kHz Whisper wants."""
        assert audio.parse_cards(LISTING)[0].id == "plughw:CARD=III,DEV=0"

    def test_label_names_the_card_and_how_it_connects(self):
        """The bus earns its place: it separates a USB headset from the
        motherboard at a glance, which is the choice being made here."""
        assert audio.parse_cards(LISTING)[0].label == "HyperX Cloud III — USB Audio"

    def test_label_does_not_repeat_itself(self):
        listing = "card 0: USB [USB Audio Device], device 0: x [USB Audio]"
        assert audio.parse_cards(listing)[0].label == "USB Audio Device"

    def test_subdevice_lines_are_not_mistaken_for_cards(self):
        assert all("Subdevice" not in d.label
                   for d in audio.parse_cards(LISTING))

    def test_no_cards_is_not_an_error(self):
        assert audio.parse_cards("**** List of CAPTURE Hardware Devices ****\n") == []

    def test_garbage_is_ignored(self):
        assert audio.parse_cards("no such command\n") == []

    def test_a_card_is_listed_once(self):
        assert len(audio.parse_cards(LISTING + LISTING)) == 2


class TestDeviceList:
    def test_system_default_comes_first(self, monkeypatch):
        monkeypatch.setattr(audio.subprocess, "run",
                            lambda *a, **k: type("R", (), {"stdout": LISTING})())
        found = audio.devices()
        assert found[0].id == audio.DEFAULT_ID
        assert found[0].is_default

    def test_default_survives_arecord_being_missing(self, monkeypatch):
        """With no way to list cards, the app must still be able to record."""
        def boom(*_a, **_k):
            raise OSError("no arecord")
        monkeypatch.setattr(audio.subprocess, "run", boom)
        assert [d.id for d in audio.devices()] == [audio.DEFAULT_ID]


class TestLabelFor:
    def test_none_reads_as_the_system_default(self):
        assert audio.label_for(None) == audio.DEFAULT_LABEL

    def test_an_unknown_id_is_shown_as_itself(self, monkeypatch):
        """A device unplugged since it was chosen must not vanish silently."""
        monkeypatch.setattr(audio, "devices", lambda: [])
        assert audio.label_for("plughw:CARD=GONE,DEV=0") == "plughw:CARD=GONE,DEV=0"


class TestSignalFloor:
    def test_silence_has_no_signal(self):
        assert not audio.has_signal(0.0)

    def test_the_measured_dead_headset_has_no_signal(self):
        """HyperX Cloud III measured 0.0000 with its capture switch on."""
        assert not audio.has_signal(0.0000)

    def test_a_working_input_has_signal(self):
        """The motherboard input measured 0.0233 at the same moment."""
        assert audio.has_signal(0.0233)


class TestReading:
    """A device PipeWire is holding must not be reported as dead.

    Measured: with the headset working and set as the system input, reading
    its ALSA card directly returned nothing at all, because PipeWire owned it.
    The first version called that "silent" and told the user their working
    microphone was broken.
    """

    def test_a_busy_device_is_not_called_silent(self):
        assert audio.Reading(opened=False).state == audio.IN_USE

    def test_a_busy_device_is_still_usable(self):
        assert audio.Reading(opened=False).usable

    def test_an_open_but_quiet_device_is_silent(self):
        assert audio.Reading(opened=True, peak=0.0).state == audio.SILENT

    def test_silence_is_the_only_verdict_against_a_device(self):
        assert not audio.Reading(opened=True, peak=0.0).usable

    def test_an_open_device_with_sound_has_signal(self):
        assert audio.Reading(opened=True, peak=0.0253).state == audio.SIGNAL

    def test_the_measured_room_noise_counts_as_signal(self):
        """System default read 0.0050 with the headset working."""
        assert audio.Reading(opened=True, peak=0.0050).state == audio.SIGNAL
