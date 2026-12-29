from __future__ import annotations

import shutil
import subprocess
import tkinter as tk

from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, ttk

from .. import core

MAX_LOG_LINES = 5000


@dataclass(frozen=True)
class Theme:
    name: str
    page: str
    card: str
    ink: str
    grey: str
    line: str
    hover: str
    green: str
    red: str
    warn: str
    blue: str
    blue_dark: str
    disabled_fg: str
    disabled_accent: str
    select_bg: str


LIGHT = Theme(
    name="light",
    page="#f2f3f5",
    card="#ffffff",
    ink="#1d2129",
    grey="#5f6673",
    line="#d5d9e0",
    hover="#e9ecf1",
    green="#137a3b",
    red="#b3261e",
    warn="#a66300",
    blue="#1f5fbf",
    blue_dark="#174a96",
    disabled_fg="#a4a9b3",
    disabled_accent="#c3cbd8",
    select_bg="#dbe8ff",
)

DARK = Theme(
    name="dark",
    page="#181a1f",
    card="#22252c",
    ink="#e6e9ef",
    grey="#9aa3b2",
    line="#343944",
    hover="#2d323c",
    green="#4ec97b",
    red="#f27474",
    warn="#e6a84c",
    blue="#4d8ef7",
    blue_dark="#3b78db",
    disabled_fg="#636b78",
    disabled_accent="#354663",
    select_bg="#2b4570",
)

THEMES = {"light": LIGHT, "dark": DARK}


def get_theme(name: str | None = None) -> Theme:
    chosen = (name or core.preference("theme", "light") or "light").lower()
    return THEMES.get(chosen, LIGHT)


def fit_to_screen(window, width, height, min_width, min_height):
    """Size a window so that it stays clear of screen edges and panels."""
    screen_w, screen_h = window.winfo_screenwidth(), window.winfo_screenheight()
    width = min(width, screen_w - 40)
    height = min(height, screen_h - 110)   # title bar plus desktop panel
    window.geometry(f"{width}x{height}+{(screen_w - width) // 2}+0")
    window.minsize(min(min_width, width), min(min_height, height))


def clock(seconds):
    minutes, seconds = divmod(int(seconds), 60)
    return f"{minutes}:{seconds:02d}"


def apply_theme(root, theme: Theme | None = None) -> Theme:
    theme = theme or get_theme()
    style = ttk.Style(root)
    if "clam" in style.theme_names():
        style.theme_use("clam")
    root.configure(background=theme.page)
    style.configure(".", background=theme.page, foreground=theme.ink)
    style.configure("TFrame", background=theme.page)
    style.configure("TPanedwindow", background=theme.page)
    style.configure("Sash", sashthickness=6, gripcount=0,
                    background=theme.page, bordercolor=theme.line)
    style.configure("TLabelframe", background=theme.page,
                    bordercolor=theme.line)
    style.configure("TLabelframe.Label", background=theme.page,
                    foreground=theme.ink)
    style.configure("TCheckbutton", background=theme.page,
                    foreground=theme.ink)
    style.map("TCheckbutton", background=[("active", theme.page)])
    style.configure("TRadiobutton", background=theme.page,
                    foreground=theme.ink)
    style.map("TRadiobutton", background=[("active", theme.page)])
    style.configure("Card.TFrame", background=theme.card)
    style.configure("Card.TLabel", background=theme.card, foreground=theme.ink)
    style.configure("Title.Card.TLabel", background=theme.card,
                    foreground=theme.ink, font=("TkDefaultFont", 11, "bold"))
    style.configure("Name.Card.TLabel", background=theme.card,
                    foreground=theme.ink, font=("TkDefaultFont", 13, "bold"))
    style.configure("Muted.Card.TLabel", background=theme.card,
                    foreground=theme.grey)
    style.configure("Warn.Card.TLabel", background=theme.card,
                    foreground=theme.warn)
    style.configure("TButton", padding=(9, 4), background=theme.card,
                    foreground=theme.ink, bordercolor=theme.line,
                    lightcolor=theme.card, darkcolor=theme.card,
                    focuscolor=theme.blue)
    style.map("TButton",
              background=[("disabled", theme.card), ("active", theme.hover)],
              foreground=[("disabled", theme.disabled_fg)])
    style.configure("Compact.TButton", padding=(6, 4))
    style.configure("Small.TButton", padding=(7, 2), font=("TkDefaultFont", 9))
    style.configure("TMenubutton", padding=(6, 4), background=theme.card,
                    foreground=theme.ink, bordercolor=theme.line,
                    lightcolor=theme.card, darkcolor=theme.card,
                    arrowcolor=theme.ink)
    style.map("TMenubutton",
              background=[("disabled", theme.card), ("active", theme.hover)],
              foreground=[("disabled", theme.disabled_fg)])
    style.configure("Accent.TButton", background=theme.blue, foreground="white",
                    bordercolor=theme.blue, lightcolor=theme.blue,
                    darkcolor=theme.blue, font=("TkDefaultFont", 10, "bold"),
                    padding=(10, 5))
    style.map("Accent.TButton",
              background=[("disabled", theme.disabled_accent),
                          ("active", theme.blue_dark)],
              foreground=[("disabled", "white")])
    for name in ("TEntry", "TCombobox", "TSpinbox"):
        style.configure(name, fieldbackground=theme.card,
                        foreground=theme.ink, bordercolor=theme.line,
                        lightcolor=theme.card, darkcolor=theme.card,
                        insertcolor=theme.ink, arrowcolor=theme.ink, padding=3)
    style.map("TCombobox",
              fieldbackground=[("readonly", theme.card),
                               ("disabled", theme.page)],
              foreground=[("disabled", theme.disabled_fg)])
    style.configure("TScrollbar", background=theme.hover,
                    troughcolor=theme.page, bordercolor=theme.line,
                    arrowcolor=theme.grey)
    style.configure("TSeparator", background=theme.line)
    return theme


def pick_directory(parent, title, start):
    """The desktop's own folder chooser when available, else Tk's."""
    start = Path(start)
    while not start.is_dir() and start != start.parent:
        start = start.parent
    if shutil.which("zenity"):
        result = subprocess.run(
            ["zenity", "--file-selection", "--directory", f"--title={title}",
             f"--filename={start}/"],
            text=True,
            env=core.child_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return (result.stdout or "").strip() if result.returncode == 0 else ""
    return filedialog.askdirectory(title=title, parent=parent,
                                   initialdir=str(start), mustexist=True)


def open_url(url):
    """Open the browser or folder with a clean environment."""
    core.open_external(url)


class Tooltip:
    """Lightweight hover tooltip; allocates nothing while idle."""

    def __init__(self, widget, text: str, get_theme_fn=None):
        self.widget = widget
        self.text = text
        self._get_theme = get_theme_fn or get_theme
        self._tip = None
        self._after_id = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _event=None):
        self._cancel()
        self._after_id = self.widget.after(450, self._show)

    def _cancel(self):
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None

    def _show(self):
        self._after_id = None
        if self._tip or not self.widget.winfo_exists():
            return
        theme = self._get_theme()
        x = self.widget.winfo_rootx() + 12
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        tip = tk.Toplevel(self.widget)
        tip.wm_overrideredirect(True)
        tip.wm_geometry(f"+{x}+{y}")
        frame = tk.Frame(tip, background=theme.line, padx=1, pady=1)
        frame.pack()
        tk.Label(
            frame, text=self.text, justify="left", wraplength=280,
            background=theme.card, foreground=theme.ink,
            padx=8, pady=4, font=("TkDefaultFont", 9),
        ).pack()
        self._tip = tip

    def _hide(self, _event=None):
        self._cancel()
        if self._tip is not None:
            try:
                self._tip.destroy()
            except tk.TclError:
                pass
            self._tip = None
