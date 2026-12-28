from __future__ import annotations

import os
import queue
import re
import shutil
import subprocess
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import webbrowser

from pathlib import Path
from tkinter import ttk, filedialog, messagebox, simpledialog

from . import core


# One accent colour, neutral surfaces, colour only where it carries meaning.
PAGE, CARD, INK, GREY = "#f2f3f5", "#ffffff", "#1d2129", "#5f6673"
LINE, HOVER = "#d5d9e0", "#e9ecf1"
GREEN, RED, BLUE, BLUE_DARK = "#137a3b", "#b3261e", "#1f5fbf", "#174a96"
PACKAGE_RE = r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+"
MAX_LOG_LINES = 5000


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


def apply_theme(root):
    style = ttk.Style()
    if "clam" in style.theme_names():
        style.theme_use("clam")
    root.configure(background=PAGE)
    style.configure(".", background=PAGE, foreground=INK)
    for name in ("Card.TFrame",):
        style.configure(name, background=CARD)
    style.configure("Card.TLabel", background=CARD)
    style.configure("Title.Card.TLabel", font=("TkDefaultFont", 11, "bold"))
    style.configure("Name.Card.TLabel", font=("TkDefaultFont", 13, "bold"))
    style.configure("Muted.Card.TLabel", foreground=GREY)
    style.configure("TButton", padding=(10, 4), background=CARD,
                    bordercolor=LINE, lightcolor=CARD, darkcolor=CARD,
                    focuscolor=BLUE)
    style.map("TButton",
              background=[("disabled", CARD), ("active", HOVER)],
              foreground=[("disabled", "#a4a9b3")])
    style.configure("Accent.TButton", background=BLUE, foreground="white",
                    bordercolor=BLUE, lightcolor=BLUE, darkcolor=BLUE,
                    font=("TkDefaultFont", 10, "bold"), padding=(10, 5))
    style.map("Accent.TButton",
              background=[("disabled", "#c3cbd8"), ("active", BLUE_DARK)],
              foreground=[("disabled", "white")])
    for name in ("TEntry", "TCombobox"):
        style.configure(name, fieldbackground=CARD, bordercolor=LINE,
                        lightcolor=CARD, padding=3)
    style.map("TCombobox", fieldbackground=[("readonly", CARD)])


def pick_directory(parent, title, start):
    """The desktop's own folder chooser when available, else Tk's."""
    start = Path(start)
    while not start.is_dir() and start != start.parent:
        start = start.parent
    if shutil.which("zenity"):
        process = subprocess.Popen(
            ["zenity", "--file-selection", "--directory", f"--title={title}",
             f"--filename={start}/"], text=True, env=core._child_env(),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        while process.poll() is None:      # keep the window responsive
            parent.update()
            parent.after(30)
        return process.stdout.read().strip()
    return filedialog.askdirectory(title=title, parent=parent,
                                   initialdir=str(start), mustexist=True)


def open_url(url):
    """Open the browser with a clean environment and no terminal noise."""
    try:
        subprocess.Popen(["xdg-open", url], env=core._child_env(),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        webbrowser.open(url)


class App:
    def __init__(self, root):
        self.root = root
        self.root.title("Liberated Android Dev")
        fit_to_screen(self.root, 1200, 800, 960, 520)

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
        self.github = None        # latest core.github_status() result
        self.repo_url = ""
        self.signin = None
        self.dialog = None        # open new-project dialog, if any
        self._events = queue.Queue()
        self._checking_github = False

        apply_theme(root)
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.bind("<FocusIn>", self._on_focus)
        self._poll()
        self.write("Welcome to Liberated Android Dev.")
        self.write("Step 1: create a new app or open an existing project.")
        self.write("Build and test as often as you like. Commit and push only "
                   "when you decide the work is worth keeping.")
        self.update_states()
        self._tick()
        self._sample()
        self.check_github()

    # ------------------------------------------------------------------
    # Interface
    # ------------------------------------------------------------------

    def _build_ui(self):
        outer = ttk.Frame(self.root, padding=10)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1, uniform="column")
        outer.columnconfigure(1, weight=1, uniform="column")
        outer.rowconfigure(0, weight=1)

        left = self._build_scrolling_column(outer)
        self._build_project_card(left)
        self._build_build_card(left)
        self._build_save_card(left)
        self._build_github_card(left)
        self._build_activity(outer)

    def _build_scrolling_column(self, outer):
        """A column that shows a scrollbar only when the window is short."""
        holder = ttk.Frame(outer)
        holder.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)
        view = ttk.Frame(holder, width=1, height=1)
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
                move(offset + (-30 if event.num == 4 else 30))

        scroll = ttk.Scrollbar(holder, command=scrolled)
        view.bind("<Configure>", lambda event: move())
        frame.bind("<Configure>", lambda event: move())
        self.root.bind_all("<Button-4>", wheel, add="+")
        self.root.bind_all("<Button-5>", wheel, add="+")
        return frame

    def _card(self, parent, title):
        edge = tk.Frame(parent, background=LINE, padx=1, pady=1)
        edge.grid(sticky="ew", pady=(0, 5))
        edge.columnconfigure(0, weight=1)
        card = ttk.Frame(edge, style="Card.TFrame", padding=(12, 5))
        card.grid(sticky="ew")
        card.columnconfigure(0, weight=1)
        ttk.Label(card, text=title, style="Title.Card.TLabel").grid(sticky="w")
        return card

    def _row(self, parent):
        row = ttk.Frame(parent, style="Card.TFrame")
        row.grid(sticky="ew", pady=(5, 0))
        return row

    def _button(self, parent, text, command, when=None, **options):
        button = ttk.Button(parent, text=text, command=command, **options)
        self.controls.append(button)
        self.rules[button] = when
        return button

    def _buttons(self, parent, items):
        row = self._row(parent)
        made = []
        for index, (text, command, when) in enumerate(items):
            row.columnconfigure(index, weight=1, uniform="buttons")
            button = self._button(row, text, command, when)
            button.grid(row=0, column=index, sticky="ew",
                        padx=(0 if index == 0 else 6, 0))
            made.append(button)
        return made

    def _wrapping_label(self, parent, style="Muted.Card.TLabel", **options):
        label = ttk.Label(parent, justify="left", style=style, **options)
        label.bind("<Configure>",
                   lambda e: label.configure(wraplength=max(e.width - 4, 100)))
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
        row.columnconfigure((0, 1, 2), weight=1, uniform="buttons")
        self.new_button = self._button(row, "New app…",
                                       self.open_create_dialog)
        self.new_button.grid(row=0, column=0, sticky="ew")
        self._button(row, "Open project…", self.open_project).grid(
            row=0, column=1, sticky="ew", padx=(6, 0))
        self._button(row, "Show code", self.show_code,
                     self._has_project).grid(
            row=0, column=2, sticky="ew", padx=(6, 0))

    def _build_build_card(self, parent):
        card = self._card(parent, "Build and test")
        self._wrapping_label(
            card, text="Uses your current files. No commit; the cloud copy "
            "is deleted.").grid(
            sticky="ew")
        row = self._row(card)
        row.columnconfigure(0, weight=1)
        self.cloud_button = self._button(
            row, "Build APK in the cloud", lambda: self.build("cloud"),
            self._has_remote)
        self.cloud_button.grid(sticky="ew")
        self.usage_label = ttk.Label(row, style="Muted.Card.TLabel",
                                     cursor="hand2")
        self.usage_label.grid(sticky="w", pady=(2, 0))
        self.usage_label.bind("<Button-1>", lambda e: self.usage())
        self._buttons(card, [
            ("Build locally", lambda: self.build("local"), self._has_project),
            ("Install on phone", self.install,
             lambda: bool(self.state.get("apk"))),
            ("Show APK", self.show_apk, lambda: bool(self.state.get("apk"))),
        ])
        row = self._row(card)
        ttk.Label(row, text="Keep Gradle running",
                  style="Card.TLabel").pack(side="left")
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
        self._button(row, "Stop now", self.stop_daemons,
                     lambda: self.daemons).pack(side="right")

    def _build_save_card(self, parent):
        card = self._card(parent, "Save your work (version control)")
        self.changes_label = self._wrapping_label(card, text="—")
        self.changes_label.grid(sticky="ew")
        self.commit_buttons = self._buttons(card, [
            ("Commit…", self.commit, lambda: self.state.get("changes", 0) > 0),
            ("Push", self.push,
             lambda: self._has_remote() and self.state.get("commits")),
            ("Pull", self.pull,
             lambda: self._has_remote() and self.state.get("commits")),
            ("Changes", self.status, self._has_git),
        ])
        row = self.branch_row = self._row(card)
        row.columnconfigure(1, weight=1)
        ttk.Label(row, text="Branch", style="Card.TLabel").grid(row=0, column=0)
        self.branch_var = tk.StringVar()
        self.branch_box = ttk.Combobox(row, textvariable=self.branch_var,
                                       state="readonly", width=8)
        self.branch_box.grid(row=0, column=1, sticky="ew", padx=6)
        self.branch_box.bind("<<ComboboxSelected>>", self.switch_branch)
        self.controls.append(self.branch_box)
        self.rules[self.branch_box] = lambda: self.state.get("commits")
        self._button(row, "New…", self.new_branch,
                     lambda: self.state.get("commits")).grid(row=0, column=2)
        self._button(
            row, "Merge into main…", self.merge,
            lambda: self.state.get("branch") not in (None, "", "main")
        ).grid(row=0, column=3, padx=(6, 0))
        self.git_button = self._button(
            card, "Start version control (Git)", self.initialize,
            self._has_project)
        self.git_button.grid(sticky="ew", pady=(5, 0))
        self.old_button = self._button(
            card, "Stop automatic builds on push (remove old workflow)…",
            self.remove_old_workflow)
        self.old_button.grid(sticky="ew", pady=(5, 0))

    def _build_github_card(self, parent):
        card = self._card(parent, "GitHub")
        self.github_label = self._wrapping_label(card, text="Checking GitHub…")
        self.github_label.grid(sticky="ew")
        self.url_label = ttk.Label(card, style="Card.TLabel",
                                   foreground=BLUE, cursor="hand2")
        self.url_label.grid(sticky="w")
        self.url_label.bind(
            "<Button-1>",
            lambda e: self.repo_url and open_url(self.repo_url))

        self.form = ttk.Frame(card, style="Card.TFrame")
        self.form.grid(sticky="ew", pady=(5, 0))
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
                row=index, column=0, sticky="w", padx=(0, 10), pady=1)
            widget.grid(row=index, column=1, sticky="ew", pady=1)
            if widget is not last:
                self.controls.append(widget)
                self.rules[widget] = None
        self.publish_button = self._button(
            last, "Publish to GitHub…", self.setup_github,
            self._has_project)
        self.publish_button.grid(row=0, column=1, sticky="ew", padx=(6, 0))

        row = self._row(card)
        self.signin_button = self._button(row, "Sign in to GitHub",
                                          self.sign_in)
        self.signin_button.pack(side="left")
        self.recheck_button = self._button(row, "Check again",
                                           self.check_github)
        self.recheck_button.pack(side="left", padx=6)
        self.change_button = self._button(row, "Change repository…",
                                          self.toggle_publish)
        self.change_button.pack(side="right")
        self._button(row, "Agent kit…", self.agent_kit,
                     lambda: self.state.get("commits")).pack(side="left")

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
        for button in (self.new_button, self.signin_button,
                       self.publish_button, self.cloud_button):
            button.configure(
                style="Accent.TButton" if button is primary else "TButton")

    def _build_activity(self, outer):
        edge = tk.Frame(outer, background=LINE, padx=1, pady=1)
        edge.grid(row=0, column=1, sticky="nsew", pady=(0, 7))
        box = ttk.Frame(edge, style="Card.TFrame", padding=(12, 7))
        box.pack(fill="both", expand=True)
        box.columnconfigure(0, weight=1)
        box.rowconfigure(1, weight=1)

        ttk.Label(box, text="Activity", style="Title.Card.TLabel").grid(
            row=0, column=0, sticky="w")
        tools = ttk.Frame(box, style="Card.TFrame")
        tools.grid(row=0, column=1, columnspan=2, sticky="e")
        ttk.Button(tools, text="Clear", command=self.clear_log).pack(
            side="right")
        ttk.Button(tools, text="Settings…", command=self.open_settings).pack(
            side="right", padx=(0, 6))
        self.menu_button = ttk.Button(tools, command=self.add_to_menu)
        self.menu_state()

        self.log = tk.Text(box, width=20, height=1, wrap="word",
                           state="disabled", font=("TkFixedFont", 10),
                           background=CARD, foreground=INK, borderwidth=0,
                           highlightthickness=0, padx=0, pady=6, spacing3=3)
        self.log.grid(row=1, column=0, columnspan=2, sticky="nsew")
        scroll = ttk.Scrollbar(box, orient="vertical", command=self.log.yview)
        scroll.grid(row=1, column=2, sticky="nse")
        self.log.configure(yscrollcommand=scroll.set)
        for tag, colour in (("success", GREEN), ("error", RED),
                            ("progress", GREY)):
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
        self.resource_label = ttk.Label(box, style="Card.TLabel")
        self.resource_label.grid(row=5, column=0, columnspan=3, sticky="w")
        self.resources = tk.Text(box, width=20, height=5, wrap="none",
                                 state="disabled",
                                 font=(tkfont.nametofont("TkFixedFont")
                                       .actual("family"), 9),
                                 background=CARD, foreground=GREY,
                                 borderwidth=0, highlightthickness=0)
        self.resources.grid(row=6, column=0, columnspan=3, sticky="ew")

    # ------------------------------------------------------------------
    # Logging, threading
    # ------------------------------------------------------------------

    def write(self, message, tag=None):
        self.log.configure(state="normal")
        self.log.insert("end", str(message) + "\n", tag or "")
        excess = int(self.log.index("end-1c").split(".")[0]) - MAX_LOG_LINES
        if excess > 0:
            self.log.delete("1.0", f"{excess + 1}.0")
        self.log.see("end")
        self.log.configure(state="disabled")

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
                messagebox.showerror("Operation failed", error[-1500:],
                                     parent=self.root)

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
        self.github_label.configure(text="Checking GitHub…", foreground=GREY)

        def done(status):
            self._checking_github = False
            self._show_github(status)
            if then:
                then()

        def failed(error):
            self._checking_github = False
            self.github_label.configure(
                text=f"Could not check GitHub: {error}", foreground=RED)

        self._background(core.github_status, done, failed)

    def _show_github(self, status):
        previous = self.github
        self.github = status
        self.signin_button.configure(text="Sign in to GitHub")
        if not status["installed"]:
            text, colour = ("GitHub CLI is not installed. Press 'Sign in to "
                            "GitHub' and it will be installed for you.", RED)
        elif not status["authenticated"]:
            detail = status["error"].splitlines()[-1] if status["error"] else ""
            text, colour = f"Not signed in. {detail}".strip(), RED
        elif status["workflow_scope"] is False:
            text, colour = (f"Signed in as {status['login']}, but the "
                            "'workflow' permission is missing.", RED)
            self.signin_button.configure(text="Grant workflow permission")
        else:
            text, colour = f"✓ Signed in as {status['login']}", GREEN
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
        refresh = bool(self.github and self.github["authenticated"]
                       and (self.github["workflow_scope"] is False
                            or scope != "workflow"))

        window = tk.Toplevel(self.root, background=PAGE)
        window.title("Sign in to GitHub")
        window.geometry("480x270")
        window.transient(self.root)
        window.columnconfigure(0, weight=1)
        status = tk.StringVar(value="Requesting a one-time code from GitHub…")
        code = tk.StringVar()
        ttk.Label(window, textvariable=status, wraplength=440,
                  justify="center").grid(pady=(18, 8), padx=16)
        ttk.Entry(window, textvariable=code, state="readonly", justify="center",
                  font=("TkFixedFont", 22, "bold"), width=12).grid()
        buttons = ttk.Frame(window)
        buttons.grid(pady=16)

        def copy():
            window.clipboard_clear()
            window.clipboard_append(code.get())

        def cancel():
            core.cancel_running()
            close()

        def close():
            self.signin = None
            if window.winfo_exists():
                window.destroy()

        ttk.Button(buttons, text="Copy code", command=copy).pack(side="left")
        ttk.Button(buttons, text="Open browser", command=lambda:
                   open_url(core.DEVICE_LOGIN_URL)).pack(
            side="left", padx=8)
        ttk.Button(buttons, text="Cancel", command=cancel).pack(side="left")
        window.protocol("WM_DELETE_WINDOW", cancel)
        self.signin = window

        def show_code(value, url):
            if not window.winfo_exists():
                return
            code.set(value)
            status.set(f"Enter this code at {url}, approve access, then come "
                       "back. This window closes automatically.")
            copy()
            open_url(url)

        def finished(_):
            close()
            self.check_github(then)

        def failed(error):
            close()
            messagebox.showerror(
                "Sign-in failed",
                error[-1200:] + "\n\nPress 'Sign in to GitHub' to retry.",
                parent=self.root)
            self.check_github()

        self._run_task(
            "Sign in to GitHub",
            lambda progress: core.github_login(
                lambda c, u: self.post(show_code, c, u), refresh, progress,
                scope),
            require_project=False, on_success=finished, on_error=failed,
            refresh=False, cancellable=True)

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
            on_success=lambda plan: self._review_publish(project, target, plan),
            refresh=False)

    def _review_publish(self, project, target, plan):
        if plan["blockers"]:
            text = "\n\n".join(plan["blockers"])
            self.write(text, "error")
            messagebox.showerror("Cannot publish yet", text[:1500],
                                 parent=self.root)
            return
        if plan["needs_identity"]:
            self._offer_identity(project, self.setup_github)
            return

        window = tk.Toplevel(self.root, background=PAGE)
        window.title("Review and publish")
        fit_to_screen(window, 680, 560, 560, 420)
        window.transient(self.root)
        window.columnconfigure(0, weight=1)
        window.rowconfigure(0, weight=1)

        text = tk.Text(window, wrap="word", height=1, padx=12, pady=10)
        text.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(window, command=text.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        text.configure(yscrollcommand=scroll.set)
        lines = [f"Publish to {plan['full_name']} as {plan['account']}", ""]
        lines += [f"• {a}" for a in plan["actions"]]
        if plan["setup_changes"]:
            lines += ["", "These changed setup files will be committed:"]
            lines += [f"   {p}" for p in plan["setup_changes"]]
        if plan["warnings"]:
            lines += [""] + [f"⚠ {w}" for w in plan["warnings"]]
        if plan["origin"]:
            lines += ["", f"Current origin: {plan['origin']}"]
        if plan["files_preview"]:
            lines += ["", "Files in the initial commit:"]
            lines += [f"   {p}" for p in plan["files_preview"][:500]]
        text.insert("1.0", "\n".join(lines))
        text.configure(state="disabled")

        options = ttk.Frame(window, padding=(12, 6))
        options.grid(row=1, column=0, columnspan=2, sticky="ew")
        consents, checks = {}, []

        def consent(key, label):
            consents[key] = tk.BooleanVar(value=False)
            check = ttk.Checkbutton(options, text=label,
                                    variable=consents[key], command=update)
            check.pack(anchor="w")
            checks.append(consents[key])

        def update():
            publish.configure(state="normal" if all(
                v.get() for v in checks) else "disabled")

        buttons = ttk.Frame(window, padding=12)
        buttons.grid(row=2, column=0, columnspan=2, sticky="ew")
        publish = ttk.Button(buttons, text="Publish", style="Accent.TButton")
        publish.pack(side="right")
        ttk.Button(buttons, text="Cancel", command=window.destroy).pack(
            side="right", padx=8)

        consent("confirm_commit",
                "Create the initial commit" if not plan["has_commits"]
                else "Make the branch and setup commits listed above")
        if plan["exists"]:
            consent("connect_existing", "Connect to this existing repository")
        if plan["needs_replace_remote"]:
            consent("replace_remote", "Replace my current 'origin' remote")

        template = core.preference("agent_template", "")
        use_kit = tk.BooleanVar(value=False)
        if template:
            warning = ("" if plan["visibility"] == "private"
                       else f" — its files become {plan['visibility']}!")
            ttk.Checkbutton(
                options, variable=use_kit,
                text=f"Add agent kit from {template}{warning}").pack(
                anchor="w")
        else:
            ttk.Label(options, foreground=GREY,
                      text="Tip: set an agent kit template in Settings to add "
                      "it here.").pack(anchor="w")
        update()

        def confirm():
            flags = {key: value.get() for key, value in consents.items()}
            flags["template"] = template if use_kit.get() else ""
            window.destroy()
            self._run_task(
                "Publish to GitHub",
                lambda progress: core.publish_project(
                    project, *target, progress=progress, **flags),
                on_success=self._published)

        publish.configure(command=confirm)
        window.wait_visibility()
        window.grab_set()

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

    def set_project(self, path):
        self.project = Path(path)
        core.save_project(self.project)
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
        self.refresh_info()
        self.refresh_usage()

    def open_project(self):
        if self.busy:
            return
        folder = core.preference("projects_folder", "")
        projects = core.list_projects(folder) if folder else []
        if projects:
            self._project_picker(Path(folder), projects)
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

    def _modal(self, title, width, height):
        window = tk.Toplevel(self.root, background=PAGE)
        window.title(title)
        fit_to_screen(window, width, height, width - 80, height - 60)
        window.transient(self.root)
        frame = ttk.Frame(window, padding=14)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        return window, frame

    def _project_picker(self, folder, projects):
        window, frame = self._modal("Open project", 620, 440)
        frame.rowconfigure(1, weight=1)
        ttk.Label(frame, text=f"Projects in {folder}").grid(sticky="w")
        listing = tk.Listbox(frame, background=CARD, activestyle="none",
                             height=1)
        listing.grid(sticky="nsew", pady=8)
        for path in projects:
            listing.insert("end", str(path.relative_to(folder)))
        listing.selection_set(0)
        listing.focus_set()

        def choose(event=None):
            picked = listing.curselection()
            if picked:
                window.destroy()
                self.load_project(projects[picked[0]])

        def elsewhere():
            window.destroy()
            self.browse_project()

        listing.bind("<Double-Button-1>", choose)
        listing.bind("<Return>", choose)
        row = ttk.Frame(frame)
        row.grid(sticky="ew")
        ttk.Button(row, text="Browse elsewhere…", command=elsewhere).pack(
            side="left")
        ttk.Button(row, text="Open", style="Accent.TButton",
                   command=choose).pack(side="right")
        ttk.Button(row, text="Cancel", command=window.destroy).pack(
            side="right", padx=8)
        window.wait_visibility()
        window.grab_set()

    def open_settings(self, note=""):
        if self.busy:
            return
        window, frame = self._modal("Settings", 660, 380)
        sdk = tk.StringVar(value=core.preference("sdk_path", ""))
        projects = tk.StringVar(value=core.preference("projects_folder", ""))
        template = tk.StringVar(value=core.preference("agent_template", ""))
        if note:
            ttk.Label(frame, text=note, foreground=BLUE).grid(sticky="w")

        def field(title, variable, hint, chooser=None):
            ttk.Label(frame, text=title,
                      font=("TkDefaultFont", 10, "bold")).grid(sticky="w",
                                                               pady=(6, 1))
            row = ttk.Frame(frame)
            row.grid(sticky="ew")
            row.columnconfigure(0, weight=1)
            ttk.Entry(row, textvariable=variable).grid(row=0, column=0,
                                                       sticky="ew")
            if chooser:
                def browse():
                    chosen = pick_directory(
                        window, title, variable.get() or Path.home())
                    if chosen:
                        variable.set(chosen)
                ttk.Button(row, text="Browse…", command=browse).grid(
                    row=0, column=1, padx=(6, 0))
            ttk.Label(frame, text=hint, foreground=GREY).grid(sticky="w")

        field("Android SDK folder", sdk,
              "Leave empty to detect it automatically.", chooser=True)
        field("Projects folder", projects,
              "'Open project' lists these; new apps are created here.",
              chooser=True)
        field("Agent kit template (owner/repository)", template,
              "Optional. A repository whose files set up agentic work.")

        def save():
            try:
                name = core.parse_template(template.get())
                core.set_projects_folder(projects.get())
                if sdk.get().strip():
                    core.set_sdk_path(sdk.get().strip())
                else:
                    core.clear_sdk_path()
                core.set_preference("agent_template", name)
            except (core.DevError, OSError) as exc:
                messagebox.showerror("Settings", str(exc), parent=window)
                return
            window.destroy()
            self.write("Settings saved.", "success")

        row = ttk.Frame(frame)
        row.grid(sticky="e", pady=(12, 0))
        ttk.Button(row, text="Cancel", command=window.destroy).pack(
            side="left", padx=8)
        ttk.Button(row, text="Save", style="Accent.TButton",
                   command=save).pack(side="left")
        window.wait_visibility()
        window.grab_set()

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
            window, frame = self._modal("Add agent kit", 560, 300)
            ttk.Label(frame, text=f"Add the files from {template}. Files you "
                      "already have are kept.", wraplength=500).grid(sticky="w")
            mode = tk.StringVar(value="branch")
            for value, label in (
                    ("branch", "Create a branch, so I can review it first"),
                    ("merge", "Merge into main and delete the branch"),
                    ("merge-keep", "Merge into main and keep the branch")):
                ttk.Radiobutton(frame, text=label, value=value,
                                variable=mode).grid(sticky="w", pady=3)
            if public:
                ttk.Label(frame, foreground=RED, wraplength=500,
                          text="This repository is PUBLIC: anyone will be "
                          "able to read the kit's files.").grid(sticky="w",
                                                                pady=6)

            def add():
                chosen = mode.get()
                window.destroy()
                self._run_task(
                    "Add agent kit",
                    lambda progress: core.add_agent_kit(
                        project, template, chosen, progress))

            row = ttk.Frame(frame)
            row.grid(sticky="e", pady=(10, 0))
            ttk.Button(row, text="Cancel", command=window.destroy).pack(
                side="left", padx=8)
            ttk.Button(row, text="Add", style="Accent.TButton",
                       command=add).pack(side="left")
            window.wait_visibility()
            window.grab_set()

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

    def switch_branch(self, event=None):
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
                self._commit_window(project, files)

        self._run_task("Review changes", inspect, on_success=ask,
                       refresh=False)

    def _commit_window(self, project, files):
        window = tk.Toplevel(self.root, background=PAGE)
        window.title("Commit changes")
        fit_to_screen(window, 620, 480, 500, 360)
        window.transient(self.root)
        frame = ttk.Frame(window, padding=14)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)
        ttk.Label(frame, text=f"{len(files)} file(s) will be committed on "
                  f"{self.state.get('branch')}").grid(sticky="w")
        listing = tk.Text(frame, height=1, wrap="none", background=CARD)
        listing.grid(sticky="nsew", pady=8)
        listing.insert("1.0", "\n".join(files))
        listing.configure(state="disabled")
        ttk.Label(frame, text="What did you change?").grid(sticky="w")
        message = tk.StringVar()
        entry = ttk.Entry(frame, textvariable=message)
        entry.grid(sticky="ew", pady=(2, 8))
        push = tk.BooleanVar(value=False)
        if self._has_remote():
            ttk.Checkbutton(frame, text="Also push to GitHub",
                            variable=push).grid(sticky="w")
        buttons = ttk.Frame(frame)
        buttons.grid(sticky="e", pady=(8, 0))

        def confirm(event=None):
            text, also = message.get().strip(), push.get()
            if not text:
                entry.focus_set()
                return

            def operation(progress):
                core.git_commit(project, text)
                if also:
                    core.push_current(project)

            window.destroy()
            self._run_task("Commit and push" if also else "Commit", operation)

        ttk.Button(buttons, text="Cancel", command=window.destroy).pack(
            side="left", padx=8)
        ttk.Button(buttons, text="Commit", style="Accent.TButton",
                   command=confirm).pack(side="left")
        entry.bind("<Return>", confirm)
        window.wait_visibility()
        window.grab_set()
        entry.focus_set()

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
            messagebox.showerror("Cloud build", error[-1500:],
                                 parent=self.root)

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
        self.resource_label.configure(
            text=f"Using {memory / 2**20:,.0f} MB of "
            f"{installed / 2**30:.0f} GB RAM · {processor:.0f}% CPU")
        ordered = sorted(rows.items(), key=lambda r: -r[1][2])
        lines = [f"{'Process':<28}{'RAM':>9}{'CPU':>6}"]
        for name, (count, cpu, size) in ordered:
            label = f"{name} ×{count}" if count > 1 else name
            lines.append(f"{label[:28]:<28}{size / 2**20:>6,.0f} MB{cpu:>5.0f}%")
        self.resources.configure(state="normal", height=min(len(lines), 7))
        self.resources.delete("1.0", "end")
        self.resources.insert("1.0", "\n".join(lines))
        self.resources.configure(state="disabled")

    def show_code(self):
        folder = core.source_folder(self.project)
        self.write(f"Code folder: {folder}")
        open_url(str(folder))

    def show_apk(self):
        apk = core.latest_apk(self.project)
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
                messagebox.showerror("Local build", error[-1500:],
                                     parent=self.root)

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

    def install(self, reinstall=False):
        if self.busy or not self.require_project():
            return
        project = self.project

        def confirm(adb):
            if not adb:
                self.install_fix(
                    [{"type": "sdk", "package": "platform-tools"}],
                    self.install)
                return
            if reinstall or messagebox.askyesno(
                    "Install on phone",
                    "Connect your phone by USB with USB debugging enabled.\n\n"
                    "Install and open the latest APK?", parent=self.root):
                self._run_task(
                    "Install and launch",
                    lambda progress: core.install_apk(
                        project, reinstall=reinstall),
                    on_success=lambda p: self.write(f"Launched {p}"),
                    on_error=retry)

        def retry(error):
            if "different key" in error:
                if messagebox.askyesno(
                        "Replace the installed app?",
                        error + "\n\nUninstall it and install this one? The "
                        "app's data on the phone will be lost.",
                        parent=self.root):
                    self.install(reinstall=True)
            elif messagebox.askretrycancel("Install on phone", error[-1200:],
                                           parent=self.root):
                self.install()
            else:
                self._background(lambda: core.stop_adb(project),
                                 lambda result: None)

        self._run_task("Look for ADB",
                       lambda progress: core.find_adb(project),
                       on_success=confirm, refresh=False)


class NewProjectDialog:
    def __init__(self, app):
        self.app = app
        self.report = None
        self.working = False

        self.window = window = tk.Toplevel(app.root, background=PAGE)
        app.dialog = window
        window.title("Create a new Android app")
        fit_to_screen(window, 780, 720, 700, 520)
        window.transient(app.root)
        window.protocol("WM_DELETE_WINDOW", self.close)
        window.columnconfigure(0, weight=1)
        window.rowconfigure(0, weight=1)

        frame = ttk.Frame(window, padding=16)
        frame.grid(sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(2, weight=1)      # only the environment panel grows

        ttk.Label(frame, text="Create a new Android app",
                  font=("TkDefaultFont", 16, "bold")).grid(row=0, sticky="w")

        form = ttk.Frame(frame)
        form.grid(row=1, sticky="ew", pady=10)
        form.columnconfigure(1, weight=1)
        self.name = tk.StringVar(value="My First App")
        self.package = tk.StringVar(value="com.example.myfirstapp")
        self.min_sdk = tk.StringVar(value="26")
        base = Path(core.preference("projects_folder", "") or
                    Path.home() / "Documents" / "Projects" / "Android")
        self.destination = tk.StringVar(value=str(base / "myfirstapp"))
        self.inputs = []
        for row, (label, variable) in enumerate((
                ("Application name", self.name),
                ("Application ID / package", self.package),
                ("Minimum SDK", self.min_sdk),
                ("Destination folder", self.destination))):
            ttk.Label(form, text=label).grid(row=row, column=0, sticky="w",
                                             padx=(0, 10), pady=3)
            entry = ttk.Entry(form, textvariable=variable)
            entry.grid(row=row, column=1, sticky="ew", pady=3)
            self.inputs.append(entry)
        browse = ttk.Button(form, text="Browse…", command=self.browse)
        browse.grid(row=3, column=2, padx=(8, 0))
        self.inputs.append(browse)
        ttk.Label(form, foreground=GREY,
                  text="The destination must be new or empty.").grid(
            row=4, column=1, sticky="w")

        box = ttk.LabelFrame(frame, text="Environment check", padding=8)
        box.grid(row=2, sticky="nsew")
        box.columnconfigure(0, weight=1)
        box.rowconfigure(1, weight=1)
        self.summary = ttk.Label(box, text="Checking…")
        self.summary.grid(row=0, column=0, sticky="w")
        self.sdk_button = ttk.Button(box, text="Choose SDK folder…",
                                     command=self.choose_sdk)
        self.sdk_button.grid(row=0, column=0, sticky="e")
        self.details = tk.Text(box, height=1, width=20, wrap="word",
                               state="disabled", font=("TkDefaultFont", 10))
        self.details.grid(row=1, column=0, sticky="nsew", pady=(6, 0))
        scroll = ttk.Scrollbar(box, command=self.details.yview)
        scroll.grid(row=1, column=1, sticky="ns", pady=(6, 0))
        self.details.configure(yscrollcommand=scroll.set)
        for tag, colour in (("ok", GREEN), ("bad", RED), ("warn", "#a66300")):
            self.details.tag_configure(tag, foreground=colour,
                                       font=("TkDefaultFont", 10, "bold"))

        self.status = ttk.Label(frame, text="", foreground=BLUE,
                                wraplength=720)
        self.status.grid(row=3, sticky="w", pady=(8, 2))
        self.bar = ttk.Progressbar(frame, mode="indeterminate")
        self.bar.grid(row=4, sticky="ew")
        self.bar.grid_remove()

        buttons = ttk.Frame(frame)
        buttons.grid(row=5, sticky="ew", pady=(10, 0))
        self.check_button = ttk.Button(buttons, text="Check again",
                                       command=self.check)
        self.check_button.pack(side="left")
        self.fix_button = ttk.Button(buttons, text="Install…",
                                     command=self.fix)
        self.fix_button.pack(side="left", padx=8)
        ttk.Button(buttons, text="Android CLI help", command=lambda:
                   open_url(core.ANDROID_CLI_PAGE)).pack(side="left")
        self.create_button = ttk.Button(
            buttons, text="Create app", style="Accent.TButton",
            command=self.create)
        self.create_button.pack(side="right")
        self.cancel_button = ttk.Button(buttons, text="Cancel",
                                        command=self.close)
        self.cancel_button.pack(side="right", padx=8)

        window.wait_visibility()
        window.grab_set()
        self.set_working(False)
        self.check()

    def alive(self):
        return bool(self.window.winfo_exists())

    def set_working(self, working, message=""):
        if not self.alive():
            return
        self.working = working
        if working:
            self.bar.grid()
            self.bar.start(10)
        else:
            self.bar.stop()
            self.bar.grid_remove()
        self.status.configure(text=message)
        state = "disabled" if working else "normal"
        for widget in (*self.inputs, self.check_button, self.cancel_button,
                       self.sdk_button):
            widget.configure(state=state)
        ready = bool(self.report and self.report["ready"])
        fixable = bool(self.fixes())
        self.create_button.configure(
            state="normal" if ready and not working else "disabled")
        self.fix_button.configure(
            text="Install required…" if not ready
            else "Install build tools (optional)…",
            state="normal" if fixable and not working else "disabled")

    def progress(self, message):
        if self.alive():
            self.status.configure(text=str(message)[:200])

    def fixes(self):
        if not self.report:
            return []
        # While something required is missing, offer only the required items.
        return [c["fix"] for c in self.report["checks"]
                if c["fix"] and (c["required"] or self.report["ready"])]

    def choose_sdk(self):
        selected = pick_directory(
            self.window, "Choose your Android SDK folder",
            (self.report or {}).get("sdk_path") or Path.home())
        if not selected:
            return
        try:
            path = core.set_sdk_path(selected)
        except (core.DevError, OSError) as exc:
            messagebox.showerror("Android SDK", str(exc), parent=self.window)
            return
        self.app.write(f"Android SDK folder set to {path}", "success")
        self.check()

    def close(self):
        if self.working or not self.alive():
            return
        self.window.grab_release()
        self.window.destroy()
        self.app.dialog = None

    def browse(self):
        selected = pick_directory(
            self.window, "Choose the parent folder",
            Path(self.destination.get()).expanduser().parent)
        if selected:
            self.destination.set(
                str(Path(selected) / self.app._slug(self.name.get())))

    def failed(self, error):
        self.set_working(False, "Failed. Correct the problem and try again.")
        if self.alive():
            messagebox.showerror("Could not complete", error[-1500:],
                                 parent=self.window)

    def check(self):
        def done(report):
            self.report = report
            self.render()
            self.set_working(False)

        if self.app._run_task(
                "Check Android environment",
                lambda progress: core.check_android_environment(),
                require_project=False, on_success=done, refresh=False,
                on_error=self.failed):
            self.set_working(True, "Checking the development environment…")

    def render(self):
        if not self.alive():
            return
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        for item in self.report["checks"]:
            if item["ok"]:
                symbol, tag = "✓", "ok"
            elif item["required"]:
                symbol, tag = "✗", "bad"
            else:
                symbol, tag = "!", "warn"
            optional = "" if item["required"] else " (optional)"
            self.details.insert("end", f"{symbol} {item['name']}", tag)
            self.details.insert("end", f"{optional}\n     {item['detail']}\n")
        self.details.configure(state="disabled")
        ready = self.report["ready"]
        self.summary.configure(
            text="Ready to create your app. '!' items are only for local "
            "builds." if ready else "The Android CLI is missing.",
            foreground=GREEN if ready else RED)

    def fix(self):
        def done():
            self.set_working(False)
            self.check()

        if self.app.install_fix(self.fixes(), done, self.progress,
                                self.failed):
            self.set_working(True, "Installing components…")

    def create(self):
        name = self.name.get().strip()
        package = self.package.get().strip()
        destination = self.destination.get().strip()
        minimum = self.min_sdk.get().strip()
        error = None
        if not name:
            error = "Enter an application name."
        elif not re.fullmatch(PACKAGE_RE, package):
            error = "Use an application ID such as com.example.myapp."
        elif not minimum.isdigit() or not 23 <= int(minimum) <= 100:
            error = "Minimum SDK must be a whole number from 23 to 100."
        elif not destination:
            error = "Choose a destination folder."
        if error:
            messagebox.showerror("Check the form", error, parent=self.window)
            return

        if self.app._run_task(
                "Create Android app",
                lambda progress: core.create_android_project(
                    name=name, application_id=package, min_sdk=int(minimum),
                    destination=destination, progress=progress),
                require_project=False, on_success=self.completed,
                refresh=False, on_error=self.failed,
                on_progress=self.progress):
            self.set_working(True, "Creating your app…")

    def completed(self, result):
        # Close first, so nothing in the main-window update can leave a
        # frozen modal window behind.
        self.working = False
        self.close()
        app = self.app
        app.set_project(result["path"])
        app.write(f"New Android project created at {result['path']}",
                  "success")
        for warning in result.get("warnings", []):
            app.write(f"WARNING: {warning}", "error")
        app.write("Next: publish it to GitHub to enable cloud builds.")


def main():
    root = tk.Tk(className=core.WINDOW_CLASS)
    try:
        root.icon_image = tk.PhotoImage(data=core.ICON_PNG_BASE64)
        root.iconphoto(True, root.icon_image)
    except tk.TclError:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()

