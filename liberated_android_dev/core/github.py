from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import sys
import tarfile
import tempfile
import zipfile

from pathlib import Path
from typing import Optional

from .git_ops import (
    _branch_exists,
    _commit_files,
    _current_branch,
    _enclosing_repository,
    _git_net,
    _require_git,
    changed_files,
    detect_project,
    ensure_gitignore,
    files_for_first_commit,
    get_git_identity,
    git_commit,
    has_commits,
    init_git,
    merge_branch,
    start_branch,
)
from .process import (
    DEVICE_LOGIN_URL,
    DevError,
    KIT_MODES,
    LOCAL_BIN,
    VISIBILITIES,
    _download,
    _reporter,
    run,
    stream,
    which,
)
from .storage import save_project
from .workflow import workflow_state


def _gh(project: Optional[Path], *args, check=True):
    if not which("gh"):
        raise DevError("GitHub CLI (gh) is not installed. Use 'Sign in to "
                       "GitHub' to install it and sign in.")
    return run(["gh", *args], project, check=check, timeout=600,
               env={"GH_PROMPT_DISABLED": "1", "GH_HOST": "github.com"})


def install_gh(progress=None) -> str:
    """Install the official GitHub CLI release for this user (no root)."""
    report = _reporter(progress)
    machine = platform.machine().lower()
    arch = {"x86_64": "amd64", "amd64": "amd64",
            "aarch64": "arm64", "arm64": "arm64"}.get(machine)
    if not arch:
        raise DevError(f"No automatic GitHub CLI install for {machine}.")
    is_win = sys.platform.startswith("win")
    is_mac = sys.platform == "darwin"
    if not (is_win or is_mac or sys.platform.startswith("linux")):
        raise DevError(f"No automatic GitHub CLI install for {sys.platform}.")
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        report("Finding the latest GitHub CLI release…")
        _download("https://api.github.com/repos/cli/cli/releases/latest",
                  folder / "release.json")
        release = json.loads((folder / "release.json").read_text())
        assets = {a["name"]: a["browser_download_url"]
                  for a in release["assets"]}
        version = release["tag_name"].lstrip("v")
        if is_win:
            name = f"gh_{version}_windows_{arch}.zip"
            member_path = "bin/gh.exe"
            target_name = "gh.exe"
        elif is_mac:
            name = f"gh_{version}_macOS_{arch}.zip"
            member_path = f"gh_{version}_macOS_{arch}/bin/gh"
            target_name = "gh"
        else:
            name = f"gh_{version}_linux_{arch}.tar.gz"
            member_path = f"gh_{version}_linux_{arch}/bin/gh"
            target_name = "gh"
        sums = f"gh_{version}_checksums.txt"
        if name not in assets or sums not in assets:
            raise DevError("The expected GitHub CLI download was not found.")
        report(f"Downloading GitHub CLI {version}…")
        _download(assets[name], folder / name)
        _download(assets[sums], folder / sums)
        digest = hashlib.sha256((folder / name).read_bytes()).hexdigest()
        if f"{digest}  {name}" not in (folder / sums).read_text():
            raise DevError("GitHub CLI checksum verification failed.")
        LOCAL_BIN.mkdir(parents=True, exist_ok=True)
        partial = LOCAL_BIN / f"{target_name}.part"
        if name.endswith(".zip"):
            with zipfile.ZipFile(folder / name) as archive:
                with archive.open(member_path) as source, partial.open("wb") as out:
                    shutil.copyfileobj(source, out)
        else:
            with tarfile.open(folder / name) as archive:
                member = archive.getmember(member_path)
                with archive.extractfile(member) as source, partial.open("wb") as out:
                    shutil.copyfileobj(source, out)
        if not is_win:
            partial.chmod(0o755)
        partial.replace(LOCAL_BIN / target_name)
    return str(LOCAL_BIN / target_name)


def github_status() -> dict:
    status = {"installed": bool(which("gh")), "authenticated": False,
              "login": "", "workflow_scope": None, "orgs": [], "error": ""}
    if not status["installed"]:
        return status
    r = _gh(None, "api", "-i", "user", check=False)
    if r.returncode:
        status["error"] = (r.stderr or r.stdout).strip()
        return status
    headers, _, body = r.stdout.replace("\r\n", "\n").partition("\n\n")
    try:
        status["login"] = json.loads(body)["login"]
    except (ValueError, KeyError):
        status["error"] = "Unexpected response from GitHub."
        return status
    status["authenticated"] = True
    scopes = re.search(r"(?im)^x-oauth-scopes:[ \t]*(.*)$", headers)
    if scopes and scopes.group(1).strip():
        status["workflow_scope"] = "workflow" in scopes.group(1)
    orgs = _gh(None, "api", "user/orgs", "--jq", ".[].login", check=False)
    if not orgs.returncode:
        status["orgs"] = orgs.stdout.split()
    return status


def github_identity() -> tuple[str, str]:
    data = json.loads(_gh(None, "api", "user").stdout)
    login = data["login"]
    return (data.get("name") or login,
            f"{data['id']}+{login}@users.noreply.github.com")


def github_login(on_code, refresh=False, progress=None, scope="workflow"):
    """
    GitHub CLI's browser/device flow. on_code(code, url) receives the one-time
    code. The 'workflow' permission is requested because GitHub requires it
    to push files under .github/workflows.
    """
    if not which("gh"):
        raise DevError("GitHub CLI is not installed.")
    if refresh:
        args = ["gh", "auth", "refresh", "-h", "github.com", "-s", scope]
    else:
        args = ["gh", "auth", "login", "--hostname", "github.com",
                "--git-protocol", "https", "--web", "-s", "workflow"]

    def line(text):
        found = re.search(r"\b([0-9A-F]{4}-[0-9A-F]{4})\b", text)
        if found:
            on_code(found.group(1), DEVICE_LOGIN_URL)
        elif progress:
            progress(text)

    stream(args, on_line=line, timeout=960)


def validate_repository(owner: str, repo: str, visibility: str):
    owner, repo = owner.strip(), repo.strip()
    if repo.endswith(".git"):
        repo = repo[:-4]
    visibility = visibility.strip().lower()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", owner):
        raise DevError("Enter a valid GitHub username or organisation.")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", repo) or repo in (".", ".."):
        raise DevError("Repository names may use letters, numbers, . _ and -")
    if visibility not in VISIBILITIES:
        raise DevError("Choose private, public or internal visibility.")
    return owner, repo, visibility


def parse_github_remote(url: str) -> Optional[str]:
    m = re.match(
        r"(?:https://(?:[^/@]+@)?github\.com/|git@github\.com:|"
        r"ssh://git@github\.com/)([^/]+)/([^/]+?)(?:\.git)?/?$",
        url.strip(),
    )
    return f"{m.group(1)}/{m.group(2)}" if m else None


def check_repository(full_name: str) -> Optional[dict]:
    """Return repository details, or None only if GitHub says it is absent."""
    r = _gh(None, "repo", "view", full_name, "--json",
            "nameWithOwner,url,visibility,isEmpty,viewerPermission", check=False)
    if r.returncode == 0:
        return json.loads(r.stdout)
    if "Could not resolve to a Repository" in r.stderr:
        return None
    raise DevError(f"Could not check {full_name}:\n{r.stderr.strip()}")


def repository_is_public(project: Path) -> bool:
    repo = parse_github_remote(run(
        ["git", "remote", "get-url", "origin"], project, check=False).stdout)
    if not repo or not which("gh"):
        return False
    r = _gh(None, "api", f"repos/{repo}", "--jq", ".private", check=False)
    return r.stdout.strip() == "false"


def parse_template(value: str) -> str:
    """Accept 'owner/repo' or a GitHub address; '' means no template."""
    value = value.strip().rstrip("/")
    if not value:
        return ""
    full = parse_github_remote(value) or re.sub(r"\.git$", "", value)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+", full):
        raise DevError("Enter the template as owner/repository.")
    return full


def _fetch_template(template: str, folder: Path) -> Path:
    target = folder / "kit"
    url = f"https://github.com/{parse_template(template)}.git"
    try:
        _git_net(folder, "clone", "--quiet", "--depth", "1", url, target)
    except DevError as exc:
        raise DevError(f"Could not download the template {template}. Check "
                       f"the name and your access.\n{exc}")
    return target


def _apply_template(project: Path, source: Path) -> tuple[list, list]:
    """Copy template files that the project lacks. Never overwrites."""
    added, skipped = [], []
    for item in sorted(source.rglob("*")):
        relative = item.relative_to(source)
        if relative.parts[0] == ".git" or item.is_dir():
            continue
        name = relative.as_posix()
        target = project / relative
        # Workflows are left out: they could start builds on every push.
        inside = project.resolve() in target.resolve().parents
        if (item.is_symlink() or name.startswith(".github/workflows/")
                or target.exists() or target.is_symlink() or not inside
                or any(p.is_file() for p in target.parents)):
            skipped.append(name)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, target)
        added.append(name)
    return added, skipped


def add_agent_kit(project: Path, template: str, mode: str = "branch",
                  progress=None) -> dict:
    """
    Add the template's files to an existing project on a new branch.
    mode: 'branch' (stay there), 'merge' (merge into main and delete the
    branch) or 'merge-keep' (merge and keep it).
    """
    report = _reporter(progress)
    if mode not in KIT_MODES or not parse_template(template):
        raise DevError("Choose an agent kit template and what to do with it.")
    if not has_commits(project):
        raise DevError("Commit the project first, or add the kit when "
                       "publishing.")
    if changed_files(project):
        raise DevError("Commit or stash your changes first.")
    if not all(get_git_identity(project)):
        raise DevError("Git author name and email are not configured.")
    online = run(["git", "remote", "get-url", "origin"],
                 project, check=False).returncode == 0
    previous = _current_branch(project)

    with tempfile.TemporaryDirectory() as folder:
        report(f"Downloading {template}…")
        source = _fetch_template(template, Path(folder))
        name, number = "agent-kit", 2
        while _branch_exists(project, name):
            name, number = f"agent-kit-{number}", number + 1
        start_branch(project, name)
        added = []
        try:
            added, skipped = _apply_template(project, source)
            if skipped:
                report("Kept your own / left out: " + ", ".join(skipped))
            committed = _commit_files(project, added, "Add agent kit", report)
        except (DevError, OSError):
            for path in added:
                (project / path).unlink(missing_ok=True)
            run(["git", "switch", previous], project, check=False)
            run(["git", "branch", "-d", name], project, check=False)
            raise

    if not committed:
        run(["git", "switch", previous], project)
        run(["git", "branch", "-d", name], project)
        report("The project already has every file in the kit.")
        return {"branch": None, "added": []}
    if online and mode != "merge":
        _git_net(project, "push", "-u", "origin", name)
    if mode != "branch":
        merge_branch(project, delete_branch=mode == "merge")
    return {"branch": name, "added": added}


def publish_plan(project: Path, owner: str, repo: str, visibility: str) -> dict:
    """Inspect local and GitHub state. Changes nothing in the project files."""
    owner, repo, visibility = validate_repository(owner, repo, visibility)
    detect_project(project)
    _require_git()
    status = github_status()
    if not status["authenticated"]:
        raise DevError(status["error"] or "Sign in to GitHub first.")

    full_name = f"{owner}/{repo}"
    blockers, warnings, actions = [], [], []
    is_git = (project / ".git").exists()
    commits = has_commits(project)
    origin, source = "", "main"

    if not is_git:
        parent = _enclosing_repository(project)
        if parent:
            blockers.append(f"The project is inside another repository: {parent}")
        actions.append("Initialise a local Git repository (branch main)")
    else:
        origin = run(["git", "remote", "get-url", "origin"],
                     project, check=False).stdout.strip()
        if (project / ".git/MERGE_HEAD").exists():
            blockers.append("A merge is in progress. Finish or abort it first.")

    workflow = workflow_state(project)
    setup, other = [], []
    if commits:
        managed = {".gitignore"}
        for path in changed_files(project):
            (setup if path in managed else other).append(path)
        if other:
            blockers.append(
                "Uncommitted changes must be reviewed and committed (use "
                "'Commit changes') or stashed before publishing:\n  "
                + "\n  ".join(other[:20])
            )
        current = _current_branch(project)
        if _branch_exists(project, "main"):
            if current != "main":
                actions.append("Switch to the main branch")
        else:
            source = "master" if _branch_exists(project, "master") else current
            if source:
                actions.append(f"Rename branch '{source}' to 'main'")
            else:
                blockers.append("The repository is in a detached HEAD state.")
        if run(["git", "ls-files", "local.properties"], project).stdout.strip():
            warnings.append("local.properties is tracked by Git and will be "
                            "published. It normally should not be.")

    account = _gh(None, "api", f"users/{owner}", "--jq", ".type", check=False)
    if account.returncode:
        blockers.append(f"GitHub account '{owner}' was not found or is not "
                        "accessible.")
    elif visibility == "internal" and account.stdout.strip() != "Organization":
        blockers.append("Internal visibility is only available for eligible "
                        "organisations.")

    remote = check_repository(full_name)
    if remote:
        if remote.get("viewerPermission") not in ("ADMIN", "MAINTAIN", "WRITE"):
            blockers.append("You do not have permission to push to this "
                            "repository.")
        if remote.get("visibility", "").lower() != visibility:
            warnings.append(
                f"The repository already exists and stays "
                f"{remote.get('visibility', '').lower()}.")
        if not remote.get("isEmpty"):
            url = f"https://github.com/{full_name}.git"
            refs = _git_net(project, "ls-remote", "--heads", url).stdout \
                if is_git else ""
            compatible = False
            if commits and "refs/heads/main" in refs and source:
                _git_net(project, "fetch", "--no-tags", url, "main")
                compatible = run(
                    ["git", "merge-base", "--is-ancestor", "FETCH_HEAD", source],
                    project, check=False).returncode == 0
            if not compatible:
                blockers.append(
                    "The GitHub repository already contains history that is "
                    "not part of this project. Nothing will be overwritten; "
                    "choose another repository name.")
        actions.append(f"Connect to the existing repository {full_name}")
    else:
        actions.append(f"Create the {visibility} repository {full_name}")

    other_remote = bool(origin) and (
        (parse_github_remote(origin) or "").lower() != full_name.lower())
    if other_remote:
        actions.append("Replace the 'origin' remote (the old URL is kept as "
                       "'previous-origin')")
    elif not origin:
        actions.append("Add the 'origin' remote")

    preview = []
    if not commits and not blockers:
        preview = files_for_first_commit(project)
        actions.append(f"Create the initial commit ({len(preview)} existing "
                       "files, plus .gitignore)")
    elif commits:
        actions.append("If needed, commit only the updated .gitignore")
    actions.append("Push main to GitHub")

    secrets = [p for p in preview if re.search(
        r"(?i)(secret|token|credential|\.pem$|\.p12$)", p)]
    if secrets:
        warnings.append("Check these possibly sensitive files: "
                        + ", ".join(secrets[:10]))

    return {
        "full_name": full_name, "owner": owner, "repo": repo,
        "visibility": visibility, "account": status["login"],
        "exists": bool(remote), "origin": origin,
        "needs_replace_remote": other_remote,
        "has_commits": commits, "source_branch": source,
        "setup_changes": setup, "workflow_state": workflow,
        "workflow_scope": status["workflow_scope"],
        "needs_identity": not all(get_git_identity(project)),
        "files_preview": preview, "actions": actions,
        "warnings": warnings, "blockers": blockers,
    }


def publish_project(
    project: Path, owner: str, repo: str, visibility: str, *,
    connect_existing=False, replace_remote=False, confirm_commit=False,
    progress=None, template="",
) -> dict:
    """Publish safely. Every risky step requires an explicit consent flag."""
    report = _reporter(progress)
    report("Checking local and GitHub state…")
    plan = publish_plan(project, owner, repo, visibility)
    full_name = plan["full_name"]

    if plan["blockers"]:
        raise DevError("\n\n".join(plan["blockers"]))
    if plan["workflow_scope"] is False:
        raise DevError("Your GitHub login lacks the 'workflow' permission. "
                       "Press 'Sign in to GitHub' to grant it, then retry.")
    if plan["exists"] and not connect_existing:
        raise DevError(f"{full_name} already exists; confirm connecting to it.")
    if plan["needs_replace_remote"] and not replace_remote:
        raise DevError("Replacing the existing 'origin' needs your consent.")
    if not confirm_commit:
        raise DevError("Publishing needs your consent to create commits.")
    if plan["needs_identity"]:
        raise DevError("Git author name and email are not configured.")

    with tempfile.TemporaryDirectory() as folder:
        # Download first, so a failure leaves the project untouched.
        kit = None
        if template:
            report(f"Downloading {template}…")
            kit = _fetch_template(template, Path(folder))

        commits = plan["has_commits"]
        if not commits:
            init_git(project)
        else:
            source = plan["source_branch"]
            if source != "main":
                run(["git", "branch", "-m", source, "main"], project)
            if _current_branch(project) != "main":
                run(["git", "switch", "main"], project)
            ensure_gitignore(project)

        added = []
        if kit:
            added, skipped = _apply_template(project, kit)
            report(f"Added {len(added)} agent kit file(s).")
            if skipped:
                report("Kept your own / left out: " + ", ".join(skipped))

        if not commits:
            # HEAD may be unborn on another branch name in an empty repo.
            run(["git", "symbolic-ref", "HEAD", "refs/heads/main"], project)
            report("Creating the initial commit…")
            git_commit(project, "Initial commit")
        else:
            _commit_files(project, [".gitignore", *added],
                          "Add agent kit" if added else "Update .gitignore",
                          report)

    if not plan["exists"]:
        report(f"Creating {full_name} on GitHub…")
        _gh(None, "repo", "create", full_name, f"--{plan['visibility']}")

    url = f"https://github.com/{full_name}.git"
    if not plan["origin"]:
        run(["git", "remote", "add", "origin", url], project)
    elif plan["needs_replace_remote"]:
        if run(["git", "remote", "get-url", "previous-origin"],
               project, check=False).returncode:
            run(["git", "remote", "add", "previous-origin", plan["origin"]],
                project)
        else:
            report(f"Previous origin was: {plan['origin']}")
        run(["git", "remote", "set-url", "origin", url], project)

    report("Pushing main to GitHub…")
    _git_net(project, "push", "-u", "origin", "main")

    web = f"https://github.com/{full_name}"
    save_project(project, github={
        "owner": plan["owner"], "repo": plan["repo"],
        "visibility": plan["visibility"]})
    return {"url": web, "full_name": full_name}
