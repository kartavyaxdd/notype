"""Failed, interrupted and cancelled dictations must never lose words. Synthetic audio and mocked providers only."""

from array import array
import queue
from pathlib import Path
import random
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import app
import audio
import windows_input
from audio import Capture, Microphone
from context import Snapshot
from pipeline import COOLDOWNS, Result
from provider import BASE_URL, ProviderError, network_block
from routing import RunningApp
from settings import Settings

SPEECH = b"\x10\x20" * 8000  # Half a second at 16 kHz
HERE, ELSEWHERE = (1, 2), (9, 9)


class Value:
    def __init__(self, value=""):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class Harness(unittest.TestCase):
    """The app's own pipeline and decisions, without its windows, microphone or keyboard."""

    def setUp(self):
        COOLDOWNS.clear()
        self.addCleanup(COOLDOWNS.clear)
        self.target, self.typed = HERE, []
        self.app = notype = app.Notype.__new__(app.Notype)
        for name in ("root", "tray", "record_button", "overlay", "audio_mute", "media_volume", "runlog", "typewriter", "clipboard", "hotkey",
                     "transcript", "history_list", "wave", "status", "detail", "refresh_runs", "watch_corrections", "stop_playback"):
            setattr(notype, name, MagicMock())
        notype.overlay.notices = []
        notype.overlay.notice.side_effect = lambda title, text, *_: notype.overlay.notices.append((title, text))
        notype.clipboard.paste.side_effect = lambda text, target, *_: bool(target) and not self.typed.append((text, target))
        notype.wave.winfo_viewable.return_value = False
        notype.typewriter.focused_editor.return_value = None
        notype.typewriter.parent.winfo_viewable.return_value = False
        notype.settings = Settings(voice_profile=False, learn_corrections=False, alert_sounds=False)
        notype.keys = [Value("main-key"), Value(), Value("backup-key"), Value(), Value()]
        notype.messages = queue.Queue()
        notype.microphone = Microphone()
        for name in ("instance", "recorder", "active", "current", "waiting", "preview", "watcher", "writer_target", "original_control",
                     "setup_testing", "timer", "release_timer", "pending_start", "pending_mode", "player", "finished_at", "mode",
                     "session", "hold_binding", "toggle_binding", "inserted", "changes", "armed"):
            setattr(notype, name, None)
        notype.attempts, notype.retry_next, notype.last_text, notype.history = 0, False, "", []
        notype.last_spoken = ""
        notype.local_test_active, notype.shown_playback, notype.state = False, (0, 0), "ready"
        for patcher in (patch.object(app, "modifiers_released", return_value=True),
                        patch.object(app, "focused_target", side_effect=lambda: self.target),
                        patch.object(app, "window_metadata", return_value=("notepad", "Untitled")),
                        patch.object(app, "running_apps", return_value=[]), patch.object(app, "runs_elevated", return_value=False),
                        patch.object(app, "GLANCE", .4),  # A busy test computer still gets every answer in time.
                        patch.object(app, "strayed", side_effect=lambda snapshot: bool(snapshot.target) and snapshot.target != self.target),
                        patch.object(app, "insertion_target", side_effect=lambda *_: self.target),
                        patch.object(app, "type_text", side_effect=lambda text, target: bool(target) and not self.typed.append((text, target)))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def record(self, chunks=(SPEECH,), **changes):
        """Start a dictation that has already captured this audio."""
        capture = Capture(self.app.microphone, 16000, 10_000_000)
        capture.chunks, capture.bytes_recorded = list(chunks), sum(map(len, chunks))
        self.app.recorder = self.app.microphone.capture = capture
        self.app.session = app.Dictation(capture, self.app.settings, self.app.provider_keys(self.app.settings),
                                         Snapshot(HERE, (1,)), "Global", ahead=SimpleNamespace(finish=lambda: None, cancel=lambda: None),
                                         **changes)
        return capture

    def settle(self):
        """Let the background work finish, then deliver its messages as the window would."""
        for thread in app.threading.enumerate():
            if thread is not app.threading.current_thread() and thread.daemon and "(process)" in thread.name:
                thread.join(5)
        self.app.pump()

    def notices(self):
        return self.app.overlay.notices


class StatusTests(Harness):
    def test_a_slow_tray_never_holds_up_the_notch_and_ends_up_right(self):
        gate, order = threading.Event(), []
        class Tray:
            icon = None
            def __setattr__(self, name, value):
                gate.wait(5)
                order.append((name, value))
                object.__setattr__(self, name, value)
        self.app.tray = Tray()
        self.app.set_status("Listening", "", "recording")
        self.app.set_status("Ready to dictate", "")
        self.app.status.set.assert_called_with("Ready to dictate")
        self.assertEqual(order, [])
        gate.set()
        app.TRAY.submit(int).result(5)
        self.assertEqual((self.app.tray.icon, self.app.tray.title), (app.tray_image("ready"), "Notype — Ready to dictate"))


class LiveWordsTests(Harness):
    def test_the_live_words_stop_with_the_recording(self):
        for end in (lambda: self.app.finish(), lambda: self.app.cancel()):
            live = self.record().live = MagicMock()
            with patch("pipeline.transcribe", return_value="the words"), patch("pipeline.cleanup", return_value="The words."):
                end()
                self.settle()
            live.cancel.assert_called_once()

    def test_the_switch_works_in_the_middle_of_a_dictation(self):
        self.app.live_switch, self.app.options = Value(False), {"live_words": Value()}
        self.app.settings = Settings(live_words="Google", live_service="", languages="en")
        self.app.keys[4].set("synthetic-key")
        self.app.save_now = lambda **changes: setattr(self.app, "settings", app.replace(self.app.settings, **changes))
        recorder = self.record()
        first = recorder.live = MagicMock()
        self.app.switch_live_words()
        first.cancel.assert_called_once()
        self.app.overlay.live.assert_called_with("")
        self.assertEqual((recorder.live, self.app.settings.live_words, self.app.settings.live_service), (None, "Off", "Google"))
        self.app.live_switch.set(True)
        with patch.object(app, "LiveWords") as started:
            self.app.switch_live_words()
        self.assertIs(recorder.live, started.return_value)
        self.assertEqual((started.call_args.args[0].name, self.app.options["live_words"].get()), ("Google", "Google"))
        self.assertIs(self.app.recorder, recorder)  # The dictation itself goes on.

    def test_the_switch_never_picks_a_service_for_the_user(self):
        self.app.live_switch, self.app.tabs, self.app.advanced_page = Value(True), MagicMock(), "advanced"
        self.app.switch_live_words()
        self.assertEqual((self.app.settings.live_words, self.app.live_switch.get()), ("Off", False))
        self.app.tabs.select.assert_called_with("advanced")


class HistoryTests(Harness):
    def test_the_text_comes_before_the_history_even_when_it_has_to_wait(self):
        order, held = [], [True]
        self.app.clipboard.paste.side_effect = lambda *_: order.append("text") or True
        self.app.runlog.put.side_effect = lambda run: order.append(run.text)
        self.record()
        with patch("pipeline.transcribe", return_value="some words"), patch("pipeline.cleanup", return_value="Some words."), \
                patch.object(app, "modifiers_released", side_effect=lambda: not held[0]):
            self.app.finish()
            self.settle()
            self.assertEqual(order, [])
            held[0] = False
            call = self.app.root.after.call_args.args
            call[1](*call[2:])
        self.app.pump()
        self.assertEqual(order, ["text", "Some words."])

    def test_a_run_is_saved_when_dictation_or_insertion_fails(self):
        for failing in ({"pipeline.transcribe": ProviderError("synthetic outage")}, {"app.Notype.place_text": RuntimeError("synthetic")}):
            self.app.runlog.put.reset_mock()
            self.record()
            with patch("pipeline.transcribe", return_value="x"), patch("pipeline.cleanup", return_value="X."):
                name, error = next(iter(failing.items()))
                with patch(name, side_effect=error):
                    self.app.finish()
                    try:
                        self.settle()
                    except RuntimeError:
                        pass
            self.app.pump()
            self.app.runlog.put.assert_called_once()


class RetryTests(Harness):
    def test_failed_dictation_is_retried_with_paste_again(self):
        self.record()
        with patch("pipeline.transcribe", side_effect=ProviderError("synthetic outage")):
            self.app.finish()
            self.settle()
        self.assertEqual(self.typed, [])
        self.assertIn("Ctrl+Alt+V tries again", self.notices()[0])
        run = self.app.runlog.put.call_args.args[0]
        self.assertEqual(run.audio, "")  # Default settings never store the recording.
        with patch("pipeline.transcribe", return_value="all of my words") as transcribe, \
                patch("pipeline.cleanup", return_value="All of my words."):
            self.app.paste_again()
            self.settle()
        self.assertIn(SPEECH, transcribe.call_args.args[0])
        self.assertEqual(self.typed, [("All of my words.", HERE)])
        self.assertIsNone(self.app.waiting)

    def test_the_notice_and_the_status_give_the_real_reason(self):
        for error, title in ((network_block(BASE_URL), "Groq blocks this network. Turn off any VPN"),
                             (ProviderError("rejected", 401), "API key rejected, but your words are safe")):
            COOLDOWNS.clear()
            self.record()
            with patch("pipeline.transcribe", side_effect=error):
                self.app.finish()
                self.settle()
            self.assertEqual(self.notices()[-1], (title, "Ctrl+Alt+V tries again"))
            self.assertIn(str(error), self.app.detail.set.call_args.args[0])
            self.assertIsNotNone(self.app.waiting)
        self.assertEqual(self.typed, [])

    def test_retry_obeys_the_wrong_window_check(self):
        self.record()
        with patch("pipeline.transcribe", side_effect=ProviderError("synthetic outage")):
            self.app.finish()
            self.settle()
        self.target = ELSEWHERE
        with patch("pipeline.transcribe", return_value="private words"), patch("pipeline.cleanup", return_value="Private words."):
            self.app.paste_again()
            self.settle()
        self.assertEqual(self.typed, [])
        self.assertEqual(self.notices()[-1], ("You switched windows", "Ctrl+Alt+V inserts it here"))
        self.app.paste_again()
        self.assertEqual(self.typed, [("Private words.", ELSEWHERE)])

    def test_newer_text_comes_before_an_older_recording(self):
        self.record()
        with patch("pipeline.transcribe", side_effect=ProviderError("synthetic outage")):
            self.app.finish()
            self.settle()
        self.record()
        with patch("pipeline.transcribe", return_value="newer"), patch("pipeline.cleanup", return_value="Newer."):
            self.app.finish()
            self.settle()
        self.app.paste_again()
        self.assertEqual(self.typed, [("Newer.", HERE)] * 2)
        self.assertIsNotNone(self.app.waiting)  # Still available from the tray.

    def test_kept_recording_expires_and_protected_fields_are_never_kept(self):
        self.record()
        with patch("pipeline.transcribe", side_effect=RuntimeError("synthetic surprise")):
            self.app.finish()
            self.settle()
        self.app.waiting.kept_at -= app.KEEP_SECONDS + 1
        self.app.pump()
        self.assertIsNone(self.app.waiting)
        self.record()
        self.app.session.snapshot = Snapshot(HERE, (1,), password=True)
        self.app.finish()
        self.settle()
        self.assertIsNone(self.app.waiting)

    def test_microphone_that_fails_to_close_loses_nothing(self):
        self.record()
        with patch.object(self.app.microphone, "end", side_effect=app.sd.PortAudioError("synthetic")), \
                patch("pipeline.transcribe", return_value="kept"), patch("pipeline.cleanup", return_value="Kept."):
            self.app.finish()
            self.settle()
        self.assertEqual(self.typed, [("Kept.", HERE)])


class PartialAudioTests(Harness):
    def finish_with(self, capture):
        with patch("pipeline.transcribe", return_value="the first half") as transcribe, \
                patch("pipeline.cleanup", return_value="The first half."):
            self.app.pump()
            if self.app.recorder:
                self.app.finish()
            self.settle()
        self.assertIn(b"".join(capture.chunks), transcribe.call_args.args[0])
        self.assertEqual(self.typed, [("The first half.", HERE)])

    def test_overflow_keeps_the_recording_and_warns(self):
        capture = self.record((SPEECH, SPEECH))
        capture.overflow = True
        self.finish_with(capture)
        self.assertEqual(self.notices(), [("The microphone skipped for a moment", "Check the text for gaps")])
        self.assertIn("gaps", self.app.status.set.call_args_list and self.app.detail.set.call_args.args[0])

    def test_unplugged_microphone_finishes_by_itself_with_what_exists(self):
        capture = self.record()
        capture.heard_at -= 2
        self.finish_with(capture)
        self.assertEqual(self.notices(), [("The microphone disconnected", "Everything before that is here")])

    def test_a_stuck_stream_is_released_without_waiting(self):
        capture, released = self.record(), app.threading.Event()
        stream = capture.stream = self.app.microphone.stream = MagicMock()
        stream.abort.side_effect = lambda: released.wait(5)  # A driver that does not answer
        capture.stalled = self.app.microphone.warm = True
        self.assertEqual(len(capture.stop()), 44 + len(SPEECH))
        self.assertIsNone(self.app.microphone.stream)
        stream.stop.assert_not_called()
        released.set()

    def test_finishing_a_recording_never_closes_a_newer_one(self):
        old = self.record()
        old.stream = self.app.microphone.stream = MagicMock()
        self.app.microphone.running = True
        new = self.record()
        new.stream = old.stream
        self.app.microphone.rest(old)
        self.assertIs(self.app.microphone.capture, new)
        new.stream.abort.assert_not_called()
        self.app.microphone.detach(new)
        self.app.microphone.rest(new)
        new.stream.abort.assert_called_once()


class CancelTests(Harness):
    def bring_back(self):
        self.assertEqual(self.typed, [])
        with patch("pipeline.transcribe", return_value="here again"), patch("pipeline.cleanup", return_value="Here again."):
            self.app.paste_again()
            self.settle()
        self.assertEqual(self.typed, [("Here again.", HERE)])

    def test_cancel_while_recording(self):
        ahead = MagicMock()
        self.record()
        self.app.session.ahead = ahead
        self.app.messages.put(("cancel", None))
        with patch("pipeline.transcribe", side_effect=AssertionError("nothing may be sent")):
            self.settle()
        self.assertIsNone(self.app.recorder)
        ahead.cancel.assert_called_once()
        self.assertEqual(self.notices(), [("Cancelled", "Ctrl+Alt+V brings it back")])
        self.bring_back()

    def test_late_result_of_a_cancelled_dictation_is_ignored(self):
        release = app.threading.Event()
        self.record()
        with patch("pipeline.transcribe", side_effect=lambda *_, **__: release.wait(5) and "late words"), \
                patch("pipeline.cleanup", return_value="Late words."):
            self.app.finish()
            self.app.cancel()
            release.set()
            self.settle()
        self.assertEqual(self.app.last_text, "")
        self.app.runlog.put.assert_not_called()
        self.bring_back()

    def test_cancel_while_waiting_for_the_shortcut_keys(self):
        self.record()
        with patch("pipeline.transcribe", return_value="ready"), patch("pipeline.cleanup", return_value="Ready."), \
                patch.object(app, "modifiers_released", return_value=False):
            self.app.finish()
            self.settle()
            waiting = self.app.root.after.call_args.args
            self.app.cancel()
        waiting[1](*waiting[2:])  # The timer that was already scheduled
        self.assertEqual(self.typed, [])
        self.assertEqual(self.notices()[-1], ("Cancelled", "Ctrl+Alt+V inserts your text"))
        self.app.paste_again()
        self.assertEqual(self.typed, [("Ready.", HERE)])

    def test_escape_follows_the_activity_even_after_an_error(self):
        self.record()
        self.app.poll()
        self.app.hotkey.escape.assert_called_with(True)
        with patch.object(self.app, "result", side_effect=RuntimeError("synthetic")), \
                patch("pipeline.transcribe", return_value="x"), patch("pipeline.cleanup", return_value="X."):
            self.app.finish()
            for thread in app.threading.enumerate():
                if "(process)" in thread.name:
                    thread.join(5)
            with self.assertRaises(RuntimeError):
                self.app.poll()
        self.app.poll()
        self.app.hotkey.escape.assert_called_with(False)


class EscapeKeyTests(unittest.TestCase):
    def test_escape_is_registered_only_while_wanted(self):
        messages = queue.Queue()
        hotkey = windows_input.Hotkey(messages, {})
        try:
            self.assertTrue(hotkey.ready.wait(3))
            for wanted in (True, False):
                hotkey.escape(wanted)
                user32 = windows_input.user32
                for _ in range(20):  # Another program can take the key only when Notype does not hold it.
                    app.time.sleep(.05)
                    free = user32.RegisterHotKey(None, 5, 0x4000, 0x1B)
                    if free:
                        user32.UnregisterHotKey(None, 5)
                    if bool(free) != wanted:
                        break
                self.assertEqual(bool(free), not wanted)
        finally:
            hotkey.close()
        self.assertFalse(hotkey.thread.is_alive())

    @patch("windows_input.user32")
    def test_only_escape_is_withheld(self, user32):
        user32.CallNextHookEx.return_value = 0
        messages = queue.Queue()
        key = windows_input.EscapeKey(messages)

        def send(vk, message):
            event = windows_input.LowLevelKeyboard(vk=vk)
            return key.handle_event(0, message, windows_input.ct.addressof(event))
        self.assertEqual([send(0x41, 0x100), send(0x1B, 0x100), send(0x1B, 0x100), send(0x1B, 0x101), send(0x1B, 0x101)],
                         [0, 1, 1, 1, 0])
        self.assertEqual(messages.qsize(), 1)


FOUND = [(4, "Desk Mic (USB Audio)", "MME"), (7, "Headset", "MME"), (9, "Desk Mic (USB Audio)", "Windows WASAPI")]


class MicrophoneTests(unittest.TestCase):
    def test_names_survive_renumbering_and_old_settings(self):
        self.assertEqual(audio.find("Desk Mic (USB Audio) · Windows WASAPI", FOUND), 9)
        self.assertEqual(audio.find("Desk Mic (3- USB Audio) · Windows WASAPI", FOUND), 9)  # Another USB port
        self.assertEqual(audio.find("2: Headset", FOUND), 7)  # Saved by an older version, renumbered since
        self.assertEqual(audio.find("9: Desk Mic (USB Audio)", FOUND), 9)
        self.assertIsNone(audio.find("Studio Mic · MME", FOUND))
        self.assertEqual(audio.preferred("Default"), [])
        self.assertEqual(audio.preferred("5: Odd\r\nname"), ["5: Odd name"])
        self.assertEqual(audio.preferred("5: Odd name\nHeadset · MME"), ["5: Odd name", "Headset · MME"])

    def open(self, setting, broken=()):
        microphone, opened = Microphone(), []

        def connect(device, _run=True):
            opened.append(device)
            if device in broken:
                raise app.sd.PortAudioError("synthetic")
        with patch.object(microphone, "refresh"), patch.object(microphone, "connect", side_effect=connect), \
                patch.object(audio, "devices", return_value=FOUND), \
                patch.object(audio.sd, "query_devices", side_effect=lambda device, _kind: {"name": f"device {device}"}):
            microphone.setting = setting
            microphone.open()
        return opened, microphone.fallback

    def test_next_choice_then_the_windows_default(self):
        self.assertEqual(self.open("Headset · MME"), ([7], ""))
        self.assertEqual(self.open("Studio Mic · MME\nHeadset · MME"), ([7], "device 7"))
        self.assertEqual(self.open("Headset · MME\nStudio Mic · MME", broken=(7,)), ([7, None], "device None"))
        self.assertEqual(self.open("Default"), ([None], ""))

    def test_plugging_something_in_refreshes_the_list(self):
        microphone = Microphone()
        with patch.object(audio, "connected", return_value=("New Mic",)), patch.object(audio.sd, "_terminate") as end, \
                patch.object(audio.sd, "_initialize") as begin:
            microphone.refresh()
            microphone.refresh()
        self.assertEqual((end.call_count, begin.call_count), (1, 1))

    def heard(self, *moments):
        """Feed (loudness, seconds) pairs in 20 ms packets; return the times at which the warning was showing."""
        microphone, noise, warned = Microphone(), random.Random(7), []
        capture = microphone.capture = Capture(microphone, 16000, 10_000_000)
        for level, seconds in moments:
            for _ in range(round(seconds / .02)):
                packet = array("h", (round(noise.gauss(0, level)) for _ in range(320))).tobytes()
                microphone.receive(packet, 320, None, SimpleNamespace(input_overflow=False))
                if capture.silent():
                    warned.append(capture.seconds())
        return warned

    def test_silent_microphone_warns_within_three_seconds(self):
        for level in (0, 20, 120):  # Muted, a quiet room and a noisy room
            self.assertLess(self.heard((level, 4))[0], 3, level)
        warned = self.heard((0, 4), (900, 1))
        self.assertLess(warned[-1], 4.3)  # Speech clears it.

    def test_speech_and_later_pauses_never_warn(self):
        self.assertEqual(self.heard((30, 1), (180, .4), (40, .2), (200, .4), (0, 6)), [])  # Quiet speech, then a long pause
        self.assertEqual(self.heard((900, 5)), [])

    def test_twenty_minutes_with_a_warning_before_the_end(self):
        microphone = Microphone()
        microphone.stream, microphone.rate, microphone.heard_at = MagicMock(), 16000, app.time.monotonic()
        microphone.setting = "Default"
        capture = microphone.start("Default", Settings().max_minutes)
        capture.heard, minute, status = True, bytes(60 * 32000), SimpleNamespace(input_overflow=False)
        notes = []
        for _ in range(21):
            microphone.receive(minute, 0, None, status)
            notes.append(app.Notype.recording_note(capture))
        self.assertEqual([index + 1 for index, note in enumerate(notes) if note], [19, 20, 21])
        self.assertEqual((capture.seconds(), capture.limited), (1200, True))  # Memory stays bounded.
        self.assertEqual(capture.problem()[1], "Everything before that is here")

    def test_the_overlay_names_the_microphone_and_the_problem(self):
        capture = Capture(None, 16000, 10_000_000)
        capture.fallback = "Headset"
        self.assertEqual(app.Notype.recording_note(capture), "Using Headset")
        capture.bytes_recorded = 3 * 32000
        self.assertEqual(app.Notype.recording_note(capture), "We can't hear you")
        capture.heard = True
        capture.bytes_recorded = 5 * 32000
        self.assertEqual(app.Notype.recording_note(capture), "")

    def test_the_overlay_shows_the_latest_words_but_a_problem_comes_first(self):
        notype, capture = app.Notype.__new__(app.Notype), Capture(None, 16000, 10_000_000)
        self.assertEqual(notype.caption_for(capture), ("", False))
        notype.heard(capture, "Please bring the paper lanterns to the hall by Monday")
        self.assertEqual(notype.caption_for(capture), (notype.caption[1], False))
        self.assertTrue(notype.caption[1].startswith("…") and notype.caption[1].endswith("by Monday") and len(notype.caption[1]) < 40)
        self.assertEqual(notype.caption_for(Capture(None, 16000, 10_000_000))[0], "")  # Another recording
        capture.bytes_recorded = 3 * 32000
        self.assertEqual(notype.caption_for(capture), ("We can't hear you", True))

    def stream(self, microphone):
        microphone.stream, microphone.rate, microphone.setting = MagicMock(), 16000, "Default"
        return microphone.stream

    def test_a_ready_microphone_starts_without_opening_and_is_switched_off_again(self):
        microphone = Microphone()
        stream = self.stream(microphone)
        with patch.object(microphone, "open") as opened:
            for count in (1, 2):
                capture = microphone.start("Default")
                self.assertEqual((stream.start.call_count, microphone.running), (count, True))
                microphone.detach(capture)
                microphone.rest(capture)
                self.assertEqual((stream.abort.call_count, microphone.running), (count, False))
            opened.assert_not_called()
        stream.close.assert_not_called()

    def test_a_newer_recording_keeps_the_microphone_on(self):
        microphone = Microphone()
        stream = self.stream(microphone)
        first = microphone.start("Default")
        second = microphone.start("Default")
        microphone.rest(first)
        stream.abort.assert_not_called()
        self.assertIs(microphone.capture, second)

    def test_a_ready_microphone_is_reopened_after_a_change(self):
        def opened(run=True):
            self.stream(microphone)
            microphone.running = run
        for change in ("plugged", "broken", "stalled"):
            with self.subTest(change=change):
                microphone = Microphone()
                stream = self.stream(microphone)
                if change == "broken":
                    stream.start.side_effect = audio.sd.PortAudioError("synthetic")
                with patch.object(microphone, "open", side_effect=opened) as opening, \
                        patch.object(audio, "connected", return_value=("New Mic",) if change == "plugged" else microphone.connected):
                    capture = microphone.start("Default")
                    if change == "stalled":
                        capture.stalled = True
                        microphone.detach(capture)
                        microphone.rest(capture)
                        self.assertIsNone(microphone.stream)
                    else:
                        opening.assert_called_once()

    def test_keeping_ready_never_records(self):
        microphone = Microphone()
        microphone.closed.wait = lambda _seconds: True
        with patch.object(audio, "connected", return_value=("Mic",)), patch.object(microphone, "open") as opened:
            microphone.keep_ready()
        opened.assert_called_once_with(run=False)
        self.assertIsNone(microphone.capture)


class SpeedTests(Harness):
    def arm(self):
        self.app.hold_binding = SimpleNamespace(key=0, pressed=lambda: True)
        self.app.shortcuts = {"hold": self.app.hold_binding}
        capture = Capture(self.app.microphone, 16000, 10_000_000)
        with patch.object(self.app.microphone, "start", return_value=capture):
            self.app.request_start("hold", HERE)
        return capture

    def test_the_notch_and_the_microphone_come_with_the_keys(self):
        capture = self.arm()
        self.app.overlay.show.assert_called_once()
        self.assertIs(self.app.armed, capture)
        self.assertIsNone(self.app.recorder)  # Nothing is read or sent until the keys have been held for a moment.

    def test_a_windows_shortcut_drops_the_recording(self):
        capture = self.arm()
        with patch.object(self.app.microphone, "end") as end:
            self.app.cancel_modifier_hold()
        end.assert_called_once_with(capture)
        self.app.overlay.hide.assert_called_once()
        self.assertEqual((self.app.armed, self.app.pending_start, self.app.waiting), (None, None, None))

    def dictate(self):
        self.record()
        with patch("pipeline.transcribe", return_value="some words"), patch("pipeline.cleanup", return_value="Some words."):
            self.app.finish()
            self.settle()

    def test_the_text_and_the_tick_come_before_the_window(self):
        order = []
        self.app.clipboard.paste.side_effect = lambda *_: order.append("text") or True
        self.app.overlay.finish.side_effect = lambda *_: order.append("tick")
        self.app.history_list.fill.side_effect = lambda *_: order.append("window")
        self.dictate()
        self.assertEqual(order, ["text", "tick", "window"])

    def test_text_is_typed_only_where_pasting_is_not_safe(self):
        for program, limit, keeps, typed in (("notepad", 5000, True, 0), ("WindowsTerminal", 5000, True, 0),
                                             ("WindowsTerminal", 5, True, 1), ("alacritty", 5000, True, 1), ("notepad", 5000, False, 1)):
            with self.subTest(program=program, limit=limit, keeps=keeps), patch.object(app, "TERMINAL_PASTE", limit), \
                    patch.object(app, "window_metadata", return_value=(program, "x")):
                app.type_text.reset_mock()
                self.typed.clear()
                self.app.clipboard.paste.side_effect = lambda text, target, *_: keeps and not self.typed.append((text, target))
                self.dictate()
                self.assertEqual((app.type_text.call_count, self.typed), (typed, [("Some words.", HERE)]))


class Pressing(Harness):
    """Dictations that begin with the shortcut, with a microphone, a field and senders that are all simulated."""

    def setUp(self):
        super().setUp()
        self.answer, self.found = threading.Event(), Snapshot(HERE, (1,), confirmed=True)
        self.addCleanup(self.answer.set)
        self.app.desk, self.app.hold_binding, self.app.toggle_binding = SimpleNamespace(taker=None), None, None
        self.app.keys[4].set("synthetic-key")
        self.app.settings = Settings(voice_profile=False, learn_corrections=False, alert_sounds=False, context=True,
                                     live_words="Google", transcription_url="http://127.0.0.1:9/v1", cleanup_url="http://127.0.0.1:9/v1")
        self.senders = {}
        for name in ("LiveWords", "AheadTranscriber", "RealtimeSession", "Draft", "ContextTask"):
            patcher = patch.object(app, name)
            self.senders[name] = patcher.start()
            self.addCleanup(patcher.stop)
        self.senders["AheadTranscriber"].return_value.finish.return_value = None
        self.senders["Draft"].return_value.finish.return_value = None
        self.senders["ContextTask"].return_value.resolve.side_effect = lambda: self.found
        for patcher in (patch.object(app.CONNECTIONS, "warm"), patch.object(app, "capture", side_effect=self.capture),
                        patch.object(self.app.microphone, "start", side_effect=self.microphone), patch.object(app, "FIELD_SECONDS", .2)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def capture(self, *_arguments, **_options):
        self.answer.wait(5)
        return self.found

    def microphone(self, *_):
        capture = self.app.microphone.capture = Capture(self.app.microphone, 16000, 10_000_000)
        capture.chunks, capture.bytes_recorded = [SPEECH], len(SPEECH)
        return capture

    def checked(self):
        """Let the program answer, and deliver its answer."""
        self.answer.set()
        for thread in threading.enumerate():
            if thread.name == "Other programs":
                thread.join(5)
        self.app.pump()

    def sent(self):
        return [name for name, sender in self.senders.items() if sender.called]


class FieldCheckTests(Pressing):
    """The microphone never waits for another program, and nothing is sent before the field is known not to hold a password."""

    def finish(self):
        with patch("pipeline.transcribe", return_value="some words") as transcribe, patch("pipeline.cleanup", return_value="Some words."):
            self.app.finish()
            self.settle()
        return transcribe

    def test_the_microphone_starts_at_once_and_the_senders_after_the_check(self):
        for streaming, senders in ((False, ["LiveWords", "AheadTranscriber", "Draft", "ContextTask"]),
                                   (True, ["LiveWords", "RealtimeSession", "ContextTask"])):
            with self.subTest(streaming=streaming):
                self.answer.clear()
                for sender in self.senders.values():
                    sender.reset_mock()
                self.app.settings.realtime_streaming = streaming
                began = app.time.perf_counter()
                self.app.start("toggle", HERE)
                self.assertLess(app.time.perf_counter() - began, .05)
                self.assertIsNotNone(self.app.recorder)
                self.app.pump()
                self.assertEqual(self.sent(), [])
                app.CONNECTIONS.warm.assert_not_called()
                self.checked()
                self.assertEqual(self.sent(), senders)
                self.app.cancel(quiet=True)
                app.CONNECTIONS.warm.reset_mock()

    def test_a_password_field_sends_nothing_and_forgets_the_audio(self):
        self.found = Snapshot(HERE, (1,), password=True)
        for moment in ("recording", "finished", "cancelled"):
            with self.subTest(moment=moment):
                self.answer.clear()
                self.app.runlog.put.reset_mock()
                self.app.settings.retain_audio = True
                self.app.start("toggle", HERE)
                recorder = self.app.recorder
                if moment == "recording":
                    self.checked()
                    self.assertEqual(self.notices()[-1], ("This is a password field", "Dictation is off here"))
                elif moment == "finished":
                    threading.Timer(.05, self.answer.set).start()
                    self.finish().assert_not_called()
                    self.assertEqual(self.app.runlog.put.call_args.args[0].audio, "")
                else:
                    self.app.cancel()
                    self.checked()
                self.assertEqual((recorder.chunks, self.app.recorder, self.app.waiting, self.sent(), self.typed), ([], None, None, [], []))

    def test_a_short_dictation_waits_for_the_check_and_keeps_its_context(self):
        self.app.start("toggle", HERE)
        threading.Timer(.05, self.answer.set).start()
        self.finish().assert_called_once()
        self.assertEqual((self.sent(), self.typed), (["ContextTask"], [("Some words.", HERE)]))

    def test_an_unchecked_field_sends_nothing_until_it_is_checked(self):
        self.app.settings.retain_audio = True
        self.app.start("toggle", HERE)
        self.finish().assert_not_called()
        self.assertEqual(self.notices()[-1], ("Couldn't check that field, but your words are safe", "Ctrl+Alt+V tries again"))
        self.assertEqual(self.app.runlog.put.call_args.args[0].audio, "")
        # Another field of the same window says nothing about the one that was spoken into, so only the user can tell.
        with patch.object(app, "capture", return_value=Snapshot(HERE, (55,), confirmed=True)) as look, \
                patch("pipeline.transcribe", return_value="some words") as transcribe, patch("pipeline.cleanup", return_value="Some words."):
            for answer, typed in ((False, []), (True, [("Some words.", HERE)])):
                with patch.object(app.messagebox, "askyesno", return_value=answer) as question:
                    self.app.paste_again()
                    self.settle()
                question.assert_called_once()
                self.assertEqual((transcribe.called, self.typed), (answer, typed))
        look.assert_not_called()

    def test_a_late_password_answer_still_forgets_a_kept_recording(self):
        self.found = Snapshot(HERE, (1,), password=True)
        self.app.start("toggle", HERE)
        self.finish().assert_not_called()
        kept = self.app.waiting
        self.checked()
        self.assertEqual((self.app.waiting, kept.recorder.chunks), (None, []))

    def test_the_live_words_switch_waits_for_the_check_too(self):
        self.app.live_switch, self.app.options = Value(False), {"live_words": Value()}
        self.app.save_now = lambda **changes: setattr(self.app, "settings", app.replace(self.app.settings, **changes))
        self.app.start("toggle", HERE)
        for on in (False, True):
            self.app.live_switch.set(on)
            self.app.switch_live_words()
        self.assertEqual(self.sent(), [])
        self.checked()
        self.senders["LiveWords"].assert_called_once()


class TalkAgainTests(Pressing):
    """A press while the last words are still being written starts the next recording, and both texts arrive in the order spoken."""

    def setUp(self):
        super().setUp()
        self.answer.set()
        self.down, self.timers, self.words = True, [], iter(("first", "second", "third"))
        self.app.settings = Settings(voice_profile=False, learn_corrections=False, alert_sounds=False, transcription_url="http://127.0.0.1:9/v1",
                                     cleanup_url="http://127.0.0.1:9/v1")
        self.app.shortcuts = {"hold": SimpleNamespace(key=1, pressed=lambda: self.down)}
        self.app.root.after.side_effect = lambda _delay, work, *arguments: self.timers.append((work, arguments))
        app.modifiers_released.side_effect = lambda: not self.down
        for patcher in (patch("pipeline.transcribe", side_effect=lambda *_, **__: next(self.words)), patch.object(app, "PASTE_SECONDS", 0),
                        patch("pipeline.cleanup", side_effect=lambda text, *_, **__: text.title() + ".")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_all(self, rounds=3):
        for _ in range(rounds):
            self.settle()
            timers, self.timers = self.timers, []
            for work, arguments in timers:
                work(*arguments)
        self.settle()

    def press(self):
        self.down = True
        self.app.messages.put(("hold", self.target))
        self.app.pump()
        return self.app.recorder

    def release(self):
        self.down = False
        self.app.pump()

    def overlap(self):
        """Say something, and press again before its text is there."""
        self.press()
        self.release()
        self.assertIsNotNone(self.press())
        self.run_all()
        self.assertEqual(self.typed, [])  # It waits for the keys.

    def test_both_texts_arrive_in_order_after_the_keys_are_released(self):
        self.overlap()
        self.run_all(40)  # However long the keys are held
        self.app.overlay.finish.assert_not_called()  # The notch belongs to the recording.
        self.assertEqual((self.typed, self.app.state), ([], "recording"))
        self.release()
        self.assertEqual(self.app.microphone.capture, None)
        self.run_all()
        self.assertEqual(self.typed, [("First.", HERE), ("Second.", HERE)])
        self.assertEqual((self.app.processing, self.app.queued, self.app.last_text, self.notices()), (False, None, "Second.", []))
        self.assertEqual([call.args[0].text for call in self.app.runlog.put.call_args_list], ["First.", "Second."])

    def test_each_text_keeps_its_own_target(self):
        self.press()
        self.release()
        self.target, self.found = ELSEWHERE, Snapshot(ELSEWHERE, (2,), confirmed=True)
        self.press()
        self.release()
        self.run_all()
        self.assertEqual(self.typed, [("Second.", ELSEWHERE)])
        self.assertEqual(self.notices()[0][0], "You switched windows")
        self.assertEqual([text for text, _ in self.app.history], ["Second.", "First."])

    def test_a_notice_never_promises_a_text_that_a_newer_one_replaces(self):
        pressed = threading.Event()
        self.addCleanup(pressed.set)

        def fail_first(*_, **__):
            word = next(self.words)
            if word == "first":
                pressed.wait(5)
                raise ProviderError("synthetic")
            return word
        self.press()
        self.release()
        self.target, self.found = ELSEWHERE, Snapshot(ELSEWHERE, (2,), confirmed=True)
        self.press()
        self.release()
        self.run_all()
        self.assertEqual(self.notices(), [("You switched windows", "Copy it from Notype")])
        self.app.overlay.notices.clear()
        self.words = iter(("first", "second"))
        with patch("pipeline.transcribe", side_effect=fail_first):
            self.press()
            self.release()
            self.press()
            pressed.set()
            self.run_all()
            self.release()
            self.run_all()
        self.assertEqual(self.notices()[0][1], "Retry from the tray menu")

    def test_a_text_for_another_app_waits_for_the_recording_and_the_next_finds_its_window(self):
        slack, back = (7, 7), []
        self.app.settings.voice_routing = True
        self.app.shortcuts, self.down = {}, False
        self.words = iter(("type hello there in slack", "second"))

        def go(_app):
            self.target = slack
            return slack

        def restore(window, _target):
            back.append(window)
            self.target = HERE
        with patch.object(app, "running_apps", return_value=[RunningApp("slack", 7)]), patch.object(app, "activate_app", side_effect=go) as opened, \
                patch.object(app, "restore_window", side_effect=restore):
            self.app.toggle(HERE)
            self.app.pump()
            self.app.toggle(HERE)
            self.app.toggle(HERE)
            self.run_all(10)
            opened.assert_not_called()
            self.assertIsNotNone(self.app.recorder)
            self.app.toggle(HERE)
            self.run_all(6)
        self.assertEqual((back, [target for _, target in self.typed]), ([HERE[0]], [slack, HERE]))

    def test_the_moment_before_a_modifier_press_counts_belongs_to_the_new_recording(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.app.shortcuts = {"hold": SimpleNamespace(key=0, pressed=lambda: self.down)}

        def start_second():
            self.press()
            timers, self.timers = self.timers, []
            for work, arguments in timers:
                work(*arguments)
            self.release()
            self.app.overlay.reset_mock()
            self.press()
            self.app.pending_start = "timer"  # As the window's own timer would be named
            self.assertIsNotNone(self.app.armed)
        with patch("pipeline.transcribe", side_effect=lambda *_, **__: gate.wait(5) and ""):
            start_second()
            self.app.cancel()  # Esc takes back the newest press only.
            self.assertEqual((self.app.armed, self.app.pending_start, self.app.processing), (None, None, True))
            self.app.overlay.reset_mock()
            self.press()
            gate.set()
            self.settle()
        self.app.overlay.finish.assert_not_called()
        self.app.overlay.hide.assert_not_called()

    def test_an_open_draft_never_replaces_a_dictation(self):
        with patch.object(app, "Preview") as preview, patch.object(app, "activate_window"):
            self.app.beside_overlay = None
            self.app.act(SimpleNamespace(kind="write", text="draft"), Snapshot(HERE))
            self.press()
            self.release()
            preview.call_args.args[4]("A draft.")
            self.run_all(8)
        self.assertEqual(self.typed, [("First.", HERE), ("A draft.", HERE)])

    def test_escape_cancels_the_newest_and_the_first_still_arrives(self):
        for queued in (False, True):
            with self.subTest(queued=queued):
                self.typed.clear()
                self.words = iter(("first", "second"))
                self.overlap()
                if queued:
                    self.release()
                self.app.messages.put(("cancel", None))
                self.app.pump()
                self.assertEqual((self.app.recorder, self.app.queued, self.app.processing), (None, None, True))
                self.down = False
                self.run_all()
                self.assertEqual(self.typed, [("First.", HERE)])
                self.app.paste_again()  # As the notice said, this brings the cancelled one back.
                self.run_all()
                self.assertEqual(self.typed, [("First.", HERE), ("Second.", HERE)])

    def test_when_the_first_fails_both_recordings_are_kept(self):
        with patch("pipeline.transcribe", side_effect=ProviderError("synthetic outage")):
            self.press()
            self.release()
            self.press()
            self.run_all()
            self.release()
            self.run_all()
        self.assertEqual(self.typed, [])
        self.app.waiting.older.kept_at -= app.KEEP_SECONDS + 1
        older = self.app.waiting.older
        self.app.pump()
        self.assertIsNone(self.app.waiting.older)  # Each is kept for ten minutes, no longer.
        self.app.waiting.older = older
        older.kept_at += app.KEEP_SECONDS + 1
        for count in (1, 2):
            self.app.retry_waiting()
            self.run_all()
            self.assertEqual(len(self.typed), count)
        self.assertIsNone(self.app.waiting)

    def test_a_press_that_cannot_follow_gets_a_notice_and_the_first_text_still_arrives(self):
        for change in ("third", "original field"):
            with self.subTest(change=change):
                self.typed.clear()
                self.words = iter(("first", "second"))
                self.app.settings.original_field = change == "original field"
                self.press()
                self.release()
                if change == "third":
                    self.press()
                    self.release()
                self.app.overlay.notices.clear()
                self.assertIsNone(self.press())
                self.assertEqual(self.notices(), [("Still writing your last words", "Talk again in a moment")])
                self.run_all(40)
                self.assertEqual(self.typed, [])
                self.down = False
                self.run_all()
                self.assertEqual([text for text, _ in self.typed], ["First.", "Second."][:2 if change == "third" else 1])

    def test_the_second_text_gives_the_app_time_to_read_the_first(self):
        self.overlap()
        with patch.object(app, "PASTE_SECONDS", 60):
            self.release()
            self.run_all()
            self.assertEqual(self.typed, [("First.", HERE)])
        self.run_all()
        self.assertEqual(self.typed, [("First.", HERE), ("Second.", HERE)])


class AdministratorTests(Harness):
    NOTICE = ("This app runs as administrator", "Notype can't type there")

    def setUp(self):
        super().setUp()
        app.runs_elevated.side_effect = lambda target: target == ELSEWHERE

    def test_the_user_hears_it_before_speaking(self):
        self.target, self.app.shortcuts = ELSEWHERE, {}
        with patch.object(self.app.microphone, "start") as start:
            for press in (self.app.hold, self.app.toggle, self.app.ask, lambda target: self.app.rewrite(0, target)):
                self.app.overlay.notices.clear()
                press(ELSEWHERE)
                self.assertEqual(self.notices(), [self.NOTICE])
        start.assert_not_called()
        app.runs_elevated.side_effect = lambda _target: None  # Unknown is treated as normal.
        with patch.object(self.app, "start") as begun:
            self.app.toggle(HERE)
        begun.assert_called_once()

    def test_text_is_kept_and_never_reported_as_inserted(self):
        self.target, self.app.last_text = ELSEWHERE, "Some words."
        with patch.object(app, "press_enter") as enter:
            self.app.paste_again()
            self.app.processing = True
            self.app.insert(Result("", "", Snapshot(), submit=True))
            self.app.processing = True
            self.app.insert(Result("More words.", "", Snapshot(), submit=True))
        enter.assert_not_called()
        self.assertEqual((self.typed, self.app.last_text, self.app.processing), ([], "Some words.", False))
        self.assertEqual(self.notices()[0], (self.NOTICE[0], "Copy it from the tray menu"))
        self.assertIn("Copy latest transcript", self.app.detail.set.call_args.args[0])
        self.assertNotIn(True, [call.args[0] for call in self.app.overlay.finish.call_args_list])
        self.app.messages.put(("copy_latest", None))
        self.app.pump()
        self.app.root.clipboard_append.assert_called_with("Some words.")
        self.target = HERE
        self.app.paste_again()
        self.assertEqual(self.typed, [("Some words.", HERE)])


class SlowAppTests(Harness):
    """A program that does not respond must never freeze Notype, and text goes only where nothing can have changed."""

    def setUp(self):
        super().setUp()
        self.answer = threading.Event()
        self.addCleanup(self.answer.set)
        app.insertion_target.side_effect = lambda *_: self.answer.wait(5) and self.target
        patcher = patch.object(app, "GLANCE", .03)
        patcher.start()
        self.addCleanup(patcher.stop)

    def dictate(self, submit=False, **snapshot):
        self.record()
        self.app.session.snapshot = Snapshot(HERE, (1,), **{"title": "Untitled", "confirmed": True, "native": object(), **snapshot})
        self.app.settings.press_enter = submit
        longest = [0]
        with patch("pipeline.transcribe", return_value="some words" + " press enter" * submit), \
                patch("pipeline.cleanup", return_value="Some words."), patch.object(app, "press_enter") as enter:
            self.app.finish()
            began = app.time.perf_counter()
            self.settle()
            longest.append(app.time.perf_counter() - began)
            while self.app.processing:  # What the window's own timer would do
                call = self.app.root.after.call_args.args
                began = app.time.perf_counter()
                call[1](*call[2:])
                longest.append(app.time.perf_counter() - began)
                app.time.sleep(.02)
        self.assertLess(max(longest), .25)
        enter.assert_not_called()

    def test_text_is_inserted_only_when_nothing_changed_and_the_field_was_checked(self):
        with patch.object(app, "PLACE_SECONDS", .6):
            self.dictate()
            self.assertEqual(self.typed, [("Some words.", HERE)])
            self.dictate(submit=True)
            self.assertEqual(len(self.typed), 2)
            self.assertIn("Enter was not sent", self.app.detail.set.call_args.args[0])
            self.typed.clear()
            for changed in ({"confirmed": False}, {"title": "Another conversation"}, {"native": None}):
                self.dictate(**changed)
                self.assertEqual((self.typed, self.app.last_text), ([], "Some words."))
                self.assertEqual(self.notices()[-1], ("The app isn't responding", "Ctrl+Alt+V inserts it here"))
            self.target = ELSEWHERE
            app.strayed.side_effect = lambda _: self.answer.wait(5)
            self.dictate()
            self.assertEqual(self.typed, [])

    def test_a_slow_app_still_gets_text_that_is_pasted_again(self):
        self.app.last_text = "Some words."
        threading.Timer(.6, self.answer.set).start()
        self.app.paste_again()
        self.assertEqual(self.typed, [])
        deadline = app.time.monotonic() + 5
        while self.app.processing and app.time.monotonic() < deadline:
            call = self.app.root.after.call_args.args
            app.time.sleep(.04)
            call[1](*call[2:])
        self.assertEqual(self.typed, [("Some words.", HERE)])


class RewriteTests(Harness):
    def rewrite(self, answer, selected="um the the plan", **window):
        with patch.object(app, "capture", return_value=Snapshot(HERE, (1,), selected=selected)), \
                patch.object(app, "window_metadata", return_value=("notepad", "x")) if not window else patch.object(
                    app, "window_metadata", return_value=(window["app"], "x")), \
                patch("pipeline.cleanup", side_effect=[answer] * 2) as cleanup, patch.object(app, "Changes") as changes:
            self.app.rewrite(0, HERE)
            self.settle()
        return cleanup, changes

    def test_the_selection_is_replaced_and_can_be_undone(self):
        cleanup, changes = self.rewrite("The plan")
        self.assertEqual(cleanup.call_args.kwargs["selection"], "um the the plan")
        self.assertEqual(self.typed, [("The plan", HERE)])
        self.assertEqual(changes.call_args.args[1:4], ("Tighten", "um the the plan", "The plan"))
        self.assertEqual((self.app.inserted.other, self.app.processing), ("um the the plan", False))

    def test_a_failed_or_empty_rewrite_leaves_the_selection_alone(self):
        for answer in (ProviderError("synthetic outage"), "", "um the the plan"):
            _, changes = self.rewrite(answer)
            changes.assert_not_called()
        self.assertEqual((self.typed, self.app.processing), ([], False))
        self.assertEqual(self.notices()[-1][0], "Your text is unchanged")
        self.rewrite(network_block(BASE_URL))
        self.assertEqual(self.notices()[-1], ("Your text is unchanged", "Groq blocks this network"))

    def test_nothing_is_sent_without_a_selection_or_in_a_terminal(self):
        for cleanup, _ in (self.rewrite("x", selected=""), self.rewrite("x", app="WindowsTerminal")):
            cleanup.assert_not_called()
        self.assertFalse(self.app.processing)

    def test_esc_stops_a_rewrite(self):
        with patch.object(app, "capture", return_value=Snapshot(HERE, (1,), selected="old")), \
                patch("pipeline.cleanup", return_value="new"):
            self.app.rewrite(0, HERE)
            self.app.cancel()
            self.settle()
        self.assertEqual(self.typed, [])


class UndoTests(Harness):
    def setUp(self):
        super().setUp()
        self.field, self.selected = "", []
        for patcher in (patch.object(app, "native_field", return_value=None),
                        patch.object(app, "select_text", side_effect=self.select)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def select(self, target, text):
        self.selected.append(text)
        return self.field == text

    def dictate(self):
        self.record()
        with patch("pipeline.transcribe", return_value="um send it on friday"), \
                patch("pipeline.cleanup", return_value="Send it on Friday."):
            self.app.finish()
            self.settle()
        self.field = self.typed[-1][0]

    def test_undo_swaps_to_the_spoken_words_and_back(self):
        self.dictate()
        for expected in ("um send it on friday", "Send it on Friday.", "um send it on friday"):
            self.app.undo_cleanup()
            self.assertEqual(self.typed[-1], (expected, HERE))
            self.field = expected

    def test_changed_text_is_never_touched_and_the_original_is_copied(self):
        self.dictate()
        self.field = "Send it on Friday. And more"
        self.app.undo_cleanup()
        self.assertEqual(len(self.typed), 1)
        self.app.root.clipboard_append.assert_called_with("um send it on friday")
        self.assertIn("Copied", self.notices()[-1][1])

    def test_undo_in_another_window_or_a_terminal_only_copies(self):
        self.dictate()
        self.target = ELSEWHERE
        self.app.undo_cleanup()
        self.target = HERE
        with patch.object(app, "window_metadata", return_value=("WindowsTerminal", "Synthetic")):
            self.app.undo_cleanup()
        self.assertEqual((len(self.typed), self.selected), (1, []))

    def test_times_for_the_comparison_hold_no_words(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "times.txt"
            self.dictate()
            self.assertFalse(path.exists())
            with patch.dict("os.environ", {"NOTYPE_BENCH_TIMES": str(path)}):
                self.dictate()
            self.assertRegex(path.read_text(), r"^\d+\.\d{3}\n$")

    def test_nothing_to_undo(self):
        self.app.undo_cleanup()
        self.assertEqual(self.notices()[-1][0], "Nothing to undo")


if __name__ == "__main__":
    unittest.main()
