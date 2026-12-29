"""Tkinter desktop GUI package for Liberated Android Dev."""

from .app import App, main
from .dialogs import NewProjectDialog, show_error_dialog
from .theme import (
    DARK,
    LIGHT,
    MAX_LOG_LINES,
    THEMES,
    Theme,
    Tooltip,
    apply_theme,
    clock,
    fit_to_screen,
    get_theme,
    open_url,
    pick_directory,
)

__all__ = [
    "App",
    "DARK",
    "LIGHT",
    "MAX_LOG_LINES",
    "NewProjectDialog",
    "THEMES",
    "Theme",
    "Tooltip",
    "apply_theme",
    "clock",
    "fit_to_screen",
    "get_theme",
    "main",
    "open_url",
    "pick_directory",
    "show_error_dialog",
]
