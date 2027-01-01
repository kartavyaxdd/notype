"""What the overlay says while processing takes long, and the color and room each outcome gets."""

from types import SimpleNamespace
import unittest
from unittest.mock import patch

import overlay
from settings import Settings
import theme

STYLES = ("Notch", "Pill", "Compact")
LONG = (("Groq blocks this network. Turn off any VPN", "Ctrl+Alt+V tries again"),
        ("This app runs as administrator", "Ctrl+Alt+V inserts it here"))


def contrast(first, second):
    def light(color):
        parts = [value / 255 for value in bytes.fromhex(color[1:])]
        parts = [value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4 for value in parts]
        return .2126 * parts[0] + .7152 * parts[1] + .0722 * parts[2]
    high, low = sorted((light(first), light(second)), reverse=True)
    return (high + .05) / (low + .05)


class OverlayCase(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        for change in (patch.object(overlay, "time", SimpleNamespace(monotonic=lambda: self.now)),
                       patch.object(theme, "motion_enabled", return_value=False)):
            change.start()
            self.addCleanup(change.stop)
        self.overlay = overlay.RecordingOverlay(None)
        self.addCleanup(self.overlay.close)
        if not self.overlay.handle:
            self.skipTest("No interactive window station")
        self.overlay.paint = lambda *_: None  # Nothing appears on the screen of whoever runs the tests.

    def later(self, seconds):
        self.now += seconds
        self.overlay.tick()

    def written(self):
        """Every text of the next frame, with its color and how far it reaches from the middle."""
        drawn = []
        with patch.object(overlay, "write", lambda image, x, y, text, font, fill, anchor="mm": drawn.append((text, fill, font.getlength(text)))):
            self.overlay.render(self.now)
        return drawn

    def texts(self):
        return [text for text, *_ in self.written()]


class SlowProcessingTests(OverlayCase):
    def begin(self, style="Notch"):
        self.overlay.show(None, Settings(overlay_style=style))
        self.later(0)
        self.overlay.process()
        self.later(.01)

    def test_a_long_wait_says_the_words_are_safe_in_every_style(self):
        for style in STYLES:
            with self.subTest(style=style):
                self.begin(style)
                self.later(2.9)
                self.assertEqual(self.texts(), [])
                self.later(1.2)
                self.assertEqual(self.texts(), ["Still working. Your words are safe."])
                room = (self.overlay.width - 2 * self.overlay.MARGIN * overlay.scale()) * self.overlay.sampling
                self.assertLess(self.written()[0][2], room)

    def test_a_press_that_has_to_wait_is_answered_at_once(self):
        settings = Settings()
        self.overlay.show(None, settings, "processing")
        self.overlay.notice("Still writing your last words", "Talk again in a moment", None, settings, None, True)
        self.assertEqual((self.overlay.slow, self.overlay.phase, self.overlay.notices), ("Still writing your last words", "processing", []))
        self.overlay.show(None, settings)  # While someone speaks it waits, as any other notice.
        self.overlay.notice("Still writing your last words", "Talk again in a moment", None, settings, None, True)
        self.assertEqual((self.overlay.slow, len(self.overlay.notices)), ("", 1))

    def test_the_message_leaves_with_every_outcome(self):
        for change in (self.overlay.finish, lambda: self.overlay.finish(False, "No speech"), self.overlay.hide,
                       lambda: self.overlay.show(None, Settings()), lambda: self.overlay.show(None, Settings(), "processing")):
            self.begin()
            self.later(5)
            self.assertTrue(self.overlay.slow)
            change()
            self.assertEqual((self.overlay.slow, self.overlay.tall), ("", self.overlay.base))
            self.later(.1)
            self.assertNotIn(self.overlay.PATIENCE, self.texts() if self.overlay.visible else [])
            self.overlay.remove()

    def test_only_processing_is_timed_and_each_one_starts_again(self):
        self.overlay.show(None, Settings())
        self.later(30)
        self.assertFalse(self.overlay.slow)  # A long recording is not a long wait.
        self.overlay.process()
        self.later(3)
        self.overlay.show(None, Settings())
        self.overlay.process()
        self.later(3)
        self.assertFalse(self.overlay.slow)
        self.later(1.1)
        self.assertTrue(self.overlay.slow)


class OutcomeTests(OverlayCase):
    def notice(self, title, text, *good, style="Notch"):
        self.overlay.remove()
        self.overlay.notice(title, text, None, Settings(overlay_style=style), *good)
        self.later(1)
        return self.written()

    def test_what_needs_the_user_is_amber_and_good_news_is_mint(self):
        for title, text in (("Not inserted", "Ctrl+Alt+V inserts it here"), ("You switched windows", "Ctrl+Alt+V inserts it here"), *LONG):
            self.assertEqual(self.notice(title, text)[0][:2], (title, self.overlay.AMBER))
        for title, text in (("New word added to vocabulary", "Wrenlow"), ("Cancelled", "Ctrl+Alt+V brings it back"),
                            ("The original text", "Copied. Press Ctrl+V to paste")):
            self.assertEqual(self.notice(title, text)[0][:2], (title, self.overlay.MINT))
        self.assertEqual(self.notice("Anything", "else", True)[0][1], self.overlay.MINT)
        self.assertEqual(self.notice("Cancelled", "but badly", False)[0][1], self.overlay.AMBER)

    def test_a_failure_is_amber_and_fits(self):
        self.overlay.show(None, Settings())
        self.overlay.finish(False, "A failure with rather more words than usual")
        self.later(1)
        (_text, color, width), = self.written()
        self.assertEqual(color, self.overlay.AMBER)
        self.assertLess(width, self.overlay.wide.value * overlay.scale() * self.overlay.sampling)

    def test_amber_is_readable_and_unlike_mint(self):
        for face in ("#000000", "#1f1e1b"):
            self.assertGreater(contrast(self.overlay.AMBER, face), 7)
        red, green, _blue = bytes.fromhex(self.overlay.AMBER[1:])
        self.assertGreater(red, green)
        self.assertNotEqual(self.overlay.AMBER, self.overlay.MINT)

    def test_long_titles_are_whole_and_inside_the_shape_in_every_style(self):
        for style in STYLES:
            for title, text in LONG:
                with self.subTest(style=style, title=title):
                    drawn = self.notice(title, text, style=style)
                    self.assertEqual([line[0] for line in drawn], [title, text])
                    inside = (self.overlay.wide.value - 40) * overlay.scale() * self.overlay.sampling
                    self.assertTrue(all(width <= inside for *_, width in drawn))
                    self.assertGreaterEqual(self.overlay.width, self.overlay.wide.value * overlay.scale())

    def test_a_shortcut_with_many_keys_is_not_cut_but_a_notice_has_a_greatest_width(self):
        self.assertEqual(self.notice("Cancelled", "Ctrl+Shift+Alt+Space brings it back")[1][0], "Ctrl+Shift+Alt+Space brings it back")
        title = self.notice("Name " * 40, "Select some text first")[0][0]
        self.assertTrue(title.startswith("Name Name") and title.endswith("…"))
        self.assertLessEqual(self.overlay.wide.value, self.overlay.WIDEST)

    def test_letters_are_heavier_than_the_thinnest_figtree(self):
        zoom = overlay.scale() * self.overlay.sampling
        for font, size in ((self.overlay.font, 13), (self.overlay.medium, 14), (self.overlay.large, 17)):
            self.assertGreater(font.getlength("Not inserted"), overlay.typeface(round(size * zoom), 300).getlength("Not inserted"))

    def test_notices_and_the_slow_message_never_take_focus(self):
        styles = overlay.user32.GetWindowLongW(self.overlay.handle, -20)
        self.assertTrue(styles & 0x08000000 and styles & 0x20)  # WS_EX_NOACTIVATE and WS_EX_TRANSPARENT
        self.notice(*LONG[0])
        self.overlay.show(None, Settings(), "processing")
        self.later(5)
        self.assertNotEqual(overlay.user32.GetForegroundWindow(), self.overlay.handle)


if __name__ == "__main__":
    unittest.main()
