"""Dark-themed translucent always-on-top tkinter overlay with Win32 click-through,
multiple named OCR chat areas with paging tabs, Save/Load Profiles,
true transparent-BG crisp subtitle text mode, and Alt-Tab guard.
"""

from __future__ import annotations

import ctypes
import queue
import sys
import threading
import tkinter as tk
from tkinter import filedialog, simpledialog, ttk
from typing import Dict, List, Optional, Tuple

from . import __version__
from .chatlog_reader import ChatLogTailer, ChatMessage
from .ocr_reader import OCR_AVAILABLE, OcrChatWatcher
from .config import (
    AppConfig,
    CHANNEL_ORDER,
    PRIVATE_CHANNELS,
    SavedVarsWatcher,
    VALID_LANGS,
    load_config,
    save_config,
)
from .glossary_engine import GlossaryEngine
from .translator import TranslationResult, TranslationService

# Win32 extended window style constants for click-through mode
_GWL_EXSTYLE = -20
_WS_EX_LAYERED = 0x00080000
_WS_EX_TRANSPARENT = 0x00000020

# Dark overlay palette & chroma-key for 100% crisp-text transparent background
_BG_ROOT = "#12151c"
_BG_BAR = "#1b202b"
_BG_TAB = "#161b24"
_BG_BTN = "#262d3d"
_BG_BTN_HOVER = "#343e54"
_BG_BTN_ACTIVE = "#2563eb"
_FG_TEXT = "#e6e9ef"
_FG_MUTED = "#8c96a8"
_BORDER = "#2d3545"
_TRANSPARENT_KEY = "#010203"

# WoW Classic Era style channel colors
_CHANNEL_COLORS: Dict[str, str] = {
    "CHANNEL": "#ffc0c0",
    "SAY": "#ffffff",
    "YELL": "#ff5555",
    "PARTY": "#aaaaff",
    "RAID": "#ff8c1a",
    "GUILD": "#40ff40",
    "OFFICER": "#40c040",
    "WHISPER": "#ff80ff",
    "EMOTE": "#ff8040",
}

# Distinct high-contrast palette for up to 8 named OCR chat areas:
# (bright_outline_and_label_hex, rich_tab_active_bg_hex)
_AREA_PALETTE: Tuple[Tuple[str, str], ...] = (
    ("#60a5fa", "#2563eb"),  # 1: Blue
    ("#34d399", "#059669"),  # 2: Emerald
    ("#fbbf24", "#d97706"),  # 3: Amber
    ("#f472b6", "#db2777"),  # 4: Pink
    ("#a78bfa", "#7c3aed"),  # 5: Violet
    ("#22d3ee", "#0891b2"),  # 6: Cyan
    ("#fb923c", "#ea580c"),  # 7: Orange
    ("#a3e635", "#65a30d"),  # 8: Lime
)

_ENGINE_BADGES: Dict[str, Tuple[str, str]] = {
    "glossary": ("[G]", "#34d399"),
    "google": ("[GT]", "#60a5fa"),
    "fallback": ("[FB]", "#fbbf24"),
    "passthrough": ("", _FG_MUTED),
}


def _set_win32_click_through(widget: tk.Misc, enabled: bool) -> bool:
    """Toggle WS_EX_LAYERED | WS_EX_TRANSPARENT on Windows for true click-through (x64-safe, F-16)."""
    if sys.platform != "win32":
        return False
    try:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        user32.GetParent.argtypes = [wintypes.HWND]
        user32.GetParent.restype = wintypes.HWND
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
        user32.SetWindowLongW.restype = ctypes.c_long

        hwnd = widget.winfo_id()
        parent = user32.GetParent(hwnd)
        if parent:
            hwnd = parent
        style = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
        if enabled:
            new_style = style | _WS_EX_LAYERED | _WS_EX_TRANSPARENT
        else:
            new_style = style & ~_WS_EX_TRANSPARENT
        user32.SetWindowLongW(hwnd, _GWL_EXSTYLE, new_style)
        return True
    except Exception:
        return False


def _enable_dpi_awareness() -> None:
    """Ensure 1:1 pixel coordinates between Tkinter region selector and PIL ImageGrab on Windows."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class _RegionSelector(tk.Toplevel):
    """Full-screen translucent overlay allowing the user to drag-select a WoW chat box,
    while displaying colored outlines of all already-taken chat areas matching their tabs.
    """

    def __init__(
        self,
        parent: tk.Tk,
        area_name: str,
        on_selected,
        active_color: str = "#22c55e",
        existing_boxes: Optional[List[Tuple[str, List[int], str, bool]]] = None,
    ) -> None:
        super().__init__(parent)
        self._on_selected = on_selected
        self._active_color = active_color or "#22c55e"
        self._start_x = 0
        self._start_y = 0
        self._rect_id = None

        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.attributes("-alpha", 0.35)
        self.configure(bg="#000000")

        # Multi-monitor virtual desktop bounds on Windows (P2-02)
        vx, vy = 0, 0
        vw = self.winfo_screenwidth()
        vh = self.winfo_screenheight()
        if sys.platform == "win32":
            try:
                user32 = ctypes.windll.user32
                vx = int(user32.GetSystemMetrics(76))  # SM_XVIRTUALSCREEN
                vy = int(user32.GetSystemMetrics(77))  # SM_YVIRTUALSCREEN
                vw = int(user32.GetSystemMetrics(78))  # SM_CXVIRTUALSCREEN
                vh = int(user32.GetSystemMetrics(79))  # SM_CYVIRTUALSCREEN
            except Exception:
                pass
        self._vx = vx
        self._vy = vy
        self.geometry(f"{vw}x{vh}{vx:+d}{vy:+d}")
        self.config(cursor="crosshair")

        self._canvas = tk.Canvas(self, bg="#000000", highlightthickness=0, cursor="crosshair")
        self._canvas.pack(fill="both", expand=True)

        # Draw colored outlines for all existing taken chat areas so user sees what is already occupied
        for ex_name, ex_region, ex_color, is_current in (existing_boxes or []):
            if not ex_region or len(ex_region) != 4:
                continue
            rx1 = int(ex_region[0]) - vx
            ry1 = int(ex_region[1]) - vy
            rx2 = int(ex_region[2]) - vx
            ry2 = int(ex_region[3]) - vy
            if (rx2 - rx1) < 10 or (ry2 - ry1) < 10:
                continue
            if is_current:
                self._canvas.create_rectangle(
                    rx1, ry1, rx2, ry2,
                    outline=ex_color, width=2, dash=(6, 4),
                )
                tag_label = f" {ex_name} (Current) "
            else:
                self._canvas.create_rectangle(
                    rx1, ry1, rx2, ry2,
                    outline=ex_color, width=3, fill=ex_color, stipple="gray12",
                )
                tag_label = f" {ex_name} (Taken) "
            # High-contrast dark label pill with matching colored border & text
            lbl_y = max(14, ry1 - 12)
            txt_id = self._canvas.create_text(
                rx1 + 4,
                lbl_y,
                text=tag_label,
                fill=ex_color,
                font=("Segoe UI", 10, "bold"),
                anchor="w",
            )
            bbox = self._canvas.bbox(txt_id)
            if bbox:
                bg_id = self._canvas.create_rectangle(
                    bbox[0] - 2, bbox[1] - 1, bbox[2] + 2, bbox[3] + 1,
                    fill="#0b0f17", outline=ex_color, width=2,
                )
                self._canvas.tag_lower(bg_id, txt_id)

        # Center instruction banner colored to match the new/active area's tab
        banner_txt = self._canvas.create_text(
            vw // 2,
            vh // 2 - 40,
            text=f"  Drag a box around WoW Chat Area '{area_name}'  (Press ESC to cancel)  ",
            fill=self._active_color,
            font=("Segoe UI", 16, "bold"),
        )
        bb = self._canvas.bbox(banner_txt)
        if bb:
            bb_bg = self._canvas.create_rectangle(
                bb[0] - 8, bb[1] - 4, bb[2] + 8, bb[3] + 4,
                fill="#0b0f17", outline=self._active_color, width=2,
            )
            self._canvas.tag_lower(bb_bg, banner_txt)

        self._canvas.bind("<ButtonPress-1>", self._on_press)
        self._canvas.bind("<B1-Motion>", self._on_drag)
        self._canvas.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Escape>", lambda _e: self.destroy())
        self.focus_force()

    def _on_press(self, event: tk.Event) -> None:
        self._start_x = event.x_root
        self._start_y = event.y_root
        cx = event.x_root - self._vx
        cy = event.y_root - self._vy
        if self._rect_id is not None:
            self._canvas.delete(self._rect_id)
        self._rect_id = self._canvas.create_rectangle(
            cx, cy, cx, cy,
            outline=self._active_color, width=3, fill=self._active_color, stipple="gray25",
        )

    def _on_drag(self, event: tk.Event) -> None:
        if self._rect_id is not None:
            self._canvas.coords(
                self._rect_id,
                self._start_x - self._vx,
                self._start_y - self._vy,
                event.x_root - self._vx,
                event.y_root - self._vy,
            )

    def _on_release(self, event: tk.Event) -> None:
        x1, x2 = sorted((int(self._start_x), int(event.x_root)))
        y1, y2 = sorted((int(self._start_y), int(event.y_root)))
        self.destroy()
        if (x2 - x1) >= 40 and (y2 - y1) >= 20:
            self._on_selected([x1, y1, x2, y2])


class _SettingsDialog(tk.Toplevel):
    """Modal settings window for channels, OCR behavior, transparent BG, opacity, and font."""

    def __init__(self, parent: tk.Tk, config: AppConfig, on_save) -> None:
        super().__init__(parent)
        self.title("WoWChatTranslate Settings")
        self.configure(bg=_BG_ROOT)
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()
        self.attributes("-topmost", True)

        self._config = config
        self._on_save = on_save

        self._wow_dir_var = tk.StringVar(value=config.wow_dir)
        self._chatlog_var = tk.StringVar(value=config.chatlog_path)
        self._show_orig_var = tk.BooleanVar(value=config.show_original)
        self._translate_items_var = tk.BooleanVar(value=config.translate_items)
        self._translate_names_var = tk.BooleanVar(value=config.translate_names)
        self._only_wow_var = tk.BooleanVar(value=config.only_when_wow_active)
        self._ignore_sys_var = tk.BooleanVar(value=config.ignore_system_messages)
        self._transparent_bg_var = tk.BooleanVar(value=config.transparent_bg)
        self._sync_sv_var = tk.BooleanVar(value=config.sync_savedvars)
        self._opacity_var = tk.DoubleVar(value=config.opacity)
        self._font_size_var = tk.IntVar(value=config.font_size)
        self._channel_vars: Dict[str, tk.BooleanVar] = {
            ch: tk.BooleanVar(value=config.channels.get(ch, False))
            for ch in CHANNEL_ORDER
        }

        self._build_ui()
        self.update_idletasks()
        px = max(20, parent.winfo_rootx() + 24)
        py = max(20, parent.winfo_rooty() + 24)
        self.geometry(f"+{px}+{py}")

    def _build_ui(self) -> None:
        container = tk.Frame(self, bg=_BG_ROOT)
        container.pack(fill="both", expand=True, padx=12, pady=10)

        # Channels section
        chan_frame = tk.LabelFrame(
            container,
            text="Channels to Translate (Filters Live OCR by Tag & WoW Color)",
            fg=_FG_TEXT,
            bg=_BG_ROOT,
            bd=1,
            relief="groove",
        )
        chan_frame.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 8))

        for idx, ch in enumerate(CHANNEL_ORDER):
            if ch in PRIVATE_CHANNELS:
                label = f"{ch} (Private)"
            elif ch == "EMOTE":
                label = "EMOTE (ChatLog)"
            else:
                label = ch
            cb = tk.Checkbutton(
                chan_frame,
                text=label,
                variable=self._channel_vars[ch],
                bg=_BG_ROOT,
                fg="#fbbf24" if ch in PRIVATE_CHANNELS else _FG_TEXT,
                selectcolor=_BG_BAR,
                activebackground=_BG_ROOT,
                activeforeground=_FG_TEXT,
                anchor="w",
            )
            cb.grid(row=idx // 3, column=idx % 3, sticky="w", padx=8, pady=2)

        # Live OCR & Display options
        opts_frame = tk.LabelFrame(
            container,
            text="Live OCR & Display Options",
            fg=_FG_TEXT,
            bg=_BG_ROOT,
            bd=1,
            relief="groove",
        )
        opts_frame.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(0, 8))

        tk.Checkbutton(
            opts_frame,
            text="Only scan when WoW is active (pause on Alt-Tab)",
            variable=self._only_wow_var,
            bg=_BG_ROOT,
            fg="#34d399",
            selectcolor=_BG_BAR,
            activebackground=_BG_ROOT,
            activeforeground="#34d399",
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=6, pady=2)

        tk.Checkbutton(
            opts_frame,
            text="Ignore yellow System & NPC town spam",
            variable=self._ignore_sys_var,
            bg=_BG_ROOT,
            fg=_FG_TEXT,
            selectcolor=_BG_BAR,
            activebackground=_BG_ROOT,
            activeforeground=_FG_TEXT,
        ).grid(row=1, column=0, columnspan=2, sticky="w", padx=6, pady=2)

        tk.Checkbutton(
            opts_frame,
            text="Transparent BG with crisp subtitle text (in Top:ON Overlay)",
            variable=self._transparent_bg_var,
            bg=_BG_ROOT,
            fg="#38bdf8",
            selectcolor=_BG_BAR,
            activebackground=_BG_ROOT,
            activeforeground="#38bdf8",
        ).grid(row=2, column=0, columnspan=2, sticky="w", padx=6, pady=2)

        tk.Checkbutton(
            opts_frame,
            text="Show original chat line",
            variable=self._show_orig_var,
            bg=_BG_ROOT,
            fg=_FG_TEXT,
            selectcolor=_BG_BAR,
            activebackground=_BG_ROOT,
            activeforeground=_FG_TEXT,
        ).grid(row=3, column=0, sticky="w", padx=6, pady=2)

        tk.Checkbutton(
            opts_frame,
            text="Translate CN item names",
            variable=self._translate_items_var,
            bg=_BG_ROOT,
            fg=_FG_TEXT,
            selectcolor=_BG_BAR,
            activebackground=_BG_ROOT,
            activeforeground=_FG_TEXT,
        ).grid(row=3, column=1, sticky="w", padx=6, pady=2)

        tk.Checkbutton(
            opts_frame,
            text="Show English next to player name",
            variable=self._translate_names_var,
            bg=_BG_ROOT,
            fg=_FG_TEXT,
            selectcolor=_BG_BAR,
            activebackground=_BG_ROOT,
            activeforeground=_FG_TEXT,
        ).grid(row=4, column=0, columnspan=2, sticky="w", padx=6, pady=2)

        # Opacity & Font Size
        sliders = tk.Frame(container, bg=_BG_ROOT)
        sliders.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(0, 4))

        tk.Label(sliders, text="Overlay Opacity:", fg=_FG_TEXT, bg=_BG_ROOT).grid(row=0, column=0, sticky="w")
        tk.Scale(
            sliders,
            from_=0.35,
            to=1.0,
            resolution=0.05,
            orient="horizontal",
            variable=self._opacity_var,
            bg=_BG_ROOT,
            fg=_FG_TEXT,
            troughcolor=_BG_BAR,
            highlightthickness=0,
            length=150,
        ).grid(row=0, column=1, sticky="w", padx=(6, 14))

        tk.Label(sliders, text="Font Size:", fg=_FG_TEXT, bg=_BG_ROOT).grid(row=0, column=2, sticky="w")
        tk.Spinbox(
            sliders,
            from_=8,
            to=18,
            textvariable=self._font_size_var,
            width=4,
            bg=_BG_BAR,
            fg=_FG_TEXT,
            buttonbackground=_BG_BTN,
            relief="flat",
        ).grid(row=0, column=3, sticky="w", padx=(6, 0))

        tk.Label(
            container,
            text="Tip: Overlay Opacity dims the whole window. Check 'Transparent BG' above for sharp subtitle text!",
            fg=_FG_MUTED,
            bg=_BG_ROOT,
            font=("Segoe UI", 8, "italic"),
            anchor="w",
        ).grid(row=3, column=0, columnspan=3, sticky="w", pady=(0, 8))

        # Optional WoW folder
        opt_wow = tk.LabelFrame(
            container,
            text="Optional: WoW Folder (Addon Sync only - Not needed for Live OCR)",
            fg=_FG_MUTED,
            bg=_BG_ROOT,
            bd=1,
            relief="groove",
        )
        opt_wow.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(0, 8))

        tk.Entry(
            opt_wow,
            textvariable=self._wow_dir_var,
            width=42,
            bg=_BG_BAR,
            fg=_FG_TEXT,
            insertbackground=_FG_TEXT,
            relief="flat",
        ).grid(row=0, column=0, sticky="ew", padx=(6, 4), pady=4)
        tk.Button(
            opt_wow,
            text="Browse...",
            command=self._browse_wow_dir,
            bg=_BG_BTN,
            fg=_FG_TEXT,
            activebackground=_BG_BTN_HOVER,
            activeforeground=_FG_TEXT,
            relief="flat",
            padx=8,
        ).grid(row=0, column=1, padx=(0, 6), pady=4)

        tk.Checkbutton(
            opt_wow,
            text="Auto-sync target language from addon on /reload",
            variable=self._sync_sv_var,
            bg=_BG_ROOT,
            fg=_FG_MUTED,
            selectcolor=_BG_BAR,
            activebackground=_BG_ROOT,
            activeforeground=_FG_TEXT,
        ).grid(row=1, column=0, columnspan=2, sticky="w", padx=6, pady=(0, 4))

        # Action buttons
        btn_row = tk.Frame(container, bg=_BG_ROOT)
        btn_row.grid(row=5, column=0, columnspan=3, sticky="e", pady=(4, 0))
        tk.Button(
            btn_row,
            text="Cancel",
            command=self.destroy,
            bg=_BG_BTN,
            fg=_FG_TEXT,
            activebackground=_BG_BTN_HOVER,
            activeforeground=_FG_TEXT,
            relief="flat",
            padx=12,
            pady=4,
        ).pack(side="right", padx=(6, 0))
        tk.Button(
            btn_row,
            text="Save",
            command=self._save_and_close,
            bg=_BG_BTN_ACTIVE,
            fg="#ffffff",
            activebackground="#1d4ed8",
            activeforeground="#ffffff",
            relief="flat",
            padx=14,
            pady=4,
        ).pack(side="right")

    def _browse_wow_dir(self) -> None:
        chosen = filedialog.askdirectory(
            parent=self,
            title="Select WoW _classic_era_ Folder",
            initialdir=self._wow_dir_var.get() or None,
        )
        if chosen:
            self._wow_dir_var.set(chosen)

    def _save_and_close(self) -> None:
        self._config.wow_dir = self._wow_dir_var.get().strip()
        self._config.chatlog_path = self._chatlog_var.get().strip()
        self._config.show_original = bool(self._show_orig_var.get())
        self._config.translate_items = bool(self._translate_items_var.get())
        self._config.translate_names = bool(self._translate_names_var.get())
        self._config.only_when_wow_active = bool(self._only_wow_var.get())
        self._config.ignore_system_messages = bool(self._ignore_sys_var.get())
        self._config.transparent_bg = bool(self._transparent_bg_var.get())
        self._config.sync_savedvars = bool(self._sync_sv_var.get())
        self._config.opacity = float(self._opacity_var.get())
        try:
            self._config.font_size = int(self._font_size_var.get())
        except (TypeError, ValueError):
            pass
        for ch, var in self._channel_vars.items():
            self._config.channels[ch] = bool(var.get())
        self._config.sanitize()
        self._on_save()
        self.destroy()


class WoWChatTranslateOverlay:
    """Main translucent always-on-top overlay application with Named Chat Areas & Profiles."""

    def __init__(self, config: Optional[AppConfig] = None) -> None:
        self.config = config or load_config()
        self.config.sanitize()
        # Ensure active profile exists in profiles map on first launch
        if self.config.active_profile not in self.config.profiles:
            self.config.save_profile(self.config.active_profile)

        self.glossary = GlossaryEngine()
        self.translator = TranslationService(glossary_engine=self.glossary)
        self.sv_watcher = SavedVarsWatcher()

        self._ui_queue: queue.Queue[Tuple[ChatMessage, TranslationResult, Optional[str]]] = queue.Queue(maxsize=500)
        self._paused = False
        self._locked = False
        self._minimized = False
        self._saved_geometry = self.config.geometry
        self._unlock_pill: Optional[tk.Toplevel] = None

        # Dynamic pages keyed by area["id"] plus "all"
        self._active_page: str = self.config.chat_areas[0]["id"]
        self._page_frames: Dict[str, tk.Frame] = {}
        self._page_texts: Dict[str, tk.Text] = {}
        self._page_scrollbars: Dict[str, ttk.Scrollbar] = {}
        self._page_buttons: Dict[str, tk.Button] = {}
        self._page_line_counts: Dict[str, int] = {}
        self._page_unread: Dict[str, int] = {}
        self._page_missed_scroll: Dict[str, int] = {}
        self._page_auto_scroll: Dict[str, bool] = {}
        self._programmatic_scroll: bool = False

        self._drag_x = 0
        self._drag_y = 0
        self._resize_start_x = 0
        self._resize_start_y = 0
        self._resize_start_w = 640
        self._resize_start_h = 440

        _enable_dpi_awareness()
        self.root = tk.Tk()
        self.root.title(f"WoWChatTranslate v{__version__}")
        self.root.configure(bg=_BG_ROOT)
        self.root.minsize(520, 260)
        try:
            self.root.geometry(self.config.geometry)
        except tk.TclError:
            self.root.geometry("640x440+40+40")

        self._lang_buttons: Dict[str, tk.Button] = {}
        self._out_lang_var = tk.StringVar(value=self.config.outgoing_lang.upper())
        self._profile_var = tk.StringVar(value=self.config.active_profile)

        self._build_ui()
        self._rebuild_area_tabs(select_page=self.config.chat_areas[0]["id"])
        self._refresh_profile_menu()
        self._apply_window_mode(initial=True)

        self.tailer = ChatLogTailer(
            path=self.config.get_effective_chatlog_path(),
            on_message=self._on_chatlog_message,
        )
        self.tailer.start()

        self.ocr_watcher = OcrChatWatcher(
            areas=self.config.chat_areas,
            on_message=self._on_chat_message,
            only_when_wow_active=self.config.only_when_wow_active,
            ignore_system_messages=self.config.ignore_system_messages,
        )
        self.ocr_watcher.start()

        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.bind("<Map>", self._on_restore_from_taskbar)
        self.root.after(50, self._poll_ui_queue)
        self.root.after(500, self._update_status_indicator)
        self.root.after(1500, self._poll_savedvars)

        active_names = [a["name"] for a in self.config.chat_areas if a.get("region")]
        if active_names:
            self._append_system_note(
                f"Profile '{self.config.active_profile}' loaded. Live OCR active on: {', '.join(active_names)}.",
                page="all",
            )
        else:
            self._append_system_note(
                "Click 'Set Box' (or '+ Area' to add more named areas), drag over your WoW chat, then click 'Save Profile'!",
                page="all",
            )

    def _build_ui(self) -> None:
        self._outer = tk.Frame(self.root, bg=_BORDER, bd=1)
        self._outer.pack(fill="both", expand=True)

        self._inner = tk.Frame(self._outer, bg=_BG_ROOT)
        self._inner.pack(fill="both", expand=True)

        # 1. Top Control Bar (packed FIRST so resize never clips it)
        self._topbar = tk.Frame(self._inner, bg=_BG_BAR, height=28)
        self._topbar.pack(fill="x", side="top")
        self._topbar.bind("<ButtonPress-1>", self._start_drag)
        self._topbar.bind("<B1-Motion>", self._on_drag)

        self._status_dot = tk.Label(
            self._topbar, text="●", fg="#34d399", bg=_BG_BAR, font=("Segoe UI", 9, "bold")
        )
        self._status_dot.pack(side="left", padx=(6, 2))
        self._status_dot.bind("<ButtonPress-1>", self._start_drag)
        self._status_dot.bind("<B1-Motion>", self._on_drag)

        self._status_label = tk.Label(
            self._topbar, text="Live OCR", fg=_FG_TEXT, bg=_BG_BAR, font=("Segoe UI", 8, "bold")
        )
        self._status_label.pack(side="left", padx=(0, 6))
        self._status_label.bind("<ButtonPress-1>", self._start_drag)
        self._status_label.bind("<B1-Motion>", self._on_drag)

        for lang in VALID_LANGS:
            btn = tk.Button(
                self._topbar,
                text=lang.upper(),
                command=lambda code=lang: self._set_target_lang(code),
                bg=_BG_BTN,
                fg=_FG_TEXT,
                activebackground=_BG_BTN_HOVER,
                activeforeground="#ffffff",
                relief="flat",
                font=("Segoe UI", 8, "bold"),
                padx=4,
                pady=1,
            )
            btn.pack(side="left", padx=1, pady=3)
            self._lang_buttons[lang] = btn
        self._refresh_lang_buttons()

        tk.Button(
            self._topbar,
            text="×",
            command=self.close,
            bg=_BG_BAR,
            fg="#f87171",
            activebackground="#7f1d1d",
            activeforeground="#ffffff",
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            padx=5,
            pady=0,
        ).pack(side="right", padx=(2, 4), pady=2)

        tk.Button(
            self._topbar,
            text="—",
            command=self._minimize_window,
            bg=_BG_BAR,
            fg=_FG_TEXT,
            activebackground=_BG_BTN_HOVER,
            activeforeground="#ffffff",
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=5,
            pady=0,
        ).pack(side="right", padx=(2, 0), pady=2)

        tk.Button(
            self._topbar,
            text="Clear",
            command=self._clear_chat,
            bg=_BG_BTN,
            fg=_FG_TEXT,
            activebackground=_BG_BTN_HOVER,
            activeforeground="#ffffff",
            relief="flat",
            font=("Segoe UI", 8),
            padx=4,
            pady=1,
        ).pack(side="right", padx=1, pady=3)

        tk.Button(
            self._topbar,
            text="Settings",
            command=self._open_settings,
            bg=_BG_BTN,
            fg=_FG_TEXT,
            activebackground=_BG_BTN_HOVER,
            activeforeground="#ffffff",
            relief="flat",
            font=("Segoe UI", 8),
            padx=4,
            pady=1,
        ).pack(side="right", padx=1, pady=3)

        self._lock_btn = tk.Button(
            self._topbar,
            text="Lock",
            command=self._toggle_lock,
            bg=_BG_BTN,
            fg=_FG_TEXT,
            activebackground=_BG_BTN_HOVER,
            activeforeground="#ffffff",
            relief="flat",
            font=("Segoe UI", 8),
            padx=4,
            pady=1,
        )
        self._lock_btn.pack(side="right", padx=1, pady=3)

        self._overlay_btn = tk.Button(
            self._topbar,
            text="Top:OFF",
            command=self._toggle_overlay_mode,
            bg=_BG_BTN,
            fg=_FG_TEXT,
            activebackground=_BG_BTN_HOVER,
            activeforeground="#ffffff",
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=4,
            pady=1,
        )
        self._overlay_btn.pack(side="right", padx=1, pady=3)

        self._pause_btn = tk.Button(
            self._topbar,
            text="Pause",
            command=self._toggle_pause,
            bg=_BG_BTN,
            fg=_FG_TEXT,
            activebackground=_BG_BTN_HOVER,
            activeforeground="#ffffff",
            relief="flat",
            font=("Segoe UI", 8),
            padx=4,
            pady=1,
        )
        self._pause_btn.pack(side="right", padx=1, pady=3)

        # 2. Profile & Area Management Bar (packed SECOND, fixed height)
        self._profilebar = tk.Frame(self._inner, bg="#141923", height=26)
        self._profilebar.pack(fill="x", side="top")

        tk.Label(
            self._profilebar, text="Profile:", fg=_FG_MUTED, bg="#141923", font=("Segoe UI", 8, "bold")
        ).pack(side="left", padx=(6, 2), pady=2)

        self._profile_menu = tk.OptionMenu(
            self._profilebar,
            self._profile_var,
            self.config.active_profile,
            command=self._on_profile_selected,
        )
        self._profile_menu.configure(
            bg=_BG_BTN,
            fg="#ffffff",
            activebackground=_BG_BTN_HOVER,
            activeforeground="#ffffff",
            highlightthickness=0,
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=4,
            pady=0,
        )
        self._profile_menu["menu"].configure(bg=_BG_BAR, fg=_FG_TEXT)
        self._profile_menu.pack(side="left", padx=(0, 3), pady=2)

        tk.Button(
            self._profilebar,
            text="Save Profile",
            command=self._save_current_profile,
            bg="#047857",
            fg="#ffffff",
            activebackground="#065f46",
            activeforeground="#ffffff",
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=6,
            pady=1,
        ).pack(side="left", padx=2, pady=2)

        tk.Button(
            self._profilebar,
            text="Save As...",
            command=self._save_profile_as,
            bg=_BG_BTN,
            fg=_FG_TEXT,
            activebackground=_BG_BTN_HOVER,
            activeforeground="#ffffff",
            relief="flat",
            font=("Segoe UI", 8),
            padx=5,
            pady=1,
        ).pack(side="left", padx=1, pady=2)

        tk.Button(
            self._profilebar,
            text="Del",
            command=self._delete_current_profile,
            bg=_BG_BTN,
            fg="#fca5a5",
            activebackground="#7f1d1d",
            activeforeground="#ffffff",
            relief="flat",
            font=("Segoe UI", 8),
            padx=4,
            pady=1,
        ).pack(side="left", padx=1, pady=2)

        # Right side of profile bar: Area controls (+ Area, Set Box, Rename, - Area)
        tk.Button(
            self._profilebar,
            text="- Area",
            command=self._delete_active_area,
            bg=_BG_BTN,
            fg="#fca5a5",
            activebackground="#7f1d1d",
            activeforeground="#ffffff",
            relief="flat",
            font=("Segoe UI", 8),
            padx=4,
            pady=1,
        ).pack(side="right", padx=(1, 6), pady=2)

        tk.Button(
            self._profilebar,
            text="Rename",
            command=self._rename_active_area,
            bg=_BG_BTN,
            fg=_FG_TEXT,
            activebackground=_BG_BTN_HOVER,
            activeforeground="#ffffff",
            relief="flat",
            font=("Segoe UI", 8),
            padx=5,
            pady=1,
        ).pack(side="right", padx=1, pady=2)

        tk.Button(
            self._profilebar,
            text="Set Box",
            command=self._select_box_for_active_area,
            bg="#0e7490",
            fg="#ffffff",
            activebackground="#155e75",
            activeforeground="#ffffff",
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=6,
            pady=1,
        ).pack(side="right", padx=1, pady=2)

        tk.Button(
            self._profilebar,
            text="+ Area",
            command=self._add_new_area,
            bg="#1d4ed8",
            fg="#ffffff",
            activebackground="#1e40af",
            activeforeground="#ffffff",
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=6,
            pady=1,
        ).pack(side="right", padx=1, pady=2)

        # 3. Dynamic Named Paging Tabs Bar (packed THIRD, fixed height)
        self._tabbar = tk.Frame(self._inner, bg=_BG_TAB, height=26)
        self._tabbar.pack(fill="x", side="top")

        # 4. Bottom Outgoing Bar (packed FOURTH, BEFORE body so resizing NEVER hides chatbox!)
        self._outbar = tk.Frame(self._inner, bg=_BG_BAR, height=30)
        self._outbar.pack(fill="x", side="bottom")

        tk.Label(
            self._outbar, text="Send:", fg=_FG_MUTED, bg=_BG_BAR, font=("Segoe UI", 8, "bold")
        ).pack(side="left", padx=(6, 2), pady=4)

        out_menu = tk.OptionMenu(
            self._outbar,
            self._out_lang_var,
            *[code.upper() for code in VALID_LANGS],
            command=self._on_outgoing_lang_change,
        )
        out_menu.configure(
            bg=_BG_BTN,
            fg="#ffffff",
            activebackground=_BG_BTN_HOVER,
            activeforeground="#ffffff",
            highlightthickness=0,
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=4,
            pady=0,
        )
        out_menu["menu"].configure(bg=_BG_BAR, fg=_FG_TEXT)
        out_menu.pack(side="left", padx=(0, 4), pady=3)

        self._out_entry = tk.Entry(
            self._outbar,
            bg="#0f1117",
            fg="#ffffff",
            insertbackground="#ffffff",
            relief="flat",
            font=("Segoe UI", 9),
        )
        self._out_entry.pack(side="left", fill="x", expand=True, padx=2, pady=4)
        self._out_entry.bind("<Return>", self._submit_outgoing_translate)

        tk.Button(
            self._outbar,
            text="Translate & Copy",
            command=self._submit_outgoing_translate,
            bg=_BG_BTN_ACTIVE,
            fg="#ffffff",
            activebackground="#1d4ed8",
            activeforeground="#ffffff",
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=8,
            pady=2,
        ).pack(side="right", padx=(4, 14), pady=3)

        # 5. Expandable Chat Body (packed LAST with width=1, height=1 so resizing is 100% fluid!)
        self._body = tk.Frame(self._inner, bg=_BG_ROOT)
        self._body.pack(side="top", fill="both", expand=True)

        # Floating "Jump to Bottom" pill shown only when user scrolls up to read older chat
        self._jump_btn = tk.Button(
            self._body,
            text="↓ Jump to Bottom",
            command=self._jump_to_bottom,
            bg="#1d4ed8",
            fg="#ffffff",
            activebackground="#2563eb",
            activeforeground="#ffffff",
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=10,
            pady=3,
            cursor="hand2",
        )

        # Bottom-right resize grip (used in borderless Overlay mode)
        self._grip = tk.Label(
            self._inner,
            text="◢",
            fg=_FG_MUTED,
            bg=_BG_BAR,
            font=("Segoe UI", 8),
            cursor="size_nw_se",
        )
        self._grip.place(relx=1.0, rely=1.0, anchor="se")
        self._grip.bind("<ButtonPress-1>", self._start_resize)
        self._grip.bind("<B1-Motion>", self._on_resize)

    # ------------------------------------------------------------------
    # Dynamic Area Tabs & Text Widgets
    # ------------------------------------------------------------------
    def _ensure_page_widget(self, page_key: str) -> None:
        if page_key in self._page_frames:
            return
        is_trans = bool(self.config.overlay_mode and self.config.transparent_bg and sys.platform == "win32")
        bg_col = _TRANSPARENT_KEY if is_trans else _BG_ROOT
        pframe = tk.Frame(self._body, bg=bg_col)
        sb = ttk.Scrollbar(pframe, orient="vertical")
        def _on_scrollbar_move(*args, k: str = page_key) -> None:
            self._page_texts[k].yview(*args)
            self.root.after_idle(lambda key=k: self._sync_user_scroll_state(key))

        txt = tk.Text(
            pframe,
            bg=bg_col,
            fg=_FG_TEXT,
            width=1,
            height=1,
            wrap="word",
            state="disabled",
            relief="flat",
            highlightthickness=0,
            padx=8,
            pady=6,
            font=("Segoe UI", self.config.font_size),
            yscrollcommand=sb.set,
        )
        sb.configure(command=_on_scrollbar_move)
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>", "<Prior>", "<Next>", "<Home>", "<End>"):
            txt.bind(seq, lambda _e, key=page_key: self.root.after_idle(lambda k=key: self._sync_user_scroll_state(k)))
        if not self._locked:
            sb.pack(side="right", fill="y")
        txt.pack(side="left", fill="both", expand=True)

        self._page_frames[page_key] = pframe
        self._page_texts[page_key] = txt
        self._page_scrollbars[page_key] = sb
        self._page_line_counts.setdefault(page_key, 0)
        self._page_unread.setdefault(page_key, 0)
        self._page_missed_scroll.setdefault(page_key, 0)
        self._page_auto_scroll.setdefault(page_key, True)

    def _rebuild_area_tabs(self, select_page: Optional[str] = None) -> None:
        """Rebuild dynamic paging tabs and ensure widgets exist for all configured areas + All."""
        for child in self._tabbar.winfo_children():
            child.destroy()
        self._page_buttons.clear()

        valid_keys: List[str] = [a["id"] for a in self.config.chat_areas] + ["all"]
        for key in valid_keys:
            self._ensure_page_widget(key)

        # Clean up removed area widgets
        for old_key in list(self._page_frames.keys()):
            if old_key not in valid_keys:
                try:
                    self._page_frames[old_key].destroy()
                except tk.TclError:
                    pass
                self._page_frames.pop(old_key, None)
                self._page_texts.pop(old_key, None)
                self._page_scrollbars.pop(old_key, None)
                self._page_line_counts.pop(old_key, None)
                self._page_unread.pop(old_key, None)
                self._page_missed_scroll.pop(old_key, None)
                self._page_auto_scroll.pop(old_key, None)

        for idx, key in enumerate(valid_keys):
            btn = tk.Button(
                self._tabbar,
                text=self._get_page_tab_label(key),
                command=lambda k=key: self._select_page(k),
                bg=_BG_BTN,
                fg=_FG_TEXT,
                activebackground=_BG_BTN_HOVER,
                activeforeground="#ffffff",
                relief="flat",
                font=("Segoe UI", 8, "bold"),
                padx=8,
                pady=1,
            )
            btn.pack(side="left", padx=(4 if idx == 0 else 2, 0), pady=2)
            if key != "all":
                btn.bind("<Double-Button-1>", lambda _e, k=key: self._rename_area_by_id(k))
            self._page_buttons[key] = btn

        self._configure_text_tags()
        target = select_page if select_page in valid_keys else (
            self._active_page if self._active_page in valid_keys else valid_keys[0]
        )
        self._select_page(target)

    def _find_area(self, area_id: str) -> Optional[Dict[str, object]]:
        for a in self.config.chat_areas:
            if a["id"] == area_id:
                return a
        return None

    def _get_area_colors(self, area_id: str) -> Tuple[str, str]:
        """Return (bright_outline_hex, rich_tab_bg_hex) for a chat area matching its tab index."""
        for idx, a in enumerate(self.config.chat_areas):
            if a["id"] == area_id:
                return _AREA_PALETTE[idx % len(_AREA_PALETTE)]
        return ("#94a3b8", "#475569")

    def _get_page_tab_label(self, key: str) -> str:
        unread = self._page_unread.get(key, 0)
        if key == "all":
            base = "All"
        else:
            area = self._find_area(key)
            name = str(area["name"]) if area else key
            has_box = bool(area and area.get("region"))
            base = f"● {name} ✓" if has_box else f"● {name}"
        if unread > 0 and key != self._active_page:
            return f"{base} ({unread})"
        return base

    def _sync_user_scroll_state(self, page_key: str) -> None:
        """Update sticky auto-scroll state after an explicit user scroll action (wheel/scrollbar/keys)."""
        txt = self._page_texts.get(page_key)
        if txt is None:
            return
        try:
            _, bottom = txt.yview()
            at_bottom = float(bottom) >= 0.985
        except Exception:
            at_bottom = True
        self._page_auto_scroll[page_key] = at_bottom
        if at_bottom:
            self._page_missed_scroll[page_key] = 0
            if page_key == self._active_page:
                self._jump_btn.place_forget()
        elif page_key == self._active_page and not self._locked:
            self._show_jump_button(page_key)

    def _is_page_at_bottom(self, page_key: str) -> bool:
        return bool(self._page_auto_scroll.get(page_key, True))

    def _show_jump_button(self, page_key: str) -> None:
        if page_key != self._active_page or self._locked:
            return
        missed = self._page_missed_scroll.get(page_key, 0)
        label = f"↓ {missed} new — Jump to Bottom" if missed > 0 else "↓ Jump to Bottom"
        self._jump_btn.configure(text=label)
        self._jump_btn.place(relx=1.0, rely=1.0, x=-24, y=-8, anchor="se")
        self._jump_btn.lift()

    def _jump_to_bottom(self) -> None:
        k = self._active_page
        txt = self._page_texts.get(k)
        if txt is None:
            return
        self._page_auto_scroll[k] = True
        self._programmatic_scroll = True
        try:
            # Trim any deferred lines once user returns to live tail
            max_lines = self.config.max_lines
            cur_lines = self._page_line_counts.get(k, 0)
            if cur_lines > max_lines:
                txt.configure(state="normal")
                excess = cur_lines - max_lines
                txt.delete("1.0", f"{excess + 1}.0")
                self._page_line_counts[k] = max_lines
                txt.configure(state="disabled")
            txt.see("end")
        except tk.TclError:
            pass
        finally:
            self._programmatic_scroll = False
        self._page_missed_scroll[k] = 0
        self._jump_btn.place_forget()

    def _select_page(self, key: str) -> None:
        if key not in self._page_frames:
            return
        self._active_page = key
        self._page_unread[key] = 0
        for k, frame in self._page_frames.items():
            if k == key:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()
        self._refresh_page_buttons()
        if self._is_page_at_bottom(key):
            self._page_missed_scroll[key] = 0
            self._jump_btn.place_forget()
            try:
                self._page_texts[key].see("end")
            except tk.TclError:
                pass
        else:
            self._show_jump_button(key)

    def _refresh_page_buttons(self) -> None:
        for k, btn in self._page_buttons.items():
            unread = self._page_unread.get(k, 0)
            label = self._get_page_tab_label(k)
            if k == "all":
                if k == self._active_page:
                    btn.configure(text=label, bg="#475569", fg="#ffffff")
                else:
                    btn.configure(text=label, bg=_BG_BTN, fg="#facc15" if unread > 0 else _FG_TEXT)
            else:
                bright_col, rich_bg = self._get_area_colors(k)
                if k == self._active_page:
                    btn.configure(text=label, bg=rich_bg, fg="#ffffff")
                else:
                    btn.configure(text=label, bg=_BG_BTN, fg=bright_col)

    def _configure_text_tags(self) -> None:
        is_trans = bool(self.config.overlay_mode and self.config.transparent_bg)
        sz = self.config.font_size + (1 if is_trans else 0)
        weight = "bold" if is_trans else "normal"
        base_font = ("Segoe UI", sz, weight)
        bold_font = ("Segoe UI", sz, "bold")
        orig_font = ("Segoe UI", max(8, sz - 1), "bold" if is_trans else "italic")
        badge_font = ("Consolas", max(8, sz - 1), "bold")

        # Subtitle-style dark backing on text lines while empty window space is 100% transparent
        tag_bg = "#0d111a" if is_trans else _BG_ROOT
        orig_fg = "#e8dcc4" if is_trans else "#c4b5a0"
        sys_fg = "#cbd5e1" if is_trans else _FG_MUTED

        for txt in self._page_texts.values():
            txt.configure(font=base_font)
            txt.tag_configure("system", foreground=sys_fg, background=tag_bg, font=orig_font, spacing1=2, spacing3=3)
            txt.tag_configure("original", foreground=orig_fg, background=tag_bg, font=base_font, spacing1=4, spacing3=0)
            txt.tag_configure("wt_arrow", foreground="#38e8ff", background=tag_bg, font=bold_font)
            txt.tag_configure("wt_tag", foreground="#38e8ff", background=tag_bg, font=bold_font)
            txt.tag_configure("wt_body", foreground="#ffffff", background=tag_bg, font=base_font, spacing1=0, spacing3=7)
            txt.tag_configure("wt_star", foreground="#ffe44d", background=tag_bg, font=bold_font)
            txt.tag_configure("sender", foreground="#ffe44d", background=tag_bg, font=bold_font)
            txt.tag_configure("sender_en", foreground="#5ef2ff", background=tag_bg, font=bold_font)
            txt.tag_configure("area_badge", foreground="#cbd5e1", background=tag_bg, font=badge_font)
            for idx, (bright_col, _) in enumerate(_AREA_PALETTE):
                txt.tag_configure(f"area_badge_{idx}", foreground=bright_col, background=tag_bg, font=badge_font)
            # Click-to-Whisper on either the original OR translated player name in the overlay
            txt.tag_bind("whisper_click", "<Enter>", lambda _e, w=txt: w.configure(cursor="hand2"))
            txt.tag_bind("whisper_click", "<Leave>", lambda _e, w=txt: w.configure(cursor=""))
            txt.tag_bind("whisper_click", "<Button-1>", self._on_click_sender_name)

            for ch_key, color in _CHANNEL_COLORS.items():
                txt.tag_configure(f"ch_{ch_key}", foreground=color, background=tag_bg, font=bold_font)

            for engine, (_, color) in _ENGINE_BADGES.items():
                txt.tag_configure(f"eng_{engine}", foreground=color, background=tag_bg, font=badge_font)

    # ------------------------------------------------------------------
    # Named Area Actions (+ Area, Set Box, Rename, - Area)
    # ------------------------------------------------------------------
    def _prompt_string(self, title: str, prompt: str, initial: str = "") -> Optional[str]:
        was_top = bool(self.config.overlay_mode)
        if was_top:
            self.root.attributes("-topmost", False)
        val = simpledialog.askstring(title, prompt, initialvalue=initial, parent=self.root)
        if was_top:
            self.root.attributes("-topmost", True)
        return val.strip() if isinstance(val, str) and val.strip() else None

    def _add_new_area(self) -> None:
        if len(self.config.chat_areas) >= 8:
            self._append_system_note("Maximum 8 chat areas reached.", page=self._active_page)
            return
        default_name = f"Chat {len(self.config.chat_areas) + 1}"
        name = self._prompt_string(
            "New Chat Area",
            "Enter a name for this chat area (e.g. World, Guild, Party, Trade):",
            initial=default_name,
        )
        if not name:
            return
        existing_ids = {a["id"] for a in self.config.chat_areas}
        idx = len(self.config.chat_areas) + 1
        while f"area_{idx}" in existing_ids:
            idx += 1
        new_id = f"area_{idx}"
        self.config.chat_areas.append({"id": new_id, "name": name[:20], "region": []})
        self.config.sanitize()
        save_config(self.config)
        self.ocr_watcher.set_areas(self.config.chat_areas)
        self._rebuild_area_tabs(select_page=new_id)
        self._select_ocr_area(new_id)

    def _rename_active_area(self) -> None:
        if self._active_page == "all":
            self._append_system_note("Select a chat area tab first to rename it.", page="all")
            return
        self._rename_area_by_id(self._active_page)

    def _rename_area_by_id(self, area_id: str) -> None:
        area = self._find_area(area_id)
        if not area:
            return
        new_name = self._prompt_string(
            "Rename Chat Area",
            f"Enter new name for '{area['name']}':",
            initial=str(area["name"]),
        )
        if not new_name:
            return
        area["name"] = new_name[:20]
        self.config.sanitize()
        save_config(self.config)
        self.ocr_watcher.set_areas(self.config.chat_areas)
        self._refresh_page_buttons()
        self._append_system_note(f"Renamed chat area to '{area['name']}'.", page=area_id)

    def _delete_active_area(self) -> None:
        if self._active_page == "all":
            self._append_system_note("Select a specific chat area tab to remove it.", page="all")
            return
        if len(self.config.chat_areas) <= 1:
            self._append_system_note("Cannot delete the last remaining chat area.", page=self._active_page)
            return
        area = self._find_area(self._active_page)
        if not area:
            return
        removed_name = str(area["name"])
        self.config.chat_areas = [a for a in self.config.chat_areas if a["id"] != self._active_page]
        self.config.sanitize()
        save_config(self.config)
        self.ocr_watcher.set_areas(self.config.chat_areas)
        next_id = self.config.chat_areas[0]["id"]
        self._rebuild_area_tabs(select_page=next_id)
        self._append_system_note(f"Removed chat area '{removed_name}'.", page=next_id)

    def _select_box_for_active_area(self) -> None:
        target_id = self._active_page if self._active_page != "all" else self.config.chat_areas[0]["id"]
        self._select_ocr_area(target_id)

    def _select_ocr_area(self, area_id: str) -> None:
        if not OCR_AVAILABLE:
            self._append_system_note("OCR engine not available in this Python environment.")
            return
        area = self._find_area(area_id)
        if not area:
            return
        area_name = str(area["name"])
        was_overlay = bool(self.config.overlay_mode)
        self.root.withdraw()

        def _on_region(region: List[int]) -> None:
            area["region"] = region
            self.config.sanitize()
            save_config(self.config)
            self.ocr_watcher.set_areas(self.config.chat_areas)
            self.root.deiconify()
            if was_overlay:
                self._apply_window_mode()
            self._refresh_page_buttons()
            self._select_page(area_id)
            self._append_system_note(
                f"Area '{area_name}' box set ({region[2] - region[0]}x{region[3] - region[1]} px). Click 'Save Profile' to lock in your setup!",
                page=area_id,
            )
            self._update_status_indicator()

        active_bright, _ = self._get_area_colors(area_id)
        existing_boxes: List[Tuple[str, List[int], str, bool]] = []
        for a in self.config.chat_areas:
            reg = a.get("region")
            if isinstance(reg, list) and len(reg) == 4:
                a_bright, _ = self._get_area_colors(str(a["id"]))
                existing_boxes.append((str(a["name"]), reg, a_bright, str(a["id"]) == area_id))

        sel = _RegionSelector(
            self.root,
            area_name,
            _on_region,
            active_color=active_bright,
            existing_boxes=existing_boxes,
        )
        sel.bind("<Destroy>", lambda _e: self.root.deiconify() if self.root.state() == "withdrawn" else None)

    # ------------------------------------------------------------------
    # Save / Load / Delete Profiles
    # ------------------------------------------------------------------
    def _refresh_profile_menu(self) -> None:
        menu = self._profile_menu["menu"]
        menu.delete(0, "end")
        names = sorted(self.config.profiles.keys())
        if self.config.active_profile not in names:
            names.insert(0, self.config.active_profile)
        for pname in names:
            menu.add_command(
                label=pname,
                command=lambda n=pname: self._on_profile_selected(n),
            )
        self._profile_var.set(self.config.active_profile)

    def _on_click_sender_name(self, event: tk.Event) -> None:
        """Click either the original or translated player name to copy '/whisper <OrigName> ' to clipboard."""
        widget = event.widget
        if not isinstance(widget, tk.Text):
            return
        try:
            idx = widget.index(f"@{event.x},{event.y}")
            rng = widget.tag_prevrange("whisper_click", f"{idx}+1c")
            if not rng:
                return
            orig_rng = widget.tag_nextrange("sender_orig", rng[0], rng[1])
            if orig_rng:
                name = widget.get(orig_rng[0], orig_rng[1]).strip()
            else:
                raw_chunk = widget.get(rng[0], rng[1]).strip()
                name = raw_chunk.lstrip("[").split("(", 1)[0].rstrip("]:* ").strip()
            if not name or name.lower() == "chat":
                return
            cmd = f"/whisper {name} "
            self.root.clipboard_clear()
            self.root.clipboard_append(cmd)
            self.root.update_idletasks()
            self._append_system_note(
                f"[Copied Whisper] {cmd} (Press Enter then Ctrl+V in WoW)",
                page=self._active_page,
            )
        except Exception:
            pass

    def _capture_current_geometry(self) -> None:
        """Capture current window geometry without overwriting saved layout if minimized (-32000, NEW-P2-02)."""
        if self._minimized:
            if self._saved_geometry:
                self.config.geometry = self._saved_geometry
            return
        try:
            if self.root.state() == "iconic":
                if self._saved_geometry:
                    self.config.geometry = self._saved_geometry
                return
            cur = self.root.geometry()
            if cur and not cur.startswith("1x1+") and "-32000" not in cur:
                self.config.geometry = cur
        except tk.TclError:
            pass

    def _save_current_profile(self) -> None:
        self._capture_current_geometry()
        pname = self.config.save_profile(self.config.active_profile)
        save_config(self.config)
        self._refresh_profile_menu()
        count_boxes = sum(1 for a in self.config.chat_areas if a.get("region"))
        self._append_system_note(
            f"Saved profile '{pname}' ({len(self.config.chat_areas)} areas, {count_boxes} active boxes, layout & settings)!",
            page=self._active_page,
        )

    def _save_profile_as(self) -> None:
        new_name = self._prompt_string(
            "Save Profile As",
            "Enter a profile name (e.g. Raid 1080p, Solo, Dual Monitor):",
            initial=self.config.active_profile,
        )
        if not new_name:
            return
        self._capture_current_geometry()
        pname = self.config.save_profile(new_name)
        save_config(self.config)
        self._refresh_profile_menu()
        self._append_system_note(f"Saved new profile '{pname}'!", page=self._active_page)

    def _on_profile_selected(self, name: str) -> None:
        if not name or name not in self.config.profiles:
            return
        if not self.config.load_profile(name):
            return
        save_config(self.config)
        self._profile_var.set(self.config.active_profile)
        self._out_lang_var.set(self.config.outgoing_lang.upper())
        self._refresh_lang_buttons()
        self.ocr_watcher.set_areas(self.config.chat_areas)
        self.ocr_watcher.set_options(
            only_when_wow_active=self.config.only_when_wow_active,
            ignore_system_messages=self.config.ignore_system_messages,
        )
        self._rebuild_area_tabs(select_page=self.config.chat_areas[0]["id"])
        self._apply_window_mode(initial=True)
        self._update_status_indicator()
        self._append_system_note(
            f"Loaded profile '{name}' ({len(self.config.chat_areas)} areas).",
            page=self._active_page,
        )

    def _delete_current_profile(self) -> None:
        if len(self.config.profiles) <= 1:
            self._append_system_note("Cannot delete the last remaining profile.", page=self._active_page)
            return
        old = self.config.active_profile
        if self.config.delete_profile(old):
            nxt = self.config.active_profile
            self.config.load_profile(nxt)
            save_config(self.config)
            self._refresh_profile_menu()
            self._on_profile_selected(nxt)
            self._append_system_note(f"Deleted profile '{old}'. Switched to '{nxt}'.", page=self._active_page)

    # ------------------------------------------------------------------
    # Window Drag & Resize
    # ------------------------------------------------------------------
    def _start_drag(self, event: tk.Event) -> None:
        self._drag_x = event.x_root - self.root.winfo_x()
        self._drag_y = event.y_root - self.root.winfo_y()

    def _on_drag(self, event: tk.Event) -> None:
        x = event.x_root - self._drag_x
        y = event.y_root - self._drag_y
        self.root.geometry(f"+{x}+{y}")

    def _start_resize(self, event: tk.Event) -> None:
        self._resize_start_x = event.x_root
        self._resize_start_y = event.y_root
        self._resize_start_w = self.root.winfo_width()
        self._resize_start_h = self.root.winfo_height()

    def _on_resize(self, event: tk.Event) -> None:
        new_w = max(520, self._resize_start_w + (event.x_root - self._resize_start_x))
        new_h = max(260, self._resize_start_h + (event.y_root - self._resize_start_y))
        self.root.geometry(f"{new_w}x{new_h}")

    # ------------------------------------------------------------------
    # Controls & Window Modes (including True Transparent BG + Crisp Text)
    # ------------------------------------------------------------------
    def _refresh_lang_buttons(self) -> None:
        for code, btn in self._lang_buttons.items():
            if code == self.config.target_lang:
                btn.configure(bg=_BG_BTN_ACTIVE, fg="#ffffff")
            else:
                btn.configure(bg=_BG_BTN, fg=_FG_TEXT)

    def _set_target_lang(self, lang: str) -> None:
        if lang not in VALID_LANGS:
            return
        self.config.target_lang = lang
        self._refresh_lang_buttons()
        save_config(self.config)

    def _apply_transparency(self) -> None:
        """Apply either true transparent BG (sharp subtitle text) or whole-window opacity."""
        is_overlay = bool(self.config.overlay_mode)
        use_trans_bg = bool(is_overlay and self.config.transparent_bg and sys.platform == "win32")

        chat_bg = _TRANSPARENT_KEY if use_trans_bg else _BG_ROOT
        border_bg = _TRANSPARENT_KEY if use_trans_bg else _BORDER

        self.root.configure(bg=chat_bg)
        self._outer.configure(bg=border_bg)
        self._inner.configure(bg=chat_bg)
        self._body.configure(bg=chat_bg)
        for pframe in self._page_frames.values():
            pframe.configure(bg=chat_bg)
        for txt in self._page_texts.values():
            txt.configure(bg=chat_bg)

        if use_trans_bg:
            try:
                self.root.attributes("-alpha", 1.0)
                self.root.attributes("-transparentcolor", _TRANSPARENT_KEY)
            except tk.TclError:
                pass
        else:
            try:
                self.root.attributes("-transparentcolor", "")
            except tk.TclError:
                pass
            self.root.attributes("-alpha", self.config.opacity if is_overlay else 1.0)

        self._configure_text_tags()

    def _apply_window_mode(self, initial: bool = False) -> None:
        """Apply either normal standard OS window mode or optional borderless Overlay mode."""
        is_overlay = bool(self.config.overlay_mode)
        if not is_overlay and self._locked:
            self._disable_click_through()
        if initial:
            geo = self.config.geometry
        else:
            try:
                cur_geo = self.root.geometry()
                geo = cur_geo if not cur_geo.startswith("1x1+") else self.config.geometry
            except tk.TclError:
                geo = self.config.geometry
        self.root.overrideredirect(is_overlay)
        self.root.attributes("-topmost", is_overlay)
        self._apply_transparency()
        if geo:
            try:
                self.root.geometry(geo)
            except tk.TclError:
                self.root.geometry("640x440+40+40")
        try:
            self.root.deiconify()
            self.root.lift()
        except tk.TclError:
            pass
        if is_overlay:
            self._overlay_btn.configure(text="Top:ON", bg="#047857", fg="#ffffff")
            self._grip.place(relx=1.0, rely=1.0, anchor="se")
        else:
            self._overlay_btn.configure(text="Top:OFF", bg=_BG_BTN, fg=_FG_TEXT)
            self._grip.place_forget()

    def _toggle_overlay_mode(self) -> None:
        self.config.overlay_mode = not self.config.overlay_mode
        self._apply_window_mode()
        save_config(self.config)

    def _on_outgoing_lang_change(self, val: str) -> None:
        code = (val or "zh").strip().lower()
        if code in VALID_LANGS:
            self.config.outgoing_lang = code
            save_config(self.config)

    def _submit_outgoing_translate(self, _event: Optional[tk.Event] = None) -> None:
        raw = self._out_entry.get().strip()
        if not raw:
            return
        self._out_entry.delete(0, "end")
        target = self.config.outgoing_lang

        def _on_done(result: TranslationResult) -> None:
            def _copy_and_show() -> None:
                translated = result.translated_text or raw
                try:
                    self.root.clipboard_clear()
                    self.root.clipboard_append(translated)
                    self.root.update_idletasks()
                except tk.TclError:
                    pass
                self._append_system_note(
                    f"[Copied -> {target.upper()}] {translated}  (Press Ctrl+V in WoW)",
                    page=self._active_page,
                )

            self.root.after(0, _copy_and_show)

        self.translator.submit(
            raw,
            target_lang=target,
            callback=_on_done,
            translate_items=self.config.translate_items,
        )

    def _minimize_window(self) -> None:
        """Minimize cleanly to the Windows taskbar in both Normal and Overlay modes."""
        if self._minimized:
            return
        if self._locked:
            self._disable_click_through()
        self._capture_current_geometry()
        self._saved_geometry = self.config.geometry
        if not self.config.overlay_mode:
            self.root.iconify()
            return
        self._minimized = True
        self.root.attributes("-topmost", False)
        self.root.overrideredirect(False)
        self.root.iconify()

    def _on_restore_from_taskbar(self, _event: tk.Event) -> None:
        """Restore borderless always-on-top overlay state when un-minimized from taskbar."""
        if not self._minimized:
            return
        try:
            if self.root.state() != "normal":
                return
        except tk.TclError:
            return
        self._minimized = False
        self._apply_window_mode()
        if self._saved_geometry:
            try:
                self.root.geometry(self._saved_geometry)
            except tk.TclError:
                pass

    def _toggle_pause(self) -> None:
        self._paused = not self._paused
        self.ocr_watcher.set_paused(self._paused)
        self._pause_btn.configure(
            text="Resume" if self._paused else "Pause",
            bg="#b45309" if self._paused else _BG_BTN,
        )
        self._update_status_indicator()

    def _toggle_lock(self) -> None:
        if not self._locked:
            if not self.config.overlay_mode:
                self.config.overlay_mode = True
                self._apply_window_mode()
                save_config(self.config)
            self._enable_click_through()
        else:
            self._disable_click_through()

    def _enable_click_through(self) -> None:
        self._locked = True
        self._topbar.pack_forget()
        self._profilebar.pack_forget()
        self._tabbar.pack_forget()
        self._outbar.pack_forget()
        for sb in self._page_scrollbars.values():
            sb.pack_forget()
        self._grip.place_forget()
        self._jump_btn.place_forget()
        _set_win32_click_through(self.root, True)
        self._lock_btn.configure(text="Locked", bg="#b45309")

        if self._unlock_pill is not None:
            try:
                self._unlock_pill.destroy()
            except tk.TclError:
                pass

        pill = tk.Toplevel(self.root)
        pill.overrideredirect(True)
        pill.attributes("-topmost", True)
        pill.attributes("-alpha", 0.92)
        pill.configure(bg="#b45309")

        btn = tk.Button(
            pill,
            text="Unlock",
            command=self._disable_click_through,
            bg="#d97706",
            fg="#ffffff",
            activebackground="#b45309",
            activeforeground="#ffffff",
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=8,
            pady=2,
        )
        btn.pack()

        self.root.update_idletasks()
        pill.update_idletasks()
        px = self.root.winfo_x() + self.root.winfo_width() - pill.winfo_reqwidth() - 4
        py = self.root.winfo_y() + 2
        pill.geometry(f"{px:+d}{py:+d}")
        self._unlock_pill = pill

    def _disable_click_through(self) -> None:
        self._locked = False
        _set_win32_click_through(self.root, False)
        self._lock_btn.configure(text="Lock", bg=_BG_BTN)
        try:
            self._topbar.pack(fill="x", side="top", before=self._body)
            self._profilebar.pack(fill="x", side="top", before=self._body)
            self._tabbar.pack(fill="x", side="top", before=self._body)
            self._outbar.pack(fill="x", side="bottom", before=self._body)
            for k, sb in self._page_scrollbars.items():
                sb.pack(side="right", fill="y", before=self._page_texts[k])
            if self.config.overlay_mode:
                self._grip.place(relx=1.0, rely=1.0, anchor="se")
        except tk.TclError:
            pass
        if self._unlock_pill is not None:
            try:
                self._unlock_pill.destroy()
            except tk.TclError:
                pass
            self._unlock_pill = None

    def _clear_chat(self) -> None:
        targets = list(self._page_texts.keys()) if self._active_page == "all" else [self._active_page]
        for k in targets:
            txt = self._page_texts.get(k)
            if txt is None:
                continue
            txt.configure(state="normal")
            txt.delete("1.0", "end")
            txt.configure(state="disabled")
            self._page_line_counts[k] = 0
            self._page_unread[k] = 0
            self._page_missed_scroll[k] = 0
            self._page_auto_scroll[k] = True
        self._jump_btn.place_forget()
        self._refresh_page_buttons()

    def _open_settings(self) -> None:
        _SettingsDialog(self.root, self.config, self._apply_settings)

    def _apply_settings(self) -> None:
        self._apply_transparency()
        self._refresh_lang_buttons()
        self.ocr_watcher.set_options(
            only_when_wow_active=self.config.only_when_wow_active,
            ignore_system_messages=self.config.ignore_system_messages,
        )
        self.tailer.set_path(self.config.get_effective_chatlog_path())
        self.sv_watcher.reset()
        save_config(self.config)
        self._update_status_indicator()

    # ------------------------------------------------------------------
    # Message Pipeline (Background Thread -> UI Queue -> Tkinter)
    # ------------------------------------------------------------------
    def _on_chatlog_message(self, msg: ChatMessage) -> None:
        # When Live OCR is active, still allow Korean Hangul lines from WoWChatLog.txt
        # because default RapidOCR ch_PP-OCRv3 does not recognize Hangul syllables (P0-03).
        if self.ocr_watcher.is_live():
            has_hangul = any("\uac00" <= ch <= "\ud7a3" for ch in (msg.text + msg.sender))
            if not has_hangul:
                return
        self._on_chat_message(msg)

    def _enqueue_ui(self, item: Tuple[ChatMessage, TranslationResult, Optional[str]]) -> None:
        """Bounded non-blocking enqueue into the Tkinter UI queue (drops oldest under extreme flood)."""
        try:
            self._ui_queue.put_nowait(item)
        except queue.Full:
            try:
                self._ui_queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._ui_queue.put_nowait(item)
            except queue.Full:
                pass

    def _on_chat_message(self, msg: ChatMessage) -> None:
        if self._paused:
            return
        if not self.config.channels.get(msg.channel_key, False):
            return

        target_lang = self.config.target_lang
        translate_items = self.config.translate_items
        translate_names = self.config.translate_names
        caller_tid = threading.get_ident()

        def _on_translated(result: TranslationResult) -> None:
            tr_name: Optional[str] = None
            if translate_names and result.status != "passthrough" and msg.sender and msg.sender != "Chat":
                # P0-02: Never run blocking HTTPS on the OCR/ChatLog caller thread!
                if threading.get_ident() == caller_tid:
                    tr_name = self.translator.translate_player_name_fast(msg.sender, target_lang=target_lang)
                    self.translator.warmup_player_name_async(msg.sender, target_lang=target_lang)
                else:
                    tr_name = self.translator.translate_player_name(
                        msg.sender, target_lang=target_lang, allow_network=True
                    )
            self._enqueue_ui((msg, result, tr_name))

        self.translator.submit(
            msg.text,
            target_lang=target_lang,
            callback=_on_translated,
            translate_items=translate_items,
        )

    def _poll_ui_queue(self) -> None:
        processed = 0
        while processed < 30:
            try:
                msg, result, tr_name = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            self._render_message(msg, result, tr_name)
            processed += 1
        self.root.after(50, self._poll_ui_queue)

    def _append_system_note(self, text: str, page: Optional[str] = None) -> None:
        if page is None:
            targets = [self._active_page]
        elif page == "all":
            targets = list(self._page_texts.keys())
        else:
            targets = [page]
        for k in targets:
            txt = self._page_texts.get(k)
            if txt is None:
                continue
            was_at_bottom = self._is_page_at_bottom(k)
            self._programmatic_scroll = True
            try:
                txt.configure(state="normal")
                txt.insert("end", f"{text}\n", ("system",))
                if was_at_bottom:
                    txt.see("end")
                txt.configure(state="disabled")
            finally:
                self._programmatic_scroll = False

    def _insert_message_into_widget(
        self,
        page_key: str,
        msg: ChatMessage,
        result: TranslationResult,
        tr_name: Optional[str],
        area_badge_text: str,
        area_color_idx: int = -1,
    ) -> None:
        txt = self._page_texts.get(page_key)
        if txt is None:
            return
        was_at_bottom = self._is_page_at_bottom(page_key)
        ch_tag = f"ch_{msg.channel_key}" if msg.channel_key in _CHANNEL_COLORS else "wt_tag"
        badge_tag = f"area_badge_{area_color_idx % len(_AREA_PALETTE)}" if area_color_idx >= 0 else "area_badge"
        can_whisper = bool(msg.sender and msg.sender.strip().lower() != "chat")
        txt.configure(state="normal")

        # 1. Original line above (visually paired with the translated line right below it)
        show_orig_pair = bool(self.config.show_original and result.translated_text.strip() != msg.text.strip())
        if show_orig_pair:
            if area_badge_text:
                txt.insert("end", f"[{area_badge_text}] ", (badge_tag,))
            txt.insert("end", f"[{msg.channel_label}] ", (ch_tag,))
            if can_whisper:
                txt.insert("end", "[", ("sender", "whisper_click"))
                txt.insert("end", msg.sender, ("sender", "sender_orig", "whisper_click"))
                txt.insert("end", "]", ("sender", "whisper_click"))
                txt.insert("end", ": ", ("sender",))
            else:
                txt.insert("end", f"[{msg.sender}]: ", ("sender",))
            txt.insert("end", f"{msg.text}\n", ("original",))
            self._page_line_counts[page_key] = self._page_line_counts.get(page_key, 0) + 1

        # 2. Full translated line right below with "↳ " pairing arrow + Engine Badge + Channel + Name!
        if show_orig_pair:
            txt.insert("end", "  ↳ ", ("wt_arrow",))
        if area_badge_text:
            txt.insert("end", f"[{area_badge_text}] ", (badge_tag,))
        badge_str, _ = _ENGINE_BADGES.get(result.engine, ("", _FG_MUTED))
        if badge_str:
            txt.insert("end", f"{badge_str} ", (f"eng_{result.engine}",))
        txt.insert("end", f"[WT-{msg.channel_label}] ", (ch_tag,))
        if tr_name and tr_name.lower() != msg.sender.lower():
            if can_whisper:
                txt.insert("end", "[", ("sender", "whisper_click"))
                txt.insert("end", msg.sender, ("sender", "sender_orig", "whisper_click"))
                txt.insert("end", " ", ("sender", "whisper_click"))
                txt.insert("end", f"({tr_name})", ("sender_en", "whisper_click"))
                txt.insert("end", "*", ("wt_star", "whisper_click"))
                txt.insert("end", "]", ("sender", "whisper_click"))
                txt.insert("end", ": ", ("sender",))
            else:
                txt.insert("end", f"[{msg.sender} ", ("sender",))
                txt.insert("end", f"({tr_name})", ("sender_en",))
                txt.insert("end", "*", ("wt_star",))
                txt.insert("end", "]: ", ("sender",))
        else:
            if can_whisper:
                txt.insert("end", "[", ("sender", "whisper_click"))
                txt.insert("end", msg.sender, ("sender", "sender_orig", "whisper_click"))
                txt.insert("end", "]", ("sender", "whisper_click"))
                txt.insert("end", ": ", ("sender",))
            else:
                txt.insert("end", f"[{msg.sender}]: ", ("sender",))
        txt.insert("end", f"{result.translated_text}\n", ("wt_body",))
        self._page_line_counts[page_key] = self._page_line_counts.get(page_key, 0) + 1

        # Smart Sticky Auto-Scroll + Bounded RAM protection for 4h+ sessions:
        # - At bottom: trim to max_lines and auto-scroll smoothly.
        # - Scrolled up reading old chat: do NOT pull viewport down; defer trimming up to hard cap (max_lines * 3).
        max_lines = self.config.max_lines
        hard_cap = max_lines * 3
        if was_at_bottom:
            if self._page_line_counts[page_key] > max_lines:
                excess = self._page_line_counts[page_key] - max_lines
                txt.delete("1.0", f"{excess + 1}.0")
                self._page_line_counts[page_key] = max_lines
            txt.see("end")
        else:
            if self._page_line_counts[page_key] > hard_cap:
                excess = self._page_line_counts[page_key] - hard_cap
                txt.delete("1.0", f"{excess + 1}.0")
                self._page_line_counts[page_key] = hard_cap
            self._page_missed_scroll[page_key] = self._page_missed_scroll.get(page_key, 0) + 1
            if page_key == self._active_page:
                self._show_jump_button(page_key)
        txt.configure(state="disabled")

    def _render_message(
        self,
        msg: ChatMessage,
        result: TranslationResult,
        tr_name: Optional[str] = None,
    ) -> None:
        if result.status == "passthrough":
            return

        area_key = str(msg.area_id)
        if area_key not in self._page_texts:
            area_key = self.config.chat_areas[0]["id"]
        area_obj = self._find_area(area_key)
        area_label = msg.area_name or (str(area_obj["name"]) if area_obj else "")
        area_idx = next(
            (i for i, a in enumerate(self.config.chat_areas) if a["id"] == area_key),
            0,
        )

        self._insert_message_into_widget(area_key, msg, result, tr_name, area_badge_text="", area_color_idx=area_idx)
        show_badge = area_label if len(self.config.chat_areas) > 1 else ""
        self._insert_message_into_widget("all", msg, result, tr_name, area_badge_text=show_badge, area_color_idx=area_idx)

        unread_changed = False
        if self._active_page != area_key:
            self._page_unread[area_key] = self._page_unread.get(area_key, 0) + 1
            unread_changed = True
        if self._active_page != "all":
            self._page_unread["all"] = self._page_unread.get("all", 0) + 1
            unread_changed = True
        if unread_changed:
            self._refresh_page_buttons()

    # ------------------------------------------------------------------
    # Status & SavedVariables Sync Polling
    # ------------------------------------------------------------------
    def _update_status_indicator(self) -> None:
        backoff = self.translator.get_backoff_remaining()
        ocr_live = self.ocr_watcher.is_live()
        waiting_wow = self.ocr_watcher.is_waiting_for_wow()

        if self._paused:
            self._status_dot.configure(fg="#fbbf24")
            self._status_label.configure(text="Paused")
        elif backoff > 0.0:
            self._status_dot.configure(fg="#fbbf24")
            self._status_label.configure(text=f"Backoff {int(backoff) + 1}s")
        elif ocr_live and waiting_wow:
            self._status_dot.configure(fg="#fbbf24")
            self._status_label.configure(text="Alt-Tabbed")
        elif ocr_live and self.ocr_watcher.is_beacon_synced():
            self._status_dot.configure(fg="#22c55e")
            self._status_label.configure(text="Live Sync")
        elif ocr_live:
            self._status_dot.configure(fg="#22c55e")
            self._status_label.configure(text="Live OCR")
        elif self.tailer.is_file_found():
            self._status_dot.configure(fg="#34d399")
            self._status_label.configure(text="ChatLog")
        else:
            self._status_dot.configure(fg="#fbbf24")
            self._status_label.configure(text="Click Set Box")

        self.root.after(1000, self._update_status_indicator)

    def _poll_savedvars(self) -> None:
        if self.config.sync_savedvars and self.config.wow_dir:
            parsed = self.sv_watcher.poll(self.config.wow_dir)
            if parsed:
                changed = False
                if "targetLang" in parsed and parsed["targetLang"] != self.config.target_lang:
                    self.config.target_lang = parsed["targetLang"]
                    self._refresh_lang_buttons()
                    changed = True
                if "translateItems" in parsed and parsed["translateItems"] != self.config.translate_items:
                    self.config.translate_items = parsed["translateItems"]
                    changed = True
                if changed:
                    save_config(self.config)
                    self._append_system_note(
                        f"Synced settings from SavedVariables (target={self.config.target_lang.upper()}).",
                        page="all",
                    )
        self.root.after(2000, self._poll_savedvars)

    def run(self) -> None:
        """Start the Tkinter main loop."""
        self.root.mainloop()

    def close(self) -> None:
        """Persist geometry/active profile and cleanly stop all background threads."""
        try:
            self._capture_current_geometry()
            self.config.save_profile(self.config.active_profile)
            save_config(self.config)
        except Exception:
            pass
        self._disable_click_through()
        self.tailer.stop()
        self.ocr_watcher.stop()
        self.translator.stop()
        try:
            self.root.destroy()
        except tk.TclError:
            pass
