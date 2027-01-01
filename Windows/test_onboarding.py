"""The five setup steps with a synthetic app: no microphone, provider, credentials or global shortcuts."""

from dataclasses import fields, replace
import queue
from types import SimpleNamespace
import time
import tkinter as tk
import unittest
from unittest.mock import MagicMock, patch

from PIL import Image

import onboarding
from onboarding import STEPS, Onboarding
from provider import ProviderError, network_block
from settings import Settings
import theme


class SyntheticApp:
    def __init__(self, root, settings, key="synthetic"):
        self.root, self.settings = root, settings
        self.options = {item.name: (tk.BooleanVar if isinstance(getattr(settings, item.name), bool) else tk.StringVar)(
            root, getattr(settings, item.name)) for item in fields(Settings) if isinstance(getattr(settings, item.name), (bool, str))}
        self.keys = [tk.StringVar(root, key)]
        self.typewriter = SimpleNamespace(capsule_image=lambda: Image.new("RGBA", (40, 20)), rail_image=lambda width, _ground: Image.new("RGB", (width, 20)))
        self.messages, self.shortcuts, self.hotkey = queue.Queue(), {}, MagicMock()
        self.microphone, self.recorder, self.processing, self.setup_testing, self.state = MagicMock(), None, False, None, "ready"
        self.saves, self.saving, self.show, self.record_shortcut = 0, True, MagicMock(), MagicMock()

    def microphone_names(self):
        return ["Synthetic Mic"]

    def save(self):
        if not self.saving:
            return None
        self.saves += 1
        self.settings = replace(self.settings, **{name: variable.get() for name, variable in self.options.items()})
        return True


class OnboardingTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("No desktop")
        self.root.withdraw()  # The setup window belongs to this one, so it stays hidden too.
        self.addCleanup(self.close)
        theme.apply(self.root)
        self.hotkeys = []
        for change in (patch.object(onboarding, "Hotkey", side_effect=lambda *_: self.hotkeys.append(MagicMock()) or self.hotkeys[-1]),
                       patch.object(onboarding, "get_shortcuts", return_value={"hold": 1}), patch.object(onboarding, "messagebox"),
                       patch.object(theme, "motion_enabled", return_value=False),
                       patch.object(onboarding, "models", side_effect=AssertionError("no provider call was asked for"))):
            change.start()
            self.addCleanup(change.stop)

    def close(self):
        for timer in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.tk.call("after", "cancel", timer)
        self.root.destroy()

    def open(self, settings=None, **options):
        self.app = SyntheticApp(self.root, settings or Settings(), **options)
        self.setup = Onboarding(self.app)
        self.setup.window.withdraw()
        return self.setup

    def reach(self, name):
        while STEPS[self.setup.step] != name:
            self.setup.next()

    def words(self, widget=None):
        """Everything written on the current step."""
        widget = widget or self.setup.content
        found = [str(widget.cget("text"))] if "text" in tk.Misc.keys(widget) else []
        if isinstance(widget, tk.Canvas):
            found += [widget.itemcget(item, "text") for item in widget.find_all() if widget.type(item) == "text"]
        for child in widget.winfo_children():
            found += self.words(child)
        return found

    def test_each_of_the_five_steps_shows_what_it_is_for(self):
        self.assertEqual(STEPS, ("Your key", "Microphone", "Shortcut", "Try it", "Ready"))
        setup = self.open()
        for name, expected in zip(STEPS, (("Speech API key", "Remember API keys", "Check the key"), ("Input device", "Test microphone"),
                                          ("Hold to talk", "Tap to toggle"), ("Say a short sentence. Your words appear here.",),
                                          ("Hold to talk", "Tap to toggle", "Paste again"))):
            with self.subTest(step=name):
                self.assertEqual(STEPS[setup.step], name)
                shown = self.words()
                for text in expected:
                    self.assertIn(text, shown)
                self.assertEqual(setup.next_button.cget("text"), "Finish" if name == "Ready" else "Continue")
                self.assertEqual(str(setup.back_button.cget("state")), "disabled" if name == "Your key" else "normal")
            setup.next()
        self.assertTrue(setup.closed)
        self.app.show.assert_called_once()

    def test_the_test_is_live_on_arrival_from_both_sides_and_off_after_leaving(self):
        setup = self.open()
        for leave, arrive in ((setup.next, setup.back), (setup.back, setup.next)):
            self.reach("Try it")
            self.assertIs(self.app.setup_testing, setup.test_result)
            self.assertIs(self.app.hotkey, self.hotkeys[-1])
            leave()
            self.assertIsNone(self.app.setup_testing)
            self.hotkeys[-1].close.assert_called()
            arrive()
            self.assertEqual(STEPS[setup.step], "Try it")
            self.assertIs(self.app.setup_testing, setup.test_result)
        setup.finish()
        self.assertIsNone(self.app.setup_testing)

    def test_drawing_the_steps_saves_nothing_and_registers_nothing(self):
        """The packaged self-test draws every step with empty keys. Saving those would delete the user's own."""
        setup = self.open()
        for step in range(len(STEPS)):
            setup.step = step
            setup.render()
        self.assertEqual((self.app.saves, self.hotkeys, self.app.setup_testing), (0, [], None))

    def test_settings_that_cannot_be_saved_keep_the_user_where_they_can_be_corrected(self):
        setup = self.open()
        self.reach("Shortcut")
        self.app.saving = False
        setup.next()
        self.assertEqual((STEPS[setup.step], self.app.setup_testing), ("Shortcut", None))

    def test_the_step_cannot_be_left_during_a_test_recording(self):
        setup = self.open()
        self.reach("Try it")
        self.app.recorder = SimpleNamespace(level=.5)
        for leave in (setup.next, setup.back, setup.finish):
            leave()
            self.assertEqual((STEPS[setup.step], setup.closed), ("Try it", False))
        self.assertIs(self.app.setup_testing, setup.test_result)
        self.app.recorder = None

    def test_without_a_key_or_a_shortcut_the_step_says_what_is_missing(self):
        for settings, key, words in ((Settings(), "", "Add your key"), (Settings(hold="Disabled", toggle="Disabled"), "synthetic", "Both shortcuts are off")):
            setup = self.open(settings, key=key)
            self.reach("Try it")
            self.assertIn(words, setup.test_result.get())
            self.assertIsNone(self.app.setup_testing)
            setup.finish()

    def test_finishing_or_skipping_changes_nothing_but_that_setup_is_done(self):
        for skip_at in (*STEPS, None):
            with self.subTest(skip_at=skip_at):
                setup = self.open()
                self.reach(skip_at or "Ready")
                setup.finish() if skip_at else setup.next()
                self.assertTrue(setup.closed)
                self.assertEqual(self.app.settings, Settings(completed_setup=True))
                self.assertIsNone(self.app.setup_testing)
                self.assertIs(self.app.hotkey, self.hotkeys[-1])
        off = Settings()
        self.assertFalse(off.context or off.vision_context or off.desktop_fallback or off.edit_mode or off.launch_at_login
                         or off.double_tap or off.original_field or off.calendar)

    def test_the_buttons_can_be_reached_and_pressed_with_the_keyboard(self):
        setup = self.open()
        skip = next(child for child in setup.next_button.master.winfo_children() if child.cget("text") == "Skip setup")
        for button in (skip, setup.next_button, setup.back_button):
            self.assertNotEqual(str(button.cget("takefocus")), "0")
            self.assertIn("<Key-space>", button.bind_class("TButton"))
        setup.next_button.invoke()
        setup.back_button.invoke()
        self.assertEqual(setup.step, 0)
        skip.invoke()
        self.assertTrue(setup.closed)

    def check(self, **models):
        setup = self.open()
        with patch.object(onboarding, "models", **models):
            setup.validate_key()
            end = time.monotonic() + 5
            while setup.validation.cget("text") == "Checking…" and time.monotonic() < end:
                self.root.update()
                time.sleep(.01)
        return setup.validation.cget("text")

    def test_the_key_check_names_a_network_block_and_nothing_else(self):
        block = network_block("https://api.groq.com/openai/v1")
        self.assertEqual(self.check(side_effect=block), str(block))
        self.assertIn("VPN", str(block))
        for error in (ProviderError("private detail", 401), ValueError("private detail")):
            self.assertEqual(self.check(side_effect=error), "Could not validate the provider. Check the API key and URL.")
        self.assertEqual(self.check(return_value=["synthetic"]), "The key works.")


if __name__ == "__main__":
    unittest.main()
