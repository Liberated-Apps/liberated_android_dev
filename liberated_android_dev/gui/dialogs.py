from __future__ import annotations

import re
import tkinter as tk

from pathlib import Path
from tkinter import messagebox, ttk

from .. import core
from .theme import Theme, fit_to_screen, open_url, pick_directory


def _bind_modal_keys(window, on_cancel, on_confirm=None):
    window.bind("<Escape>", lambda _e: on_cancel())
    if on_confirm:
        window.bind("<Return>", lambda _e: on_confirm())


def make_modal(parent, title: str, width: int, height: int, theme: Theme):
    window = tk.Toplevel(parent, background=theme.page)
    window.title(title)
    fit_to_screen(window, width, height, max(360, width - 80),
                  max(240, height - 60))
    window.transient(parent)
    frame = ttk.Frame(window, padding=14)
    frame.pack(fill="both", expand=True)
    frame.columnconfigure(0, weight=1)
    return window, frame


def show_error_dialog(parent, title: str, message: str, theme: Theme,
                      log_path: Path | None = None):
    """Scrollable, selectable, copyable error modal."""
    window, frame = make_modal(parent, title, 640, 420, theme)
    frame.rowconfigure(1, weight=1)

    ttk.Label(frame, text=title, font=("TkDefaultFont", 11, "bold"),
              foreground=theme.red).grid(row=0, column=0, sticky="w",
                                         pady=(0, 6))

    text_row = ttk.Frame(frame)
    text_row.grid(row=1, column=0, sticky="nsew")
    text_row.columnconfigure(0, weight=1)
    text_row.rowconfigure(0, weight=1)

    box = tk.Text(text_row, wrap="word", height=1, width=20,
                  font=("TkFixedFont", 10), background=theme.card,
                  foreground=theme.ink, insertbackground=theme.ink,
                  selectbackground=theme.select_bg, padx=10, pady=8,
                  borderwidth=1, relief="solid")
    box.grid(row=0, column=0, sticky="nsew")
    scroll = ttk.Scrollbar(text_row, orient="vertical", command=box.yview)
    scroll.grid(row=0, column=1, sticky="ns")
    box.configure(yscrollcommand=scroll.set)
    box.insert("1.0", str(message))
    box.configure(state="disabled")

    buttons = ttk.Frame(frame)
    buttons.grid(row=2, column=0, sticky="ew", pady=(10, 0))

    copied = ttk.Label(buttons, text="", foreground=theme.green)

    def copy():
        window.clipboard_clear()
        window.clipboard_append(str(message))
        copied.configure(text="Copied to clipboard")

    ttk.Button(buttons, text="Copy error", command=copy).pack(side="left")
    if log_path and log_path.is_file():
        ttk.Button(
            buttons, text="Open full log",
            command=lambda: open_url(str(log_path)),
        ).pack(side="left", padx=8)
    copied.pack(side="left", padx=8)
    ttk.Button(buttons, text="Close", style="Accent.TButton",
               command=window.destroy).pack(side="right")

    _bind_modal_keys(window, window.destroy)
    window.wait_visibility()
    window.grab_set()


def open_signin_dialog(app, then=None, scope="workflow"):
    theme = app.theme
    refresh = bool(app.github and app.github["authenticated"]
                   and (app.github["workflow_scope"] is False
                        or scope != "workflow"))

    window = tk.Toplevel(app.root, background=theme.page)
    window.title("Sign in to GitHub")
    window.geometry("480x270")
    window.transient(app.root)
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
        app.signin = None
        if window.winfo_exists():
            window.destroy()

    ttk.Button(buttons, text="Copy code", command=copy).pack(side="left")
    ttk.Button(buttons, text="Open browser", command=lambda:
               open_url(core.DEVICE_LOGIN_URL)).pack(
        side="left", padx=8)
    ttk.Button(buttons, text="Cancel", command=cancel).pack(side="left")
    window.protocol("WM_DELETE_WINDOW", cancel)
    _bind_modal_keys(window, cancel)
    app.signin = window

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
        app.check_github(then)

    def failed(error):
        close()
        app.show_error(
            "Sign-in failed",
            error[-1200:] + "\n\nPress 'Sign in to GitHub' to retry.",
        )
        app.check_github()

    app._run_task(
        "Sign in to GitHub",
        lambda progress: core.github_login(
            lambda c, u: app.post(show_code, c, u), refresh, progress,
            scope),
        require_project=False, on_success=finished, on_error=failed,
        refresh=False, cancellable=True)


def open_publish_review(app, project, target, plan):
    theme = app.theme
    if plan["blockers"]:
        text = "\n\n".join(plan["blockers"])
        app.write(text, "error")
        app.show_error("Cannot publish yet", text)
        return
    if plan["needs_identity"]:
        app._offer_identity(project, app.setup_github)
        return

    window = tk.Toplevel(app.root, background=theme.page)
    window.title("Review and publish")
    fit_to_screen(window, 680, 560, 560, 420)
    window.transient(app.root)
    window.columnconfigure(0, weight=1)
    window.rowconfigure(0, weight=1)

    text = tk.Text(window, wrap="word", height=1, padx=12, pady=10,
                   background=theme.card, foreground=theme.ink,
                   selectbackground=theme.select_bg)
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
        ttk.Label(options, foreground=theme.grey,
                  text="Tip: set an agent kit template in Settings to add "
                  "it here.").pack(anchor="w")
    update()

    def confirm():
        flags = {key: value.get() for key, value in consents.items()}
        flags["template"] = template if use_kit.get() else ""
        window.destroy()
        app._run_task(
            "Publish to GitHub",
            lambda progress: core.publish_project(
                project, *target, progress=progress, **flags),
            on_success=app._published)

    publish.configure(command=confirm)
    _bind_modal_keys(window, window.destroy)
    window.wait_visibility()
    window.grab_set()


def open_project_picker(app, folder: Path, projects: list[Path]):
    theme = app.theme
    window, frame = make_modal(app.root, "Open project", 620, 440, theme)
    frame.rowconfigure(1, weight=1)
    ttk.Label(frame, text=f"Projects in {folder}").grid(sticky="w")

    list_frame = ttk.Frame(frame)
    list_frame.grid(sticky="nsew", pady=8)
    list_frame.columnconfigure(0, weight=1)
    list_frame.rowconfigure(0, weight=1)

    listing = tk.Listbox(list_frame, background=theme.card,
                         foreground=theme.ink,
                         selectbackground=theme.blue,
                         selectforeground="white",
                         activestyle="none", height=1)
    listing.grid(row=0, column=0, sticky="nsew")
    scroll = ttk.Scrollbar(list_frame, orient="vertical", command=listing.yview)
    scroll.grid(row=0, column=1, sticky="ns")
    listing.configure(yscrollcommand=scroll.set)

    for path in projects:
        listing.insert("end", str(path.relative_to(folder)))
    listing.selection_set(0)
    listing.focus_set()

    def choose(_event=None):
        picked = listing.curselection()
        if picked:
            window.destroy()
            app.load_project(projects[picked[0]])

    def elsewhere():
        window.destroy()
        app.browse_project()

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
    _bind_modal_keys(window, window.destroy)
    window.wait_visibility()
    window.grab_set()


def open_settings_dialog(app, note=""):
    theme = app.theme
    window, frame = make_modal(app.root, "Settings", 660, 470, theme)
    sdk = tk.StringVar(value=core.preference("sdk_path", ""))
    projects = tk.StringVar(value=core.preference("projects_folder", ""))
    template = tk.StringVar(value=core.preference("agent_template", ""))
    theme_var = tk.StringVar(
        value=(core.preference("theme", "light") or "light").title()
    )
    reopen_var = tk.BooleanVar(
        value=bool(core.preference("reopen_last_project", False))
    )

    if note:
        ttk.Label(frame, text=note, foreground=theme.blue).grid(sticky="w")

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
        ttk.Label(frame, text=hint, foreground=theme.grey).grid(sticky="w")

    field("Android SDK folder", sdk,
          "Leave empty to detect it automatically.", chooser=True)
    field("Projects folder", projects,
          "'Open project' lists these; new apps are created here.",
          chooser=True)
    field("Agent kit template (owner/repository)", template,
          "Optional. A repository whose files set up agentic work.")

    prefs = ttk.Frame(frame)
    prefs.grid(sticky="ew", pady=(10, 2))
    ttk.Label(prefs, text="Appearance",
              font=("TkDefaultFont", 10, "bold")).pack(side="left")
    ttk.Combobox(
        prefs, textvariable=theme_var, state="readonly", width=10,
        values=["Light", "Dark"],
    ).pack(side="left", padx=(8, 18))
    ttk.Checkbutton(
        prefs, text="Reopen last project on startup", variable=reopen_var,
    ).pack(side="left")

    def save():
        try:
            name = core.parse_template(template.get())
            core.set_projects_folder(projects.get())
            if sdk.get().strip():
                core.set_sdk_path(sdk.get().strip())
            else:
                core.clear_sdk_path()
            core.set_preference("agent_template", name)
            chosen_theme = theme_var.get().strip().lower()
            core.set_preference("theme", chosen_theme)
            core.set_preference("reopen_last_project", bool(reopen_var.get()))
        except (core.DevError, OSError) as exc:
            messagebox.showerror("Settings", str(exc), parent=window)
            return
        window.destroy()
        app.apply_current_theme(chosen_theme)
        app.write("Settings saved.", "success")

    row = ttk.Frame(frame)
    row.grid(sticky="e", pady=(14, 0))
    ttk.Button(row, text="Cancel", command=window.destroy).pack(
        side="left", padx=8)
    ttk.Button(row, text="Save", style="Accent.TButton",
               command=save).pack(side="left")
    _bind_modal_keys(window, window.destroy)
    window.wait_visibility()
    window.grab_set()


def open_agent_kit_dialog(app, project: Path, template: str, public: bool):
    theme = app.theme
    window, frame = make_modal(app.root, "Add agent kit", 560, 300, theme)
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
        ttk.Label(frame, foreground=theme.red, wraplength=500,
                  text="This repository is PUBLIC: anyone will be "
                  "able to read the kit's files.").grid(sticky="w", pady=6)

    def add():
        chosen = mode.get()
        window.destroy()
        app._run_task(
            "Add agent kit",
            lambda progress: core.add_agent_kit(
                project, template, chosen, progress))

    row = ttk.Frame(frame)
    row.grid(sticky="e", pady=(10, 0))
    ttk.Button(row, text="Cancel", command=window.destroy).pack(
        side="left", padx=8)
    ttk.Button(row, text="Add", style="Accent.TButton",
               command=add).pack(side="left")
    _bind_modal_keys(window, window.destroy, add)
    window.wait_visibility()
    window.grab_set()


def open_commit_dialog(app, project: Path, files: list[str]):
    theme = app.theme
    window, frame = make_modal(app.root, "Commit changes", 820, 560, theme)
    frame.rowconfigure(1, weight=1)
    ttk.Label(frame, text=f"{len(files)} file(s) will be committed on "
              f"{app.state.get('branch')} — click a file to preview diff").grid(
                  sticky="w")

    panes = tk.PanedWindow(
        frame, orient="horizontal", sashwidth=6, sashrelief="flat",
        bd=0, background=theme.page,
    )
    panes.grid(sticky="nsew", pady=8)

    left = ttk.Frame(panes)
    left.columnconfigure(0, weight=1)
    left.rowconfigure(0, weight=1)
    listing = tk.Listbox(
        left, background=theme.card, foreground=theme.ink,
        selectbackground=theme.blue, selectforeground="white",
        activestyle="none", exportselection=False, height=1,
    )
    listing.grid(row=0, column=0, sticky="nsew")
    lscroll = ttk.Scrollbar(left, orient="vertical", command=listing.yview)
    lscroll.grid(row=0, column=1, sticky="ns")
    listing.configure(yscrollcommand=lscroll.set)
    for item in files:
        listing.insert("end", item)

    right = ttk.Frame(panes)
    right.columnconfigure(0, weight=1)
    right.rowconfigure(0, weight=1)
    diff_box = tk.Text(
        right, wrap="none", height=1, width=20, state="disabled",
        font=("TkFixedFont", 9), background=theme.card,
        foreground=theme.ink, selectbackground=theme.select_bg,
        padx=8, pady=6,
    )
    diff_box.grid(row=0, column=0, sticky="nsew")
    dscroll_y = ttk.Scrollbar(right, orient="vertical", command=diff_box.yview)
    dscroll_y.grid(row=0, column=1, sticky="ns")
    dscroll_x = ttk.Scrollbar(right, orient="horizontal", command=diff_box.xview)
    dscroll_x.grid(row=1, column=0, sticky="ew")
    diff_box.configure(yscrollcommand=dscroll_y.set, xscrollcommand=dscroll_x.set)
    diff_box.tag_configure("add", foreground=theme.green)
    diff_box.tag_configure("del", foreground=theme.red)
    diff_box.tag_configure("hdr", foreground=theme.blue)

    panes.add(left, minsize=220, stretch="always")
    panes.add(right, minsize=300, stretch="always")

    def render_diff(text: str):
        if not window.winfo_exists():
            return
        diff_box.configure(state="normal")
        diff_box.delete("1.0", "end")
        for line in text.splitlines():
            tag = ""
            if line.startswith("+") and not line.startswith("+++"):
                tag = "add"
            elif line.startswith("-") and not line.startswith("---"):
                tag = "del"
            elif line.startswith(("@@", "diff ", "+++", "---")):
                tag = "hdr"
            diff_box.insert("end", line + "\n", tag)
        diff_box.configure(state="disabled")

    def on_select(_event=None):
        sel = listing.curselection()
        if not sel:
            return
        rel = files[sel[0]]
        render_diff(f"Loading diff for {rel}…")
        app._background(
            lambda p=rel: core.git_diff(project, p),
            render_diff,
            lambda e: render_diff(f"Could not load diff: {e}"),
        )

    listing.bind("<<ListboxSelect>>", on_select)
    if files:
        listing.selection_set(0)
        on_select()

    ttk.Label(frame, text="What did you change?").grid(sticky="w")
    msg_row = ttk.Frame(frame)
    msg_row.grid(sticky="ew", pady=(2, 8))
    msg_row.columnconfigure(1, weight=1)

    prefix = tk.StringVar(value="")
    ttk.Combobox(
        msg_row, textvariable=prefix, state="readonly", width=10,
        values=["", "feat:", "fix:", "chore:", "docs:", "refactor:"],
    ).grid(row=0, column=0, padx=(0, 6))

    message = tk.StringVar()
    entry = ttk.Entry(msg_row, textvariable=message)
    entry.grid(row=0, column=1, sticky="ew")

    push = tk.BooleanVar(value=False)
    if app._has_remote():
        ttk.Checkbutton(frame, text="Also push to GitHub",
                        variable=push).grid(sticky="w")
    buttons = ttk.Frame(frame)
    buttons.grid(sticky="e", pady=(8, 0))

    def confirm(_event=None):
        raw, pfx, also = message.get().strip(), prefix.get().strip(), push.get()
        if not raw:
            entry.focus_set()
            return
        text = f"{pfx} {raw}" if pfx and not raw.startswith(pfx) else raw

        def operation(progress):
            core.git_commit(project, text)
            if also:
                core.push_current(project)

        window.destroy()
        app._run_task("Commit and push" if also else "Commit", operation)

    ttk.Button(buttons, text="Cancel", command=window.destroy).pack(
        side="left", padx=8)
    ttk.Button(buttons, text="Commit", style="Accent.TButton",
               command=confirm).pack(side="left")
    entry.bind("<Return>", confirm)
    _bind_modal_keys(window, window.destroy)
    window.wait_visibility()
    panes.sash_place(0, 260, 0)
    window.grab_set()
    entry.focus_set()


def open_history_dialog(app, project: Path, commits: list[dict]):
    theme = app.theme
    window, frame = make_modal(app.root, "Commit history", 840, 560, theme)
    frame.rowconfigure(1, weight=1)
    ttk.Label(
        frame, text=f"Recent commits in {project.name} — select a commit to inspect"
    ).grid(sticky="w")

    panes = tk.PanedWindow(
        frame, orient="vertical", sashwidth=6, sashrelief="flat",
        bd=0, background=theme.page,
    )
    panes.grid(sticky="nsew", pady=8)

    top = ttk.Frame(panes)
    top.columnconfigure(0, weight=1)
    top.rowconfigure(0, weight=1)
    listing = tk.Listbox(
        top, background=theme.card, foreground=theme.ink,
        selectbackground=theme.blue, selectforeground="white",
        activestyle="none", exportselection=False,
        font=("TkFixedFont", 9), height=1,
    )
    listing.grid(row=0, column=0, sticky="nsew")
    tscroll = ttk.Scrollbar(top, orient="vertical", command=listing.yview)
    tscroll.grid(row=0, column=1, sticky="ns")
    listing.configure(yscrollcommand=tscroll.set)
    for c in commits:
        listing.insert("end", f"{c['hash']}  {c['date']}  {c['subject']}  ({c['author']})")

    bottom = ttk.Frame(panes)
    bottom.columnconfigure(0, weight=1)
    bottom.rowconfigure(0, weight=1)
    detail = tk.Text(
        bottom, wrap="none", height=1, width=20, state="disabled",
        font=("TkFixedFont", 9), background=theme.card,
        foreground=theme.ink, selectbackground=theme.select_bg,
        padx=8, pady=6,
    )
    detail.grid(row=0, column=0, sticky="nsew")
    bscroll_y = ttk.Scrollbar(bottom, orient="vertical", command=detail.yview)
    bscroll_y.grid(row=0, column=1, sticky="ns")
    bscroll_x = ttk.Scrollbar(bottom, orient="horizontal", command=detail.xview)
    bscroll_x.grid(row=1, column=0, sticky="ew")
    detail.configure(yscrollcommand=bscroll_y.set, xscrollcommand=bscroll_x.set)
    detail.tag_configure("add", foreground=theme.green)
    detail.tag_configure("del", foreground=theme.red)
    detail.tag_configure("hdr", foreground=theme.blue)

    panes.add(top, minsize=140, stretch="always")
    panes.add(bottom, minsize=180, stretch="always")

    def render_commit(text: str):
        if not window.winfo_exists():
            return
        detail.configure(state="normal")
        detail.delete("1.0", "end")
        for line in text.splitlines():
            tag = ""
            if line.startswith("+") and not line.startswith("+++"):
                tag = "add"
            elif line.startswith("-") and not line.startswith("---"):
                tag = "del"
            elif line.startswith(("commit ", "@@", "diff ", "+++", "---")):
                tag = "hdr"
            detail.insert("end", line + "\n", tag)
        detail.configure(state="disabled")

    def on_select(_event=None):
        sel = listing.curselection()
        if not sel:
            return
        sha = commits[sel[0]]["hash"]
        render_commit(f"Loading commit {sha}…")
        app._background(
            lambda rev=sha: core.git_show_commit(project, rev),
            render_commit,
            lambda e: render_commit(f"Could not load commit: {e}"),
        )

    listing.bind("<<ListboxSelect>>", on_select)
    if commits:
        listing.selection_set(0)
        on_select()
    else:
        render_commit("No commits yet.")

    buttons = ttk.Frame(frame)
    buttons.grid(sticky="e")
    ttk.Button(buttons, text="Close", style="Accent.TButton",
               command=window.destroy).pack()
    _bind_modal_keys(window, window.destroy)
    window.wait_visibility()
    panes.sash_place(0, 0, 190)
    window.grab_set()


def open_device_picker(app, devices: list[dict], title: str, on_pick):
    theme = app.theme
    window, frame = make_modal(app.root, title, 480, 280, theme)
    frame.rowconfigure(1, weight=1)
    ttk.Label(frame, text="Multiple Android devices are connected. Choose one:").grid(
        sticky="w"
    )
    listing = tk.Listbox(
        frame, background=theme.card, foreground=theme.ink,
        selectbackground=theme.blue, selectforeground="white",
        activestyle="none", height=1,
    )
    listing.grid(sticky="nsew", pady=8)
    for dev in devices:
        label = f"{dev['model']} ({dev['serial']})" if dev["model"] else dev["serial"]
        listing.insert("end", label)
    listing.selection_set(0)
    listing.focus_set()

    def choose(_event=None):
        sel = listing.curselection()
        if sel:
            serial = devices[sel[0]]["serial"]
            window.destroy()
            on_pick(serial)

    listing.bind("<Double-Button-1>", choose)
    listing.bind("<Return>", choose)

    buttons = ttk.Frame(frame)
    buttons.grid(sticky="e")
    ttk.Button(buttons, text="Cancel", command=window.destroy).pack(
        side="left", padx=8)
    ttk.Button(buttons, text="Select", style="Accent.TButton",
               command=choose).pack(side="left")
    _bind_modal_keys(window, window.destroy)
    window.wait_visibility()
    window.grab_set()


def open_logcat_dialog(app, project: Path, serial: str | None, initial_text: str):
    theme = app.theme
    window, frame = make_modal(app.root, "App logs (Logcat)", 820, 520, theme)
    frame.rowconfigure(1, weight=1)

    header = ttk.Frame(frame)
    header.grid(row=0, column=0, sticky="ew", pady=(0, 6))
    status_lbl = ttk.Label(
        header, text="Snapshot from device (ADB stops immediately after capture).",
        foreground=theme.grey,
    )
    status_lbl.pack(side="left")

    text_row = ttk.Frame(frame)
    text_row.grid(row=1, column=0, sticky="nsew")
    text_row.columnconfigure(0, weight=1)
    text_row.rowconfigure(0, weight=1)

    box = tk.Text(
        text_row, wrap="none", height=1, width=20, state="disabled",
        font=("TkFixedFont", 9), background=theme.card,
        foreground=theme.ink, selectbackground=theme.select_bg,
        padx=8, pady=6,
    )
    box.grid(row=0, column=0, sticky="nsew")
    sy = ttk.Scrollbar(text_row, orient="vertical", command=box.yview)
    sy.grid(row=0, column=1, sticky="ns")
    sx = ttk.Scrollbar(text_row, orient="horizontal", command=box.xview)
    sx.grid(row=1, column=0, sticky="ew")
    box.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
    box.tag_configure("err", foreground=theme.red)
    box.tag_configure("warn", foreground=theme.warn)

    def render(content: str):
        if not window.winfo_exists():
            return
        box.configure(state="normal")
        box.delete("1.0", "end")
        for line in content.splitlines():
            tag = ""
            if " E " in line or " F " in line or "FATAL EXCEPTION" in line:
                tag = "err"
            elif " W " in line:
                tag = "warn"
            box.insert("end", line + "\n", tag)
        box.see("end")
        box.configure(state="disabled")

    render(initial_text)

    buttons = ttk.Frame(frame)
    buttons.grid(row=2, column=0, sticky="ew", pady=(10, 0))
    refresh_btn = ttk.Button(buttons, text="Refresh")

    def refresh():
        refresh_btn.configure(state="disabled")
        status_lbl.configure(text="Capturing latest logs…")

        def done(text):
            if window.winfo_exists():
                refresh_btn.configure(state="normal")
                status_lbl.configure(text="Updated.")
                render(text)

        def fail(err):
            if window.winfo_exists():
                refresh_btn.configure(state="normal")
                status_lbl.configure(text=f"Error: {err}")

        app._background(
            lambda: core.read_app_logs(project, serial=serial),
            done, fail,
        )

    def copy():
        window.clipboard_clear()
        window.clipboard_append(box.get("1.0", "end-1c"))
        status_lbl.configure(text="Logs copied to clipboard.")

    refresh_btn.configure(command=refresh)
    refresh_btn.pack(side="left")
    ttk.Button(buttons, text="Copy", command=copy).pack(side="left", padx=8)
    ttk.Button(buttons, text="Close", style="Accent.TButton",
               command=window.destroy).pack(side="right")

    _bind_modal_keys(window, window.destroy)
    window.wait_visibility()
    window.grab_set()


class NewProjectDialog:
    def __init__(self, app):
        self.app = app
        self.theme = app.theme
        self.report = None
        self.working = False
        self._syncing = False
        self._pkg_edited = False
        self._dest_edited = False

        self.window = window = tk.Toplevel(app.root, background=self.theme.page)
        app.dialog = window
        window.title("Create a new Android app")
        fit_to_screen(window, 780, 740, 700, 520)
        window.transient(app.root)
        window.protocol("WM_DELETE_WINDOW", self.close)
        window.bind("<Escape>", lambda _e: self.close())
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
        self._base_dir = Path(core.preference("projects_folder", "") or
                              Path.home() / "Documents" / "Projects" / "Android")
        self.destination = tk.StringVar(value=str(self._base_dir / "myfirstapp"))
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

        self.validation_label = ttk.Label(
            form, foreground=self.theme.grey,
            text="The destination must be new or empty.",
        )
        self.validation_label.grid(row=4, column=1, sticky="w")

        # Live auto-sync & inline validation
        self.name.trace_add("write", self._on_name_change)
        self.package.trace_add("write", self._on_package_change)
        self.destination.trace_add("write", self._on_dest_change)
        self.min_sdk.trace_add("write", lambda *_: self._validate_inline())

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
                               state="disabled", font=("TkDefaultFont", 10),
                               background=self.theme.card,
                               foreground=self.theme.ink,
                               selectbackground=self.theme.select_bg)
        self.details.grid(row=1, column=0, sticky="nsew", pady=(6, 0))
        scroll = ttk.Scrollbar(box, command=self.details.yview)
        scroll.grid(row=1, column=1, sticky="ns", pady=(6, 0))
        self.details.configure(yscrollcommand=scroll.set)
        for tag, colour in (("ok", self.theme.green),
                            ("bad", self.theme.red),
                            ("warn", self.theme.warn)):
            self.details.tag_configure(tag, foreground=colour,
                                       font=("TkDefaultFont", 10, "bold"))

        self.status = ttk.Label(frame, text="", foreground=self.theme.blue,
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
        self._validate_inline()
        self.check()

    def _on_name_change(self, *_args):
        slug = self.app._slug(self.name.get())
        self._syncing = True
        try:
            if not self._pkg_edited:
                prefix = self.package.get().rsplit(".", 1)[0]
                if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)*", prefix):
                    prefix = "com.example"
                self.package.set(f"{prefix}.{slug}")
            if not self._dest_edited:
                self.destination.set(str(self._base_dir / slug))
        finally:
            self._syncing = False
        self._validate_inline()

    def _on_package_change(self, *_args):
        if not self._syncing:
            self._pkg_edited = True
        self._validate_inline()

    def _on_dest_change(self, *_args):
        if not self._syncing:
            self._dest_edited = True
        self._validate_inline()

    def _validate_inline(self) -> bool:
        try:
            _, _, _, dest = core.validate_new_project(
                self.name.get(),
                self.package.get(),
                self.min_sdk.get(),
                self.destination.get(),
            )
        except core.DevError as exc:
            self.validation_label.configure(
                text=str(exc), foreground=self.theme.red
            )
            return False
        if dest.exists() and dest.is_dir() and any(dest.iterdir()):
            self.validation_label.configure(
                text="Destination folder is not empty.",
                foreground=self.theme.warn,
            )
            return False
        self.validation_label.configure(
            text="✓ Form looks good. Destination must be new or empty.",
            foreground=self.theme.green,
        )
        return True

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
            self._base_dir = Path(selected)
            self._syncing = True
            try:
                self.destination.set(
                    str(self._base_dir / self.app._slug(self.name.get())))
            finally:
                self._syncing = False
            self._dest_edited = False
            self._validate_inline()

    def failed(self, error):
        self.set_working(False, "Failed. Correct the problem and try again.")
        if self.alive():
            show_error_dialog(self.window, "Could not complete", error,
                              self.theme)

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
            foreground=self.theme.green if ready else self.theme.red)

    def fix(self):
        def done():
            self.set_working(False)
            self.check()

        if self.app.install_fix(self.fixes(), done, self.progress,
                                self.failed):
            self.set_working(True, "Installing components…")

    def create(self):
        try:
            name, package, min_sdk, destination = core.validate_new_project(
                self.name.get(),
                self.package.get(),
                self.min_sdk.get(),
                self.destination.get(),
            )
        except core.DevError as exc:
            messagebox.showerror("Check the form", str(exc), parent=self.window)
            return

        if self.app._run_task(
                "Create Android app",
                lambda progress: core.create_android_project(
                    name=name, application_id=package, min_sdk=min_sdk,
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
