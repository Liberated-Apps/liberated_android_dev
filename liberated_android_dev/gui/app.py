from __future__ import annotations

import os
import queue
import re
import threading
import time
import tkinter as tk
import tkinter.font as tkfont

from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from .. import core
from .dialogs import (
    NewProjectDialog,
    open_agent_kit_dialog,
    open_commit_dialog,
    open_device_picker,
    open_history_dialog,
    open_logcat_dialog,
    open_project_picker,
    open_publish_review,
    open_settings_dialog,
    open_signin_dialog,
    show_error_dialog,
)
from .theme import (
    MAX_LOG_LINES,
    Tooltip,
    apply_theme,
    clock,
    fit_to_screen,
    get_theme,
    open_url,
    pick_directory,
)


class App:
    def __init__(self, root):
        self.root = root
        self.root.title("Liberated Android Dev")
        fit_to_screen(self.root, 1240, 820, 940, 560)

        self.project = None
        self.busy = False
        self.controls = []        # widgets disabled while an operation runs
        self.rules = {}           # widget -> when it makes sense to use it
        self.state = {}           # latest core.project_status()
        self.closing = False
        self.show_publish = False
        self.started = 0
        self.task_label = ""
        self.gradle_deadline = None      # (time, project) to stop daemons
        self.daemons = False
        self._samples = {}
        self._sampled = 0
        self._resources_expanded = False
        self._last_resource_lines = []
        self._card_edges = []
        self.github = None        # latest core.github_status() result
        self.repo_url = ""
        self.signin = None
        self.dialog = None        # open new-project dialog, if any
        self._events = queue.Queue()
        self._checking_github = False

        self.theme = apply_theme(root, get_theme())
        self._build_ui()
        self._bind_shortcuts()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.bind("<FocusIn>", self._on_focus)
        self.root.after_idle(self._set_initial_sash)
        self._poll()
        self.write("Welcome to Liberated Android Dev.")
        self.write("Step 1: create a new app or open an existing project.")
        self.write("Build and test as often as you like. Commit and push only "
                   "when you decide the work is worth keeping.")
        self._refresh_recent_menu()
        self._maybe_reopen_last()
        self.update_states()
        self._tick()
        self._sample()
        self.check_github()

    # ------------------------------------------------------------------
    # Interface & theme
    # ------------------------------------------------------------------

    def _bind_shortcuts(self):
        self.root.bind_all("<Control-n>", lambda _e: self.open_create_dialog())
        self.root.bind_all("<Control-o>", lambda _e: self.open_project())
        self.root.bind_all("<Control-b>", lambda _e: self._shortcut_build())
        self.root.bind_all("<Control-k>", lambda _e: self._shortcut_commit())
        self.root.bind_all("<Control-comma>", lambda _e: self.open_settings())

    def _shortcut_build(self):
        if self.busy or not self.project or self.dialog:
            return
        self.build("cloud" if self._has_remote() else "local")

    def _shortcut_commit(self):
        if self.busy or not self.project or self.dialog:
            return
        if self.state.get("changes", 0) > 0:
            self.commit()

    def _tip(self, widget, text: str):
        Tooltip(widget, text, lambda: self.theme)

    def _set_initial_sash(self):
        if not self.panes.winfo_exists():
            return
        self.root.update_idletasks()
        total = self.panes.winfo_width()
        if total < 200:
            return
        saved = core.preference("sash_x")
        if isinstance(saved, int) and 480 <= saved <= total - 400:
            pos = saved
        else:
            pos = max(510, min(int(total * 0.48), total - 400))
        try:
            self.panes.sash_place(0, pos, 0)
        except tk.TclError:
            pass

    def _save_sash(self):
        try:
            pos = int(self.panes.sash_coord(0)[0])
            if pos >= 480:
                core.set_preference("sash_x", pos)
        except (tk.TclError, IndexError, ValueError):
            pass

    def apply_current_theme(self, name: str | None = None):
        self.theme = apply_theme(self.root, get_theme(name))
        self.panes.configure(background=self.theme.page)
        for edge in self._card_edges:
            if edge.winfo_exists():
                edge.configure(background=self.theme.line)
        self.log.configure(
            background=self.theme.card,
            foreground=self.theme.ink,
            selectbackground=self.theme.select_bg,
        )
        for tag, colour in (("success", self.theme.green),
                            ("error", self.theme.red),
                            ("progress", self.theme.grey)):
            self.log.tag_configure(tag, foreground=colour)
        self.resources.configure(
            background=self.theme.card,
            foreground=self.theme.grey,
            selectbackground=self.theme.select_bg,
        )
        self.url_label.configure(foreground=self.theme.blue)
        if self.github:
            self._show_github(self.github)

    def _build_ui(self):
        outer = ttk.Frame(self.root, padding=10)
        outer.pack(fill="both", expand=True)

        panes = tk.PanedWindow(
            outer, orient="horizontal", sashwidth=7, sashrelief="flat",
            showhandle=False, bd=0, background=self.theme.page,
        )
        panes.pack(fill="both", expand=True)
        self.panes = panes

        left_pane = ttk.Frame(panes)
        right_pane = ttk.Frame(panes)
        panes.add(left_pane, minsize=480, stretch="always")
        panes.add(right_pane, minsize=400, stretch="always")

        left = self._build_scrolling_column(left_pane)
        self._build_project_card(left)
        self._build_build_card(left)
        self._build_save_card(left)
        self._build_github_card(left)
        self._build_activity(right_pane)

    def _build_scrolling_column(self, parent):
        """A column that shows a scrollbar only when the window is short."""
        holder = ttk.Frame(parent)
        holder.pack(fill="both", expand=True, padx=(0, 4))
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)
        view = ttk.Frame(holder, width=480, height=1)
        view.grid(row=0, column=0, sticky="nsew")
        frame = ttk.Frame(view)
        frame.columnconfigure(0, weight=1)
        frame.place(x=0, y=0, relwidth=1)
        offset = 0

        def move(to=None):
            nonlocal offset
            needed, visible = frame.winfo_reqheight(), view.winfo_height()
            limit = max(needed - visible, 0)
            offset = max(0, min(offset if to is None else to, limit))
            frame.place_configure(y=-offset)
            if limit and visible > 1:
                scroll.set(offset / needed, (offset + visible) / needed)
                scroll.grid(row=0, column=1, sticky="ns")
            else:
                scroll.grid_remove()

        def scrolled(action, amount, unit=None):
            if action == "moveto":
                move(int(float(amount) * frame.winfo_reqheight()))
            else:
                move(offset + int(amount) * (30 if unit == "units" else 200))

        def wheel(event):
            if (str(event.widget).startswith(str(view))
                    and not isinstance(event.widget, ttk.Combobox)):
                if getattr(event, "delta", 0):
                    step = -30 if event.delta > 0 else 30
                else:
                    step = -30 if event.num == 4 else 30
                move(offset + step)

        scroll = ttk.Scrollbar(holder, command=scrolled)
        view.bind("<Configure>", lambda _e: move())
        frame.bind("<Configure>", lambda _e: move())
        self.root.bind_all("<Button-4>", wheel, add="+")
        self.root.bind_all("<Button-5>", wheel, add="+")
        self.root.bind_all("<MouseWheel>", wheel, add="+")
        return frame

    def _card(self, parent, title):
        edge = tk.Frame(parent, background=self.theme.line, padx=1, pady=1)
        edge.grid(sticky="ew", pady=(0, 8))
        edge.columnconfigure(0, weight=1)
        self._card_edges.append(edge)
        card = ttk.Frame(edge, style="Card.TFrame", padding=(14, 9))
        card.grid(sticky="ew")
        card.columnconfigure(0, weight=1)
        header = ttk.Frame(card, style="Card.TFrame")
        header.grid(sticky="ew", pady=(0, 2))
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text=title, style="Title.Card.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        card._header = header
        return card

    def _row(self, parent):
        row = ttk.Frame(parent, style="Card.TFrame")
        row.grid(sticky="ew", pady=(6, 0))
        return row

    def _button(self, parent, text, command, when=None, **options):
        button = ttk.Button(parent, text=text, command=command, **options)
        self.controls.append(button)
        self.rules[button] = when
        return button

    def _buttons(self, parent, items, style="TButton"):
        row = self._row(parent)
        made = []
        for index, (text, command, when) in enumerate(items):
            row.columnconfigure(index, weight=1, uniform="buttons")
            button = self._button(row, text, command, when, style=style)
            button.grid(row=0, column=index, sticky="ew",
                        padx=(0 if index == 0 else 6, 0))
            made.append(button)
        return made

    def _wrapping_label(self, parent, style="Muted.Card.TLabel", **options):
        label = ttk.Label(parent, justify="left", style=style, **options)
        label.bind("<Configure>",
                   lambda e: label.configure(wraplength=max(e.width - 4, 120)))
        return label

    # Conditions under which actions are available
    def _has_project(self):
        return bool(self.project)

    def _has_git(self):
        return bool(self.state.get("git"))

    def _has_remote(self):
        return bool(self.state.get("remote"))

    def _build_project_card(self, parent):
        card = self._card(parent, "Project")
        self.name_label = ttk.Label(card, text="No project open",
                                    style="Name.Card.TLabel")
        self.name_label.grid(sticky="w")
        self.info = self._wrapping_label(
            card, text="Create an app or open one to begin.")
        self.info.grid(sticky="ew")
        row = self._row(card)
        row.columnconfigure((0, 1, 2, 3), weight=1, uniform="buttons")
        self.new_button = self._button(
            row, "New app…", self.open_create_dialog, style="Compact.TButton"
        )
        self.new_button.grid(row=0, column=0, sticky="ew")
        self._tip(self.new_button, "Create a new Android project (Ctrl+N)")
        open_btn = self._button(
            row, "Open…", self.open_project, style="Compact.TButton"
        )
        open_btn.grid(row=0, column=1, sticky="ew", padx=(6, 0))
        self._tip(open_btn, "Open an existing Android project (Ctrl+O)")

        self.recent_menu = tk.Menu(self.root, tearoff=False)
        self.recent_button = ttk.Menubutton(
            row, text="Recent", menu=self.recent_menu
        )
        self.recent_button.grid(row=0, column=2, sticky="ew", padx=(6, 0))
        self.controls.append(self.recent_button)
        self.rules[self.recent_button] = lambda: bool(self._recent_items)
        self._recent_items = []
        self._tip(self.recent_button, "Quickly reopen a recent project")

        code_btn = self._button(
            row, "Show code", self.show_code, self._has_project,
            style="Compact.TButton",
        )
        code_btn.grid(row=0, column=3, sticky="ew", padx=(6, 0))

    def _build_build_card(self, parent):
        card = self._card(parent, "Build and test")
        self._wrapping_label(
            card, text="Uses your current files. No commit; the cloud copy "
            "is deleted.").grid(sticky="ew")
        row = self._row(card)
        row.columnconfigure(0, weight=1)
        self.cloud_button = self._button(
            row, "Build APK in the cloud", lambda: self.build("cloud"),
            self._has_remote)
        self.cloud_button.grid(sticky="ew")
        self._tip(self.cloud_button,
                  "Build a debug APK on GitHub Actions (Ctrl+B)")
        self.usage_label = self._wrapping_label(row, cursor="hand2")
        self.usage_label.grid(sticky="ew", pady=(3, 0))
        self.usage_label.bind("<Button-1>", lambda _e: self.usage())
        self._tip(self.usage_label,
                  "Click to view or adjust your monthly GitHub Actions allowance")
        self._buttons(card, [
            ("Build locally", lambda: self.build("local"), self._has_project),
            ("Install on phone", self.install,
             lambda: bool(self.state.get("apk"))),
            ("Show APK", self.show_apk, lambda: bool(self.state.get("apk"))),
        ], style="Compact.TButton")
        self._buttons(card, [
            ("Run tests", self.run_tests, self._has_project),
            ("Run lint", self.run_lint, self._has_project),
            ("App logs…", self.open_logcat, self._has_project),
        ], style="Compact.TButton")
        self.apk_label = self._wrapping_label(card, text="")
        self.apk_label.grid(sticky="ew", pady=(4, 0))
        self.apk_label.grid_remove()

        row = self._row(card)
        keep_lbl = ttk.Label(row, text="Keep Gradle running",
                             style="Card.TLabel")
        keep_lbl.pack(side="left")
        self._tip(keep_lbl,
                  "Keep the local Gradle daemon alive between builds for "
                  "faster rebuilds; 0 stops it right away to save RAM.")
        self.keep_var = tk.StringVar(
            value=str(core.preference("gradle_keep_minutes", 0)))
        keep = ttk.Spinbox(row, from_=0, to=240, width=4,
                           textvariable=self.keep_var)
        keep.pack(side="left", padx=6)
        self.controls.append(keep)
        self.rules[keep] = None
        self.gradle_label = ttk.Label(row, text="min (0 = stop at once)",
                                      style="Muted.Card.TLabel")
        self.gradle_label.pack(side="left")
        stop_btn = self._button(row, "Stop now", self.stop_daemons,
                                lambda: self.daemons, style="Small.TButton")
        stop_btn.pack(side="right")
        self._tip(stop_btn,
                  "Stop all Gradle and Kotlin daemons running under your user")

    def _build_save_card(self, parent):
        card = self._card(parent, "Save your work (version control)")
        history_btn = self._button(
            card._header, "History…", self.open_history,
            lambda: bool(self.state.get("commits")), style="Small.TButton",
        )
        history_btn.grid(row=0, column=1, sticky="e")
        self._tip(history_btn, "Browse recent commits and inspect their diffs")

        self.changes_label = self._wrapping_label(card, text="—")
        self.changes_label.grid(sticky="ew")
        self.commit_buttons = self._buttons(card, [
            ("Commit…", self.commit, lambda: self.state.get("changes", 0) > 0),
            ("Push", self.push,
             lambda: self._has_remote() and self.state.get("commits")),
            ("Pull", self.pull,
             lambda: self._has_remote() and self.state.get("commits")),
            ("Changes", self.status, self._has_git),
        ], style="Compact.TButton")
        self._tip(self.commit_buttons[0],
                  "Review file diffs and commit changes (Ctrl+K)")
        row = self.branch_row = self._row(card)
        row.columnconfigure(1, weight=1)
        ttk.Label(row, text="Branch", style="Card.TLabel").grid(row=0, column=0)
        self.branch_var = tk.StringVar()
        self.branch_box = ttk.Combobox(row, textvariable=self.branch_var,
                                       state="readonly", width=10)
        self.branch_box.grid(row=0, column=1, sticky="ew", padx=6)
        self.branch_box.bind("<<ComboboxSelected>>", self.switch_branch)
        self.controls.append(self.branch_box)
        self.rules[self.branch_box] = lambda: self.state.get("commits")
        self._button(
            row, "New…", self.new_branch,
            lambda: self.state.get("commits"), style="Compact.TButton",
        ).grid(row=0, column=2)
        self._button(
            row, "Merge…", self.merge,
            lambda: self.state.get("branch") not in (None, "", "main"),
            style="Compact.TButton",
        ).grid(row=0, column=3, padx=(6, 0))
        self.git_button = self._button(
            card, "Start version control (Git)", self.initialize,
            self._has_project)
        self.git_button.grid(sticky="ew", pady=(6, 0))
        self.old_button = self._button(
            card, "Stop automatic builds on push (remove old workflow)…",
            self.remove_old_workflow)
        self.old_button.grid(sticky="ew", pady=(6, 0))

    def _build_github_card(self, parent):
        card = self._card(parent, "GitHub")
        self.github_label = self._wrapping_label(card, text="Checking GitHub…")
        self.github_label.grid(sticky="ew")
        self.url_label = ttk.Label(card, style="Card.TLabel",
                                   foreground=self.theme.blue, cursor="hand2")
        self.url_label.grid(sticky="w")
        self.url_label.bind(
            "<Button-1>",
            lambda _e: self.repo_url and open_url(self.repo_url))

        self.form = ttk.Frame(card, style="Card.TFrame")
        self.form.grid(sticky="ew", pady=(6, 0))
        self.form.columnconfigure(1, weight=1)
        self.owner_var = tk.StringVar()
        self.repo_var = tk.StringVar()
        self.visibility_var = tk.StringVar(value="Private")
        self.owner_box = ttk.Combobox(self.form, textvariable=self.owner_var)
        last = ttk.Frame(self.form, style="Card.TFrame")
        last.columnconfigure(1, weight=1)
        visibility = ttk.Combobox(
            last, textvariable=self.visibility_var, state="readonly", width=9,
            values=["Private", "Public", "Internal"])
        visibility.grid(row=0, column=0)
        self.controls.append(visibility)
        self.rules[visibility] = None
        fields = (
            ("Owner", self.owner_box),
            ("Repository", ttk.Entry(self.form, textvariable=self.repo_var)),
            ("Visibility", last),
        )
        for index, (label, widget) in enumerate(fields):
            ttk.Label(self.form, text=label, style="Card.TLabel").grid(
                row=index, column=0, sticky="w", padx=(0, 10), pady=2)
            widget.grid(row=index, column=1, sticky="ew", pady=2)
            if widget is not last:
                self.controls.append(widget)
                self.rules[widget] = None
        self.publish_button = self._button(
            last, "Publish to GitHub…", self.setup_github,
            self._has_project)
        self.publish_button.grid(row=0, column=1, sticky="ew", padx=(6, 0))

        row = self._row(card)
        self.signin_button = self._button(
            row, "Sign in to GitHub", self.sign_in, style="Compact.TButton"
        )
        self.signin_button.pack(side="left")
        self.recheck_button = self._button(
            row, "Check again", self.check_github, style="Compact.TButton"
        )
        self.recheck_button.pack(side="left", padx=6)
        self.change_button = self._button(
            row, "Change repo…", self.toggle_publish, style="Compact.TButton"
        )
        self.change_button.pack(side="right")
        kit_btn = self._button(
            row, "Agent kit…", self.agent_kit,
            lambda: self.state.get("commits"), style="Compact.TButton",
        )
        kit_btn.pack(side="left", padx=(6, 0))
        self._tip(kit_btn,
                  "Add files from your configured agent kit template repository")

    def toggle_publish(self):
        self.show_publish = not self.show_publish
        self.update_states()

    def update_states(self):
        """Enable only what works now, and highlight the one likely next step."""
        for widget in self.controls:
            rule = self.rules.get(widget)
            if self.busy or (rule and not rule()):
                widget.configure(state="disabled")
            elif isinstance(widget, ttk.Combobox) and widget is not self.owner_box:
                widget.configure(state="readonly")
            else:
                widget.configure(state="normal")

        def shown(widget, visible):
            if visible:
                widget.grid()
            else:
                widget.grid_remove()

        connected = self._has_remote()
        shown(self.form, bool(self.project)
              and (self.show_publish or not connected))
        shown(self.url_label, bool(self.repo_url))
        shown(self.usage_label, connected)
        no_git = bool(self.project) and not self._has_git()
        shown(self.git_button, no_git)
        # Nothing to commit or branch until Git has been started.
        shown(self.commit_buttons[0].master, not no_git)
        shown(self.branch_row, not no_git)
        shown(self.old_button, bool(self.state.get("old_workflow")))
        if connected:
            self.change_button.pack(side="right")
        else:
            self.change_button.pack_forget()

        signed_in = bool(self.github and self.github["authenticated"]
                         and self.github["workflow_scope"] is not False)
        if signed_in:
            self.recheck_button.pack_forget()
        else:
            self.recheck_button.pack(side="left", padx=6)
        if not self.project:
            primary = self.new_button
        elif not signed_in:
            primary = self.signin_button
        elif not connected:
            primary = self.publish_button
        else:
            primary = self.cloud_button
        for button, default_style in (
            (self.new_button, "Compact.TButton"),
            (self.signin_button, "Compact.TButton"),
            (self.publish_button, "TButton"),
            (self.cloud_button, "TButton"),
        ):
            button.configure(
                style="Accent.TButton" if button is primary else default_style
            )

    def _build_activity(self, parent):
        edge = tk.Frame(parent, background=self.theme.line, padx=1, pady=1)
        edge.pack(fill="both", expand=True, padx=(4, 0), pady=(0, 8))
        self._card_edges.append(edge)
        box = ttk.Frame(edge, style="Card.TFrame", padding=(14, 9))
        box.pack(fill="both", expand=True)
        box.columnconfigure(0, weight=1)
        box.rowconfigure(1, weight=1)

        header = ttk.Frame(box, style="Card.TFrame")
        header.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 4))
        header.columnconfigure(0, weight=1, minsize=70)
        ttk.Label(header, text="Activity", style="Title.Card.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        tools = ttk.Frame(header, style="Card.TFrame")
        tools.grid(row=0, column=1, sticky="e")
        ttk.Button(tools, text="Clear", style="Small.TButton",
                   command=self.clear_log).pack(side="right")
        ttk.Button(tools, text="Save…", style="Small.TButton",
                   command=self.save_log).pack(side="right", padx=(0, 4))
        ttk.Button(tools, text="Copy", style="Small.TButton",
                   command=self.copy_log).pack(side="right", padx=(0, 4))
        settings_btn = ttk.Button(tools, text="Settings…",
                                  style="Small.TButton",
                                  command=self.open_settings)
        settings_btn.pack(side="right", padx=(0, 4))
        self._tip(settings_btn, "Open settings (Ctrl+,)")
        self.menu_button = ttk.Button(tools, style="Small.TButton",
                                      command=self.add_to_menu)
        self.menu_state()

        self.log = tk.Text(box, width=20, height=1, wrap="word",
                           state="disabled", font=("TkFixedFont", 10),
                           background=self.theme.card,
                           foreground=self.theme.ink,
                           selectbackground=self.theme.select_bg,
                           borderwidth=0, highlightthickness=0,
                           padx=0, pady=6, spacing3=3)
        self.log.grid(row=1, column=0, columnspan=2, sticky="nsew")
        scroll = ttk.Scrollbar(box, orient="vertical", command=self.log.yview)
        scroll.grid(row=1, column=2, sticky="nse")
        self.log.configure(yscrollcommand=scroll.set)
        for tag, colour in (("success", self.theme.green),
                            ("error", self.theme.red),
                            ("progress", self.theme.grey)):
            self.log.tag_configure(tag, foreground=colour)

        self.busy_label = self._wrapping_label(box, text="Ready")
        self.busy_label.grid(row=2, column=0, sticky="ew", pady=(6, 2))
        self.stop_button = ttk.Button(box, text="Stop", state="disabled",
                                      command=core.cancel_running)
        self.stop_button.grid(row=2, column=1, columnspan=2, sticky="e")
        self.progress = ttk.Progressbar(box, mode="indeterminate")
        self.progress.grid(row=3, column=0, columnspan=3, sticky="ew",
                           pady=(2, 0))
        self.progress.grid_remove()

        ttk.Separator(box).grid(row=4, column=0, columnspan=3, sticky="ew",
                                pady=(6, 4))
        self.resource_label = ttk.Label(
            box, style="Card.TLabel", cursor="hand2",
            text="Resource monitor ▸",
        )
        self.resource_label.grid(row=5, column=0, columnspan=3, sticky="w")
        self.resource_label.bind("<Button-1>", self._toggle_resources)
        self._tip(self.resource_label,
                  "Click to show or hide per-process RAM and CPU details")
        self.resources = tk.Text(
            box, width=20, height=5, wrap="none", state="disabled",
            font=(tkfont.nametofont("TkFixedFont").actual("family"), 9),
            background=self.theme.card, foreground=self.theme.grey,
            selectbackground=self.theme.select_bg,
            borderwidth=0, highlightthickness=0,
        )
        self.resources.grid(row=6, column=0, columnspan=3, sticky="ew")
        self.resources.grid_remove()

    def _toggle_resources(self, _event=None):
        self._resources_expanded = not self._resources_expanded
        if self._resources_expanded:
            self.resources.grid()
            self._render_resource_table()
        else:
            self.resources.grid_remove()
        self._update_resource_header_arrow()

    def _update_resource_header_arrow(self):
        text = self.resource_label.cget("text").rstrip(" ▸▾")
        arrow = "▾" if self._resources_expanded else "▸"
        self.resource_label.configure(text=f"{text}  {arrow}")

    def _render_resource_table(self):
        if not self._last_resource_lines:
            return
        self.resources.configure(
            state="normal", height=min(len(self._last_resource_lines), 7)
        )
        self.resources.delete("1.0", "end")
        self.resources.insert("1.0", "\n".join(self._last_resource_lines))
        self.resources.configure(state="disabled")

    # ------------------------------------------------------------------
    # Logging, errors, threading
    # ------------------------------------------------------------------

    def write(self, message, tag=None):
        # Smart auto-scroll: only follow the bottom if already near it.
        at_bottom = self.log.yview()[1] >= 0.98
        self.log.configure(state="normal")
        self.log.insert("end", str(message) + "\n", tag or "")
        excess = int(self.log.index("end-1c").split(".")[0]) - MAX_LOG_LINES
        if excess > 0:
            self.log.delete("1.0", f"{excess + 1}.0")
        if at_bottom:
            self.log.see("end")
        self.log.configure(state="disabled")

    def copy_log(self):
        content = self.log.get("1.0", "end-1c")
        self.root.clipboard_clear()
        self.root.clipboard_append(content)
        self.write("Activity log copied to clipboard.", "success")

    def save_log(self):
        target = filedialog.asksaveasfilename(
            parent=self.root,
            title="Save activity log",
            defaultextension=".log",
            initialfile="liberated-android-dev.log",
            filetypes=[("Log files", "*.log *.txt"), ("All files", "*.*")],
        )
        if not target:
            return
        try:
            Path(target).write_text(
                self.log.get("1.0", "end-1c") + "\n", encoding="utf-8"
            )
            self.write(f"Saved activity log to {target}", "success")
        except OSError as exc:
            self.show_error("Could not save log", str(exc))

    def show_error(self, title: str, message: str):
        log_path = None
        if self.project:
            candidate = self.project / "app/build/cloud-build.log"
            if candidate.is_file() and "cloud-build.log" in str(message):
                log_path = candidate
        show_error_dialog(self.root, title, str(message), self.theme,
                          log_path=log_path)

    def menu_state(self):
        try:
            state = core.desktop_state()
        except OSError:
            state = "unsupported"
        if state in ("missing", "outdated"):
            self.menu_button.configure(
                text="Add to app menu" if state == "missing"
                else "Update menu entry")
            self.menu_button.pack(side="right", padx=(0, 6))
        else:
            self.menu_button.pack_forget()

    def add_to_menu(self):
        try:
            entry = core.install_desktop_entry()
        except (core.DevError, OSError) as exc:
            messagebox.showerror("App menu", str(exc), parent=self.root)
            return
        self.write(f"Added to your application menu: {entry}", "success")
        self.menu_state()

    def clear_log(self):
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def post(self, callback, *args):
        """Thread-safe: run callback on the Tk main thread."""
        self._events.put((callback, args))

    def _poll(self):
        # Re-armed first: a callback may open a modal dialog.
        self.root.after(80, self._poll)
        for _ in range(200):
            try:
                callback, args = self._events.get_nowait()
            except queue.Empty:
                return
            try:
                callback(*args)
            except Exception as exc:
                self.write(f"ERROR: {exc}", "error")

    def _background(self, fn, done, failed=None):
        """Quiet read-only work that does not lock the interface."""
        def work():
            try:
                result = fn()
            except Exception as exc:
                self.post(failed or (lambda e: self.write(e, "error")),
                          str(exc))
            else:
                self.post(done, result)
        threading.Thread(target=work, daemon=True).start()

    def _set_busy(self, busy, label="Ready", cancellable=False):
        self.busy = busy
        if busy:
            self.started, self.task_label = time.monotonic(), label
            self.progress.grid()
            self.progress.start(10)
        else:
            self.progress.stop()
            self.progress.grid_remove()
        self.busy_label.configure(text=label)
        self.stop_button.configure(
            state="normal" if busy and cancellable else "disabled")
        self.update_states()
        if not busy and self.closing:
            self.root.after(100, self.root.destroy)

    def _run_task(self, label, fn, require_project=True, on_success=None,
                  refresh=True, on_error=None, cancellable=False,
                  on_progress=None):
        """Run fn(progress) in a thread. Only one operation runs at a time."""
        if self.busy:
            self.write("Please wait for the current operation to finish.")
            return False
        if require_project and not self.require_project():
            return False

        core.reset_cancel()
        self._set_busy(True, label + "…", cancellable)
        self.write(label + "…", "progress")

        def report(message):
            stamp = clock(time.monotonic() - self.started)
            self.post(self.write, f"[{stamp}] {message}", "progress")
            if on_progress:
                self.post(on_progress, message)

        def took():
            elapsed = time.monotonic() - self.started
            return f" (took {clock(elapsed)})" if elapsed >= 2 else ""

        def succeeded(result):
            message = f"✓ {label}{took()}"
            self._set_busy(False)
            self.write(message, "success")
            if on_success:
                on_success(result)
            if refresh:
                self.refresh_info()

        def failed(error):
            message = took()
            self._set_busy(False)
            self.write(f"ERROR: {error}{message}", "error")
            if refresh:
                self.refresh_info()
            if on_error:
                on_error(error)
            else:
                self.show_error("Operation failed", error)

        def work():
            try:
                result = fn(report)
            except core.Cancelled as exc:
                message = str(exc)
                self.post(self._set_busy, False)
                self.post(self.write, message)
            except Exception as exc:
                self.post(failed, str(exc))
            else:
                self.post(succeeded, result)

        threading.Thread(target=work, daemon=True).start()
        return True

    def require_project(self):
        if not self.project:
            messagebox.showwarning(
                "No project",
                "Create a new Android app or open an existing project first.",
                parent=self.root)
            return False
        return True

    def close(self):
        self._save_sash()
        if not self.busy:
            self.root.destroy()
        elif messagebox.askyesno(
                "Operation running",
                "Stop the current operation, tidy up, and quit?",
                parent=self.root):
            self.closing = True
            core.cancel_running()

    # ------------------------------------------------------------------
    # Installing missing tools
    # ------------------------------------------------------------------

    def install_fix(self, fixes, done, progress_to=None, failed=None):
        """Ask for consent, install the listed components, then call done()."""
        lines, unique = [], []
        for fix in fixes:
            if fix in unique:
                continue
            unique.append(fix)
            if fix["type"] == "apt":
                lines.append(f"• {fix['package']} (system package; your "
                             "password will be requested)")
            elif fix["type"] == "sdk":
                lines.append(f"• Android SDK package {fix['package']}")
            elif fix["type"] == "gh":
                lines.append("• GitHub CLI, official release, into "
                             "~/.local/bin")
            else:
                lines.append("• Android CLI, using Google's installer run as "
                             "administrator from dl.google.com")
        if not unique or not messagebox.askyesno(
                "Install components",
                "Liberated Android Dev can install:\n\n" + "\n".join(lines)
                + "\n\nDownload and install now? Licence terms of each "
                "component apply.",
                parent=self.dialog or self.root):
            return False

        order = {"apt": 0, "android_cli": 1, "sdk": 2, "gh": 3}

        def operation(progress):
            for fix in sorted(unique, key=lambda f: order[f["type"]]):
                if fix["type"] == "apt":
                    core.install_system_package(fix["package"], progress)
                elif fix["type"] == "sdk":
                    core.install_sdk_package(fix["package"], progress)
                elif fix["type"] == "gh":
                    core.install_gh(progress)
                else:
                    core.install_android_cli(progress)

        return self._run_task(
            "Install components", operation, require_project=False,
            on_success=lambda _: done(), refresh=False, on_error=failed,
            cancellable=True, on_progress=progress_to)

    # ------------------------------------------------------------------
    # GitHub
    # ------------------------------------------------------------------

    def check_github(self, then=None):
        if self._checking_github:
            return
        self._checking_github = True
        self.github_label.configure(text="Checking GitHub…",
                                    foreground=self.theme.grey)

        def done(status):
            self._checking_github = False
            self._show_github(status)
            if then:
                then()

        def failed(error):
            self._checking_github = False
            self.github_label.configure(
                text=f"Could not check GitHub: {error}",
                foreground=self.theme.red)

        self._background(core.github_status, done, failed)

    def _show_github(self, status):
        previous = self.github
        self.github = status
        self.signin_button.configure(text="Sign in to GitHub")
        if not status["installed"]:
            text, colour = ("GitHub CLI is not installed. Press 'Sign in to "
                            "GitHub' and it will be installed for you.",
                            self.theme.red)
        elif not status["authenticated"]:
            detail = status["error"].splitlines()[-1] if status["error"] else ""
            text, colour = f"Not signed in. {detail}".strip(), self.theme.red
        elif status["workflow_scope"] is False:
            text, colour = (f"Signed in as {status['login']}, but the "
                            "'workflow' permission is missing.", self.theme.red)
            self.signin_button.configure(text="Grant workflow permission")
        else:
            text, colour = f"✓ Signed in as {status['login']}", self.theme.green
            self.signin_button.configure(text="Switch account")
        self.github_label.configure(text=text, foreground=colour)
        if status["authenticated"]:
            self.owner_box.configure(
                values=[status["login"], *status["orgs"]])
            if not self.owner_var.get():
                self.owner_var.set(status["login"])
            if not previous or not previous["authenticated"]:
                self.write(text, "success")
        self.update_states()

    def _on_focus(self, event):
        # Recheck when the user returns from an editor, browser or terminal.
        if event.widget is self.root and not self.busy:
            self.refresh_info()
        if (event.widget is self.root and not self.busy and self.github
                and not self.github["authenticated"]):
            self.check_github()

    def sign_in(self, then=None, scope="workflow"):
        if self.busy:
            return
        if not core.which("gh"):
            self.install_fix(
                [{"type": "gh"}], lambda: self.sign_in(then, scope))
            return
        open_signin_dialog(self, then=then, scope=scope)

    def setup_github(self):
        if self.busy or not self.require_project():
            return
        if not core.which("git"):
            self.install_fix([{"type": "apt", "package": "git"}],
                             self.setup_github)
            return
        status = self.github
        if (not status or not status["authenticated"]
                or status["workflow_scope"] is False):
            if messagebox.askyesno(
                    "GitHub sign-in needed",
                    "Sign in to GitHub (with workflow permission) now?",
                    parent=self.root):
                self.sign_in(self.setup_github)
            return
        try:
            target = core.validate_repository(
                self.owner_var.get(), self.repo_var.get(),
                self.visibility_var.get())
        except core.DevError as exc:
            messagebox.showerror("Check the GitHub fields", str(exc),
                                 parent=self.root)
            return
        project = self.project
        self._run_task(
            "Check repository",
            lambda progress: core.publish_plan(project, *target),
            on_success=lambda plan: open_publish_review(
                self, project, target, plan),
            refresh=False)

    def _published(self, result):
        self._set_url(result["url"])
        self.show_publish = False
        self.write(f"Published: {result['url']}", "success")
        self.refresh_usage()
        self.write("Next: edit your app, then 'Build APK in the cloud'.")
        if messagebox.askyesno(
                "Published",
                f"Your project is on GitHub:\n{result['url']}\n\n"
                "Open it in your browser?", parent=self.root):
            open_url(result["url"])

    def _set_url(self, url):
        self.repo_url = url
        self.url_label.configure(text=url.replace("https://", ""))
        self.update_states()

    def _offer_identity(self, project, then):
        """Configure a missing Git author name/email from the GitHub account."""
        if not self.github or not self.github["authenticated"]:
            if messagebox.askyesno(
                    "Git identity missing",
                    "Git needs an author name and email. Sign in to GitHub "
                    "so they can be filled in from your account?",
                    parent=self.root):
                self.sign_in(lambda: self._offer_identity(project, then))
            return

        def ask(identity):
            name, email = identity
            if messagebox.askyesno(
                    "Configure Git identity",
                    "Git author details are missing. Use these for this "
                    f"project?\n\nName: {name}\nEmail: {email}\n\n"
                    "Values you already set are kept.", parent=self.root):
                self._run_task(
                    "Configure Git identity",
                    lambda progress: core.set_git_identity(
                        project, name, email),
                    on_success=lambda _: then())

        self._run_task("Read GitHub account",
                       lambda progress: core.github_identity(),
                       require_project=False, on_success=ask, refresh=False)

    # ------------------------------------------------------------------
    # Projects
    # ------------------------------------------------------------------

    @staticmethod
    def _slug(value):
        slug = re.sub(r"[^a-zA-Z0-9]+", "", value.strip().lower()) or "myapp"
        return "app" + slug if slug[0].isdigit() else slug

    def open_create_dialog(self):
        if not self.busy and not self.dialog:
            NewProjectDialog(self)

    def _refresh_recent_menu(self):
        self._recent_items = core.recent_projects(limit=10)
        self.recent_menu.delete(0, "end")
        for item in self._recent_items:
            path = item["path"]
            label = f"{item['name']}  ({path})"
            self.recent_menu.add_command(
                label=label,
                command=lambda p=path: self.load_project(p),
            )
        self.update_states()

    def _maybe_reopen_last(self):
        if not core.preference("reopen_last_project", False):
            return
        if not self._recent_items:
            return
        last_path = self._recent_items[0]["path"]
        try:
            details = core.detect_project(last_path)
            self.set_project(details["path"])
            self.write(f"Reopened {self.project}", "success")
        except (core.DevError, OSError):
            pass

    def set_project(self, path):
        self.project = Path(path)
        core.save_project(self.project)
        self._refresh_recent_menu()
        self.name_label.configure(text=self.project.name)
        saved = core.project_settings(self.project).get("github", {})
        login = self.github["login"] if self.github else ""
        self.owner_var.set(saved.get("owner", login))
        self.repo_var.set(saved.get(
            "repo", re.sub(r"[^A-Za-z0-9._-]+", "-", self.project.name)))
        self.visibility_var.set(saved.get("visibility", "private").title())
        self.state = {}
        self.show_publish = False
        self._set_url("")
        self.usage_label.configure(text="")
        self.apk_label.grid_remove()
        self.refresh_info()
        self.refresh_usage()

    def open_project(self):
        if self.busy:
            return
        folder = core.preference("projects_folder", "")
        projects = core.list_projects(folder) if folder else []
        if projects:
            open_project_picker(self, Path(folder), projects)
        else:
            self.browse_project()

    def browse_project(self):
        start = core.preference("projects_folder", "") or (
            self.project.parent if self.project else Path.home())
        path = pick_directory(self.root, "Select Android project root", start)
        if path:
            self.load_project(path)

    def load_project(self, path):
        try:
            details = core.detect_project(path)
            self.set_project(details["path"])
            self.write(f"Opened {self.project}", "success")
        except Exception as exc:
            messagebox.showerror("Project detection failed", str(exc),
                                 parent=self.root)

    def open_settings(self, note=""):
        if self.busy:
            return
        open_settings_dialog(self, note=note)

    def agent_kit(self):
        if self.busy or not self.require_project():
            return
        template = core.preference("agent_template", "")
        if not template:
            self.open_settings("Enter your agent kit template, save, then "
                               "press 'Agent kit…' again.")
            return
        project = self.project

        def check(progress):
            return (core.repository_is_public(project),
                    core.get_git_identity(project))

        def show(result):
            public, identity = result
            if not all(identity):
                self._offer_identity(project, self.agent_kit)
                return
            open_agent_kit_dialog(self, project, template, public)

        self._run_task("Prepare agent kit", check, on_success=show,
                       refresh=False)

    def refresh_info(self):
        project = self.project
        if not project:
            return

        def done(state):
            if project != self.project:
                return
            self.state = state
            self.info.configure(text=str(project))
            branches = state["branches"]
            self.branch_box.configure(values=branches)
            self.branch_var.set(state["branch"] or "—")
            if not state["git"]:
                text = "Git is not set up for this project."
            else:
                count = state["changes"]
                text = (f"{count} uncommitted file{'s' * (count != 1)}"
                        if count else "Nothing to commit")
                if state["ahead"]:
                    text += f" · {state['ahead']} commit(s) to push"
                if state["behind"]:
                    text += f" · {state['behind']} to pull"
            self.changes_label.configure(text=text)

            if state.get("apk") and state.get("apk_mtime"):
                stamp = time.strftime(
                    "%Y-%m-%d %H:%M", time.localtime(state["apk_mtime"])
                )
                if state.get("apk_stale"):
                    self.apk_label.configure(
                        text=f"APK built {stamp} · source changed (rebuild recommended)",
                        style="Warn.Card.TLabel",
                    )
                else:
                    self.apk_label.configure(
                        text=f"APK ready (built {stamp})",
                        style="Muted.Card.TLabel",
                    )
                self.apk_label.grid()
            else:
                self.apk_label.grid_remove()

            full = core.parse_github_remote(state["remote"])
            self._set_url(f"https://github.com/{full}" if full else "")

        self._background(
            lambda: core.project_status(project), done,
            lambda e: self.info.configure(text=f"Status unavailable: {e}"))

    # ------------------------------------------------------------------
    # Version control (entirely separate from building)
    # ------------------------------------------------------------------

    def _need_git(self, retry):
        if core.which("git"):
            return False
        self.install_fix([{"type": "apt", "package": "git"}], retry)
        return True

    def initialize(self):
        if self.busy or not self.require_project() \
                or self._need_git(self.initialize):
            return
        project = self.project
        self._run_task("Start version control",
                       lambda progress: core.init_git(project),
                       on_success=lambda _: self.write(
                           "Git is ready. Press Commit to save a first version."))

    def new_branch(self):
        if self.busy or not self.require_project():
            return
        name = simpledialog.askstring(
            "New branch", "Branch name (for example feature/new-screen):",
            parent=self.root)
        if name:
            project = self.project
            self._run_task(
                "Create branch",
                lambda progress: core.start_branch(project, name.strip()),
                on_success=lambda b: self.write(f"Now on branch {b}."))

    def switch_branch(self, _event=None):
        name, project = self.branch_var.get(), self.project
        if self.busy or name == self.state.get("branch"):
            return
        self._run_task(f"Switch to {name}",
                       lambda progress: core.switch_branch(project, name))

    def commit(self):
        if self.busy or not self.require_project():
            return
        project = self.project

        def inspect(progress):
            return core.changed_files(project), core.get_git_identity(project)

        def ask(result):
            files, identity = result
            if not files:
                self.write("There are no changes to commit.")
            elif not all(identity):
                self._offer_identity(project, self.commit)
            else:
                open_commit_dialog(self, project, files)

        self._run_task("Review changes", inspect, on_success=ask,
                       refresh=False)

    def push(self):
        if self.busy:
            return
        project = self.project
        self._run_task("Push to GitHub",
                       lambda progress: core.push_current(project))

    def pull(self):
        if self.busy:
            return
        project = self.project
        self._run_task("Pull from GitHub",
                       lambda progress: core.pull_current(project))

    def status(self):
        if self.busy or not self.require_project():
            return
        project = self.project
        self._run_task("Git status",
                       lambda progress: core.git_status(project),
                       on_success=self.write)

    def merge(self):
        if self.busy or not self.require_project():
            return
        branch, project = self.state.get("branch"), self.project
        answer = messagebox.askyesnocancel(
            "Merge into main",
            f"Merge '{branch}' into main and push.\n\nDelete the branch "
            f"'{branch}' afterwards?", parent=self.root)
        if answer is None:
            return
        self._run_task(
            "Merge into main",
            lambda progress: core.merge_branch(project, delete_branch=answer),
            on_success=lambda b: self.write(f"Merged {b} into main."))

    def remove_old_workflow(self):
        if self.busy:
            return
        project = self.project
        if messagebox.askyesno(
                "Remove old workflow",
                "An earlier version of this app added "
                ".github/workflows/android.yml, which builds on every push.\n\n"
                "Remove it in one small commit? Cloud builds no longer need it."
                " Press Push afterwards.", parent=self.root):
            self._run_task(
                "Remove old workflow",
                lambda progress: core.remove_old_workflow(project, progress))

    # ------------------------------------------------------------------
    # Build and install
    # ------------------------------------------------------------------

    def _built(self, apk, kind, started):
        seconds = time.monotonic() - started
        times = core.project_settings(self.project).get("durations", {})
        previous = times.get(kind)
        times[kind] = round(seconds)
        core.save_project(self.project, durations=times)
        self.write(f"APK ready: {apk}", "success")
        self.write(f"Build time {clock(seconds)}"
                   + (f" (previous {kind} build {clock(previous)})"
                      if previous else ""))
        self.write("Press 'Install on phone' to test it.")

    def keep_minutes(self):
        try:
            minutes = max(0, min(int(self.keep_var.get()), 240))
        except ValueError:
            minutes = 0
        self.keep_var.set(str(minutes))
        core.set_preference("gradle_keep_minutes", minutes)
        return minutes

    def stop_daemons(self):
        if not messagebox.askyesno(
                "Stop Gradle",
                "Stop all your Gradle and Kotlin daemons? This includes any "
                "used by Android Studio or another project.",
                parent=self.root):
            return
        self.gradle_deadline = None
        count = core.kill_daemons()
        self.write(f"Asked {count} daemon(s) to stop.", "success")

    def usage(self):
        if self.busy or not self.github or not self.github["authenticated"]:
            return
        owner = (core.parse_github_remote(self.state.get("remote", ""))
                 or self.owner_var.get() or self.github["login"]).split("/")[0]

        def show(result):
            usage, problem = result
            self.write(core.usage_summary(usage) if usage else problem)
            if usage:
                value = simpledialog.askinteger(
                    "Actions usage",
                    core.usage_summary(usage)
                    + "\n\nIncluded minutes per month for this account "
                    "(change if your plan differs):",
                    initialvalue=usage["allowance"], minvalue=0,
                    parent=self.root)
                if value:
                    allowances = core.preference("allowance", {})
                    allowances[owner] = value
                    core.set_preference("allowance", allowances)
                    usage["allowance"] = value
                    self.write(core.usage_summary(usage))
                self.refresh_usage()
            elif owner == self.github["login"]:
                if messagebox.askyesno(
                        "Allow usage lookup?",
                        "Reading usage needs GitHub's 'user' permission. It "
                        "also allows changing your profile, so grant it only "
                        "if you are happy with that.\n\nGrant it now?",
                        parent=self.root):
                    self.sign_in(self.usage, scope="user")
            elif messagebox.askyesno(
                    "Usage not available",
                    problem + " Only organisation owners or billing managers "
                    "can see it. Open the billing page in your browser?",
                    parent=self.root):
                open_url("https://github.com/organizations/"
                         f"{owner}/settings/billing")

        def fetch(progress):
            try:
                return core.actions_usage(owner), ""
            except core.UsagePermission as exc:
                return None, str(exc)

        self._run_task("Look up Actions usage", fetch, require_project=False,
                       on_success=show, refresh=False)

    def _show_usage(self, info):
        self.usage_label.configure(text=core.usage_line(info) + "  ›")

    def refresh_usage(self):
        """Fetch the latest figures quietly, for the line under Build."""
        project = self.project
        if not project:
            return
        self.usage_label.configure(text="Checking usage…")
        self._background(
            lambda: core.cloud_usage(project),
            lambda info: project == self.project and self._show_usage(info),
            lambda e: self.usage_label.configure(text="Usage not available"))

    def confirm_cloud_build(self):
        """Show up-to-date usage and ask before spending build minutes."""
        project = self.project

        def ask(info):
            self._show_usage(info)
            text = core.usage_line(info).replace(" · ", "\n") + "."
            usage = info["usage"]
            if usage and usage["allowance"] \
                    and usage["used"] >= usage["allowance"]:
                text += "\n\nYour included minutes appear to be used up."
            if not info["public"]:
                text += "\n\nGitHub's figures can lag behind."
            if messagebox.askyesno("Build in the cloud?",
                                   text + "\n\nContinue?",
                                   parent=self.root):
                self._cloud_build(project)

        self._run_task("Check usage",
                       lambda progress: core.cloud_usage(project),
                       on_success=ask, refresh=False)

    def _cloud_build(self, project):
        started = time.monotonic()

        def succeeded(apk):
            self._built(apk, "cloud", started)
            self.refresh_usage()

        def failed(error):
            self.refresh_usage()
            self.show_error("Cloud build failed", error)

        self._run_task(
            "Cloud build",
            lambda progress: core.cloud_build(project, progress),
            on_success=succeeded, on_error=failed, cancellable=True)

    # ------------------------------------------------------------------
    # Clock and resource monitor
    # ------------------------------------------------------------------

    def _tick(self):
        self.root.after(1000, self._tick)
        if self.busy:
            self.busy_label.configure(
                text=f"{self.task_label} {clock(time.monotonic() - self.started)}")
        if self.gradle_deadline:
            left = self.gradle_deadline[0] - time.monotonic()
            if not self.daemons and left < 0:
                self.gradle_deadline = None
            elif left > 0:
                self.gradle_label.configure(text=f"min · stops in {clock(left)}")
                return
            elif not self.busy:
                project = self.gradle_deadline[1]
                self.gradle_deadline = None
                self._run_task("Stop Gradle daemons",
                               lambda progress: core.stop_gradle(
                                   project, progress),
                               require_project=False, refresh=False)
        self.gradle_label.configure(text="min (0 = stop at once)")

    def _sample(self):
        self.root.after(2000, self._sample)
        try:
            found = core.process_snapshot()
            installed = core.total_memory()
        except (OSError, ValueError, IndexError, AttributeError):
            self.resource_label.configure(text="Resource use unavailable")
            return
        if not found and not installed:
            self.resource_label.configure(text="Resource monitor is Linux-only")
            return
        now = time.monotonic()
        span, cores = now - self._sampled, os.cpu_count() or 1
        rows = {}
        for item in found:
            before = self._samples.get(item["pid"])
            cpu = 0.0
            if before is not None and span > 0:
                cpu = max(item["seconds"] - before, 0) / span / cores * 100
            row = rows.setdefault(item["name"], [0, 0.0, 0])
            row[0] += 1
            row[1] += cpu
            row[2] += item["bytes"]
        self._samples = {i["pid"]: i["seconds"] for i in found}
        self._sampled = now

        had = self.daemons
        self.daemons = any("daemon" in name for name in rows)
        if had != self.daemons:
            self.update_states()
        memory = sum(r[2] for r in rows.values())
        processor = sum(r[1] for r in rows.values())
        arrow = "▾" if self._resources_expanded else "▸"
        self.resource_label.configure(
            text=f"Using {memory / 2**20:,.0f} MB of "
            f"{installed / 2**30:.0f} GB RAM · {processor:.0f}% CPU  {arrow}")
        ordered = sorted(rows.items(), key=lambda r: -r[1][2])
        lines = [f"{'Process':<28}{'RAM':>9}{'CPU':>6}"]
        for name, (count, cpu, size) in ordered:
            label = f"{name} ×{count}" if count > 1 else name
            lines.append(f"{label[:28]:<28}{size / 2**20:>6,.0f} MB{cpu:>5.0f}%")
        self._last_resource_lines = lines
        if self._resources_expanded:
            self._render_resource_table()

    def show_code(self):
        folder = core.source_folder(self.project)
        self.write(f"Code folder: {folder}")
        open_url(str(folder))

    def show_apk(self):
        apk = core.find_apk(self.project)
        folder = apk.parent if apk else (self.project / "app/build/outputs/apk/debug")
        open_url(str(folder))

    def build(self, mode):
        if self.busy or not self.require_project():
            return
        project = self.project

        if mode == "cloud":
            if not self._need_git(lambda: self.build(mode)):
                self.confirm_cloud_build()
            return

        def build():
            keep, started = self.keep_minutes(), time.monotonic()
            self.gradle_deadline = None

            def countdown():
                if keep:
                    self.gradle_deadline = (
                        time.monotonic() + keep * 60, project)

            def succeeded(apk):
                countdown()
                self._built(apk, "local", started)

            def failed(error):
                countdown()
                self.show_error("Local build failed", error)

            self._run_task(
                "Local build",
                lambda progress: core.local_build(project, progress, keep),
                on_success=succeeded, on_error=failed, cancellable=True)

        def offer(missing):
            if not missing or not self.install_fix(
                    [{"type": "sdk", "package": p} for p in missing], build):
                build()

        self._run_task("Check local build tools",
                       lambda progress: core.missing_local_components(project),
                       on_success=offer, refresh=False)

    def open_history(self):
        if self.busy or not self.require_project():
            return
        project = self.project
        self._run_task(
            "Load commit history",
            lambda progress: core.git_log(project, limit=30),
            on_success=lambda commits: open_history_dialog(
                self, project, commits
            ),
            refresh=False,
        )

    def _run_local_gradle_check(self, label: str, fn):
        if self.busy or not self.require_project():
            return
        project = self.project

        def execute():
            keep = self.keep_minutes()
            self.gradle_deadline = None

            def countdown():
                if keep:
                    self.gradle_deadline = (
                        time.monotonic() + keep * 60, project)

            def succeeded(_):
                countdown()

            def failed(error):
                countdown()
                self.show_error(f"{label} failed", error)

            self._run_task(
                label,
                lambda progress: fn(project, progress, keep),
                on_success=succeeded, on_error=failed, cancellable=True,
                refresh=False,
            )

        def offer(missing):
            if not missing or not self.install_fix(
                    [{"type": "sdk", "package": p} for p in missing], execute):
                execute()

        self._run_task(
            "Check local build tools",
            lambda progress: core.missing_local_components(project),
            on_success=offer, refresh=False,
        )

    def run_tests(self):
        self._run_local_gradle_check("Unit tests", core.run_tests)

    def run_lint(self):
        self._run_local_gradle_check("Android Lint", core.run_lint)

    def _with_adb_device(self, project: Path, title: str, callback,
                         retry_cb=None):
        """Ensure ADB exists, list devices, and pick a device if >1 ready."""
        def inspect(_progress):
            adb = core.find_adb(project)
            if not adb:
                return None, []
            return adb, core.list_adb_devices(project, keep_server=False)

        def ready(result):
            adb, devices = result
            if not adb:
                self.install_fix(
                    [{"type": "sdk", "package": "platform-tools"}],
                    retry_cb or (lambda: self._with_adb_device(
                        project, title, callback)),
                )
                return
            online = [d for d in devices if d["state"] == "device"]
            if len(online) > 1:
                open_device_picker(self, online, title, callback)
            elif len(online) == 1:
                callback(online[0]["serial"])
            else:
                callback(None)

        self._run_task("Look for Android devices", inspect,
                       on_success=ready, refresh=False)

    def open_logcat(self):
        if self.busy or not self.require_project():
            return
        project = self.project

        def capture(serial):
            self._run_task(
                "Capture app logs",
                lambda progress: core.read_app_logs(project, serial=serial),
                on_success=lambda text: open_logcat_dialog(
                    self, project, serial, text
                ),
                refresh=False,
            )

        self._with_adb_device(project, "Choose device for logs", capture,
                              retry_cb=self.open_logcat)

    def install(self, reinstall=False, serial=None):
        if self.busy or not self.require_project():
            return
        project = self.project

        def do_install(chosen_serial):
            if reinstall or messagebox.askyesno(
                    "Install on phone",
                    "Connect your phone by USB with USB debugging enabled.\n\n"
                    "Install and open the latest APK?", parent=self.root):
                self._run_task(
                    "Install and launch",
                    lambda progress: core.install_apk(
                        project, reinstall=reinstall, serial=chosen_serial),
                    on_success=lambda p: self.write(f"Launched {p}"),
                    on_error=lambda err: retry(err, chosen_serial))

        def retry(error, chosen_serial):
            if "different key" in error:
                if messagebox.askyesno(
                        "Replace the installed app?",
                        error + "\n\nUninstall it and install this one? The "
                        "app's data on the phone will be lost.",
                        parent=self.root):
                    self.install(reinstall=True, serial=chosen_serial)
            elif messagebox.askretrycancel("Install on phone", error[-1200:],
                                           parent=self.root):
                self.install(serial=chosen_serial)
            else:
                self._background(lambda: core.stop_adb(project),
                                 lambda result: None)

        if serial is not None:
            do_install(serial)
        else:
            self._with_adb_device(
                project, "Choose device to install on", do_install,
                retry_cb=lambda: self.install(reinstall=reinstall),
            )


def main():
    root = tk.Tk(className=core.WINDOW_CLASS)
    try:
        root.icon_image = tk.PhotoImage(data=core.ICON_PNG_BASE64)
        root.iconphoto(True, root.icon_image)
    except tk.TclError:
        pass
    App(root)
    root.mainloop()
