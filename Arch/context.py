"""Best-effort UI Automation context and guarded original-field activation."""

from dataclasses import dataclass, field
import base64
import hashlib
import io
import threading

from linux_input import NativeField, activate_window, focused_target, native_field, native_password, window_metadata, wayland, command


@dataclass(frozen=True)
class Snapshot:
    target: tuple | None = None
    identity: tuple | None = None
    selected: str = ""
    nearby: str = ""
    password: bool = False
    fingerprint: str = ""
    native: NativeField | None = None
    image: str = ""
    control: object = field(default=None, compare=False, repr=False)


def capture(target, context=False, edit=False, original=False, retain_control=False):
    if not target or focused_target()!=target:
        return Snapshot(target)
    if native_password(target):
        return Snapshot(target,password=True)
    state=native_field(target)
    selected=nearby=fingerprint=""
    identity=tuple(target)
    native=None
    if state:
        native, text=state
        start,end=native.selection
        fingerprint=native.digest+f":{start}:{end}"
        identity=(native.handle,)
        if edit and end-start<=8000:
            selected=text[start:end]
        if context:
            nearby=text[max(0,start-800):min(len(text),end+800)][:1600]
    if context:
        app,title=window_metadata(target)
        nearby=f"Application: {app}\nWindow: {title}\nNearby text: {nearby}"
    if focused_target()!=target:
        return Snapshot(target)
    return Snapshot(target,identity,selected,nearby,fingerprint=fingerprint,native=native)


def insertion_target(original, edit, original_field):
    current = focused_target()
    if not current:
        return None
    snapshot = capture(current, edit=edit, original=original_field)
    if snapshot.password:
        return None
    if original_field or edit:
        if original.native and snapshot.native == original.native and original.target == snapshot.target:
            return current
        if (not original.identity or original.target != snapshot.target
                or original.identity != snapshot.identity):
            return None
        if edit and original.selected != snapshot.selected:
            return None
        if (original_field or edit) and (not original.fingerprint or original.fingerprint != snapshot.fingerprint):
            return None
    return current


def reactivate_original(snapshot, control, edit=False):
    if snapshot.password or not snapshot.native or focused_target()!=snapshot.target:
        return None,None
    return insertion_target(snapshot,edit,True),None

def capture_image(snapshot,max_dimension,desktop_fallback=False):
    if not snapshot.target or not snapshot.identity or snapshot.password or focused_target()!=snapshot.target:
        return ""
    try:
        from PIL import ImageGrab, Image
        if wayland():
            # grim is available on wlroots/Hyprland only. Full desktop is opt-in.
            if not desktop_fallback: return ""
            import subprocess
            result=subprocess.run(["grim","-"],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=4,check=True)
            image=Image.open(io.BytesIO(result.stdout))
        else:
            geometry=command("xdotool","getwindowgeometry","--shell",str(snapshot.target[0]))
            if geometry:
                values=dict(line.split("=",1) for line in geometry.splitlines() if "=" in line)
                x,y,w,h=(int(values[key]) for key in ("X","Y","WIDTH","HEIGHT"))
                image=ImageGrab.grab(bbox=(x,y,x+w,y+h))
            elif desktop_fallback: image=ImageGrab.grab()
            else: return ""
        if focused_target()!=snapshot.target: return ""
        image.thumbnail((max_dimension,max_dimension))
        buffer=io.BytesIO();image.convert("RGB").save(buffer,format="JPEG",quality=78)
        return "data:image/jpeg;base64,"+base64.b64encode(buffer.getvalue()).decode("ascii")
    except Exception: return ""


class ContextTask:
    """Collect optional context concurrently with microphone recording."""

    def __init__(self, initial, settings):
        self.initial = initial
        self.settings = settings
        self.value = initial
        self.done = threading.Event()
        threading.Thread(target=self.collect, daemon=True).start()

    def collect(self):
        try:
            settings = self.settings
            result = capture(self.initial.target, settings.context, settings.edit_mode, settings.original_field)
            if result.target != self.initial.target or (self.initial.identity and result.identity != self.initial.identity):
                return
            if settings.vision_context:
                from dataclasses import replace
                result = replace(result, image=capture_image(result, settings.context_dimension, settings.desktop_fallback))
            self.value = result
        finally:
            self.done.set()

    def resolve(self):
        self.done.wait(2)
        return self.value
