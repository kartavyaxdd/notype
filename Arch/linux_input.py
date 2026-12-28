"""Linux desktop integrations. No privileged input devices or key logging."""
from dataclasses import dataclass
from pathlib import Path
import ctypes as ct
import fcntl
import hashlib
import json
import os
import socket
import subprocess
import threading
import time
import tempfile

def wayland():
    return bool(os.environ.get("WAYLAND_DISPLAY"))

def command(*args, data=None):
    try:
        result = subprocess.run(args, input=data, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=2, check=True)
        return result.stdout.decode("utf-8", "replace").strip()
    except (OSError, subprocess.SubprocessError):
        return None

def x11(*args):
    return command("xdotool", *map(str,args))

def active_window():
    if wayland():
        if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            try:
                item = json.loads(command("hyprctl", "-j", "activewindow") or "{}")
                if item.get("pid") != os.getpid() and item.get("address") not in (None, "0x0"):
                    return (item["address"], item.get("pid"), item.get("class", ""), item.get("title", ""))
            except (ValueError, TypeError): pass
        elif os.environ.get("SWAYSOCK"):
            def focused(node):
                if node.get("focused") and node.get("pid"): return node
                for child in node.get("nodes", []) + node.get("floating_nodes", []):
                    value = focused(child)
                    if value: return value
            try:
                item = focused(json.loads(command("swaymsg", "-t", "get_tree", "-r") or "{}"))
                if item and item.get("pid") != os.getpid():
                    return (item["id"], item.get("pid"), item.get("app_id") or "", item.get("name") or "")
            except (ValueError, TypeError): pass
        return None
    handle = x11("getactivewindow")
    if not handle: return None
    pid = x11("getwindowpid", handle)
    if pid == str(os.getpid()): return None
    return (handle, pid, "", x11("getwindowname", handle) or "")

def focused_target():
    item = active_window()
    if not item: return None
    if wayland(): return (item[0], item[1])
    return (item[0], x11("getwindowfocus") or item[0])

def window_metadata(target):
    item = active_window()
    if not item or not target or item[0] != target[0]: return "", ""
    name = item[2]
    if not name and item[1]:
        try: name = Path("/proc", str(item[1]), "comm").read_text().strip()
        except OSError: pass
    return name, item[3][:200]

def atspi_field():
    # Only inspect the currently focused accessible. Do not read other controls.
    try:
        import pyatspi as a
        desktop = a.Registry.getDesktop(0)
        stack = [(desktop, 0)]
        visited = 0
        while stack and visited < 2500:
            node, depth = stack.pop()
            visited += 1
            try:
                state = node.getState()
                if state.contains(a.STATE_FOCUSED):
                    return node
                if depth < 32:
                    stack.extend((node[i], depth+1) for i in range(min(node.childCount, 200)-1,-1,-1))
            except Exception: continue
    except Exception: pass
    return None

def is_password(node):
    try:
        import pyatspi as a
        return node is not None and node.getRole() == a.ROLE_PASSWORD_TEXT
    except Exception: return False

def native_password(target):
    return bool(target and target == focused_target() and is_password(atspi_field()))

@dataclass(frozen=True)
class NativeField:
    handle: str
    process: int
    selection: tuple
    digest: str

def native_field(target):
    if not target or focused_target() != target: return None
    try:
        node = atspi_field()
        if node is None or is_password(node): return None
        import pyatspi as a
        if not node.getState().contains(a.STATE_EDITABLE): return None
        obj = node.queryText()
        if obj.characterCount > 32000: return None
        text = obj.getText(0, obj.characterCount)
        start,end = obj.getSelection(0) if obj.getNSelections() else (obj.caretOffset, obj.caretOffset)
        if min(start,end) < 0: return None
        identity = str(getattr(node,"path",""))
        if not identity: return None
        return NativeField(identity, 0, (start,end), hashlib.sha256(text.encode()).hexdigest()), text
    except Exception: return None

def replace_native(target, original, text):
    if not original or "\x00" in text: return False
    current = native_field(target)
    if not current or current[0] != original: return False
    start,end = original.selection
    expected = current[1][:start]+text+current[1][end:]
    try:
        node = atspi_field()
        if str(getattr(node,"path","")) != original.handle or focused_target() != target: return False
        editable = node.queryEditableText()
        # A single replacement avoids partially deleting selected text.
        if not editable.setTextContents(expected): return False
        obj = node.queryText()
        obj.setCaretOffset(start+len(text))
        return obj.getText(0,obj.characterCount) == expected
    except Exception: return False

external_pressed = set()

def pressed_keys():
    if wayland(): return set()
    # Query only in memory; never persist or transmit keys.
    try:
        lib = ct.CDLL("libX11.so.6")
        lib.XOpenDisplay.argtypes=[ct.c_char_p]; lib.XOpenDisplay.restype=ct.c_void_p
        lib.XQueryKeymap.argtypes=[ct.c_void_p,ct.c_void_p]
        lib.XKeysymToKeycode.argtypes=[ct.c_void_p,ct.c_ulong]; lib.XKeysymToKeycode.restype=ct.c_ubyte
        lib.XCloseDisplay.argtypes=[ct.c_void_p]
        display = lib.XOpenDisplay(None)
        if not display: return set()
        try:
            buf=(ct.c_ubyte*32)(); lib.XQueryKeymap(display,buf)
            symbols={0xA0:0xffe1,0xA1:0xffe2,0xA2:0xffe3,0xA3:0xffe4,0xA4:0xffe9,0xA5:0xffea,0x5B:0xffeb,0x5C:0xffec,0x20:0x20,0x0D:0xff0d,0x09:0xff09}
            symbols.update({i:i+32 for i in range(65,91)})
            symbols.update({i:i for i in range(48,58)})
            symbols.update({i:0xffbe+i-0x70 for i in range(0x70,0x88)})
            mapped={lib.XKeysymToKeycode(display,s):v for v,s in symbols.items()}
            return {mapped.get(i,-i) for i in range(8,256) if buf[i//8] & (1<<(i%8))}
        finally: lib.XCloseDisplay(display)
    except OSError: return set()

def modifiers_released():
    return not external_pressed if wayland() else not (pressed_keys() & (set(SIDE_MASKS)|{0x20}))

MODIFIERS = {"alt": (1, (0x12,)), "ctrl": (2, (0x11,)),
             "shift": (4, (0x10,)), "win": (8, (0x5B, 0x5C))}
SIDES = {"leftalt": (1, 0xA4), "rightalt": (1, 0xA5), "leftctrl": (2, 0xA2), "rightctrl": (2, 0xA3),
         "leftshift": (4, 0xA0), "rightshift": (4, 0xA1), "leftwin": (8, 0x5B), "rightwin": (8, 0x5C)}
SIDE_MASKS = {key: mask for mask, key in SIDES.values()}
KEYS = {"space": 0x20, "enter": 0x0D, "tab": 0x09,
        **{f"f{i}": 0x6F + i for i in range(1, 25)},
        **{chr(i).lower(): i for i in range(0x30, 0x3A)},
        **{chr(i).lower(): i for i in range(0x41, 0x5B)}}


@dataclass(frozen=True)
class Shortcut:
    modifiers: int
    key: int
    sides: tuple = ()

    @property
    def hook_required(self):
        return bool(self.sides) or self.key == 0

    @classmethod
    def parse(cls, text):
        if not text.strip() or text.strip().casefold() == "disabled":
            return None
        parts = [part.strip().lower().replace(" ", "") for part in text.split("+")]
        key = KEYS.get(parts[-1], 0)
        modifier_parts = parts[:-1] if key else parts
        if (len(set(parts)) != len(parts) or any(part not in MODIFIERS and part not in SIDES for part in modifier_parts)
                or (not modifier_parts and not 0x70 <= key <= 0x87)):
            raise ValueError("Use Ctrl+Alt+Space, F9, or a modifier such as Right Ctrl.")
        modifiers = 0
        sides = []
        for part in modifier_parts:
            if part in MODIFIERS:
                mask = MODIFIERS[part][0]
                if modifiers & mask:
                    raise ValueError("Avoid redundant shortcut modifiers.")
            else:
                mask, side = SIDES[part]
                if any(MODIFIERS.get(other, (0,))[0] == mask for other in modifier_parts):
                    raise ValueError("Choose a generic modifier or specific sides, not both.")
                sides.append(side)
            modifiers |= mask
        if not key and not modifiers:
            raise ValueError("Choose a valid shortcut.")
        return cls(modifiers, key, tuple(sorted(sides)))

    def pressed(self):
        if wayland():
            return self in external_pressed
        pressed = pressed_keys()
        return (not self.key or self.key in pressed) and all(
            any(SIDE_MASKS.get(key) == mask for key in pressed)
            for mask in (1, 2, 4, 8) if self.modifiers & mask
        ) and all(key in pressed for key in self.sides)

    def matches(self, pressed):
        mask = 0
        for key in pressed:
            mask |= SIDE_MASKS.get(key, 0)
        if mask != self.modifiers or (self.key and self.key not in pressed):
            return False
        if self.key and any(key not in SIDE_MASKS and key != self.key for key in pressed):
            return False
        if not self.key and any(key not in SIDE_MASKS for key in pressed):
            return False
        for side in self.sides:
            if side not in pressed:
                return False
            group = SIDE_MASKS[side]
            if any(key in pressed and key not in self.sides for key, other_group in SIDE_MASKS.items()
                   if other_group == group):
                return False
        return True


def get_shortcuts(settings):
    shortcuts = {name: shortcut for name in ("hold", "toggle", "paste")
                 if (shortcut := Shortcut.parse(getattr(settings, name))) is not None}
    if settings.edit_mode and settings.edit_style == "Manual":
        extra = MODIFIERS.get(settings.edit_modifier.lower())
        if not extra:
            raise ValueError("Choose a valid extra Edit Mode modifier.")
        for name in ("hold", "toggle"):
            shortcut = shortcuts.get(name)
            if shortcut is None:
                continue
            if shortcut.modifiers & extra[0]:
                raise ValueError("The Edit Mode modifier is already part of a dictation shortcut.")
            shortcuts[f"edit_{name}"] = Shortcut(shortcut.modifiers | extra[0], shortcut.key, shortcut.sides)
    values = list(shortcuts.values())
    for index, shortcut in enumerate(values):
        for other in values[index + 1:]:
            if (shortcut.modifiers, shortcut.key) != (other.modifiers, other.key):
                continue
            disjoint = False
            for group in (1, 2, 4, 8):
                left = {key for key in shortcut.sides if SIDE_MASKS[key] == group}
                right = {key for key in other.sides if SIDE_MASKS[key] == group}
                if left and right and left != right:
                    disjoint = True
            if not disjoint:
                raise ValueError("Hold, toggle, Paste Again, and Edit Mode must have distinct shortcuts.")
    return shortcuts



def type_text(text,target):
    if not target or focused_target()!=target or not modifiers_released() or native_password(target): return False
    if any(c in text for c in ("\r","\n","\x00")): return False
    # X11 xdotool cannot reliably type arbitrary Unicode. Use the guarded clipboard fallback in app.
    if wayland(): return command("wtype","-",data=text.encode()) is not None
    return text.isascii() and command("xdotool","type","--clearmodifiers","--file","-",data=text.encode()) is not None

def press_enter(target):
    if not target or focused_target()!=target or not modifiers_released() or native_password(target): return False
    return (command("wtype","-k","Return") if wayland() else x11("key","Return")) is not None

def paste_keys(target):
    if not target or focused_target()!=target or not modifiers_released() or native_password(target): return False
    return (command("wtype","-M","ctrl","-k","v","-m","ctrl") if wayland() else x11("key","ctrl+v")) is not None

def running_apps():
    from routing import RunningApp
    if wayland() and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        try: return [RunningApp(n.get("class",""),n["address"]) for n in json.loads(command("hyprctl","-j","clients") or "[]") if n.get("pid")!=os.getpid() and n.get("class")]
        except (ValueError,KeyError): return []
    if wayland() and os.environ.get("SWAYSOCK"):
        def walk(node):
            name=node.get("app_id") or (node.get("window_properties") or {}).get("class")
            if name and node.get("pid")!=os.getpid(): yield RunningApp(name,node["id"])
            for child in node.get("nodes",[])+node.get("floating_nodes",[]): yield from walk(child)
        try: return list(walk(json.loads(command("swaymsg","-t","get_tree","-r") or "{}")))
        except (KeyError,ValueError): return []
    if wayland(): return []
    ids=(x11("search","--onlyvisible","--name",".*") or "").splitlines()
    apps=[]
    for handle in ids[:200]:
        pid=x11("getwindowpid",handle)
        if not pid or pid==str(os.getpid()): continue
        try: name=Path("/proc",pid,"comm").read_text().strip()
        except OSError: continue
        apps.append(RunningApp(name,handle))
    return apps

def activate_window(handle):
    if wayland():
        if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"): command("hyprctl","dispatch","focuswindow","address:"+str(handle))
        elif os.environ.get("SWAYSOCK") and str(handle).isdigit(): command("swaymsg",f"[con_id={handle}] focus")
    else: x11("windowactivate","--sync",handle)
    item=active_window()
    return bool(item and item[0]==handle)

def activate_app(app):
    return focused_target() if app in running_apps() and activate_window(app.handle) else None

def restore_window(previous,temporary_target):
    if previous and focused_target()==temporary_target: activate_window(previous)

class Hotkey:
    def __init__(self,messages,shortcuts):
        self.messages=messages; self.shortcuts=shortcuts; self.stop=threading.Event(); self.ready=threading.Event()
        self.thread=threading.Thread(target=self.run,daemon=True); self.thread.start()
    def run(self):
        self.ready.set()
        if wayland(): return
        if not os.environ.get("DISPLAY"):
            for name in self.shortcuts: self.messages.put(("hotkey_error",name))
            return
        active=set()
        while not self.stop.wait(.025):
            pressed=pressed_keys()
            matches={name for name,s in self.shortcuts.items() if s.matches(pressed)}
            for name in matches-active: self.messages.put((name,focused_target()))
            if any(self.shortcuts[name].hook_required and pressed and any(k not in SIDE_MASKS for k in pressed) for name in active-matches):
                self.messages.put(("shortcut_interference",None))
            active=matches
    def close(self):
        self.stop.set(); self.thread.join(timeout=1); external_pressed.clear()

def runtime_dir():
    path=Path(os.environ.get("XDG_RUNTIME_DIR", f"/tmp/notype-{os.getuid()}"))
    path.mkdir(mode=0o700,parents=True,exist_ok=True)
    if path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077: raise OSError("Unsafe runtime directory")
    return path

class SingleInstance:
    def __init__(self,action="show"):
        path=runtime_dir()
        self.lock=open(path/"notype-arch.lock","a"); self.sock=None
        address=str(path/"notype-arch.sock")
        try:
            fcntl.flock(self.lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            self.already_running=True
            with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as client:
                try: client.sendto(action.encode(),address)
                except OSError: pass
            return
        self.already_running=False
        Path(address).unlink(missing_ok=True)
        self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM)
        self.sock.bind(address); os.chmod(address,0o600); self.sock.setblocking(False)
        self.address=address
    def requests(self):
        if self.sock:
            while True:
                try: yield self.sock.recv(128).decode()
                except BlockingIOError: break
    def close(self):
        if self.sock:
            self.sock.close(); Path(self.address).unlink(missing_ok=True)
        self.lock.close()
