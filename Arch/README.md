# Notype Arch — Windows-client port (development preview)

This independent sibling of the Rust Linux client takes the Windows Python/Tkinter code, including its original UI structure, fonts, icon, settings, onboarding, provider pipeline, history, Prompt Lab, and Typewriter Box/Studio. Windows APIs are replaced with Linux integrations. It does not overwrite the existing Linux or Windows installations.

## Install on Arch

Extract the complete archive, open a terminal in its root and run:

```bash
bash Arch/install.sh
```

The installer prompts for system prerequisites via pacman, then creates a per-user virtual environment and adds **Notype Arch** to your application menu. It uses pip for the existing Python dependencies; internet access is required. Start it from the menu or run `~/.local/bin/notype-arch`. Do not run the app as root. The installer does not enable launch-at-login unless you enable that setting. Configure your existing speech and cleanup API keys in onboarding.

## Shortcuts

**X11**: default shortcuts are Ctrl+Shift+Space (hold), Ctrl+Alt+Space (toggle) and Ctrl+Alt+V (paste again). Exact chord matching and side-specific modifiers are retained. Polling does not reserve shortcuts from other applications; choose conflict-free combinations. X11 direct typing is limited to ASCII; Unicode and multiline text use the guarded clipboard fallback in Automatic mode.

**Wayland / Hyprland**: global shortcuts are compositor-owned. Use your existing Hyprland config and add binds such as:

```ini
bind = CTRL SHIFT, SPACE, exec, ~/.local/bin/notype-arch --shortcut hold
bindr = CTRL SHIFT, SPACE, exec, ~/.local/bin/notype-arch --shortcut hold:up
bind = CTRL ALT, SPACE, exec, ~/.local/bin/notype-arch --shortcut toggle
bind = CTRL ALT, V, exec, ~/.local/bin/notype-arch --shortcut paste
```

**Sway**: equivalent compositor binds:

```ini
bindsym Ctrl+Shift+space exec ~/.local/bin/notype-arch --shortcut hold
bindsym --release Ctrl+Shift+space exec ~/.local/bin/notype-arch --shortcut hold:up
bindsym Ctrl+Alt+space exec ~/.local/bin/notype-arch --shortcut toggle
bindsym Ctrl+Alt+v exec ~/.local/bin/notype-arch --shortcut paste
```

If you change app shortcuts, update compositor binds accordingly. Manual Edit Mode may use actions `edit_hold`, `edit_hold:up` and `edit_toggle`. Other Wayland compositors may bind toggle to the launcher but automatic insertion is disabled when focus cannot be validated. The `wtype` virtual-keyboard protocol is compositor-dependent.

## Feature coverage and differences

- The Windows UI, all settings screens, all onboarding screens, API model configuration, speech/cleanup (including fallback and streaming), macros, Google routing, history/retry and Typewriter editor/export code are retained.
- Microphone input and warmup use PortAudio; sounds play through PortAudio, and optional output muting uses PulseAudio-compatible pactl.
- Linux APIs for focus and app routing use xdotool or supported compositor commands; AT-SPI provides selected text, nearby context and guarded replacement for accessible editable controls. Background replacement is intentionally **not** attempted when the original focused field cannot be verified. Password fields exposed by AT-SPI are blocked.
- Clipboard preservation is conservative: it refuses unsupported rich/multiformat data rather than discarding it, restores only if the current text still matches, and cannot guarantee restoration against identical-text copies or compositor clipboard managers. No cloud clipboard service is added.
- Screenshot context is optional: X11 active-window crop; Wayland desktop fallback only with explicit opt-in and grim installed. Unsupported captures fail closed.
- Overlay uses Tk instead of the Windows layered window; visual rendering is preserved but exact non-activation/click-through and monitor behavior are not assured on Wayland.
- Tray support depends on the desktop's tray implementation. Without a menu backend the main window minimizes rather than disappearing. Launch the app again to reopen it.
- Remembered API keys and encrypted retained history require an unlocked Secret Service (e.g. GNOME Keyring or compatible KWallet). History and keys are never written as plaintext substitutes. Use the session environment variable GROQ_API_KEY or enter a key for the session if a keyring is unavailable.
- Existing Windows Authenticode self-updates do not apply to Linux. Release checking is retained for Arch artifacts; unsigned automatic installation is disabled. Update by installing a new verified archive.
- This is a source installer, not a precompiled pacman package. Existing Rust Linux client and its settings stay untouched. Settings are stored in `$XDG_CONFIG_HOME/notype-arch` (default `~/.config/notype-arch`).

## Verification

Run `python -m unittest discover -s Arch` from the full checkout with Python requirements installed. For UI smoke: `~/.local/share/notype-arch/.venv/bin/python ~/.local/share/notype-arch/Arch/app.py --self-test`. Live microphone, focus, keyboard/clipboard, tray, accessibility, Wayland compositor and UI behavior require a real Arch desktop test before claiming complete parity.
