"""Clean up legacy Glass systemd tasks during uninstall."""
import os
from pathlib import Path
import shutil
import subprocess

from .common import UserError, is_link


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


def task_request(ident, action):
    unit = "glass-agent-" + ident
    timer, service = unit + ".timer", unit + ".service"
    if action == "status":
        if unit_properties(timer, "LoadState").get("LoadState") == "not-found":
            return None
        active = unit_properties(service, "ActiveState").get("ActiveState")
        return {"state": "Running" if active in {"active", "activating"} else "Ready"}
    if action == "pause":
        systemctl("disable", "--now", "--", timer)
    elif action == "remove":
        directory = unit_directory()
        paths = [directory / name for name in (timer, service)]
        check_units(directory, paths)
        systemctl("disable", "--now", "--", timer)
        for path in paths:
            path.unlink(missing_ok=True)
        systemctl("daemon-reload")
    else:
        raise UserError("Choose a schedule action.")


def unit_directory():
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return config / "systemd" / "user"


def check_units(directory, paths):
    if any(is_link(path) for path in (directory.parent, directory, *paths)):
        raise UserError("Glass systemd units must not use symbolic links.")
