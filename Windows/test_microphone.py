"""A microphone stream that has died, as after the PC's sleep, must not be used again. Synthetic streams only."""

from array import array
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import audio
from audio import Microphone

SILENCE, SPEECH = bytes(640), array("h", [900, -900] * 160).tobytes()  # 20 ms at 16 kHz
FINE = SimpleNamespace(input_overflow=False)


class DeadStreamTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        for patcher in (patch.object(audio, "connected", return_value=("Mic",)),
                        patch.object(audio.time, "monotonic", side_effect=lambda: self.now),
                        patch.object(audio.sd, "_terminate"), patch.object(audio.sd, "_initialize"),
                        patch.object(audio.sd, "query_devices", return_value={"name": "Mic", "default_samplerate": 16000}),
                        patch.object(audio, "devices", return_value=[]),
                        patch.object(audio.sd, "check_input_settings"),
                        patch.object(audio.sd, "RawInputStream", side_effect=lambda **_: MagicMock())):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.microphone = Microphone()

    def dictate(self, packet, seconds):
        """Record for this long and return the stream that was used."""
        capture = self.microphone.start("Default")
        for _ in range(round(seconds / .02)):
            self.now += .02
            if packet:
                self.microphone.receive(packet, 320, None, FINE)
        self.microphone.detach(capture)
        self.microphone.rest(capture)
        return capture.stream

    def test_a_stream_that_delivers_nothing_is_replaced_after_a_short_dictation(self):
        self.assertIsNot(self.dictate(None, 2), self.dictate(SPEECH, 2))

    def test_a_stream_that_delivers_only_silence_is_replaced(self):
        first = self.dictate(SILENCE, 2)
        audio.sd._initialize.reset_mock()
        self.assertIsNot(first, self.dictate(SPEECH, 2))
        audio.sd._initialize.assert_called_once()  # PortAudio's own list of devices may be just as old.

    def test_a_warm_stream_that_delivers_only_silence_is_replaced(self):
        self.microphone.warm = True
        self.assertIsNot(self.dictate(SILENCE, 2), self.dictate(SPEECH, 2))

    def test_a_working_stream_and_a_brief_key_press_keep_it_ready(self):
        first = self.dictate(SPEECH, 2)
        self.assertIs(first, self.dictate(None, .1))
        self.assertIs(first, self.dictate(SILENCE, .5))
        self.assertIs(first, self.dictate(SPEECH, 2))

    def test_a_microphone_that_begins_late_is_kept(self):
        capture = self.microphone.start("Default")
        self.now += 1.8
        self.microphone.receive(SPEECH, 320, None, FINE)
        self.microphone.detach(capture)
        self.microphone.rest(capture)
        self.assertIs(self.microphone.stream, capture.stream)

    def test_waking_up_renews_the_device_list_as_well_as_the_stream(self):
        self.dictate(SPEECH, 2)
        audio.sd._initialize.reset_mock()
        old, waits = self.microphone.stream, iter((False, True))
        self.microphone.closed.wait = lambda _seconds: next(waits)
        with patch.object(audio.time, "time", side_effect=(0, 0, 3600)):
            self.microphone.keep_ready()
        self.assertIsNot(self.microphone.stream, old)
        audio.sd._initialize.assert_called_once()

    def test_portaudio_is_not_restarted_while_a_stuck_stream_is_closing(self):
        self.dictate(SPEECH, 2)
        audio.sd._terminate.reset_mock()
        self.microphone.stream = None
        self.microphone.connected = None
        self.microphone.releasing = MagicMock(is_alive=lambda: True)
        self.microphone.refresh()
        self.microphone.closed.wait = lambda _seconds: True
        self.microphone.keep_ready()
        self.assertIsNone(self.microphone.stream)  # Nor is the microphone opened again and again meanwhile.
        audio.sd._terminate.assert_not_called()
        self.microphone.releasing = None
        self.microphone.refresh()
        audio.sd._terminate.assert_called_once()

    def test_complete_silence_is_told_apart_from_a_quiet_room(self):
        for packet, dead in ((SILENCE, True), (array("h", [3, -3] * 160).tobytes(), False)):
            capture = self.microphone.start("Default")
            for _ in range(100):
                self.microphone.receive(packet, 320, None, FINE)
            self.assertEqual(capture.muted(), dead)


if __name__ == "__main__":
    unittest.main()
