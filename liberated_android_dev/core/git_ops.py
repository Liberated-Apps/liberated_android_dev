from __future__ import annotations

import os
import re
import tempfile

from pathlib import Path
from typing import Optional

from .process import DevError, run, which

_IGNORE = [
    "**/build/", ".gradle/", "local.properties", ".idea/",
    "*.jks", "*.keystore", "keystore.properties", ".env",
    ".github/workflows/*.bak*",
]


def detect_project_files(p: Path):
    """Raise unless the folder looks like an Android project root."""
    if not p.is_dir():
        raise DevError(f"Folder does not exist: {p}")
    wrapper = p / ("gradlew.bat" if os.name == "nt" else "gradlew")
    if not wrapper.exists():
        raise DevError(
            "No Gradle wrapper found in this folder. "
            "Select the Android project root."
        )
    if not any((p / x).exists() for x in
               ("settings.gradle.kts", "settings.gradle")):
        raise DevError("No settings.gradle or settings.gradle.kts found.")
    if not any((p / x).exists() for x in
               ("app/build.gradle.kts", "app/build.gradle")):
        raise DevError(
            "No app module found at app/build.gradle(.kts). "
            "This version expects a conventional :app module."
        )


def detect_project(path: str | Path) -> dict:
    p = Path(path).expanduser().resolve()
    detect_project_files(p)

    remote = branch = ""
    if (p / ".git").exists() and which("git"):
        r = run(["git", "remote", "get-url", "origin"], p, check=False)
        remote = r.stdout.strip() if r.returncode == 0 else ""
        branch = run(
            ["git", "branch", "--show-current"], p, check=False
        ).stdout.strip()

    return {
        "path": str(p),
        "name": p.name,
        "remote": remote,
        "branch": branch,
        "git": (p / ".git").exists(),
    }


def list_projects(folder: str | Path) -> list[Path]:
    """Android projects up to two levels down, newest first."""
    def children(path):
        try:
            return [p for p in path.iterdir()
                    if p.is_dir() and not p.name.startswith(".")]
        except OSError:
            return []

    found = []
    for child in children(Path(folder)):
        for path in [child, *children(child)]:
            try:
                detect_project_files(path)
            except (DevError, OSError):
                continue
            found.append(path)
    return sorted(set(found), key=lambda p: p.stat().st_mtime, reverse=True)


def source_folder(project: Path) -> Path:
    """The folder holding the app's Kotlin/Java code."""
    main = project / "app/src/main"
    activity = sorted(main.rglob("MainActivity.kt")) or sorted(
        main.rglob("MainActivity.java"))
    if activity:
        return activity[0].parent
    sources = [*main.rglob("*.kt"), *main.rglob("*.java")]
    if sources:
        return Path(os.path.commonpath([str(f.parent) for f in sources]))
    return main if main.is_dir() else project


def ensure_gitignore(project: Path):
    f = project / ".gitignore"
    lines = f.read_text(errors="ignore").splitlines() if f.exists() else []
    missing = [item for item in _IGNORE if item not in lines]
    if missing:
        f.write_text("\n".join(lines + missing).rstrip() + "\n")


def _require_git():
    if not which("git"):
        raise DevError("Git is not installed.")


def _enclosing_repository(project: Path) -> Optional[Path]:
    if (project / ".git").exists():
        return None
    r = run(["git", "rev-parse", "--show-toplevel"], project, check=False)
    return Path(r.stdout.strip()) if r.returncode == 0 else None


def init_git(project: Path):
    _require_git()
    if not (project / ".git").exists():
        parent = _enclosing_repository(project)
        if parent:
            raise DevError(
                f"This folder is inside another Git repository ({parent}). "
                "Move the project to its own folder first."
            )
        if run(["git", "init", "-b", "main"], project, check=False).returncode:
            run(["git", "init"], project)
            run(["git", "symbolic-ref", "HEAD", "refs/heads/main"], project)
    ensure_gitignore(project)


def has_commits(project: Path) -> bool:
    return (project / ".git").exists() and run(
        ["git", "rev-parse", "--verify", "-q", "HEAD"], project, check=False
    ).returncode == 0


def changed_files(project: Path) -> list[str]:
    """Paths with uncommitted or untracked changes."""
    if not (project / ".git").exists():
        return []
    out = run(
        ["git", "status", "--porcelain", "-z", "--untracked-files=all"], project
    ).stdout.split("\0")
    paths, index = [], 0
    while index < len(out):
        entry = out[index]
        if entry:
            paths.append(entry[3:])
            if entry[0] in "RC":
                index += 1
        index += 1
    return paths


def files_for_first_commit(project: Path) -> list[str]:
    """Preview the initial commit without touching the project."""
    _require_git()
    excludes = [f"--exclude={x}" for x in _IGNORE]
    with tempfile.TemporaryDirectory() as folder:
        run(["git", "init", "-q", folder])
        git_dir = (project / ".git") if (project / ".git").exists() \
            else Path(folder) / ".git"
        return run(
            ["git", f"--git-dir={git_dir}", f"--work-tree={project}",
             "ls-files", "--cached", "--others", "--exclude-standard",
             *excludes],
            project,
        ).stdout.splitlines()


def get_git_identity(project: Optional[Path] = None) -> tuple[str, str]:
    _require_git()
    cwd = project if project and project.is_dir() else None
    return tuple(
        run(["git", "config", "--get", key], cwd, check=False).stdout.strip()
        for key in ("user.name", "user.email")
    )


def set_git_identity(project: Path, name: str, email: str):
    """Fill in only the missing values, in this project's configuration."""
    init_git(project)
    current = get_git_identity(project)
    for key, old, new in zip(("user.name", "user.email"), current, (name, email)):
        if not old:
            run(["git", "config", "--local", key, new], project)


def git_status(project: Path):
    if not (project / ".git").exists():
        return "Not a Git repository."
    return run(["git", "status", "--short", "--branch"], project).stdout.strip()


def git_diff(project: Path, path: Optional[str] = None, max_chars: int = 40000) -> str:
    """Return a unified diff for the project or a single file (including untracked)."""
    if not (project / ".git").exists():
        return "Not a Git repository."
    if path:
        target = project / path
        tracked = run(
            ["git", "ls-files", "--error-unmatch", "--", path],
            project, check=False,
        ).returncode == 0
        if not tracked:
            if not target.is_file():
                return f"(Untracked path not found: {path})"
            try:
                raw = target.read_bytes()
            except OSError as exc:
                return f"(Could not read {path}: {exc})"
            if b"\0" in raw[:4096]:
                return f"(New binary file: {path}, {len(raw):,} bytes)"
            text = raw.decode("utf-8", errors="replace")
            if len(text) > max_chars:
                text = text[:max_chars] + "\n… (truncated)"
            return f"+++ new file: {path}\n\n{text}"
        out = run(["git", "diff", "HEAD", "--", path], project, check=False).stdout
        if not out:
            out = run(["git", "diff", "--", path], project, check=False).stdout
    else:
        out = run(["git", "diff", "HEAD"], project, check=False).stdout
        if not out:
            out = run(["git", "diff"], project, check=False).stdout
    out = out.strip()
    if len(out) > max_chars:
        out = out[:max_chars] + "\n… (truncated)"
    return out or "No diff available."


def git_log(project: Path, limit: int = 25) -> list[dict]:
    """Return recent commits as a list of dicts."""
    if not has_commits(project):
        return []
    sep = "\x1f"
    fmt = f"%h{sep}%cs{sep}%an{sep}%s"
    r = run(
        ["git", "log", f"-n{int(limit)}", f"--pretty=format:{fmt}"],
        project, check=False,
    )
    if r.returncode:
        return []
    commits = []
    for line in r.stdout.splitlines():
        parts = line.split(sep, 3)
        if len(parts) == 4:
            commits.append({
                "hash": parts[0],
                "date": parts[1],
                "author": parts[2],
                "subject": parts[3],
            })
    return commits


def git_show_commit(project: Path, rev: str, max_chars: int = 40000) -> str:
    """Return commit metadata and patch for a single revision."""
    if not has_commits(project):
        return "No commits yet."
    r = run(
        ["git", "show", "--stat", "--patch", rev],
        project, check=False,
    )
    out = (r.stdout or r.stderr or "").strip()
    if len(out) > max_chars:
        out = out[:max_chars] + "\n… (truncated)"
    return out or "No details available."


def git_commit(project: Path, message: str, all_changes=True):
    if not message.strip():
        raise DevError("Commit message cannot be empty.")
    _require_git()
    if not (project / ".git").exists():
        raise DevError("Initialise Git first.")
    if not all(get_git_identity(project)):
        raise DevError("Git author name and email are not configured.")
    if not changed_files(project):
        raise DevError("There are no changes to commit.")
    if all_changes:
        run(["git", "add", "-A"], project)
    run(["git", "commit", "-m", message], project)
    return run(["git", "rev-parse", "HEAD"], project).stdout.strip()


def _current_branch(project: Path) -> str:
    return run(["git", "branch", "--show-current"], project).stdout.strip()


def _branch_exists(project: Path, name: str) -> bool:
    return run(
        ["git", "show-ref", "--verify", "-q", f"refs/heads/{name}"],
        project, check=False,
    ).returncode == 0


def _git_net(project: Path, *args, check=True):
    """Git network command, using GitHub CLI's login for github.com HTTPS."""
    helper = []
    if which("gh"):
        key = "credential.https://github.com.helper"
        helper = ["-c", f"{key}=", "-c", f"{key}=!gh auth git-credential"]
    return run(["git", *helper, *args], project, check=check, timeout=600)


def _commit_files(project: Path, paths: list, message: str, report) -> bool:
    paths = [p for p in paths if run(
        ["git", "check-ignore", "-q", "--", p], project,
        check=False).returncode]
    changed = set(changed_files(project))
    paths = [p for p in paths if p in changed]
    if paths:
        report("Committing: " + ", ".join(paths))
        run(["git", "add", "--", *paths], project)
        run(["git", "commit", "-q", "-m", message], project)
    return bool(paths)


def start_branch(project: Path, name: str):
    if (
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", name)
        or run(["git", "check-ref-format", "--branch", name],
               check=False).returncode
    ):
        raise DevError("Invalid branch name.")
    if not has_commits(project):
        raise DevError("Create the initial commit before creating a branch.")
    if changed_files(project):
        raise DevError("Commit or stash your changes before creating a branch.")
    if _branch_exists(project, name):
        raise DevError(f"Branch '{name}' already exists.")

    previous = _current_branch(project)
    run(["git", "switch", "main"], project)
    if run(["git", "remote", "get-url", "origin"],
           project, check=False).returncode == 0:
        pulled = _git_net(
            project, "pull", "--ff-only", "origin", "main", check=False)
        if pulled.returncode and "diverg" in pulled.stderr.lower():
            run(["git", "switch", previous], project)
            raise DevError(
                "Local main and GitHub main have diverged; no branch was "
                "created.\n" + pulled.stderr.strip()
            )
    run(["git", "switch", "-c", name], project)
    return name


def push_current(project: Path):
    branch = _current_branch(project)
    if not branch or not has_commits(project):
        raise DevError("Commit something before pushing.")
    result = _git_net(project, "push", "-u", "origin", branch, check=False)
    if result.returncode:
        if "rejected" in result.stderr:
            raise DevError("GitHub has newer commits. Press Pull, then Push.")
        raise DevError(result.stderr.strip())
    return branch


def pull_current(project: Path):
    branch = _current_branch(project)
    result = _git_net(project, "pull", "--ff-only", "origin", branch,
                      check=False)
    if result.returncode:
        raise DevError("Could not pull without merging:\n"
                       + result.stderr.strip())
    return branch


def switch_branch(project: Path, name: str):
    result = run(["git", "switch", name], project, check=False)
    if result.returncode:
        raise DevError(result.stderr.strip())
    return name


def merge_branch(project: Path, delete_branch=True):
    """Merge the current branch into main, push, and optionally delete it."""
    branch = _current_branch(project)
    if not branch or branch == "main":
        raise DevError("Switch to the branch you want to merge first.")
    if changed_files(project):
        raise DevError("Commit your changes before merging.")
    online = run(["git", "remote", "get-url", "origin"],
                 project, check=False).returncode == 0
    run(["git", "switch", "main"], project)
    merged = False
    try:
        if online:
            _git_net(project, "pull", "--ff-only", "origin", "main")
        run(["git", "merge", "--no-ff", branch,
             "-m", f"Merge branch '{branch}'"], project)
        merged = True
        if online:
            _git_net(project, "push", "origin", "main")
    except DevError as exc:
        # Undo only what this function did, then return to the branch.
        if merged:
            run(["git", "reset", "--keep", "ORIG_HEAD"], project, check=False)
        else:
            run(["git", "merge", "--abort"], project, check=False)
        run(["git", "switch", branch], project, check=False)
        raise DevError(f"Merge was not completed.\n{exc}")
    if delete_branch:
        run(["git", "branch", "-d", branch], project)
        if online:
            _git_net(project, "push", "origin", "--delete", branch,
                     check=False)
    return branch
