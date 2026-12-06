"""Compatibility runner and uninstall support for previously registered Glass tasks."""
import json
import os
from pathlib import Path
import re
import sys

from .agent_config import prepare_feedback, run_succeeded
from .access_review import fingerprint, review
from .common import UserError, digest, is_link, load_config, lock, now, read_text, state_dir, write_json
from .dashboard_windows import windows_request
from .project import redact
from .runner import execute_run
from .retention import prune

_IDENT = re.compile(r"[0-9a-f]{32}")

# Only the fixed operations below enter PowerShell code. All input uses JSON on stdin.
_SCHEDULER = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$job = [Console]::In.ReadToEnd() | ConvertFrom-Json
$identity = @{ TaskName = $job.name; TaskPath = '\' }
switch ($job.action) {
    'pause' { Disable-ScheduledTask @identity | Out-Null }
    'remove' { Unregister-ScheduledTask @identity -Confirm:$false }
    'status' {
        $task = Get-ScheduledTask -TaskPath '\' | Where-Object TaskName -eq $job.name
        if ($null -eq $task) { 'null'; break }
        @{state = [string]$task.State} | ConvertTo-Json -Compress
    }
    default { throw 'Invalid Glass schedule action.' }
}
"""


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


def task_request(ident, action):
    if sys.platform.startswith("linux"):
        from .scheduled_task_linux import task_request as linux_request
        return linux_request(ident, action)
    payload = {"name": "Glass-" + ident, "action": action}
    result = windows_request(_SCHEDULER, payload, "Windows Task Scheduler")
    return json.loads(result) if action == "status" else None


def schedule_access(root, agent, cfg=None):
    # Existing OS tasks approved the original access summary, before hosted research existed.
    plan = review(root, cfg or load_config(root), {"backend": "claude-sdk", "agent": agent})
    for role in plan["roles"]:
        del role["shell"], role["web"]
    return fingerprint(plan)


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
            raise UserError("The system task and its saved schedule differ. Migrate the task to your OS scheduler.")
        root = Path(job["root"])
        if not root.is_dir() or root.resolve() != root or task_id(path.parent, root, job["agent"]) != ident:
            raise UserError("The scheduled project folder changed. Review the project path in your OS scheduler.")
        with lock(state_dir(root) / "operation.lock"):
            cfg = dict(load_config(root), web_research="off")
            access = schedule_access(root, job["agent"], cfg)
            if job.get("access") != access:
                raise UserError("Scheduled access changed. Review the agent and migrate this task to your OS scheduler.")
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
