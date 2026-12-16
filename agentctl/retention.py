"""Explicit and age-based cleanup of finished run history."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from .common import Store, UserError, digest, is_link, read_text, state_dir, user_config_dir, write_json

FINISHED = {"completed", "failed", "cancelled", "scope_violation", "interrupted", "blocked", "interactive_closed"}
RUN_ID = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{8}")


def policy_path(root):
    directory = user_config_dir().absolute() / "retention"
    if directory.resolve().is_relative_to(root) or is_link(directory):
        raise UserError("Retention settings require a Glass profile outside the project.")
    path = directory / (digest(os.path.normcase(str(root))) + ".json")
    if is_link(path):
        raise UserError("Retention settings cannot be a link.")
    return path


def validate_days(days):
    if days is not None and (type(days) is not int or not 1 <= days <= 3650):
        raise UserError("Choose a retention period from 1 to 3650 days, or keep all runs.")
    return days


def policy(root):
    if (user_config_dir() / "retention").resolve().is_relative_to(root):
        return None
    path = policy_path(root)
    return validate_days(json.loads(read_text(path))["days"]) if path.is_file() else None


def save_policy(root, days):
    days = validate_days(days)
    write_json(policy_path(root), {"days": days})
    return days


def artifact_folder(root, record):
    ident = record["id"]
    if not RUN_ID.fullmatch(ident):
        raise UserError("Invalid run ID.")
    folder = state_dir(root) / "runs" / ident
    if Path(record["folder"]) != folder or is_link(folder):
        raise UserError("Run artifacts no longer match this project's run folder.")
    return folder


def referenced_runs(jobs):
    live = {job["id"] for job in jobs if job["status"] not in FINISHED}
    dependencies = {ident for job in jobs if job["id"] in live
                    for ident in [job.get("parent"), *job.get("depends_on", [])]}
    return {job["run_id"] for job in jobs if job.get("run_id") and job["id"] in live | dependencies}


def prune(root, *, ids=None, keep=()):
    days = policy(root) if ids is None else None
    if ids is None and days is None:
        return []
    store = Store(root)
    if ids is not None:
        if not isinstance(ids, list) or not ids or len(ids) > 200 or any(
                not isinstance(ident, str) or not RUN_ID.fullmatch(ident) for ident in ids):
            raise UserError("Select up to 200 finished runs to delete.")
        records = [store.get(ident) for ident in dict.fromkeys(ids)]
        if any(record["status"] not in FINISHED or record["id"] in keep for record in records):
            raise UserError("Active runs and their dependencies cannot be deleted.")
    else:
        queue = state_dir(root) / "dashboard-jobs.json"
        if queue.is_file():
            keep = set(keep) | referenced_runs(json.loads(read_text(queue)))
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        records = [record for record in store.list(-1, summary=True) if record["status"] in FINISHED
                   and record["id"] not in keep
                   and datetime.fromisoformat(record.get("finished") or record["created"]) < cutoff]
    folders = [(record["id"], artifact_folder(root, record)) for record in records]
    for ident, folder in folders:
        if folder.exists():
            shutil.rmtree(folder)
        store.delete(ident)
    return [ident for ident, _ in folders]


def summary(root):
    storage = state_dir(root)
    runs = storage / "runs"
    size = 0
    for directory, children, names in os.walk(runs, followlinks=False):
        parent = Path(directory)
        children[:] = [name for name in children if not is_link(parent / name)]
        for name in names:
            file = parent / name
            if not is_link(file):
                try:
                    size += file.stat().st_size
                except FileNotFoundError:
                    continue
    records = Store(root).list(200, summary=True)
    return {"artifact_bytes": size, "days": policy(root), "folder": str(runs),
            "runs": [{key: record[key] for key in ("id", "goal", "status", "created")}
                     for record in records if record["status"] in FINISHED]}


def open_folder(root):
    folder = state_dir(root) / "runs"
    folder.mkdir(exist_ok=True)
    if sys.platform == "win32":
        os.startfile(str(folder))
    else:
        executable = "/usr/bin/open" if sys.platform == "darwin" else shutil.which("xdg-open")
        if not executable:
            raise UserError("Open the run folder in your file manager using the displayed path.")
        subprocess.Popen([executable, str(folder)], cwd=Path.home(), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"folder": str(folder)}
