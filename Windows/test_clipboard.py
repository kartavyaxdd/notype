import unittest
from unittest.mock import Mock, patch

import clipboard
from clipboard import Clipboard


DICTATED = "dictated".encode("utf-16-le")


class ClipboardTests(unittest.TestCase):
    """The user's own clipboard must survive a paste. Windows is replaced, so the real clipboard is never touched."""

    def setUp(self):
        self.number, self.written, self.now, self.free_at = 98, {}, 0.0, 0.0
        windows = Mock()
        windows.GetClipboardSequenceNumber.side_effect = lambda: self.number
        windows.EmptyClipboard.side_effect = self.empty
        windows.OpenClipboard.side_effect = self.open
        windows.RegisterClipboardFormatW.side_effect = {"CanIncludeInClipboardHistory": 501, "CanUploadToCloudClipboard": 502}.get
        self.time = Mock(monotonic=lambda: self.now, sleep=self.wait)
        for change in (patch.object(clipboard, "user32", windows), patch.object(clipboard, "time", self.time),
                       patch.object(clipboard, "focused_target", return_value=(1, 2)),
                       patch.object(clipboard, "modifiers_released", return_value=True),
                       patch.object(clipboard, "paste_keys", return_value=True),
                       patch.object(clipboard, "write_data", side_effect=self.written.__setitem__),
                       patch.object(clipboard, "saved", return_value={13: b"mine", 49: b"<b>mine</b>"})):
            change.start()
            self.addCleanup(change.stop)
        self.timers, self.errors = {}, []
        root = Mock()
        root.after.side_effect = self.after
        root.after_cancel.side_effect = lambda name: self.timers.pop(name, None)  # Tk accepts a finished timer too.
        self.clipboard = Clipboard(root, self.errors.append)

    def empty(self):
        self.written.clear()
        self.number += 1
        return True

    def open(self, _owner):
        return self.now >= self.free_at

    def wait(self, seconds):
        self.now += seconds

    def after(self, delay, call):
        name = object()
        self.timers[name] = self.now + delay / 1000, call
        return name

    def pass_time(self, seconds):
        """Run the interface's timers that fall within this time."""
        end = self.now + seconds
        while due := sorted(((when, name) for name, (when, _) in self.timers.items() if when <= end), key=lambda timer: timer[0]):
            self.now = max(self.now, due[0][0])
            self.timers.pop(due[0][1])[1]()
        self.now = end

    def paste(self, text="dictated", **options):
        return self.clipboard.paste(text, (1, 2), **options)

    def text(self):
        return self.written.get(13, b"").removesuffix(b"\0\0")

    def copy(self, data):
        """The user copies something else."""
        self.empty()
        self.written[13] = data

    def test_everything_the_user_copied_comes_back(self):
        self.clipboard.remember()
        self.assertTrue(self.clipboard.stage("dictated"))
        clipboard.saved.assert_called_once()  # Copied ahead of time, not while the user waits.
        self.assertEqual(self.written[13], "dictated".encode("utf-16-le") + b"\0\0")
        self.clipboard.restore()
        self.assertEqual({key: self.written[key] for key in (13, 49)}, {13: b"mine", 49: b"<b>mine</b>"})

    def test_a_copy_made_since_is_read_again(self):
        self.clipboard.remember()
        self.number += 1
        self.assertTrue(self.clipboard.stage("dictated"))
        self.assertEqual(clipboard.saved.call_count, 2)

    def test_a_clipboard_that_cannot_be_kept_is_left_alone(self):
        clipboard.saved.return_value = None
        self.assertFalse(self.clipboard.stage("dictated"))
        self.assertEqual(self.written, {})

    def test_does_not_restore_over_new_copy(self):
        self.clipboard.stage("dictated")
        self.number += 1
        self.written.clear()
        self.clipboard.restore()
        self.assertEqual((self.written, self.clipboard.pending), ({}, None))

    def test_an_app_that_reads_late_still_gets_the_dictation(self):
        self.assertTrue(self.paste())
        self.pass_time(1.2)
        self.assertEqual(self.text(), DICTATED)
        self.pass_time(.5)
        self.assertEqual((self.text(), self.timers), (b"mine", {}))

    def test_a_busy_clipboard_delays_the_paste_instead_of_losing_it(self):
        self.free_at = .03
        self.assertTrue(self.paste("one\ntwo"))
        self.assertLess(self.now, .05)
        self.assertEqual(self.text(), "one\ntwo".encode("utf-16-le"))

    def test_a_clipboard_too_busy_to_copy_ahead_is_read_when_pasting(self):
        clipboard.saved.return_value = False
        self.clipboard.remember()
        clipboard.saved.return_value = {13: b"mine"}
        self.assertTrue(self.paste())
        self.pass_time(2)
        self.assertEqual(self.text(), b"mine")

    def test_copying_ahead_and_pasting_cannot_open_the_clipboard_together(self):
        self.clipboard.remember()
        self.number += 1
        self.paste()
        ahead, pasting = (call.args[1:] for call in clipboard.saved.call_args_list)
        self.assertEqual((ahead, pasting), ((), (self.clipboard.owner,)))

    def test_a_clipboard_that_cannot_be_copied_is_tried_only_once(self):
        clipboard.saved.return_value = None
        self.clipboard.remember()
        self.assertFalse(self.paste())
        clipboard.saved.assert_called_once()

    def test_a_clipboard_that_stays_busy_gives_up_soon(self):
        self.free_at = 60
        self.assertFalse(self.paste())
        self.assertLess(self.now, .35)
        self.assertEqual((self.written, self.timers), ({}, {}))

    def test_what_was_copied_while_the_paste_waited_is_what_comes_back(self):
        self.clipboard.remember()
        self.free_at = .03

        def wait(seconds):
            self.now += seconds
            if self.now >= .03 and self.written == {}:
                self.copy(b"newer")
                clipboard.saved.return_value = {13: b"newer"}
        self.time.sleep = wait
        self.assertTrue(self.paste())
        self.assertEqual(self.text(), DICTATED)
        self.pass_time(2)
        self.assertEqual(self.text(), b"newer")

    def test_a_busy_restore_tries_again_without_blocking_the_interface(self):
        self.paste()
        self.free_at = 1.53
        self.time.sleep = Mock(side_effect=AssertionError("The interface thread must not wait."))
        self.pass_time(1.6)
        self.assertEqual((self.text(), self.clipboard.pending, self.errors), (b"mine", None, []))

    def test_a_long_busy_restore_says_so_once_and_still_succeeds(self):
        self.paste()
        self.free_at = 20
        self.pass_time(19)
        self.assertEqual((self.text(), len(self.errors)), (DICTATED, 1))
        self.pass_time(3)
        self.assertEqual((self.text(), self.clipboard.pending, self.timers), (b"mine", None, {}))

    def test_a_restore_that_fails_halfway_is_repeated(self):
        self.paste()
        with patch.object(clipboard, "write_data", side_effect=OSError):
            self.pass_time(1.51)
        self.assertIsNotNone(self.clipboard.pending)
        self.pass_time(.1)
        self.assertEqual((self.text(), self.clipboard.pending), (b"mine", None))

    def test_a_new_copy_wins_while_the_restore_waits(self):
        self.paste()
        self.free_at = 1.55
        self.pass_time(1.52)
        self.copy(b"newer")
        self.pass_time(2)
        self.assertEqual((self.text(), self.clipboard.pending, self.timers), (b"newer", None, {}))

    def test_two_pastes_end_with_the_original_clipboard(self):
        self.paste("first")
        self.pass_time(1)
        clipboard.saved.return_value = {13: b"first"}  # What a fresh copy would find now.
        self.clipboard.remember()
        self.paste("second")
        self.pass_time(1)
        self.assertEqual(self.text(), "second".encode("utf-16-le"))
        self.pass_time(1)
        self.assertEqual((self.text(), self.timers), (b"mine", {}))

    def test_a_second_paste_that_finds_the_clipboard_busy_keeps_the_first_restore(self):
        self.paste("first")
        self.free_at = 1
        self.assertFalse(self.paste("second"))
        self.pass_time(1)
        self.assertEqual(self.text(), "first".encode("utf-16-le"))  # The first app still has its full time to read.
        self.pass_time(1)
        self.assertEqual((self.text(), self.clipboard.pending), (b"mine", None))

    def test_keys_that_could_not_be_sent_put_the_clipboard_back_at_once(self):
        clipboard.paste_keys.return_value = False
        self.assertFalse(self.paste())
        self.assertEqual((self.text(), self.clipboard.pending, self.timers), (b"mine", None, {}))

    def test_an_unpreserved_paste_is_not_undone_by_an_earlier_one(self):
        self.paste("first")
        self.paste("second", preserve=False)
        self.pass_time(3)
        self.assertEqual((self.text(), self.timers), ("second".encode("utf-16-le"), {}))

    def test_quitting_restores_at_once_even_when_busy(self):
        self.paste()
        self.free_at = .03
        self.clipboard.close()
        self.assertEqual((self.text(), self.clipboard.pending, self.timers), (b"mine", None, {}))

    def test_clipboard_history_skips_the_dictation_and_the_restored_copy(self):
        self.paste()
        self.assertEqual((self.written[501], self.written[502]), (bytes(4), bytes(4)))
        self.pass_time(2)
        self.assertEqual((self.written[501], self.written[502]), (bytes(4), bytes(4)))
        self.paste(history=True)
        self.assertEqual(self.written[501], b"\1\0\0\0")


if __name__ == "__main__":
    unittest.main()
