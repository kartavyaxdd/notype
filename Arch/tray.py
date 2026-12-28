"""Use the desktop's notification tray when available; otherwise keep the window accessible."""
try:
    import pystray
except (ImportError, OSError, RuntimeError, ValueError):
    class MenuItem:
        def __init__(self,*args,**kwargs): pass
    class Menu:
        def __init__(self,*args): pass
    class Icon:
        HAS_MENU=False
        def __init__(self,name,icon,title,menu):
            self.icon=icon;self.title=title
        def run(self): pass
        def stop(self): pass
    class pystray:
        MenuItem=MenuItem
        Menu=Menu
        Icon=Icon
