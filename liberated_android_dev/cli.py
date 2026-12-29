import argparse
import sys

from pathlib import Path
from . import __version__, core


def _say(message):
    print(message, flush=True)


def _confirm(question, assume_yes=False):
    """Ask before anything that costs money or changes things."""
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        raise core.DevError(f"{question} Use --yes to confirm when not "
                            "running in a terminal.")
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def _open(target):
    core.open_external(target)


def _login(scope="workflow", refresh=False):
    def on_code(code, url):
        _say(f"Open {url} and enter the code: {code}")
        _open(url)

    core.github_login(on_code, refresh=refresh, progress=_say, scope=scope)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="liberated-android-dev-cli",
        description="Liberated Android Dev: create, build, test and save "
                    "Android apps.",
    )
    parser.add_argument("--version", "-V", action="version",
                        version=f"%(prog)s {__version__}")
    parser.add_argument("--project", "-p", default=".",
                        help="Android project root folder (default: here)")
    sub = parser.add_subparsers(dest="command", metavar="command")

    def add(name, help_text):
        return sub.add_parser(name, help=help_text, description=help_text)

    add("check-env", "Check the development tools")
    create = add("create", "Create a new app that shows 'Hello Android'")
    create.add_argument("--name", required=True)
    create.add_argument("--application-id", required=True)
    create.add_argument("--min-sdk", type=int, default=26, help="23 or newer")
    create.add_argument("--output", required=True, help="New or empty folder")
    config = add("config", "Show or change settings")
    config.add_argument("--projects-folder")
    config.add_argument("--template", help="Agent kit: owner/repository")
    config.add_argument("--sdk", help="SDK folder; empty string for automatic")
    kit = add("kit", "Add the agent kit to the project on a new branch")
    kit.add_argument("--mode", choices=core.KIT_MODES, default="branch")
    kit.add_argument("--yes", "-y", action="store_true")
    sdk = add("sdk", "Choose the Android SDK folder")
    sdk.add_argument("path")
    add("detect", "Check that the folder is an Android project")
    code = add("code", "Open the folder containing your Kotlin files")
    code.add_argument("--print", action="store_true", dest="only_print",
                      help="Only print the path, e.g. cd \"$(liberated-android-dev-cli "
                           "code --print)\"")

    build = add("build", "Build an APK (release-signed if keystore configured, else debug)")
    build.add_argument("--mode", choices=["local", "cloud"], default="cloud")
    build.add_argument("--keep-gradle", type=int, metavar="MINUTES",
                       help="Keep Gradle running for faster rebuilds "
                            "(local builds; default: the app's setting)")
    build.add_argument("--yes", "-y", action="store_true",
                       help="Do not ask before a cloud build")
    install = add("install", "Install and open the latest APK on your phone")
    install.add_argument("--reinstall", action="store_true",
                         help="Uninstall first (erases the app's phone data)")
    install.add_argument("--device", "-d",
                         help="Target device serial when multiple are connected")
    add("devices", "List connected Android devices (ADB)")
    logcat = add("logcat", "Show recent app logs from a connected device")
    logcat.add_argument("--device", "-d", help="Target device serial")
    logcat.add_argument("--lines", "-n", type=int, default=200,
                        help="Maximum number of log lines (default: 200)")
    test = add("test", "Run local debug unit tests (:app:testDebugUnitTest)")
    test.add_argument("--keep-gradle", type=int, metavar="MINUTES",
                      help="Keep Gradle running for faster reruns")
    lint = add("lint", "Run Android Lint (:app:lintDebug)")
    lint.add_argument("--keep-gradle", type=int, metavar="MINUTES",
                      help="Keep Gradle running for faster reruns")
    usage = add("usage", "Show GitHub Actions usage and the last build")
    usage.add_argument("--grant", action="store_true",
                       help="Grant the GitHub 'user' permission needed to read "
                            "usage (it also allows editing your profile)")
    add("stop-daemons", "Stop all your Gradle and Kotlin daemons")

    add("login", "Sign in to GitHub")
    publish = add("publish", "Create or connect a GitHub repository and push")
    publish.add_argument("--owner", required=True, help="User or organisation")
    publish.add_argument("--repo", required=True)
    publish.add_argument("--visibility", default="private",
                         choices=core.VISIBILITIES)
    publish.add_argument("--replace-remote", action="store_true",
                         help="Allow replacing an existing 'origin'")
    publish.add_argument("--agent-kit", action="store_true",
                         help="Add the files of the configured template")
    publish.add_argument("--yes", "-y", action="store_true")

    add("init", "Start version control (Git) for the project")
    add("status", "Show Git status")
    diff = add("diff", "Show uncommitted Git diff")
    diff.add_argument("path", nargs="?", help="Optional single file path")
    log = add("log", "Show recent Git commits")
    log.add_argument("-n", "--limit", type=int, default=20)
    commit = add("commit", "Commit all project changes")
    commit.add_argument("-m", "--message", required=True)
    commit.add_argument("--push", action="store_true", help="Also push")
    add("push", "Push the current branch")
    add("pull", "Pull the current branch (fast-forward only)")
    start = add("start", "Create a branch")
    start.add_argument("name")
    switch = add("switch", "Switch to a branch")
    switch.add_argument("name")
    merge = add("merge", "Merge the current branch into main and push")
    merge.add_argument("--keep-branch", action="store_true",
                       help="Do not delete the branch afterwards")

    add("desktop", "Add the desktop app to your application menu (Linux)")
    return parser


def _check_env():
    report = core.check_android_environment()
    for item in report["checks"]:
        mark = "OK" if item["ok"] else (
            "MISSING" if item["required"] else "OPTIONAL")
        _say(f"[{mark}] {item['name']}\n       {item['detail']}")
    _say("\nReady to create apps." if report["ready"]
         else "\nThe Android CLI is required.")
    return 0 if report["ready"] else 2


def _template():
    template = core.preference("agent_template", "")
    if not template:
        raise core.DevError("No template set. Use 'config --template "
                            "owner/repository'.")
    return template


def _config(args):
    if args.template is not None:
        core.set_preference("agent_template",
                            core.parse_template(args.template))
    if args.projects_folder is not None:
        core.set_projects_folder(args.projects_folder)
    if args.sdk is not None:
        if args.sdk:
            core.set_sdk_path(args.sdk)
        else:
            core.clear_sdk_path()
    for label, key, empty in (
            ("SDK folder", "sdk_path", "automatic"),
            ("Projects folder", "projects_folder", "not set"),
            ("Agent kit", "agent_template", "not set")):
        _say(f"{label}: {core.preference(key, '') or empty}")
    return 0


def _publish(project, args):
    if not core.github_status()["authenticated"]:
        raise core.DevError("Run 'liberated-android-dev-cli login' first.")
    target = (args.owner, args.repo, args.visibility)
    plan = core.publish_plan(project, *target)
    if plan["blockers"]:
        raise core.DevError("\n".join(plan["blockers"]))
    if plan["needs_identity"]:
        name, email = core.github_identity()
        if not _confirm(f"Set the Git author to {name} <{email}>?", args.yes):
            return 1
        core.set_git_identity(project, name, email)
        plan = core.publish_plan(project, *target)

    for action in plan["actions"]:
        _say(f"- {action}")
    for path in plan["files_preview"][:30]:
        _say(f"    {path}")
    for warning in plan["warnings"]:
        _say(f"WARNING: {warning}")
    if plan["needs_replace_remote"] and not args.replace_remote:
        raise core.DevError(f"origin is {plan['origin']}. Add "
                            "--replace-remote to replace it.")
    template = ""
    if args.agent_kit:
        template = _template()
        note = ("" if args.visibility == "private"
                else f" (its files become {args.visibility}!)")
        _say(f"- Add the agent kit from {template}{note}")
    if not _confirm("Publish?", args.yes):
        return 1
    result = core.publish_project(
        project, *target, confirm_commit=True,
        connect_existing=plan["exists"],
        replace_remote=args.replace_remote, progress=_say,
        template=template)
    _say(f"Published: {result['url']}")
    return 0


def _build(project, args):
    if args.mode == "cloud":
        info = core.cloud_usage(project)
        _say(core.usage_line(info))
        if not _confirm("Start a cloud build?", args.yes):
            return 1
        _say(f"APK: {core.cloud_build(project, _say)}")
        return 0

    missing = core.missing_local_components(project)
    if missing:
        _say("Not installed: " + ", ".join(missing))
    keep = args.keep_gradle
    if keep is None:
        keep = core.preference("gradle_keep_minutes", 0)
    keep = max(0, min(int(keep), 240))
    _say(f"APK: {core.local_build(project, keep_minutes=keep)}")
    if keep:
        _say(f"Gradle stays for {keep} idle minute(s). "
             "Stop it with 'liberated-android-dev-cli stop-daemons'.")
    return 0


def _install(project, args):
    try:
        while True:
            try:
                package = core.install_apk(
                    project, reinstall=args.reinstall, serial=args.device
                )
                _say(f"Installed and opened: {package}")
                return 0
            except core.DeviceUnauthorized as exc:
                if not sys.stdin.isatty():
                    raise
                input(f"{exc}\nPress Enter to retry, or Ctrl+C to stop. ")
            except core.SignatureMismatch as exc:
                raise core.DevError(f"{exc} Use 'install --reinstall' (this "
                                    "erases the app's data on the phone).")
    finally:
        core.stop_adb(project)


def _keep_minutes(args) -> int:
    keep = getattr(args, "keep_gradle", None)
    if keep is None:
        keep = core.preference("gradle_keep_minutes", 0)
    return max(0, min(int(keep), 240))


def _run(args, parser):
    command = args.command
    if command is None:
        parser.print_help()
        return 0
    if command == "config":
        return _config(args)
    if command == "check-env":
        return _check_env()
    if command == "create":
        result = core.create_android_project(
            name=args.name, application_id=args.application_id,
            min_sdk=args.min_sdk, destination=args.output, progress=_say)
        _say(f"Project: {result['path']}")
        for warning in result.get("warnings", []):
            _say(f"WARNING: {warning}")
        return 0
    if command == "sdk":
        _say(f"Android SDK folder: {core.set_sdk_path(args.path)}")
        return 0
    if command == "login":
        status = core.github_status()
        if not status["installed"]:
            if not _confirm("Install GitHub CLI into ~/.local/bin?"):
                return 1
            core.install_gh(_say)
            status = core.github_status()
        if status["authenticated"] and status["workflow_scope"] is not False:
            _say(f"Already signed in as {status['login']}.")
        else:
            _login(refresh=status["authenticated"])
        return 0
    if command == "stop-daemons":
        _say(f"Asked {core.kill_daemons()} daemon(s) to stop.")
        return 0
    if command == "desktop":
        _say(f"Added: {core.install_desktop_entry()}")
        return 0
    if command == "devices":
        found = core.list_adb_devices()
        if not found:
            _say("No Android devices connected.")
        for dev in found:
            model = f" ({dev['model']})" if dev["model"] else ""
            _say(f"{dev['serial']}\t{dev['state']}{model}")
        return 0

    project = Path(args.project).expanduser().resolve()
    details = core.detect_project(project)

    if command == "detect":
        for key, value in details.items():
            _say(f"{key}: {value}")
    elif command == "code":
        folder = core.source_folder(project)
        _say(str(folder))
        if not args.only_print:
            _open(folder)
    elif command == "build":
        return _build(project, args)
    elif command == "test":
        core.run_tests(project, keep_minutes=_keep_minutes(args))
        _say("Unit tests passed.")
    elif command == "lint":
        core.run_lint(project, keep_minutes=_keep_minutes(args))
        _say("Lint completed.")
    elif command == "install":
        return _install(project, args)
    elif command == "logcat":
        _say(core.read_app_logs(project, serial=args.device, lines=args.lines))
    elif command == "usage":
        if args.grant:
            _login(scope="user", refresh=True)
        info = core.cloud_usage(project)
        _say(core.usage_line(info))
        if info["problem"]:
            _say(info["problem"])
    elif command == "kit":
        template = _template()
        public = core.repository_is_public(project)
        if public and not _confirm("This repository is PUBLIC. Publish the "
                                   "kit's files in it?", args.yes):
            return 1
        result = core.add_agent_kit(project, template, args.mode, _say)
        _say(f"Added {len(result['added'])} file(s).")
    elif command == "publish":
        return _publish(project, args)
    elif command == "init":
        core.init_git(project)
        _say("Git is ready.")
    elif command == "status":
        _say(core.git_status(project))
    elif command == "diff":
        _say(core.git_diff(project, args.path))
    elif command == "log":
        commits = core.git_log(project, limit=args.limit)
        if not commits:
            _say("No commits yet.")
        for c in commits:
            _say(f"{c['hash']}  {c['date']}  {c['author']}: {c['subject']}")
    elif command == "commit":
        _say(core.git_status(project))
        _say(f"Committed: {core.git_commit(project, args.message)}")
        if args.push:
            _say(f"Pushed: {core.push_current(project)}")
    elif command == "push":
        _say(f"Pushed: {core.push_current(project)}")
    elif command == "pull":
        _say(f"Pulled: {core.pull_current(project)}")
    elif command == "start":
        _say(f"Created branch: {core.start_branch(project, args.name)}")
    elif command == "switch":
        _say(f"Now on: {core.switch_branch(project, args.name)}")
    elif command == "merge":
        branch = core.merge_branch(project,
                                   delete_branch=not args.keep_branch)
        _say(f"Merged into main: {branch}")
    return 0


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    core.reset_cancel()
    try:
        return _run(args, parser)
    except core.DevError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())

