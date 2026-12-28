from __future__ import annotations

import calendar
import json
import time

from pathlib import Path

from .github import _gh, parse_github_remote
from .process import DevError, PLAN_MINUTES, UsagePermission, run
from .storage import preference, project_settings, save_project


def actions_usage(owner: str) -> dict:
    """
    Minutes GitHub has recorded this month. GitHub reports no balance, so
    "remaining" is the plan's included minutes (or the user's figure) less use.
    """
    kind = _gh(None, "api", f"users/{owner}", "--jq", ".type").stdout.strip()
    organisation = kind == "Organization"
    root = "organizations" if organisation else "users"
    now = time.gmtime()
    r = _gh(None, "api", "-H", "X-GitHub-Api-Version: 2026-03-10",
            f"{root}/{owner}/settings/billing/usage/summary"
            f"?year={now.tm_year}&month={now.tm_mon}&product=Actions",
            check=False)
    if r.returncode:
        raise UsagePermission(
            f"GitHub did not allow reading usage for {owner}.")
    used = sum(
        float(item.get("grossQuantity", 0))
        for item in json.loads(r.stdout).get("usageItems", [])
        if item.get("product", "").lower() == "actions"
        and item.get("unitType", "").lower().startswith("minute"))
    allowance = preference("allowance", {}).get(owner)
    if not allowance:
        path = f"orgs/{owner}" if organisation else f"users/{owner}"
        plan = _gh(None, "api", path, "--jq", ".plan.name // empty",
                   check=False)
        allowance = PLAN_MINUTES.get(plan.stdout.strip().lower())
    return {"owner": owner, "organisation": organisation, "used": used,
            "allowance": allowance}


def usage_summary(usage: dict) -> str:
    text = (f"{usage['owner']}: {usage['used']:.0f} Actions minutes recorded "
            "this month (GitHub's figures can lag).")
    if usage["allowance"]:
        left = max(usage["allowance"] - usage["used"], 0)
        text += (f" About {left:.0f} of {usage['allowance']} included minutes "
                 "left (estimate).")
    else:
        text += " Set your included minutes under 'Usage…' to see what is left."
    return text


def _seconds_between(start, end) -> int:
    try:
        first, last = (calendar.timegm(time.strptime(
            x[:19], "%Y-%m-%dT%H:%M:%S")) for x in (start, end))
    except (TypeError, ValueError):
        return 0
    return max(last - first, 0)


def _report_cloud_cost(project: Path, repo: str, run_id: str, report):
    """Step timings and minutes used. Informative only; never fails a build."""
    try:
        jobs = json.loads(_gh(
            project, "api", f"repos/{repo}/actions/runs/{run_id}/jobs"
        ).stdout)["jobs"]
        billed = 0
        report("Time spent on GitHub:")
        for job in jobs:
            queued = _seconds_between(job.get("created_at"),
                                      job.get("started_at"))
            report(f"   waiting for a machine: {queued} s")
            for step in job.get("steps", []):
                spent = _seconds_between(step.get("started_at"),
                                         step.get("completed_at"))
                if spent:
                    report(f"   {step['name']}: {spent} s")
            spent = _seconds_between(job.get("started_at"),
                                     job.get("completed_at"))
            billed += -(-spent // 60)
        save_project(project, last_cloud_minutes=billed)
        private = _gh(project, "api", f"repos/{repo}", "--jq",
                      ".private").stdout.strip() == "true"
        if not private:
            report(f"About {billed} runner minute(s). Public repository: free, "
                   "and not taken from your included minutes.")
            return
        report(f"This build used about {billed} of your Actions minute(s).")
        report(usage_summary(actions_usage(repo.split("/")[0])))
    except UsagePermission as exc:
        report(f"{exc} Extra permission is needed (app: click the usage line "
               "under the build button; CLI: 'usage --grant').")
    except (DevError, ValueError, KeyError) as exc:
        report(f"Usage details unavailable: {exc}")


def cloud_usage(project: Path) -> dict:
    """What a cloud build of this project costs. Never raises for lookups."""
    info = {"public": False, "usage": None, "problem": "", "owner": "",
            "last_minutes": project_settings(project).get("last_cloud_minutes")}
    try:
        origin = run(["git", "remote", "get-url", "origin"], project,
                     check=False).stdout
        repo = parse_github_remote(origin)
        if not repo:
            info["problem"] = "No GitHub repository is connected."
            return info
        info["owner"] = repo.split("/")[0]
        private = _gh(None, "api", f"repos/{repo}", "--jq", ".private").stdout
        if private.strip() == "false":
            info["public"] = True
        else:
            info["usage"] = actions_usage(info["owner"])
    except (DevError, ValueError) as exc:
        info["problem"] = str(exc)
    return info


def usage_line(info: dict) -> str:
    usage = info["usage"]
    if info["public"]:
        text = "Public repository: cloud builds are free"
    elif not usage:
        text = "Monthly usage not available"
    elif usage["allowance"]:
        left = max(usage["allowance"] - usage["used"], 0)
        text = (f"This month: {usage['used']:.0f} of {usage['allowance']:,} "
                f"min used, about {left:,.0f} left")
    else:
        text = f"This month: {usage['used']:.0f} min used"
    last = info["last_minutes"]
    return text + (f" · last build: {last} min" if last is not None
                   else " · no earlier build recorded")
