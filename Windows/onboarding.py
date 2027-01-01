"""First-run setup: a key, a microphone, a shortcut, and a first dictation. Everything else waits in Settings."""

import os
import queue
import threading
import tkinter as tk
from tkinter import ttk, messagebox
from tkinter.font import Font
import webbrowser

from PIL import ImageTk
import sounddevice as sd

from flow import Flow
from provider import ProviderError, models
import theme
from theme import INK, NIGHT, NIGHT_LINE, NIGHT_SOFT, NIGHT_TEXT, PAGE, SANS, TYPE, px
from windows_input import Hotkey, get_shortcuts

STEPS = ("Your key", "Microphone", "Shortcut", "Try it", "Ready")
KEY, MICROPHONE, SHORTCUT, TRY, READY = STEPS
GROQ = "https://api.groq.com/openai/v1"



class Checklist(tk.Canvas):
    """The numbered steps, with a marker that glides to the current one and ticks for finished ones."""

    def __init__(self, parent):
        self.row = px(46)
        width = px(212)
        super().__init__(parent, width=width, background=NIGHT, highlightthickness=0, height=self.row * len(STEPS) + px(94))
        self.create_window(px(18), px(32), window=theme.Mark(self, NIGHT, NIGHT_TEXT), anchor="w")
        self.top = px(78)
        size = (width - px(20), self.row - px(6), px(18))
        self.pill_photo = ImageTk.PhotoImage(theme.flatten(theme.rounded(*size, NIGHT_LINE), NIGHT), master=parent)
        self.pill = self.create_image(px(10), self.top + px(3), image=self.pill_photo, anchor="nw")
        dot = px(18)
        self.dots = [ImageTk.PhotoImage(theme.flatten(theme.rounded(dot, dot, dot // 2, fill, edge, px(1.5)), ground), master=parent)
                     for fill, edge, ground in ((NIGHT, "#7d7668", NIGHT), (NIGHT_LINE, PAGE, NIGHT_LINE), (PAGE, PAGE, NIGHT))]
        self.rows = []
        for index, name in enumerate(STEPS):
            y = self.top + index * self.row + self.row // 2
            self.rows.append((self.create_image(px(30), y, image=self.dots[0]),
                              self.create_text(px(30), y, text="\ue73e", font=(theme.ICONS, 7), fill=INK, state="hidden"),
                              self.create_text(px(48), y, text=name, font=(SANS, 11), fill=NIGHT_SOFT, anchor="w")))
        self.cancel = None

    def move(self, step):
        for index, (dot, tick, name) in enumerate(self.rows):
            self.itemconfigure(dot, image=self.dots[2 if index < step else 1 if index == step else 0])
            self.itemconfigure(tick, state="normal" if index < step else "hidden")
            self.itemconfigure(name, fill=NIGHT_TEXT if index <= step else NIGHT_SOFT)
        if self.cancel:
            self.cancel()
        start, end = self.coords(self.pill)[1], self.top + px(3) + step * self.row
        self.cancel = theme.animate(self, 240, lambda progress: self.coords(self.pill, px(10), round(start + (end - start) * progress)))


class TypedWord(tk.Canvas):
    """The carriage slides in and types a word, as in the Mac setup."""

    def __init__(self, parent, desk, word):
        super().__init__(parent, height=px(150), background=PAGE, highlightthickness=0)
        self.desk, self.word, self.typed = desk, word, 0
        self.font = Font(self, family=TYPE, size=40)
        self.capsule_photo = ImageTk.PhotoImage(desk.capsule_image(), master=self)
        self.letters = self.create_text(0, px(48), text="", font=self.font, fill=INK, anchor="w")
        self.bind("<Configure>", self.begin)

    def begin(self, event):
        self.unbind("<Configure>")
        self.rail_photo = ImageTk.PhotoImage(self.desk.rail_image(event.width, PAGE), master=self)
        self.left = (event.width - self.font.measure(self.word)) // 2
        self.coords(self.letters, self.left, px(48))
        rail = self.create_image(-event.width, px(80), image=self.rail_photo, anchor="nw")
        self.capsule = self.create_image(0, px(112), image=self.capsule_photo)
        self.tag_raise(self.letters)

        def slide(progress):
            offset = round(event.width * (progress - 1))
            self.coords(rail, offset, px(80))
            self.coords(self.capsule, offset + self.left, px(112))
        theme.animate(self, 520, slide, self.type_next)

    def type_next(self):
        if self.typed == len(self.word) or not self.winfo_exists():
            return
        self.typed += 1 if theme.motion_enabled() else len(self.word) - self.typed
        text = self.word[:self.typed]
        self.itemconfigure(self.letters, text=text)
        start, end = self.coords(self.capsule)[0], self.left + self.font.measure(text)
        theme.animate(self, 120, lambda progress: self.coords(self.capsule, round(start + (end - start) * progress), px(112)),
                      self.type_next)


class Onboarding:
    def __init__(self, app):
        self.app = app
        self.step = self.shown = 0
        self.closed = False
        self.mic_capture = None
        self.hero = None  # The large keys on the step where the user tries them
        self.responses = queue.Queue()
        self.window = tk.Toplevel(app.root)
        self.window.title("Welcome to Notype")
        theme.size_window(self.window, (880, 620), (800, 600))
        self.window.configure(background=PAGE)
        self.window.protocol("WM_DELETE_WINDOW", self.finish)
        self.window.transient(app.root)
        app.hotkey.close()
        self.flow = Flow(self.window)
        self.checklist = Checklist(self.window)
        self.checklist.pack(side="left", fill="y")
        right = ttk.Frame(self.window, padding=px(36, 26, 32, 24))
        right.pack(side="left", fill="both", expand=True)
        footer = ttk.Frame(right)
        footer.pack(side="bottom", fill="x", pady=px(14, 0))
        theme.button(footer, "Skip setup", self.finish).pack(side="left")
        self.next_button = theme.button(footer, "Continue", self.next, "Primary.")
        self.next_button.pack(side="right")
        self.back_button = theme.button(footer, "Back", self.back)
        self.back_button.pack(side="right", padx=px(8))
        stage = ttk.Frame(right)
        stage.pack(fill="both", expand=True)
        self.content = ttk.Frame(stage)
        self.content.place(x=0, y=0, relwidth=1, relheight=1)
        self.build()
        self.poll_timer = self.window.after(100, self.poll)

    def label(self, text, title=False):
        if title:
            theme.headline(self.content, text, 50).pack(anchor="w", pady=px(0, 8))
        else:
            theme.wrapped(self.content, text).pack(fill="x", pady=px(0, 12))

    def card(self):
        return theme.Card(self.content)

    def entry(self, card, text, variable, secret=False, hint=None):
        card.row(text, hint).add(theme.entry(card, variable, show="•" if secret else "", width=32))

    def shortcut(self, card, text, option, hint):
        row = card.row(text, hint)
        row.add(theme.button(card, "Record", lambda: self.app.record_shortcut(option, self.window)))
        row.add(theme.entry(card, self.app.options[option], width=22))

    def shortcuts(self, *options):
        """The chosen ones of these shortcuts, without those that are switched off."""
        return [(option, keys) for option in options if (keys := self.app.options[option].get()).casefold() != "disabled"]

    def render(self):
        self.flow.run(self.content.master, self.build, 1 if self.step >= self.shown else -1)

    def build(self):
        self.hero = None
        for child in self.content.winfo_children():
            child.destroy()
        self.checklist.move(self.step)
        self.shown = self.step
        self.back_button.configure(state="disabled" if self.step == 0 else "normal")
        name = STEPS[self.step]
        self.next_button.configure(text="Finish" if name == READY else "Continue")
        {KEY: self.build_key, MICROPHONE: self.build_microphone, SHORTCUT: self.build_shortcut, TRY: self.build_try, READY: self.build_ready}[name]()

    def build_key(self):
        self.label("Stop typing. *Start talking.*", title=True)
        self.label("Notype writes down what you say, in any app. Your voice goes straight to a speech service with your own key. "
                   "There is no Notype server or subscription, and a Groq key is free.")
        card = self.card()
        self.entry(card, "Speech API key", self.app.keys[0], True)
        card.switch("Remember API keys", self.app.options["remember_keys"], "Stored in Windows Credential Manager.")
        self.entry(card, "Speech API base URL", self.app.options["transcription_url"], hint="Only for another compatible service.")
        row = ttk.Frame(self.content)
        row.pack(fill="x")
        theme.button(row, "Get a free Groq key", lambda: webbrowser.open("https://console.groq.com/keys")).pack(side="left")
        theme.button(row, "Check the key", self.validate_key).pack(side="left", padx=px(8))
        self.validation = theme.wrapped(self.content)
        self.validation.pack(fill="x", pady=px(10))

    def build_microphone(self):
        self.label("Can it *hear you?*", title=True)
        self.label("Choose the microphone you will talk into. You can change it in Settings at any time.")
        card = self.card()
        card.row("Input device").add(theme.combobox(card, self.app.options["microphone"], ["Default", *self.app.microphone_names()],
                                                    state="readonly", width=30))
        row = card.row("Test microphone", "The recording is discarded and never uploaded.")
        row.add(theme.button(card, "Test", self.test_microphone))
        row = card.row("Windows access", "Desktop apps must be allowed to use the microphone.")
        row.add(theme.button(card, "Open privacy settings", lambda: os.startfile("ms-settings:privacy-microphone")))
        self.mic_status = theme.wrapped(self.content)
        self.mic_status.pack(fill="x", pady=px(0, 8))

    def build_shortcut(self):
        self.label("Pick *your keys.*", title=True)
        self.label("They work in every app. Keep these, or record your own.")
        card = self.card()
        self.shortcut(card, "Hold to talk", "hold", "Talk while the keys are down.")
        self.shortcut(card, "Tap to toggle", "toggle", "Press to start, and again to stop.")

    def build_try(self):
        """The keys as Home shows them. They act once the step has been reached with Continue or Back, not by drawing it."""
        stage = ttk.Frame(self.content, height=px(270))
        stage.pack(fill="x")
        hero = self.hero = theme.Hero(stage, tk.StringVar(), tk.StringVar())
        hero.place(x=-px(38), y=0, relwidth=1, width=px(76), relheight=1)  # Its own margins are for the main window.
        hero.show(self.app.options["hold"].get(), self.app.options["toggle"].get(), "Disabled")  # There is nothing to paste again yet.
        hero.bind("<Destroy>", lambda _event: hero.pending is not None and hero.after_cancel(hero.pending))
        ttk.Frame(self.content, style="Line.TFrame", height=1).pack(fill="x", pady=px(10, 16))
        self.test_result = tk.StringVar(value="Say a short sentence. Your words appear here.")
        theme.wrapped(self.content, "", "Heading.", textvariable=self.test_result).pack(fill="x", pady=px(0, 8))
        theme.wrapped(self.content, "The recording goes to the services you set up. Nothing is typed into another app.", "Hint.").pack(fill="x")

    def build_ready(self):
        TypedWord(self.content, self.app.typewriter, "Ready").pack(fill="x", pady=px(8, 14))
        self.label("Put the cursor where you want your words, and talk.")
        card = self.card()
        titles = {"hold": "Hold to talk", "toggle": "Tap to toggle", "paste": "Paste again"}
        for option, keys in self.shortcuts(*titles):
            card.row(titles[option]).add(theme.Keycaps(card, keys))
        calls = ("When a call starts, Notype offers to take notes. It never records one unless you say so. " if self.app.options["detect_calls"].get() else "")
        theme.wrapped(self.content, calls + "Your names and terms are on the Words page. Edit Mode, nearby text, the overlay, your calendar and "
                      "starting with Windows are in Settings.", "Hint.").pack(fill="x")

    def preserve_step(self):
        if self.mic_capture:
            messagebox.showinfo("Notype", "Wait for the local microphone test to finish.", parent=self.window)
            return False
        if STEPS[self.step] == TRY:
            if self.app.recorder or self.app.processing:
                messagebox.showinfo("Notype", "Finish your test recording before continuing.", parent=self.window)
                return False
            self.app.setup_testing = None
            self.app.hotkey.close()
        return True

    def test_microphone(self):
        if self.mic_capture:
            return
        try:
            self.mic_capture = self.app.microphone.start(self.app.options["microphone"].get())
            self.mic_status.configure(text="Testing microphone…")
            self.window.after(700, self.finish_microphone_test)
        except (sd.PortAudioError, ValueError):
            self.mic_status.configure(text="Could not open the selected microphone.")

    def finish_microphone_test(self):
        capture, self.mic_capture = self.mic_capture, None
        if capture:
            try:
                capture.stop()  # The test recording is discarded and is never uploaded.
                self.mic_status.configure(text="Microphone is available.")
            except sd.PortAudioError:
                self.mic_status.configure(text="Could not finish the microphone test.")

    def next(self):
        if not self.preserve_step():
            return
        if self.step == len(STEPS) - 1:
            self.finish()
        else:
            self.go(self.step + 1)

    def back(self):
        if self.step and self.preserve_step():
            self.go(self.step - 1)

    def go(self, step):
        trying = STEPS[step] == TRY
        if trying and not self.app.save():  # Its message says what to correct, so stay where that can be done.
            return
        self.step = step
        self.render()
        if trying:
            self.listen()

    def validate_key(self):
        key = self.app.keys[0].get().strip()
        base = self.app.options["transcription_url"].get()
        self.validation.configure(text="Checking…")
        def test():
            try:
                models(key, base)
                self.responses.put("The key works.")
            except (ProviderError, ValueError) as error:
                self.responses.put(str(error) if getattr(error, "blocked", "") else "Could not validate the provider. Check the API key and URL.")
        threading.Thread(target=test, daemon=True).start()

    def poll(self):
        if self.closed:
            return
        try:
            message = self.responses.get_nowait()
            if STEPS[self.step] == KEY:
                self.validation.configure(text=message)
        except queue.Empty:
            pass
        if self.hero:
            self.hero.draw(self.app.state, self.app.recorder.level if self.app.recorder else 0)
        self.poll_timer = self.window.after(30 if self.hero else 100, self.poll)

    def listen(self):
        """Let the shortcuts write into the test. Leaving the step ends it."""
        if not self.app.keys[0].get().strip() and self.app.settings.transcription_url == GROQ:
            self.test_result.set("Add your key in the first step to try it.")
            return
        if not self.shortcuts("hold", "toggle"):
            self.test_result.set("Both shortcuts are off. Go back to choose one.")
            return
        self.app.hotkey.close()
        self.app.shortcuts = get_shortcuts(self.app.settings)
        self.app.hotkey = Hotkey(self.app.messages, self.app.shortcuts)
        self.app.setup_testing = self.test_result

    def finish(self):
        if self.closed or not self.preserve_step():
            return
        self.app.options["completed_setup"].set(True)
        if not self.app.save():
            self.app.options["completed_setup"].set(False)
            return
        self.app.hotkey.close()
        self.app.hotkey = Hotkey(self.app.messages, self.app.shortcuts)
        self.app.setup_testing = None
        self.closed = True
        if self.poll_timer:
            self.window.after_cancel(self.poll_timer)
        self.flow.finish()
        self.window.destroy()
        self.app.show()
