"""One daily operating-system schedule per project and saved agent."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from .agent_config import prepare_feedback, run_succeeded, valid_name
from .access_review import fingerprint, review
from .common import UserError, digest, is_link, load_config, lock, now, read_text, state_dir, user_config_dir, write_json
from .dashboard_teams import read_team_config
from .dashboard_windows import windows_request
from .project import redact
from .runner import execute_run
from .trust import require_trust
from .retention import prune

_IDENT = re.compile(r"[0-9a-f]{32}")
_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")

# Only the fixed operations below enter PowerShell code. All input uses JSON on stdin.
_SCHEDULER = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$job = [Console]::In.ReadToEnd() | ConvertFrom-Json
$identity = @{ TaskName = $job.name; TaskPath = '\' }
switch ($job.action) {
    'save' {
        $who = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
        $principal = New-ScheduledTaskPrincipal -UserId $who -LogonType Interactive -RunLevel Limited
        $action = New-ScheduledTaskAction -Execute $job.exe -Argument $job.arguments -WorkingDirectory $job.cwd
        $start = [DateTime]::Today.Add([TimeSpan]::ParseExact($job.time, 'hh\:mm', [Globalization.CultureInfo]::InvariantCulture))
        $trigger = New-ScheduledTaskTrigger -Daily -At $start
        $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 25) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -Disable:([bool]$job.paused)
        Register-ScheduledTask @identity -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
    }
    'run' { Start-ScheduledTask @identity }
    'pause' { Disable-ScheduledTask @identity | Out-Null }
    'resume' { Enable-ScheduledTask @identity | Out-Null }
    'remove' { Unregister-ScheduledTask @identity -Confirm:$false }
    'status' {
        $task = Get-ScheduledTask -TaskPath '\' | Where-Object TaskName -eq $job.name
        if ($null -eq $task) { 'null'; break }
        $info = Get-ScheduledTaskInfo -InputObject $task
        @{
            state = [string]$task.State
            paused = -not $task.Settings.Enabled
            next_run = if ($info.NextRunTime.Year -gt 2000) { $info.NextRunTime.ToString('o') } else { $null }
            last_run = if ($info.LastRunTime.Year -gt 2000) { $info.LastRunTime.ToString('o') } else { $null }
            last_code = if ($info.LastRunTime.Year -gt 2000) { $info.LastTaskResult } else { $null }
        } | ConvertTo-Json -Compress
    }
    default { throw 'Invalid Glass schedule action.' }
}
"""


def available():
    if sys.platform.startswith("linux"):
        from .scheduled_task_linux import available as linux_available
        return linux_available()
    return sys.platform == "win32"


def task_id(directory, root, agent):
    identity = [os.path.normcase(str(path)) for path in (directory, root)]
    return digest(json.dumps([*identity, agent]))[:32]


def job_path(directory, ident, suffix=".json"):
    if not isinstance(ident, str) or not _IDENT.fullmatch(ident):
        raise UserError("Invalid scheduled task ID.")
    if is_link(directory) or is_link(path := directory / (ident + suffix)):
        raise UserError("Schedule storage must not use symbolic links.")
    return path


def read_job(path):
    if not path.exists():
        return None
    if path.stat().st_size > 128 * 1024 or not path.is_file():
        raise UserError("Invalid Glass schedule file.")
    return json.loads(read_text(path))


def job_digest(job):
    return digest(json.dumps(job, sort_keys=True))


def task_request(ident, action, **fields):
    if sys.platform.startswith("linux"):
        from .scheduled_task_linux import task_request as linux_request
        return linux_request(ident, action, **fields)
    payload = {"name": "Glass-" + ident, "action": action, **fields}
    result = windows_request(_SCHEDULER, payload, "Windows Task Scheduler")
    return json.loads(result) if action == "status" else None


def schedule(root, agent, action="status", body=None):
    if not available():
        raise UserError("Daily schedules require Windows Task Scheduler or a Linux systemd user session.")
    if not valid_name(agent):
        raise UserError("Choose a saved agent.")
    root = Path(root).resolve()
    directory = user_config_dir().absolute() / "schedules"
    if directory.resolve().is_relative_to(root):
        raise UserError("Choose a project folder outside your Glass profile's schedule storage.")
    ident = task_id(directory, root, agent)
    path = job_path(directory, ident)
    if action == "status":
        config, revision = read_team_config(root)
        if agent not in config["agents"]:
            raise UserError("Choose a saved agent.")
        return schedule_state(path, ident, revision)
    if action not in {"save", "run", "pause", "resume"}:
        raise UserError("Choose a schedule action.")
    with lock(job_path(directory, ident, ".lock")):
        config, revision = read_team_config(root)
        if agent not in config["agents"]:
            raise UserError("Choose a saved agent.")
        existing = read_job(path)
        if action == "save":
            save_schedule(path, ident, root, agent, config, revision, body, existing)
        else:
            if not existing:
                raise UserError("Save the schedule first.")
            if action in {"run", "resume"}:
                if existing["revision"] != revision or existing.get("access") != schedule_access(root, agent):
                    raise UserError("Scheduled access changed. Review the agent and save its schedule again.")
                require_trust(root, config)
            task_request(ident, action)
    return schedule_state(path, ident, revision)


def schedule_state(path, ident, revision):
    job = read_job(path)
    if not job:
        return {"revision": revision, "job": None}
    status = task_request(ident, "status")
    needs_review = job["revision"] != revision
    if not needs_review:
        try:
            needs_review = job.get("access") != schedule_access(Path(job["root"]), job["agent"])
        except (UserError, ValueError, OSError):
            needs_review = True
    return {"revision": revision, "job": {"goal": job["goal"], "time": job["time"],
            "needs_review": needs_review, "scheduler": status,
            "last": read_job(job_path(path.parent, ident, "-result.json"))}}


def schedule_overview(root, pause_all=False):
    if not available():
        return []
    directory = user_config_dir().absolute() / "schedules"
    try:
        _, revision = read_team_config(root)
    except (UserError, ValueError, OSError):
        revision = None
    rows = []
    for path in sorted(directory.glob("*.json")):
        ident = path.stem
        if not _IDENT.fullmatch(ident):
            continue
        job = read_job(job_path(directory, ident))
        if not job or Path(job["root"]) != root or task_id(directory, root, job["agent"]) != ident:
            continue
        try:
            row = schedule_state(path, ident, revision)["job"]
            if pause_all and row["scheduler"] and not row["scheduler"]["paused"]:
                with lock(job_path(directory, ident, ".lock")):
                    task_request(ident, "pause")
                row = schedule_state(path, ident, revision)["job"]
        except (OSError, ValueError, UserError) as exc:
            row = {"goal": job["goal"], "time": job["time"], "error": str(exc)}
        rows.append(dict(row, agent=job["agent"]))
    return rows


def schedule_access(root, agent, cfg=None):
    return fingerprint(review(root, cfg or load_config(root), {"backend": "claude-sdk", "agent": agent}))


def save_schedule(path, ident, root, agent, config, revision, body, previous):
    goal, time = body.get("goal"), body.get("time")
    if body.get("revision") != revision:
        raise UserError("Agent definitions changed. Reopen the schedule and review the agent.")
    if not isinstance(goal, str) or not goal.strip() or len(goal) > 12000 or "\x00" in goal:
        raise UserError("Describe the recurring task in 1 to 12,000 characters.")
    if not isinstance(time, str) or not _TIME.fullmatch(time):
        raise UserError("Choose a valid daily time.")
    require_trust(root, config)
    executable = Path(sys.executable)
    if sys.platform == "win32":
        executable = executable.with_name("pythonw.exe")
    if not executable.is_file():
        raise UserError("The scheduled runner is missing. Reinstall Glass.")
    status = task_request(ident, "status") if previous else None
    if status and status["state"] == "Running":
        raise UserError("Wait for the current scheduled run to finish before changing its schedule.")
    access = schedule_access(root, agent)
    if "_reviewed_access" in body and body["_reviewed_access"] != access:
        raise UserError("Scheduled access changed. Review it again before saving.")
    job = {"root": str(root), "agent": agent, "goal": goal.strip(), "time": time, "revision": revision,
           "access": access}
    write_json(path, job)
    try:
        arguments = [str(path), job_digest(job)]
        fields = {"exe": str(executable), "time": time, "paused": bool(status and status["paused"])}
        if sys.platform == "win32":
            fields.update(arguments=subprocess.list2cmdline(["-I", "-m", "agentctl.scheduled_task", *arguments]),
                          cwd=str(executable.parent))
        else:
            # The same isolated entry point also works for linked installs and zipapps.
            entry = ("import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); "
                     "runpy.run_module('agentctl.scheduled_task',run_name='__main__')")
            fields.update(argv=["-I", "-c", entry, str(Path(__file__).resolve().parents[1]), *arguments], root=root)
        task_request(ident, "save", **fields)
    except (UserError, OSError):
        if previous is None:
            path.unlink()
        else:
            write_json(path, previous)
        raise


def run_job(path, expected_job):
    path = Path(path).absolute()
    ident = path.stem
    if path != job_path(path.parent, ident):
        raise UserError("Invalid Glass schedule path.")
    os.environ["GLASS_CONFIG_HOME"] = str(path.parent.parent)
    result_path = job_path(path.parent, ident, "-result.json")
    started = now()
    result = {"started": started, "run_id": None}
    try:
        with lock(job_path(path.parent, ident, ".lock")):
            job = read_job(path)
        if not job:
            raise UserError("Glass could not find the saved schedule.")
        if job_digest(job) != expected_job:
            raise UserError("The system task and its saved schedule differ. Save the schedule again.")
        root = Path(job["root"])
        if not root.is_dir() or root.resolve() != root or task_id(path.parent, root, job["agent"]) != ident:
            raise UserError("The scheduled project folder changed. Open the project and create a new schedule.")
        with lock(state_dir(root) / "operation.lock"):
            cfg = load_config(root)
            access = schedule_access(root, job["agent"], cfg)
            if job.get("access") != access:
                raise UserError("Scheduled access changed. Review the agent and save its schedule again.")
            prune(root)
            record = prepare_feedback(root, cfg, job["goal"],
                                      ask={"agent": job["agent"], "delegate": False},
                                      expected_agent_digest=job["revision"])
            result["run_id"] = record["id"]
            record = execute_run(root, cfg, record, handoff=False, quiet=True)
        success = run_succeeded(record)
        detail = record.get("error") or record.get("answer_excerpt") or record["status"]
    except (UserError, ValueError, OSError, KeyError) as exc:
        success, detail = False, str(exc)
    write_json(result_path, dict(result, finished=now(), success=success, detail=redact(str(detail))[:1200]))
    return 0 if success else 1


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(2)
    raise SystemExit(run_job(sys.argv[1], sys.argv[2]))
