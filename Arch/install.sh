#!/usr/bin/env bash
set -euo pipefail
if [[ $EUID == 0 ]]; then echo "Run as your normal desktop user, not root."; exit 1; fi
if [[ ! -f /etc/arch-release ]]; then echo "This installer targets Arch Linux."; exit 1; fi
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
root="$(dirname "$here")"
for file in "$here/app.py" "$root/Resources/AppIcon-Source.png" "$root/Resources/Fonts/SpecialElite-Regular.ttf" "$root/LICENSE"; do
    [[ -f "$file" ]] || { echo "Missing $file; extract the full archive first."; exit 1; }
done
echo "Installing system prerequisites (pacman will ask for confirmation)."
sudo pacman -S --needed python python-pip tk portaudio libpulse xdotool xclip wl-clipboard wtype pavucontrol fontconfig python-atspi python-gobject libnotify
target="${XDG_DATA_HOME:-$HOME/.local/share}/notype-arch"
bin="$HOME/.local/bin"
applications="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$target/Arch" "$target/Resources" "$bin" "$applications"
cp "$here/"*.py "$here/requirements.txt" "$here/README.md" "$target/Arch/"
cp -r "$root/Resources/Fonts" "$target/Resources/"
cp "$root/Resources/AppIcon-Source.png" "$target/Resources/"
cp "$root/LICENSE" "$root/Info.plist" "$target/"
python -m venv --system-site-packages "$target/.venv"
"$target/.venv/bin/python" -m pip install -r "$target/Arch/requirements.txt"
cat > "$bin/notype-arch" <<EOF
#!/usr/bin/env bash
exec "$target/.venv/bin/python" "$target/Arch/app.py" "\$@"
EOF
chmod 755 "$bin/notype-arch"
cat > "$applications/notype-arch.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Notype Arch
Comment=Voice dictation and Typewriter Studio
Exec="$bin/notype-arch"
Icon=$target/Resources/AppIcon-Source.png
Terminal=false
Categories=Utility;Accessibility;
EOF
echo "Installed. Launch Notype Arch from the application menu or run $bin/notype-arch."
if [[ -n "${WAYLAND_DISPLAY:-}" ]]; then echo "Wayland detected. See $target/Arch/README.md for your compositor's shortcut bindings."; fi
