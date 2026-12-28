"""XDG desktop-session autostart."""
import os
from pathlib import Path
import sys

def startup_command():
    return '"' + sys.executable.replace('"','\\"') + '" "' + str(Path(__file__).resolve().with_name("app.py")).replace('"','\\"') + '" --background'

def set_startup(enabled):
    path=Path(os.environ.get("XDG_CONFIG_HOME",Path.home()/".config"))/"autostart"/"notype-arch.desktop"
    if enabled:
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text("[Desktop Entry]\nType=Application\nName=Notype Arch\nExec="+startup_command()+"\nTerminal=false\n")
    else: path.unlink(missing_ok=True)
