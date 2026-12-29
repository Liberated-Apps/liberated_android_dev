from __future__ import annotations

import os
import re
import signal
import sys

from pathlib import Path
from typing import Optional


def _describe(comm: str, command: str) -> Optional[str]:
    if comm == "adb":
        return "ADB server"
    # Only Java processes: an editor or shell may merely mention these names,
    # and "Stop now" must never end one of those.
    if comm != "java":
        return None
    if "GradleDaemon" in command:
        return "Gradle daemon (Java)"
    if "KotlinCompileDaemon" in command:
        return "Kotlin daemon (Java)"
    if "GradleWorkerMain" in command:
        return "Gradle worker (Java)"
    if "GradleWrapperMain" in command or "gradle-wrapper" in command:
        return "Gradle launcher (Java)"
    return None


def process_snapshot() -> list[dict]:
    """
    This app, everything it started, and Gradle/Kotlin daemons and ADB
    servers of this user (they detach from whatever started them).
    """
    if not sys.platform.startswith("linux") or not Path("/proc").is_dir():
        return []
    table = {}
    hertz = os.sysconf("SC_CLK_TCK")
    page = os.sysconf("SC_PAGE_SIZE")
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != os.getuid():
                continue
            stat = Path(entry.path, "stat").read_text()
            command = Path(entry.path, "cmdline").read_bytes().replace(
                b"\0", b" ").decode(errors="replace")
        except OSError:
            continue
        comm = stat[stat.index("(") + 1:stat.rindex(")")]
        fields = stat[stat.rindex(")") + 2:].split()
        table[int(entry.name)] = {
            "pid": int(entry.name), "parent": int(fields[1]), "comm": comm,
            "command": command,
            "seconds": (int(fields[11]) + int(fields[12])) / hertz,
            "bytes": int(fields[21]) * page,
        }

    own = {os.getpid()}
    parent = os.getppid()
    if (getattr(sys, "frozen", False) and parent in table
            and table[parent]["comm"] == table.get(os.getpid(), {}).get("comm")):
        own.add(parent)          # the PyInstaller launcher process
    family = set(own)
    grown = True
    while grown:
        children = {p for p, v in table.items() if v["parent"] in family}
        grown = not children <= family
        family |= children

    found = []
    for pid, item in table.items():
        name = _describe(item["comm"], item["command"])
        if pid in own:
            name = "This app"
        elif pid in family:
            name = name or item["comm"]
        if name:
            found.append({"pid": pid, "name": name,
                          "seconds": item["seconds"], "bytes": item["bytes"]})
    return found


def total_memory() -> int:
    meminfo = Path("/proc/meminfo")
    if not meminfo.is_file():
        return 0
    m = re.search(r"MemTotal:\s+(\d+)", meminfo.read_text())
    return int(m.group(1)) * 1024 if m else 0


def daemon_pids() -> list[int]:
    return [p["pid"] for p in process_snapshot()
            if p["name"] in ("Gradle daemon (Java)", "Kotlin daemon (Java)")]


def kill_daemons() -> int:
    """Stop every Gradle and Kotlin daemon this user is running."""
    pids = daemon_pids()
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    return len(pids)
