"""Linux recording indicator using the unchanged Windows pill artwork."""
import math
import time
import tkinter as tk
from PIL import Image,ImageDraw,ImageFont,ImageTk
from letters import resource_path
from linux_input import command

def monitors():
    result={}
    raw=command("xrandr","--listmonitors") or ""
    import re
    for line in raw.splitlines():
        match=re.search(r"(\d+)/\d+x(\d+)/\d+([+-]\d+)([+-]\d+)\s+(\S+)",line)
        if match:
            w,h,x,y,name=match.groups()
            result[name]=(int(x),int(y),int(w),int(h))
    return result

class RecordingOverlay:
    def __init__(self,root):
        self.root=root; self.visible=False; self.window=None
        self.width,self.height=240,44
        try: self.font=ImageFont.truetype(str(resource_path("Fonts/Figtree.ttf")),12)
        except OSError: self.font=ImageFont.load_default()
        if root is None: return
        self.window=tk.Toplevel(root,takefocus=False)
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.attributes("-topmost",True)
        self.window.configure(bg="#242522")
        self.label=tk.Label(self.window,bg="#242522",borderwidth=0,highlightthickness=0,takefocus=False)
        self.label.pack()
    def show(self,target,settings):
        if not settings.show_overlay or not self.window: return
        self.width,self.height=(150,30) if settings.overlay_style=="Compact" else (240,44)
        available=monitors()
        bounds=available.get(settings.overlay_display)
        if bounds is None:
            bounds=next(iter(available.values()),(0,0,self.root.winfo_screenwidth(),self.root.winfo_screenheight()))
            if settings.overlay_display=="Active display":
                px,py=self.root.winfo_pointerxy()
                bounds=next((b for b in available.values() if b[0]<=px<b[0]+b[2] and b[1]<=py<b[1]+b[3]),bounds)
        x,y,w,h=bounds
        self.window.geometry(f"{self.width}x{self.height}{x+(w-self.width)//2:+d}{y+h-self.height-24:+d}")
        self.visible=True
        self.window.deiconify()
    def draw(self, capture, settings, processing=False):
        if not self.visible or not self.window:
            return
        image = Image.new("RGBA", (self.width, self.height))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((0, 0, self.width - 1, self.height - 1), radius=self.height // 2, fill="#242522")
        center = self.height / 2
        draw.ellipse((11, center - 4, 19, center + 4), fill="#e26a65" if not processing else "#dfb258")
        if processing:
            draw.text((self.width / 2 + 5, center), "Processing…", fill="white", font=self.font, anchor="mm")
        else:
            elapsed = int(time.monotonic() - capture.started)
            bars = 11 if settings.show_timer else 15
            for index in range(bars):
                x = 28 + 6 * index
                height = 5 + capture.level * (self.height - 13) * (.4 + .6 * math.sin(index * 1.7 + elapsed) ** 2)
                draw.rounded_rectangle((x - 1, center - height / 2, x + 1, center + height / 2), radius=1, fill="#e5e7df")
            if settings.show_timer:
                draw.text((self.width - 12, center), f"{elapsed // 60}:{elapsed % 60:02d}", font=self.font, fill="white", anchor="rm")
        self.paint(image)

    def paint(self,image):
        self.photo=ImageTk.PhotoImage(image)
        self.label.configure(image=self.photo)
    def hide(self):
        self.visible=False
        if self.window: self.window.withdraw()
    def close(self):
        self.hide()
        if self.window: self.window.destroy(); self.window=None
