"""Use the project's original icon, fonts and palette on the Windows desktop."""

import shutil
import subprocess
from pathlib import Path

from PIL import Image

from letters import resource_path

CREAM = "#ece7dc"
INK = "#2a2825"
GREEN = "#034f46"


def register_fonts():
    # Fonts are shipped by the Arch installer; unpacked runs use fontconfig.
    target = Path.home()/".local/share/fonts/notype-arch"
    target.mkdir(parents=True, exist_ok=True)
    for path in resource_path("Fonts").glob("*.ttf"):
        destination = target/path.name
        if not destination.exists():
            shutil.copyfile(path, destination)
    subprocess.run(["fc-cache", "-f", str(target)], check=False)


def app_icon():
    try:
        with Image.open(resource_path("AppIcon-Source.png")) as image:
            return image.convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS)
    except OSError:
        return None
