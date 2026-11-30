"""Register Glass services and daily timers with the Linux user service manager."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess

from .common import UserError, is_link, read_text, write_text


def available():
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    return bool((runtime / "systemd/private").is_socket() and shutil.which("systemctl", path=os.defpath))


def systemctl(*arguments):
    executable = shutil.which("systemctl", path=os.defpath)
    if not executable:
        raise UserError("Linux scheduling requires systemctl.")
    try:
        result = subprocess.run([executable, "--user", *arguments], cwd=Path.home(),
                                capture_output=True, encoding="utf-8", errors="replace", timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UserError(f"The Linux user service manager did not respond: {exc}") from exc
    if result.returncode:
        raise UserError("Linux scheduling could not complete. " + result.stderr.strip()[:1200])
    return result.stdout


def unit_properties(unit, *fields):
    output = systemctl("show", "--timestamp=unix", "--property=" + ",".join(fields), "--", unit)
    return dict(line.split("=", 1) for line in output.splitlines() if "=" in line)


def timestamp(value):
    if value.startswith("@"):
        return datetime.fromtimestamp(float(value[1:]), tz=timezone.utc).isoformat()
    return None


def task_request(ident, action, **fields):
    unit = "glass-agent-" + ident
    timer, service = unit + ".timer", unit + ".service"
    if action == "status":
        data = unit_properties(timer, "LoadState", "ActiveState", "NextElapseUSecRealtime")
        if data.get("LoadState") == "not-found":
            return None
        latest = unit_properties(service, "ActiveState", "ExecMainStatus", "ExecMainStartTimestamp")
        return {"state": "Running" if latest.get("ActiveState") in {"active", "activating"} else "Ready",
                "paused": data.get("ActiveState") != "active",
                "next_run": timestamp(data.get("NextElapseUSecRealtime", "")),
                "last_run": timestamp(latest.get("ExecMainStartTimestamp", "")),
                "last_code": int(latest.get("ExecMainStatus", "0"))}
    if action == "run":
        systemctl("--no-block", "start", "--", service)
    elif action == "pause":
        systemctl("disable", "--now", "--", timer)
    elif action == "resume":
        systemctl("enable", "--now", "--", timer)
    elif action == "remove":
        directory = unit_directory()
        paths = [directory / name for name in (timer, service)]
        check_units(directory, paths)
        systemctl("disable", "--now", "--", timer)
        for path in paths:
            path.unlink(missing_ok=True)
        systemctl("daemon-reload")
    elif action == "save":
        register(service, timer, **fields)
    else:
        raise UserError("Choose a schedule action.")


def unit_directory():
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return config / "systemd" / "user"


def check_units(directory, paths):
    if any(is_link(path) for path in (directory.parent, directory, *paths)):
        raise UserError("Glass systemd units must not use symbolic links.")


def register(service, timer, *, exe, argv, time, paused, root):
    directory = unit_directory()
    if directory.resolve().is_relative_to(root):
        raise UserError("Choose a project folder outside your systemd user unit directory.")
    # The colon prefix disables environment substitution in ExecStart.
    command = " ".join(json.dumps(value.replace("%", "%%"), ensure_ascii=False) for value in [":" + exe, *argv])
    units = {
        directory / service: "[Unit]\nDescription=Glass scheduled agent\n\n[Service]\nType=oneshot\n"
                             f"ExecStart={command}\nWorkingDirectory=%h\nTimeoutStartSec=25h\n",
        directory / timer: f"[Unit]\nDescription=Glass daily schedule\n\n[Timer]\nOnCalendar=*-*-* {time}:00\n"
                           "Persistent=false\n\n[Install]\nWantedBy=timers.target\n",
    }
    check_units(directory, units)
    previous = {path: read_text(path) if path.exists() else None for path in units}
    enabled = False
    try:
        for path, content in units.items():
            write_text(path, content)
        systemctl("daemon-reload")
        if not paused:
            systemctl("enable", "--", timer)
            enabled = True
            systemctl("restart", "--", timer)
    except (UserError, OSError):
        try:
            if enabled and previous[directory / timer] is None:
                systemctl("disable", "--now", "--", timer)
        finally:
            for path, content in previous.items():
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    write_text(path, content)
            systemctl("daemon-reload")
        raise
