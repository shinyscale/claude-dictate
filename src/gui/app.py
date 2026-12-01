"""
Main application window for Claude Dictate GUI
Coordinates all GUI components and app logic.
"""

import threading
from tkinter import messagebox, filedialog
from typing import Optional

import customtkinter as ctk

from .theme import THEME, FONTS, resolve_fonts, WINDOW_WIDTH, WINDOW_HEIGHT, WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT, LEFT_PANEL_WIDTH
from .recorder import WaveformCanvas, StatusIndicator, ProgressBar, LoadingSpinner, GearSpinner, PulsingIndicator
from .editor import TextEditor
from .settings import SettingsPanel
from .widgets import Tooltip, HistoryPanel
from .tray import SystemTray, is_tray_available, get_tray_error, create_tray_icon
from .overlay import FloatingOverlay

from ..main import ClaudeDictate, HotkeyListener, SimpleHotkeyListener
from ..config import DEFAULT_CONFIG, AppConfig
from ..history import history_path, read_session_entries
from ..refiner import get_model_status
from ..lockfile import daemon_running


def is_running_in_wsl() -> bool:
    """Check if running under Windows Subsystem for Linux."""
    try:
        with open("/proc/version", "r") as f:
            version = f.read().lower()
            return "microsoft" in version or "wsl" in version
    except (FileNotFoundError, PermissionError):
        return False


class ClaudeDictateGUI(ctk.CTk):
    """Main application window."""

    def __init__(self):
        super().__init__()

        # Needs a live Tk interpreter to enumerate installed families, so it
        # runs after the root exists and before any widget is built.
        resolve_fonts()

        # Configure window
        self.title("Claude Dictate")
        self.configure(fg_color=THEME["bg_dark"])

        # Set taskbar icon (delayed to ensure window is ready)
        self.after(100, self._set_window_icon)

        # Set appearance
        ctk.set_appearance_mode("dark")

        # Load saved configuration or use defaults
        self.config = self._load_config()

        # Apply window geometry (saved or defaults)
        self._apply_window_geometry()

        # Set minimum window size
        self.minsize(WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT)

        # Initialize app
        self.app = ClaudeDictate(self.config)
        self._setup_callbacks()

        # State
        self.is_recording = False
        self.is_refining = False
        self._auto_refine_pending = False
        self.current_style = "clean"
        self.hotkey_listener: Optional[HotkeyListener] = None
        self.clear_hotkey_listener: Optional[SimpleHotkeyListener] = None
        self.system_tray: Optional[SystemTray] = None
        self._is_hidden_to_tray = False

        # The tray app is what pastes at the cursor. An editor opened on its
        # own used to take the hotkey for itself, and every dictation landed
        # in the editor's box instead of the window being typed in.
        self._daemon_spawned = self._ensure_daemon()

        # Create UI
        self._create_layout()
        self._bind_hotkey()

        # Connect waveform to audio level updates
        self.app.recorder.on_level_update = self._on_audio_level

        # Initialize floating overlay for recording feedback. It carries no
        # controls of its own -- Copy/Clear live in this window's toolbar.
        self.overlay = FloatingOverlay(self)

        # Initialize system tray if enabled
        self._init_system_tray()

        # Warn if minimize_to_tray was enabled but tray isn't available (e.g., running in WSL)
        self._check_tray_availability()

        # FR-012: Bind focus-out event for click-away behavior (when tray mode enabled)
        # Deliberately NOT bound any more (2026-11-09): clicking into another
        # app hid this window and overwrote the clipboard with the refined
        # text, undoing a copy made a second earlier.
        # self.bind("<FocusOut>", self._on_focus_out)

    def _set_window_icon(self) -> None:
        """Set the taskbar icon for the window."""
        try:
            import tempfile
            import os
            import sys
            from PIL import Image, ImageDraw

            # On Windows, set AppUserModelID so taskbar treats this as a separate app
            if sys.platform == 'win32':
                import ctypes
                app_id = 'ClaudeDictate.VoiceToText.1.0'
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)

            # Create icon with RGBA for proper Windows support
            size = 64
            image = Image.new('RGBA', (size, size), (30, 30, 30, 255))
            draw = ImageDraw.Draw(image)

            # Draw a microphone shape (scaled for 64x64)
            mic_color = (255, 107, 53, 255)  # Orange accent color
            scale = size / 32

            # Mic body
            draw.rounded_rectangle(
                [(int(11*scale), int(4*scale)), (int(21*scale), int(18*scale))],
                radius=int(5*scale),
                fill=mic_color
            )

            # Mic stand (arc)
            draw.arc(
                [(int(8*scale), int(10*scale)), (int(24*scale), int(24*scale))],
                start=0, end=180,
                fill=mic_color,
                width=int(2*scale)
            )

            # Mic stand vertical line
            draw.line(
                [(int(16*scale), int(22*scale)), (int(16*scale), int(26*scale))],
                fill=mic_color, width=int(2*scale)
            )

            # Mic stand base
            draw.line(
                [(int(11*scale), int(26*scale)), (int(21*scale), int(26*scale))],
                fill=mic_color, width=int(2*scale)
            )

            # Save as .ico file in app directory (more reliable than temp)
            app_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            ico_path = os.path.join(app_dir, "claude_dictate.ico")
            image.save(ico_path, format='ICO')
            print(f"[GUI] Created icon at {ico_path}")

            # Set icon using wm_iconbitmap (more reliable on Windows)
            if sys.platform == 'win32':
                self.wm_iconbitmap(ico_path)
            else:
                self.iconbitmap(ico_path)
            print(f"[GUI] Window icon set")
        except Exception as e:
            print(f"[GUI] Failed to set window icon: {e}")
            import traceback
            traceback.print_exc()

    def _apply_window_geometry(self) -> None:
        """Apply saved window geometry or use defaults."""
        width = self.config.get("window_width") or WINDOW_WIDTH
        height = self.config.get("window_height") or WINDOW_HEIGHT
        x = self.config.get("window_x")
        y = self.config.get("window_y")

        # Validate dimensions
        width = max(WINDOW_MIN_WIDTH, min(width, self.winfo_screenwidth()))
        height = max(WINDOW_MIN_HEIGHT, min(height, self.winfo_screenheight()))

        if x is not None and y is not None:
            # Validate position is on screen
            screen_width = self.winfo_screenwidth()
            screen_height = self.winfo_screenheight()
            x = max(0, min(x, screen_width - 100))
            y = max(0, min(y, screen_height - 100))
            self.geometry(f"{width}x{height}+{x}+{y}")
        else:
            self.geometry(f"{width}x{height}")

    def _save_window_geometry(self) -> None:
        """Save current window geometry to config."""
        try:
            self.config["window_width"] = self.winfo_width()
            self.config["window_height"] = self.winfo_height()
            self.config["window_x"] = self.winfo_x()
            self.config["window_y"] = self.winfo_y()

            # Persist to disk
            app_config = AppConfig.from_dict(self.config)
            app_config.save()
            print(f"[GUI] Window geometry saved: {self.winfo_width()}x{self.winfo_height()} at ({self.winfo_x()}, {self.winfo_y()})")
        except Exception as e:
            print(f"[GUI] Failed to save window geometry: {e}")

    def _load_config(self) -> dict:
        """Load configuration from disk or use defaults."""
        try:
            saved_config = AppConfig.load()
            config = saved_config.to_flat_dict()
            print(f"[GUI] Loaded saved configuration from {AppConfig.get_config_path()}")
            return config
        except Exception as e:
            print(f"[GUI] Could not load saved config: {e}, using defaults")
            return DEFAULT_CONFIG.copy()

    def _setup_callbacks(self) -> None:
        """Setup application callbacks."""
        self.app.on_recording_start = self._on_recording_start
        self.app.on_recording_stop = self._on_recording_stop
        self.app.on_transcription_complete = self._on_transcription_complete
        self.app.on_status_update = self._on_status_update

    def _create_layout(self) -> None:
        """Create the main layout."""
        # Header
        self._create_header()

        # Export toolbar (always visible)
        self._create_toolbar()

        # Main content
        content = ctk.CTkFrame(self, fg_color="transparent")
        content.pack(fill="both", expand=True, padx=24, pady=(0, 24))

        # Left panel container - fixed width
        left_container = ctk.CTkFrame(
            content,
            fg_color=THEME["bg_light"],
            corner_radius=12,
            width=LEFT_PANEL_WIDTH
        )
        left_container.pack(side="left", fill="y", padx=(0, 16))
        left_container.pack_propagate(False)

        # Scrollable frame inside the left container
        self.left_scroll = ctk.CTkScrollableFrame(
            left_container,
            fg_color="transparent",
            scrollbar_button_color=THEME["bg_medium"],
            scrollbar_button_hover_color=THEME["accent"]
        )
        self.left_scroll.pack(fill="both", expand=True)

        self._create_control_panel(self.left_scroll)

        # Session history sidebar (rightmost; collapsible). Packed before the
        # editors so pack gives the editors whatever space remains.
        self.history_panel = HistoryPanel(content)
        self.history_panel.pack(side="right", fill="y", padx=(16, 0))

        # Center panel - Text editors
        right_panel = ctk.CTkFrame(content, fg_color="transparent")
        right_panel.pack(side="left", fill="both", expand=True)
        self._create_editor_panel(right_panel)

        # The history file is shared with the tray daemon, so poll its mtime:
        # dictations made anywhere appear in the panel within a second or two.
        self._history_mtime = 0.0
        self.after(400, self._poll_history)

    def _create_header(self) -> None:
        """Create header with title and settings."""
        header = ctk.CTkFrame(self, fg_color="transparent", height=80)
        header.pack(fill="x", padx=24, pady=(24, 16))
        header.pack_propagate(False)

        # Logo and title
        title_frame = ctk.CTkFrame(header, fg_color="transparent")
        title_frame.pack(side="left")

        ctk.CTkLabel(
            title_frame,
            text="◉",
            font=(FONTS["title"][0], 32),
            text_color=THEME["accent"]
        ).pack(side="left", padx=(0, 12))

        ctk.CTkLabel(
            title_frame,
            text="Claude Dictate",
            font=FONTS["title"],
            text_color=THEME["text_primary"]
        ).pack(side="left")

        # Settings button
        settings_btn = ctk.CTkButton(
            header,
            text="⚙",
            font=(FONTS["title"][0], 20),
            width=44,
            height=44,
            fg_color="transparent",
            hover_color=THEME["bg_light"],
            command=self._open_settings
        )
        settings_btn.pack(side="right")
        Tooltip(settings_btn, "Settings")

        # Status indicator
        self.status = StatusIndicator(header)
        self.status.pack(side="right", padx=24)

    def _create_toolbar(self) -> None:
        """Create export toolbar below header."""
        toolbar = ctk.CTkFrame(self, fg_color=THEME["bg_light"], height=50, corner_radius=8)
        toolbar.pack(fill="x", padx=24, pady=(0, 16))
        toolbar.pack_propagate(False)

        # Left side - Export buttons
        export_frame = ctk.CTkFrame(toolbar, fg_color="transparent")
        export_frame.pack(side="left", fill="y", padx=12)

        ctk.CTkLabel(
            export_frame,
            text="Export:",
            font=FONTS["small"],
            text_color=THEME["text_secondary"]
        ).pack(side="left", padx=(0, 8))

        # Export buttons, each explained on hover. The old toolbar trashcan
        # moved into the editor panels, next to the text it clears.
        for label, tip, width, command in (
            ("📋 Copy", "Copy refined text (or raw if not refined)", 75, self._copy_to_clipboard),
            ("📝 .md", "Save as a Markdown file", 70, self._save_markdown),
            ("📄 .prd", "Save as a Product Requirements Document", 70, self._save_prd),
            ("🚀 Prompt", "Save as a Claude Code prompt", 90, self._save_prompt),
        ):
            btn = ctk.CTkButton(
                export_frame,
                text=label,
                font=FONTS["small"],
                width=width,
                height=34,
                fg_color=THEME["bg_medium"],
                hover_color=THEME["bg_dark"],
                command=command
            )
            btn.pack(side="left", padx=4)
            Tooltip(btn, tip)

        # Right side - Output directory
        right_frame = ctk.CTkFrame(toolbar, fg_color="transparent")
        right_frame.pack(side="right", fill="y", padx=12)

        # Output directory browse button
        browse_btn = ctk.CTkButton(
            right_frame,
            text="📁",
            font=FONTS["small"],
            width=40,
            height=34,
            fg_color=THEME["action_green"],
            hover_color=THEME["action_green_hover"],
            command=self._browse_output_dir
        )
        browse_btn.pack(side="right")
        Tooltip(browse_btn, "Choose the output folder for saved files")

        # Output directory entry
        self.output_dir_var = ctk.StringVar(value=self.config.get("output_dir", "./outputs"))
        self.output_dir_entry = ctk.CTkEntry(
            right_frame,
            textvariable=self.output_dir_var,
            font=FONTS["small"],
            fg_color=THEME["bg_medium"],
            border_color=THEME["border"],
            width=180,
            height=34,
            placeholder_text="Output directory..."
        )
        self.output_dir_entry.pack(side="right", padx=(0, 4))

        # Output label
        ctk.CTkLabel(
            right_frame,
            text="Save to:",
            font=FONTS["small"],
            text_color=THEME["text_secondary"]
        ).pack(side="right", padx=(0, 4))

    def _create_control_panel(self, parent) -> None:
        """Create recording control panel."""
        # Title
        ctk.CTkLabel(
            parent,
            text="Voice Input",
            font=FONTS["heading"],
            text_color=THEME["text_primary"]
        ).pack(anchor="w", padx=20, pady=(20, 8))

        ctk.CTkLabel(
            parent,
            text=f"Click button or use {self.config.get('hotkey', 'ctrl+shift')} hotkey",
            font=FONTS["small"],
            text_color=THEME["text_muted"]
        ).pack(anchor="w", padx=20, pady=(0, 16))

        # Waveform visualization
        self.waveform = WaveformCanvas(parent, height=80)
        self.waveform.pack(fill="x", padx=20, pady=(0, 12))

        # Progress bar (hidden by default)
        self.progress_bar = ProgressBar(parent)

        # Record button - click to toggle (more reliable than hold)
        self.record_btn = ctk.CTkButton(
            parent,
            text="🎤 Click to Record",
            font=FONTS["body"],
            height=56,
            fg_color=THEME["accent"],
            hover_color=THEME["accent_hover"],
            corner_radius=28,
            command=self._toggle_recording
        )
        self.record_btn.pack(fill="x", padx=20, pady=(0, 24))

        # Divider
        ctk.CTkFrame(parent, fg_color=THEME["border"], height=1).pack(fill="x", padx=20, pady=8)

        # Refinement options
        ctk.CTkLabel(
            parent,
            text="LLM Refinement",
            font=FONTS["heading"],
            text_color=THEME["text_primary"]
        ).pack(anchor="w", padx=20, pady=(16, 8))

        # Style selector dropdown
        style_frame = ctk.CTkFrame(parent, fg_color="transparent")
        style_frame.pack(fill="x", padx=20, pady=(0, 12))

        # Map display names to style codes
        self.style_map = {
            "Clean": "clean",
            "Professional": "professional",
            "Technical": "technical",
            "Casual": "casual",
            "PRD Format": "prd",
            "Light Markdown": "markdown",
            "Markdown": "bullets",
            "JSON Test Case": "json_prd",
        }
        style_names = list(self.style_map.keys())

        ctk.CTkLabel(
            style_frame,
            text="Style:",
            font=FONTS["small"],
            text_color=THEME["text_secondary"]
        ).pack(anchor="w", pady=(0, 4))

        self.style_var = ctk.StringVar(value="Clean")
        self.style_dropdown = ctk.CTkComboBox(
            style_frame,
            variable=self.style_var,
            values=style_names,
            font=FONTS["body"],
            fg_color=THEME["bg_medium"],
            border_color=THEME["border"],
            button_color=THEME["accent"],
            button_hover_color=THEME["accent_hover"],
            dropdown_fg_color=THEME["bg_medium"],
            height=36,
            state="readonly"
        )
        self.style_dropdown.pack(fill="x")

        # Refine button
        self.refine_btn = ctk.CTkButton(
            parent,
            text="✨ Refine with LLM",
            font=FONTS["body"],
            height=44,
            fg_color=THEME["action_green"],
            hover_color=THEME["action_green_hover"],
            command=self._refine_text
        )
        self.refine_btn.pack(fill="x", padx=20, pady=(8, 4))

        self.auto_refine = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(
            parent,
            text="Auto-refine after dictation",
            variable=self.auto_refine,
            command=self._request_auto_refine,
            font=FONTS["body"],
        ).pack(anchor="w", padx=20, pady=(4, 6))

        # Live model status: colored dot for load state, plus resident size
        # when LM Studio reports one. Polled so JIT loads/evictions show up.
        status_row = ctk.CTkFrame(parent, fg_color="transparent")
        status_row.pack(fill="x", padx=20, pady=(2, 4))

        self.model_dot = ctk.CTkLabel(
            status_row,
            text="○",
            font=(FONTS["small"][0], 12),
            text_color=THEME["text_muted"],
            width=14
        )
        self.model_dot.pack(side="left")

        self.model_label = ctk.CTkLabel(
            status_row,
            text="checking model...",
            font=FONTS["small"],
            text_color=THEME["text_muted"],
            anchor="w",
            justify="left",
            wraplength=LEFT_PANEL_WIDTH - 70
        )
        self.model_label.pack(side="left", padx=(4, 0))
        Tooltip(status_row, "Refinement model and whether it is resident in memory")

        self.after(600, self._poll_model_status)

        # Spinner container frame - always in layout, content shown/hidden
        self.spinner_container = ctk.CTkFrame(parent, fg_color="transparent", height=30)
        self.spinner_container.pack(fill="x", padx=20, pady=(0, 12))

        # Gear spinner for refinement (inside container, hidden by default)
        self.refine_spinner = GearSpinner(self.spinner_container)
        # Don't pack initially - will be shown when refining

    def _create_editor_panel(self, parent) -> None:
        """Create text editor panels."""
        # Top editor - Raw transcription. Carries the single trash button,
        # which clears BOTH panels (one wastebasket for the whole text area).
        self.raw_editor = TextEditor(
            parent, "Raw Transcription",
            on_clear=self._clear_editors,
            clear_tooltip="Clear both panels"
        )
        self.raw_editor.pack(fill="both", expand=True, pady=(0, 8))

        # Bottom editor - Refined text
        self.refined_editor = TextEditor(parent, "Refined Text")
        self.refined_editor.pack(fill="both", expand=True, pady=(8, 0))

    def _tray_app_present(self) -> bool:
        return daemon_running() or getattr(self, "_daemon_spawned", False)

    def _ensure_daemon(self) -> bool:
        """Start the tray app if it isn't running. True if we started it."""
        import os
        import subprocess
        import sys
        from pathlib import Path
        if os.name != "nt" or daemon_running():
            return False
        try:
            run_py = Path(__file__).resolve().parents[2] / "run.py"
            # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP: it must outlive
            # this window.
            subprocess.Popen(
                [sys.executable, str(run_py), "--daemon"],
                cwd=str(run_py.parent), close_fds=True,
                creationflags=0x00000008 | 0x00000200,
            )
            print("[GUI] Tray app was not running; started it")
            self.after(20000, self._check_daemon_started)
            return True
        except Exception as e:
            print(f"[GUI] Could not start the tray app: {e}")
            return False

    def _check_daemon_started(self) -> None:
        if self._daemon_spawned and not daemon_running():
            # Better a hotkey that fills the editor than no hotkey at all.
            self._daemon_spawned = False
            print("[GUI] Tray app did not come up; the editor takes the hotkey")
            self._bind_hotkey()

    def _bind_hotkey(self) -> None:
        """Bind keyboard hotkeys for recording and clear using pynput."""
        # Stop existing listeners
        if self.hotkey_listener:
            self.hotkey_listener.stop()
        if self.clear_hotkey_listener:
            self.clear_hotkey_listener.stop()

        # Record hotkey (hold-to-talk). If the tray daemon is running it
        # already owns this hotkey -- binding here too would record every
        # dictation twice, in two processes, with subtly different text.
        if daemon_running() or getattr(self, "_daemon_spawned", False):
            print("[GUI] Tray daemon owns the record hotkey; "
                  "editor uses the record button only")
        else:
            try:
                hotkey = self.config.get("hotkey", "ctrl+shift")
                self.hotkey_listener = HotkeyListener(
                    hotkey_combo=hotkey,
                    on_activate=lambda: self.after(0, self._start_recording),
                    on_deactivate=lambda: self.after(0, self._stop_recording)
                )
                self.hotkey_listener.start()
                print(f"[GUI] Record hotkey bound: {hotkey}")
            except Exception as e:
                print(f"Could not bind record hotkey: {e}")

        # Clear hotkey (press-once to clear transcript)
        try:
            clear_hotkey = self.config.get("clear_hotkey", "ctrl+alt+x")
            if clear_hotkey:
                self.clear_hotkey_listener = SimpleHotkeyListener(
                    hotkey_combo=clear_hotkey,
                    on_trigger=lambda: self.after(0, self._clear_editors)
                )
                self.clear_hotkey_listener.start()
                print(f"[GUI] Clear hotkey bound: {clear_hotkey}")
        except Exception as e:
            print(f"Could not bind clear hotkey: {e}")

    def _toggle_recording(self) -> None:
        """Toggle recording on/off."""
        print(f"[DEBUG] _toggle_recording called, is_recording={self.is_recording}")
        if self.is_recording:
            self._stop_recording()
        else:
            self._start_recording()

    def _start_recording(self) -> None:
        """Start recording."""
        print("[DEBUG] _start_recording called")
        if self.is_recording:
            print("[DEBUG] Already recording, returning")
            return

        try:
            self.is_recording = True
            self.record_btn.configure(text="🔴 Click to Stop", fg_color=THEME["error"])
            self.waveform.start_animation()
            self.status.set_status("Recording...", THEME["error"])
            # Update tray icon to show recording state
            if self.system_tray and self.system_tray.is_running:
                self.system_tray.update_icon(recording=True)
            # Show floating overlay for visual feedback (especially when minimized)
            if self.overlay:
                self.overlay.show_recording()
            print("[DEBUG] UI updated, starting recording thread")

            # Start recording in background
            def start():
                try:
                    print("[DEBUG] Background thread: calling app.start_recording()")
                    self.app.start_recording()
                    print("[DEBUG] Background thread: start_recording() returned")
                except Exception as e:
                    print(f"[DEBUG] Background thread error: {e}")
                    import traceback
                    traceback.print_exc()
                    error_msg = f"Recording error: {e}"
                    self.after(0, lambda msg=error_msg: self._on_error(msg))

            threading.Thread(target=start, daemon=True).start()
            print("[DEBUG] Recording thread started")

        except Exception as e:
            print(f"[DEBUG] Exception in _start_recording: {e}")
            import traceback
            traceback.print_exc()
            self._on_error(f"Failed to start recording: {e}")

    def _stop_recording(self) -> None:
        """Stop recording and transcribe."""
        if not self.is_recording:
            return

        self.is_recording = False
        self.record_btn.configure(text="🎤 Click to Record", fg_color=THEME["accent"])
        self.waveform.stop_animation()
        # Update tray icon to show idle state
        if self.system_tray and self.system_tray.is_running:
            self.system_tray.update_icon(recording=False)

        # Show progress bar
        self.progress_bar.show()
        self.progress_bar.set_progress(0.1, "Processing audio...")
        self.status.set_status("Processing...", THEME["warning"])

        # Stop recording in background
        def stop_and_transcribe():
            try:
                self.after(0, lambda: self.progress_bar.set_progress(0.3, "Transcribing..."))
                self.after(0, lambda: self.status.set_status("Transcribing...", THEME["warning"]))
                result = self.app.stop_recording()
                self.after(0, lambda: self.progress_bar.set_progress(1.0, "Done"))
                if not result:
                    self.after(0, lambda: self.status.set_status("No audio captured", THEME["warning"]))
                    # Show empty result in overlay when no audio captured
                    if self.overlay:
                        self.after(0, lambda: self.overlay.show_result(""))
                self.after(500, self.progress_bar.hide)
            except Exception as e:
                self.after(0, lambda: self._on_error(f"Transcription error: {e}"))
                self.after(0, self.progress_bar.hide)

        threading.Thread(target=stop_and_transcribe, daemon=True).start()

    def _on_error(self, message: str) -> None:
        """Handle and display errors."""
        self.is_recording = False
        self.record_btn.configure(text="🎤 Click to Record", fg_color=THEME["accent"])
        self.waveform.stop_animation()
        # Reset tray icon on error
        if self.system_tray and self.system_tray.is_running:
            self.system_tray.update_icon(recording=False)
        # Hide overlay on error
        if self.overlay:
            self.overlay.hide_overlay()
        self.status.set_status(message[:50], THEME["error"])
        print(f"Error: {message}")  # Also log to console

    def _on_audio_level(self, level: float) -> None:
        """Handle audio level updates - forward to waveform and overlay."""
        # Update main window waveform
        self.waveform.update_level(level)
        # Update overlay waveform (if visible)
        if self.overlay:
            self.overlay.update_audio_level(level)

    def _request_auto_refine(self) -> None:
        self._auto_refine_pending = self.auto_refine.get()
        if self._auto_refine_pending and not self.is_refining:
            self._auto_refine_pending = False
            self._refine_text(automatic=True)

    def _refine_text(self, *, automatic: bool = False) -> None:
        """Refine transcribed text with LLM."""
        if self.is_refining:
            return

        text = self.raw_editor.get_text()
        if not text.strip():
            print("[DEBUG] _refine_text: No text to refine")
            return

        self.is_refining = True

        # Convert display name to style code
        style_display = self.style_var.get()
        style = self.style_map.get(style_display, "clean")
        print(f"[DEBUG] _refine_text: Starting refinement with style='{style}' (display: '{style_display}'), text_len={len(text)}")

        # Show gear spinner animation inside container
        self.refine_spinner.pack(fill="x", expand=True)
        self.refine_spinner.start(f"Refining... ({len(text)} chars)")
        self.refine_btn.configure(state="disabled", text="⏳ Refining...")

        # Show progress bar too
        self.progress_bar.show()
        self.progress_bar.set_progress(0.2, f"Refining with {style} style...")

        app = self.app
        previous_draft = self.refined_editor.get_text()

        def refine():
            try:
                result = app.refine_text(text, style)
            except Exception as exc:
                print(f"[GUI] Refinement failed: {exc}")
                result = ""
            self.after(0, lambda: self._on_refine_complete(
                text, previous_draft, result, automatic
            ))

        threading.Thread(target=refine, daemon=True).start()

    def _on_refine_complete(
        self, source: str, previous_draft: str, result: str, automatic: bool
    ) -> None:
        """Called when refinement is complete - hide animations."""
        self.is_refining = False
        self.refine_spinner.stop()
        self.refine_spinner.pack_forget()
        self.refine_btn.configure(state="normal", text="✨ Refine with LLM")
        self.progress_bar.set_progress(1.0, "Done")
        self.progress_bar.hide()

        if (source == self.raw_editor.get_text()
                and previous_draft == self.refined_editor.get_text()):
            if result and result.strip():
                self.refined_editor.set_text(result)
                if automatic:
                    self.status.set_status("Refined draft ready", THEME["success"])
                else:
                    self.app.copy_to_clipboard(result)
                    self.status.set_status("Refined & copied to clipboard", THEME["success"])
            else:
                self.status.set_status("Refinement unavailable", THEME["warning"])

        if self._auto_refine_pending:
            self._request_auto_refine()

    def _copy_to_clipboard(self) -> None:
        """Copy refined or raw text to clipboard."""
        text = self.refined_editor.get_text() or self.raw_editor.get_text()
        if text.strip():
            self.app.copy_to_clipboard(text)

    def _save_markdown(self) -> None:
        """Save as markdown file."""
        text = self.refined_editor.get_text() or self.raw_editor.get_text()
        if text.strip():
            path = self.app.save_as_markdown(text)
            if path:
                messagebox.showinfo("Saved", f"Saved to:\n{path}")

    def _save_prd(self) -> None:
        """Save as PRD file."""
        text = self.refined_editor.get_text() or self.raw_editor.get_text()
        if text.strip():
            path = self.app.save_as_prd(text)
            if path:
                messagebox.showinfo("Saved", f"Saved to:\n{path}")

    def _save_prompt(self) -> None:
        """Save as Claude Code prompt."""
        text = self.refined_editor.get_text() or self.raw_editor.get_text()
        if text.strip():
            path = self.app.save_as_prompt(text)
            if path:
                messagebox.showinfo("Saved", f"Saved to:\n{path}")

    def _clear_editors(self) -> None:
        """Clear both text editors."""
        self.raw_editor.clear()
        self.refined_editor.clear()
        self.raw_editor.flash_cleared()
        self.status.set_status("Cleared", THEME["text_muted"])

    def _update_model_status_now(self) -> None:
        """One-shot model status fetch off the UI thread."""
        def work():
            backend = self.config.get("default_llm", "lm_studio")
            model = self.config.get("default_model", "")
            url_key = {"ollama": "ollama_url", "f235": "f235_url",
                       "local": "local_url"}.get(backend, "lm_studio_url")
            urls = {
                "ollama": self.config.get("ollama_url", ""),
                "lm_studio": self.config.get("lm_studio_url", ""),
                "local": self.config.get("local_url", ""),
                "f235": self.config.get("f235_url", ""),
            }
            status = get_model_status(
                backend, self.config.get(url_key, ""), model, urls=urls)
            # Auto mode: show what it resolved to, not the literal "auto".
            if "resolved_model" in status:
                resolved = status["resolved_model"]
                model = f"auto → {resolved}" if resolved else "auto (nothing loaded)"
            self.after(0, lambda: self._render_model_status(backend, model, status))

        threading.Thread(target=work, daemon=True).start()

    def _poll_model_status(self) -> None:
        """Keep the model load indicator fresh (JIT loads/evictions show up)."""
        self._update_model_status_now()
        self.after(10000, self._poll_model_status)

    def _render_model_status(self, backend: str, model: str, status: dict) -> None:
        try:
            state = status.get("state")
            if state == "loaded":
                dot, color = "●", THEME["success"]
                size = status.get("size_gb")
                text = f"{model} — loaded" + (f", {size} GB" if size else "")
            elif state == "not-loaded":
                dot, color = "○", THEME["text_muted"]
                text = f"{model} — loads on first use"
            elif state == "remote":
                dot, color = "●", THEME["accent"]
                text = f"{model} — remote ({backend})"
            else:
                dot, color = "○", THEME["warning"]
                text = f"{model} — backend unreachable"
            self.model_dot.configure(text=dot, text_color=color)
            self.model_label.configure(text=text)
        except Exception:
            pass  # window torn down mid-poll

    def _poll_history(self) -> None:
        """Refresh the session-history panel when the shared file changes."""
        try:
            mtime = history_path().stat().st_mtime
        except OSError:
            mtime = 0.0
        if mtime != self._history_mtime:
            self._history_mtime = mtime
            try:
                self.history_panel.refresh(read_session_entries())
            except Exception as e:
                print(f"[GUI] History refresh failed: {e}")
        self.after(1500, self._poll_history)

    def _browse_output_dir(self) -> None:
        """Open directory browser for output directory selection."""
        current = self.output_dir_var.get() or "./outputs"
        path = filedialog.askdirectory(
            initialdir=current,
            title="Select Output Directory"
        )
        if path:
            self.output_dir_var.set(path)
            self.config["output_dir"] = path
            # Update the app's exporter with new output directory
            if hasattr(self.app, 'exporter'):
                self.app.exporter.output_dir = path

    def _open_settings(self) -> None:
        """Open settings panel."""
        SettingsPanel(self, self.config, self._on_settings_save)

    def _on_settings_save(self, new_config: dict) -> None:
        """Handle settings save."""
        self.config.update(new_config)

        # Reinitialize app with new config
        self.app.cleanup()
        self.app = ClaudeDictate(self.config)
        self._setup_callbacks()

        # Reconnect waveform callback
        self.app.recorder.on_level_update = self.waveform.update_level

        # Rebind hotkey
        self._bind_hotkey()

        # Sync output directory to main UI
        if hasattr(self, 'output_dir_var'):
            self.output_dir_var.set(self.config.get("output_dir", "./outputs"))

        # Refresh the model indicator against the new backend/model at once
        # (the regular 10s poll would eventually catch it anyway)
        if hasattr(self, 'model_label'):
            self.model_label.configure(text="checking model...")
            self._update_model_status_now()

    # Callbacks
    def _on_recording_start(self) -> None:
        """Called when recording starts."""
        pass

    def _on_recording_stop(self) -> None:
        """Called when recording stops."""
        pass

    def _on_transcription_complete(self, text: str) -> None:
        """Called when transcription is complete. Appends to existing text and auto-copies."""
        def append():
            if not text or not text.strip():
                return
            current = self.raw_editor.get_text().strip()
            if current:
                self.raw_editor.set_text(current + " " + text)
            else:
                self.raw_editor.set_text(text)
            self.app.copy_to_clipboard(text)
            if self.overlay:
                self.overlay.show_result(text)
            if self.auto_refine.get():
                self._request_auto_refine()
        self.after(0, append)

    def _on_status_update(self, status: str) -> None:
        """Called when status updates."""
        def update():
            if status != "Ready" or not self.is_refining:
                self.status.set_status(status)

        self.after(0, update)

    def _on_focus_out(self, event) -> None:
        """FR-012: Handle click-away behavior when window loses focus.

        When minimize_to_tray is enabled and user clicks outside the window:
        - Copy current transcript to clipboard
        - Hide window to system tray
        """
        # Only activate click-away behavior when in tray mode
        if not self.config.get("minimize_to_tray", False):
            return

        # Don't trigger if recording is active
        if self.is_recording or self.is_refining:
            return

        # Don't trigger if already hidden
        if self._is_hidden_to_tray:
            return

        # Check if focus went to a child window (like settings dialog)
        # In that case, don't hide
        try:
            focused = self.focus_get()
            if focused is not None:
                # Focus is still within our app
                return
        except Exception:
            pass

        # Copy transcript to clipboard before hiding
        text = self.refined_editor.get_text() or self.raw_editor.get_text()
        if text and text.strip():
            self.app.copy_to_clipboard(text)
            print("[GUI] Click-away: copied transcript to clipboard")

        # Hide to tray
        self._hide_to_tray()
        print("[GUI] Click-away: hidden to tray")

    def _init_system_tray(self) -> None:
        """Initialize system tray if available and enabled."""
        if not is_tray_available():
            print("[GUI] System tray not available")
            return

        if self._tray_app_present():
            # The tray app already has the icon; a second one from this
            # window would be a duplicate with a different menu.
            return

        # Always create tray but only start if minimize_to_tray is enabled
        self.system_tray = SystemTray(
            on_show=self._show_from_tray,
            on_settings=self._open_settings,
            on_exit=self._exit_app
        )

        # Start tray icon if minimize to tray is enabled
        if self.config.get("minimize_to_tray", False):
            self.system_tray.start()
            print("[GUI] System tray started (minimize_to_tray enabled)")

    def _check_tray_availability(self) -> None:
        """Show warning if tray was requested but isn't available."""
        if not self.config.get("minimize_to_tray", False):
            return  # User didn't enable tray, no warning needed

        if is_tray_available():
            return  # Tray is available, all good

        # Tray was requested but isn't available
        tray_error = get_tray_error()
        if is_running_in_wsl():
            message = (
                "System tray is not available when running in WSL.\n\n"
                "To use system tray functionality, run Claude Dictate "
                "natively on Windows using run_windows.bat"
            )
        elif tray_error:
            message = (
                f"System tray unavailable: {tray_error}\n\n"
                "Try running: pip install pystray Pillow\n\n"
                "The 'minimize to tray' setting has been disabled."
            )
        else:
            message = (
                "System tray is not available on this platform.\n\n"
                "The 'minimize to tray' setting has been disabled."
            )

        # Disable the setting since it can't work
        self.config["minimize_to_tray"] = False
        app_config = AppConfig.from_dict(self.config)
        app_config.save()

        # Show warning after window is visible
        self.after(100, lambda: messagebox.showwarning("System Tray Unavailable", message))

    def _show_from_tray(self) -> None:
        """Show window from system tray."""
        self._is_hidden_to_tray = False
        self.deiconify()
        self.lift()
        self.focus_force()
        print("[GUI] Window restored from tray")

    def _hide_to_tray(self) -> None:
        """Hide window to system tray."""
        print("[GUI] _hide_to_tray called")

        if not is_tray_available():
            print("[GUI] Tray not available, cannot hide to tray")
            return

        if not self.system_tray:
            print("[GUI] SystemTray object not created, initializing now")
            self._init_system_tray()

        if not self.system_tray:
            print("[GUI] Failed to create SystemTray")
            return

        # Ensure tray is running
        if not self.system_tray.is_running:
            print("[GUI] Starting system tray...")
            success = self.system_tray.start()
            if not success:
                print("[GUI] Failed to start system tray")
                return

        self._is_hidden_to_tray = True
        self._save_window_geometry()
        self.withdraw()
        print("[GUI] Window hidden to tray successfully")

    def _exit_app(self) -> None:
        """Exit the application completely."""
        self._is_hidden_to_tray = False
        self._save_window_geometry()

        # Stop system tray
        if self.system_tray:
            self.system_tray.stop()

        # Cleanup
        self.app.cleanup()

        # Stop all hotkey listeners
        if self.hotkey_listener:
            self.hotkey_listener.stop()
        if self.clear_hotkey_listener:
            self.clear_hotkey_listener.stop()

        self.destroy()

    def on_closing(self) -> None:
        """Handle window close."""
        # The tray app keeps running without this window, so there is
        # nothing to hide to: closing the editor just closes the editor.
        if self._tray_app_present():
            self._exit_app()
            return

        # If minimize to tray is enabled, hide instead of exit
        if self.config.get("minimize_to_tray", False) and is_tray_available():
            self._hide_to_tray()
            return

        # Otherwise exit normally
        self._exit_app()


def run_gui() -> None:
    """Run the GUI application."""
    from ..logfile import start_logging
    start_logging("editor")
    import os
    from .. import shortcut
    shortcut.set_process_app_id()  # before any window exists
    app = ClaudeDictateGUI()
    app.protocol("WM_DELETE_WINDOW", app.on_closing)
    if os.name == "nt":
        import ctypes
        # winfo_id() is Tk's inner child; the taskbar button belongs to its parent.
        app.after(300, lambda: shortcut.tag_window(
            ctypes.windll.user32.GetParent(app.winfo_id())))
    app.mainloop()


if __name__ == "__main__":
    run_gui()
