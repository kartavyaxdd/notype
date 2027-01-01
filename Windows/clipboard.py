"""Windows clipboard paste that puts the user's own clipboard back afterwards."""

import ctypes as ct
from ctypes import wintypes as wt
import time

from windows_input import focused_target, modifiers_released, paste_keys, user32, kernel32

user32.GetClipboardSequenceNumber.restype = wt.DWORD
user32.OpenClipboard.argtypes = [wt.HWND]
user32.OpenClipboard.restype = wt.BOOL
user32.EmptyClipboard.restype = wt.BOOL
user32.CloseClipboard.restype = wt.BOOL
user32.CountClipboardFormats.restype = ct.c_int
user32.EnumClipboardFormats.argtypes = [wt.UINT]
user32.EnumClipboardFormats.restype = wt.UINT
user32.GetClipboardFormatNameW.argtypes = [wt.UINT, wt.LPWSTR, ct.c_int]
user32.GetClipboardData.argtypes = [wt.UINT]
user32.GetClipboardData.restype = wt.HANDLE
user32.RegisterClipboardFormatW.argtypes = [wt.LPCWSTR]
user32.RegisterClipboardFormatW.restype = wt.UINT
user32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
user32.SetClipboardData.restype = wt.HANDLE
kernel32.GlobalAlloc.argtypes = [wt.UINT, ct.c_size_t]
kernel32.GlobalAlloc.restype = wt.HANDLE
kernel32.GlobalLock.argtypes = [wt.HANDLE]
kernel32.GlobalLock.restype = ct.c_void_p
kernel32.GlobalSize.argtypes = [wt.HANDLE]
kernel32.GlobalSize.restype = ct.c_size_t
kernel32.GlobalUnlock.argtypes = [wt.HANDLE]
kernel32.GlobalFree.argtypes = [wt.HANDLE]
kernel32.GlobalFree.restype = wt.HANDLE

HANDLES = (2, 3, 9, 14)  # Bitmap, metafile, palette and enhanced metafile
LIVE = ("DataObject", "Ole Private Data")  # Pointers into the program that copied, useless once it no longer owns the clipboard
SAVE_BYTES, SAVE_SECONDS = 64_000_000, .4
RESTORE_MS = 1500  # A busy app needs a moment to read what was pasted.
BUSY_SECONDS, RETRY_MS, BUSY_TRIES = .3, 25, 12  # Other programs usually let go of the clipboard within milliseconds.


def sequence():
    return user32.GetClipboardSequenceNumber()


def open_clipboard(owner, deadline):
    """Open the clipboard, waiting until the deadline for another program to let go of it."""
    while not user32.OpenClipboard(owner):
        if time.monotonic() >= deadline:
            return False
        time.sleep(.01)
    return True


def write_data(format_id, data):
    handle = kernel32.GlobalAlloc(0x0002, len(data))
    if not handle:
        raise OSError("Could not allocate clipboard data.")
    pointer = kernel32.GlobalLock(handle)
    if not pointer:
        kernel32.GlobalFree(handle)
        raise OSError("Could not access clipboard data.")
    try:
        ct.memmove(pointer, data, len(data))
    finally:
        kernel32.GlobalUnlock(handle)
    if not user32.SetClipboardData(format_id, handle):
        kernel32.GlobalFree(handle)
        raise OSError("Could not set clipboard data.")


def saved(deadline=0, owner=None):
    """Copy everything on the clipboard, as {format: bytes}. None when it is too large, too slow
    or cannot be copied, False when it is busy."""
    if not open_clipboard(owner, deadline):
        return False
    try:
        data, total, deadline, format_id = {}, 0, time.monotonic() + SAVE_SECONDS, 0
        count = user32.CountClipboardFormats()
        while format_id := user32.EnumClipboardFormats(format_id):
            if format_id in HANDLES or 0x80 <= format_id <= 0x8E or 0x300 <= format_id <= 0x3FF:
                continue  # Drawing handles, not memory. Windows makes bitmaps from the picture data that is copied.
            name = ct.create_unicode_buffer(64)
            if user32.GetClipboardFormatNameW(format_id, name, len(name)) and name.value in LIVE:
                continue
            handle = user32.GetClipboardData(format_id)
            size = kernel32.GlobalSize(handle) if handle else 0
            total += size
            if total > SAVE_BYTES or time.monotonic() > deadline:
                return None
            pointer = kernel32.GlobalLock(handle) if size else None
            if pointer:
                try:
                    data[format_id] = ct.string_at(pointer, size)
                finally:
                    kernel32.GlobalUnlock(handle)
        return data if data or not count else None
    finally:
        user32.CloseClipboard()


class Clipboard:
    def __init__(self, root, error_callback=None):
        self.root = root
        self.owner = root.winfo_id()
        self.pending = None
        self.remembered = None, None
        self.timer = None
        self.tries = 0
        self.error_callback = error_callback

    def remember(self):
        """Copy the user's clipboard while the text is still being written, so pasting does not have to wait for it."""
        if self.pending is None:
            number = sequence()
            self.remembered = number, saved(time.monotonic() + BUSY_SECONDS)

    def restore(self):
        """Put the user's clipboard back. While another program keeps it busy, a timer tries again."""
        self.cancel()
        if self.put_back():
            return
        self.tries += 1
        if self.tries == BUSY_TRIES and self.error_callback:
            self.error_callback("Another program is using the clipboard. What you copied comes back when it is free.")
        self.schedule(RETRY_MS if self.tries < BUSY_TRIES else RESTORE_MS)

    def put_back(self, deadline=0):
        """False while the user's clipboard still has to be restored. The copy is kept until then."""
        if self.pending is None:
            return True
        original, temporary_sequence = self.pending
        if sequence() != temporary_sequence:
            self.pending = None
            return True  # A new user copy takes precedence.
        if not open_clipboard(self.owner, deadline):
            return False
        try:
            if sequence() == temporary_sequence:
                if not user32.EmptyClipboard():
                    return False
                for format_id, data in original.items():
                    write_data(format_id, data)
                if original:
                    self.label(False, original)  # Clipboard history already has it.
            self.pending = None
            return True
        except OSError:
            return False
        finally:
            user32.CloseClipboard()
            if self.pending:
                self.pending = original, sequence()

    def schedule(self, delay):
        self.cancel()
        self.timer = self.root.after(delay, self.restore)

    def cancel(self):
        if self.timer is not None:
            self.root.after_cancel(self.timer)
            self.timer = None

    @staticmethod
    def label(history, present=()):
        """Say whether clipboard history may keep this. It is never sent to other devices."""
        for name, value in (("CanIncludeInClipboardHistory", int(history)), ("CanUploadToCloudClipboard", 0)):
            format_id = user32.RegisterClipboardFormatW(name)
            if format_id and format_id not in present:
                write_data(format_id, value.to_bytes(4, "little"))

    def stage(self, text, preserve=True, history=False):
        if "\x00" in text:
            return False
        deadline = time.monotonic() + BUSY_SECONDS
        while True:
            old_sequence, original = sequence(), None
            if self.pending and self.pending[1] == old_sequence:
                original = self.pending[0]  # The clipboard still holds the previous dictation, not something the user copied.
            elif preserve:
                number, original = self.remembered
                if number != old_sequence or original is False:
                    original = saved(deadline, self.owner)  # Without an owner, this could open it together with remember.
                if original is None or original is False:
                    return False
            if not open_clipboard(self.owner, deadline):
                return False
            if sequence() == old_sequence:
                break
            user32.CloseClipboard()  # The user copied something while this waited, so that is what has to come back.
            if time.monotonic() >= deadline:
                return False
        self.remembered = None, None
        changed = False
        successful = False
        try:
            if not user32.EmptyClipboard():
                return False
            changed = True
            write_data(13, text.encode("utf-16-le") + b"\x00\x00")
            self.label(history)
            successful = True
        except (OSError, UnicodeError):
            successful = False
        finally:
            user32.CloseClipboard()
            if changed:
                self.tries = 0
                self.pending = (original, sequence()) if original is not None and (preserve or not successful) else None
        if not successful:
            self.restore()
            return False
        return True

    def paste(self, text, target, preserve=True, history=False):
        if not target or focused_target() != target or not modifiers_released():
            return False
        if not self.stage(text, preserve, history):
            return False
        if not paste_keys(target):
            self.restore()
            return False
        if preserve:
            self.schedule(RESTORE_MS)
        return True

    def record(self, text, preserve=True):
        if not self.stage(text, preserve, True):
            return False
        if preserve:
            self.schedule(RESTORE_MS)
        return True

    def close(self):
        self.cancel()
        self.put_back(time.monotonic() + BUSY_SECONDS)
