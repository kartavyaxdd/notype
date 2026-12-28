"""Conservative Linux clipboard paste: never overwrite non-text content in preserve mode."""
import subprocess
from linux_input import focused_target, modifiers_released, paste_keys, wayland

def read(args):
    try: return subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,check=True,timeout=2).stdout
    except (OSError,subprocess.SubprocessError): return None

def types():
    return read(["wl-paste","--list-types"] if wayland() else ["xclip","-selection","clipboard","-t","TARGETS","-o"])

def contents():
    return read(["wl-paste","--no-newline","--type","text/plain"] if wayland() else ["xclip","-selection","clipboard","-o"])

def write(data):
    args=["wl-copy","--type","text/plain;charset=utf-8"] if wayland() else ["xclip","-selection","clipboard","-i"]
    try:
        subprocess.run(args,input=data,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=2,check=True)
        return True
    except (OSError,subprocess.SubprocessError): return False

class Clipboard:
    def __init__(self,root,error_callback=None):
        self.root=root; self.error_callback=error_callback; self.pending=None; self.timer=None
    def restore(self):
        if self.timer is not None:
            self.root.after_cancel(self.timer); self.timer=None
        if self.pending:
            old,temporary=self.pending; self.pending=None
            if contents()==temporary and not write(old) and self.error_callback:
                self.error_callback("The clipboard could not be restored.")
    def stage(self,text,preserve=True,history=False):
        if "\x00" in text: return False
        self.restore()
        data=text.encode("utf-8")
        if preserve:
            advertised=types()
            if advertised is None: return False
            allowed={"TARGETS","TIMESTAMP","MULTIPLE","SAVE_TARGETS","UTF8_STRING","STRING","TEXT","text/plain","text/plain;charset=utf-8","text/plain;charset=UTF-8"}
            if set(advertised.decode(errors="replace").splitlines())-allowed: return False
            old=contents()
            if old is None: return False
            if contents()!=old or not write(data): return False
            self.pending=(old,data)
        elif not write(data): return False
        return True
    def paste(self,text,target,preserve=True,history=False):
        if not target or focused_target()!=target or not modifiers_released(): return False
        if not self.stage(text,preserve,history) or not paste_keys(target):
            self.restore();return False
        if preserve: self.timer=self.root.after(400,self.restore)
        return True
    def record(self,text,preserve=True):
        if not self.stage(text,preserve,True): return False
        if preserve: self.timer=self.root.after(400,self.restore)
        return True
    def close(self): self.restore()
