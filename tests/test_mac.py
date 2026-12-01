"""
Mac-specific checks for Claude Dictate: the hold-to-talk hotkey parses,
the paste combo is Cmd+V everywhere on a Mac (terminals too), the Windows
defaults are untouched, the settings file lands in ~/.config, and the
foreground-window helper never raises.

No Mac, microphone, display or GPU needed:

    python -m unittest discover -s tests -v

f235 (this dev box) has none of pynput, customtkinter or tkinter itself
installed -- only the real app's three target machines (Windows, and now
the Mac) carry those. The stubs below stand in just long enough to import
the modules under test; they are never asked to do anything real.
"""

import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _stub_module(name: str, **attrs) -> None:
    """Install a fake module at sys.modules[name] if the real one can't be
    imported. Only ever used for modules whose real code this suite does
    not exercise -- just enough surface for an import to succeed."""
    if name in sys.modules:
        return
    try:
        __import__(name)
    except ImportError:
        mod = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(mod, k, v)
        sys.modules[name] = mod


# The package import (src/__init__.py -> src/audio.py) pulls in pyaudio on
# any non-Mac platform; this dev box has neither real pyaudio nor the Mac's
# sounddevice path, so it needs the same stub tests/test_dictate.py uses.
_stub_module("pyaudio", PyAudio=object, Stream=object, paInt16=8)
_stub_module("pyperclip", copy=lambda *a, **k: None, paste=lambda: "")

if "pynput" not in sys.modules:
    try:
        import pynput  # noqa: F401
    except ImportError:
        class _Key:
            pass

        for _name in ("ctrl", "ctrl_l", "ctrl_r", "shift", "shift_l", "shift_r",
                      "alt", "alt_l", "alt_r", "cmd", "cmd_l", "cmd_r",
                      "space", "enter", "tab", "insert", "backspace"):
            setattr(_Key, _name, object())

        _keyboard = types.ModuleType("pynput.keyboard")
        _keyboard.Key = _Key
        _keyboard.Listener = object
        _keyboard.Controller = object
        _mouse = types.ModuleType("pynput.mouse")
        _mouse.Listener = object
        _pynput = types.ModuleType("pynput")
        _pynput.keyboard = _keyboard
        _pynput.mouse = _mouse
        sys.modules["pynput"] = _pynput
        sys.modules["pynput.keyboard"] = _keyboard
        sys.modules["pynput.mouse"] = _mouse

if "tkinter" not in sys.modules:
    try:
        import tkinter  # noqa: F401
    except ImportError:
        _tk = types.ModuleType("tkinter")
        _tk.TclError = type("TclError", (Exception,), {})
        _tkfont = types.ModuleType("tkinter.font")
        _tk.font = _tkfont
        sys.modules["tkinter"] = _tk
        sys.modules["tkinter.font"] = _tkfont

if "customtkinter" not in sys.modules:
    try:
        import customtkinter  # noqa: F401
    except ImportError:
        class _CTkWidget:
            def __init__(self, *a, **k):
                pass

        _ctk = types.ModuleType("customtkinter")
        _ctk.CTk = _CTkWidget
        _ctk.CTkFrame = _CTkWidget
        _ctk.CTkToplevel = _CTkWidget
        _ctk.CTkFont = _CTkWidget
        sys.modules["customtkinter"] = _ctk

from src.main import HotkeyListener, _key_variants  # noqa: E402
from src.config import AppConfig  # noqa: E402

# src/gui/__init__.py eagerly imports app.py, recorder.py, editor.py and
# settings.py along with daemon.py -- all real GUI modules this suite has
# no reason to load. Stubbing the package lets "import src.gui.daemon"
# pull in just that one file (plus its own light dependencies: theme.py,
# tray.py, overlay.py), via the stub's __path__.
if "src.gui" not in sys.modules:
    _gui_pkg = types.ModuleType("src.gui")
    _gui_pkg.__path__ = [str(ROOT / "src" / "gui")]
    sys.modules["src.gui"] = _gui_pkg

from src.gui.daemon import DictateDaemon, _foreground_window  # noqa: E402


class MacHotkey(unittest.TestCase):
    def test_default_hotkey_is_option_command_on_darwin(self):
        with mock.patch("src.config.sys.platform", "darwin"):
            self.assertEqual(AppConfig().hotkey.record_hotkey, "alt+cmd")

    def test_default_hotkey_stays_ctrl_shift_on_windows(self):
        with mock.patch("src.config.sys.platform", "win32"):
            self.assertEqual(AppConfig().hotkey.record_hotkey, "ctrl+shift")

    def test_mac_hotkey_string_parses_to_alt_and_cmd(self):
        hk = HotkeyListener("alt+cmd", on_activate=lambda: None,
                            on_deactivate=lambda: None)
        self.assertEqual(hk.hotkey_keys, {"alt", "cmd"})

    def test_key_variants_skips_names_missing_on_this_backend(self):
        # The real Mac pynput backend has no ctrl_l (no left/right split
        # for that key) and no Insert key at all -- reproduces the
        # AttributeError a real Mac run hit before this was guarded.
        class _MacLikeKey:
            ctrl = object()
            ctrl_r = object()

        with mock.patch("src.main.keyboard.Key", _MacLikeKey):
            result = _key_variants("ctrl", "ctrl_l", "ctrl_r")
        self.assertEqual(result, {_MacLikeKey.ctrl, _MacLikeKey.ctrl_r})


class MacPasteCombo(unittest.TestCase):
    def _daemon(self, config: dict) -> DictateDaemon:
        # Bypasses __init__ entirely (no Tk root, no audio device, no
        # hotkey listener) -- _paste_combo_for only reads self.config.
        d = DictateDaemon.__new__(DictateDaemon)
        d.config = config
        return d

    def test_darwin_defaults_paste_cmd_v_everywhere(self):
        with mock.patch("src.config.sys.platform", "darwin"):
            cfg = AppConfig().to_flat_dict()
        d = self._daemon(cfg)
        self.assertEqual(d._paste_combo_for("Untitled", "TextEdit"), "cmd+v")
        self.assertEqual(d._paste_combo_for("zach@macbook", "Terminal"), "cmd+v")
        self.assertEqual(d._paste_combo_for("zach@macbook", "iTerm2"), "cmd+v")

    def test_windows_defaults_unchanged(self):
        with mock.patch("src.config.sys.platform", "win32"):
            cfg = AppConfig().to_flat_dict()
        d = self._daemon(cfg)
        self.assertEqual(cfg["paste_key"], "ctrl+v")
        self.assertEqual(cfg["terminal_paste_key"], "ctrl+shift+v")
        self.assertEqual(d._paste_combo_for("C:\\Users", "CabinetWClass"), "ctrl+v")
        self.assertEqual(
            d._paste_combo_for("zach@f235", "CASCADIA_HOSTING_WINDOW_CLASS"),
            "ctrl+shift+v")


class MacConfigPath(unittest.TestCase):
    def test_config_path_is_dot_config_claude_dictate(self):
        # get_config_path() checks for a config.json in the CWD first; a
        # fresh tmp dir with no such file, actually chdir'd into (not just
        # Path.home() mocked), is what forces the ~/.config branch.
        import os
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            prev_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with mock.patch("src.config.Path.home", return_value=fake_home):
                    path = AppConfig.get_config_path()
            finally:
                os.chdir(prev_cwd)
            self.assertEqual(path, fake_home / ".config" / "claude-dictate" / "config.json")


class MacForegroundWindow(unittest.TestCase):
    def test_returns_empty_tuple_when_not_on_a_mac(self):
        # This suite runs on Linux (f235); os.name is "posix", same as a
        # Mac's, so the real sys.platform ("linux") is what keeps this on
        # the always-empty path -- same contract Windows already relied on.
        self.assertEqual(_foreground_window(), (None, "", ""))

    def test_returns_frontmost_app_name_on_darwin(self):
        fake_result = mock.Mock(stdout="TextEdit\n")
        with mock.patch("src.gui.daemon.sys.platform", "darwin"), \
             mock.patch("src.gui.daemon.subprocess.run", return_value=fake_result):
            self.assertEqual(_foreground_window(), (None, "TextEdit", "TextEdit"))

    def test_never_raises_on_darwin_when_osascript_fails(self):
        with mock.patch("src.gui.daemon.sys.platform", "darwin"), \
             mock.patch("src.gui.daemon.subprocess.run",
                        side_effect=OSError("no osascript")):
            self.assertEqual(_foreground_window(), (None, "", ""))


if __name__ == "__main__":
    unittest.main()
