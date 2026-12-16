"""Remove the running Glass installation while preserving project and user data."""
import os
from pathlib import Path
import subprocess
import sys
import zipfile

from .common import UserError, is_link, user_config_dir
from .scheduled_task import job_path, read_job, task_id, task_request
from .dashboard_windows import powershell_command

_ARCHIVE_ENTRY = b"from agentctl.cli import main\nraise SystemExit(main())\n"
_WINDOWS_REMOVE = r"""
$ErrorActionPreference = 'Stop'
$venv = $env:GLASS_REMOVE_VENV
$scripts = Join-Path $venv 'Scripts'
try {
    $parent = Get-Process -Id ([int]$env:GLASS_REMOVE_PID) -ErrorAction SilentlyContinue
    if ($parent) { Wait-Process -InputObject $parent -Timeout 30 }
    $launcher = Get-Process -Id ([int]$env:GLASS_REMOVE_LAUNCHER_PID) -ErrorAction SilentlyContinue
    if ($launcher -and $launcher.Path -eq (Join-Path $scripts 'agentctl.exe')) {
        Wait-Process -InputObject $launcher -Timeout 30
    }
    $prefix = $venv.TrimEnd('\') + '\'
    $busy = Get-CimInstance Win32_Process | Where-Object {
        $_.ExecutablePath -and $_.ExecutablePath.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)
    }
    if ($busy) { throw 'Close other Glass consoles and wait for their tasks before retrying.' }
    # Do not traverse junctions or any other reparse points.
    $pending = [Collections.Generic.Stack[string]]::new()
    $pending.Push($venv)
    while ($pending.Count) {
        $dir = $pending.Pop()
        if (([IO.File]::GetAttributes($dir) -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "Refusing to remove a linked directory: $dir"
        }
        foreach ($child in [IO.Directory]::EnumerateDirectories($dir)) { $pending.Push($child) }
    }
    Remove-Item -LiteralPath $venv -Recurse -Force
    $shell = New-Object -ComObject WScript.Shell
    $programs = $shell.SpecialFolders.Item('Programs')
    $shortcut = Join-Path $programs 'Glass.lnk'
    if ((Test-Path -LiteralPath $shortcut) -and
        $shell.CreateShortcut($shortcut).TargetPath -eq (Join-Path $scripts 'agentctl.exe')) {
        Remove-Item -LiteralPath $shortcut
    }
    $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true)
    if ($key) {
        try {
            $path = $key.GetValue('Path', $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
            if ($path -is [string]) {
                $remaining = @($path.Split(';') | Where-Object { $_.Trim('"').TrimEnd('\') -ine $scripts })
                if ($remaining.Count -lt $path.Split(';').Length) {
                    $key.SetValue('Path', ($remaining -join ';'), $key.GetValueKind('Path'))
                }
            }
        } finally { $key.Dispose() }
    }
    Write-Host 'Glass was uninstalled. Projects, logs and user settings were kept.'
} catch {
    Write-Host ('Uninstall could not finish: ' + $_.Exception.Message)
}
Read-Host 'Press Enter to close'
"""


def installation():
    """Identify a launcher made by our installers, including custom POSIX output paths."""
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        if not local:
            return None
        venv = Path(local) / "Glass" / "venv"
        exe = venv / "Scripts" / "python.exe"
        if Path(sys.executable).absolute() == exe and (venv / "pyvenv.cfg").is_file() and not any(
                is_link(path) for path in (venv.parent, venv, exe.parent, exe)):
            return venv
        return None
    if sys.platform != "darwin" and not sys.platform.startswith("linux"):
        return None
    path = Path(sys.argv[0]).absolute()
    if not path.is_file() or is_link(path):
        return None
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            try:
                if archive.getinfo("__main__.py").file_size == len(_ARCHIVE_ENTRY) and archive.read("__main__.py") == _ARCHIVE_ENTRY:
                    return path
            except KeyError:
                return None
    elif path.stat().st_size < 4096:
        with path.open("rb") as handle:
            header = handle.read()
        if (header.startswith(b"#!/usr/bin/env python3\nfrom pathlib import Path\nimport sys\n\nroot = Path(")
                and b"Run bash install.sh --link --replace" in header and header.endswith(_ARCHIVE_ENTRY)):
            return path
    return None


def remove_schedules():
    if sys.platform == "darwin":
        # Glass has never registered macOS jobs with either legacy scheduler.
        return
    directory = user_config_dir().absolute() / "schedules"
    identifiers = []
    for path in sorted(directory.glob("*.json")):
        ident = path.stem
        if len(ident) != 32 or any(c not in "0123456789abcdef" for c in ident):
            continue
        job = read_job(job_path(directory, ident))
        if job and task_id(directory, Path(job["root"]), job["agent"]) == ident:
            if (status := task_request(ident, "status")) is not None:
                if status["state"] == "Running":
                    raise UserError("Wait for scheduled runs to finish before uninstalling.")
                identifiers.append(ident)
    for ident in identifiers:
        task_request(ident, "pause")
        if task_request(ident, "status")["state"] == "Running":
            raise UserError("A scheduled run started. Close it or wait for it to finish, then retry.")
        task_request(ident, "remove")


def finish_uninstall(path):
    if installation() != path:
        raise UserError("The installation changed. Restart Glass before uninstalling.")
    if sys.platform == "win32":
        subprocess.Popen(powershell_command(_WINDOWS_REMOVE), cwd=Path.home(),
                         creationflags=subprocess.CREATE_NEW_CONSOLE,
                         env=dict(os.environ, GLASS_REMOVE_VENV=str(path), GLASS_REMOVE_PID=str(os.getpid()),
                                  GLASS_REMOVE_LAUNCHER_PID=str(os.getppid())))
    else:
        path.unlink()
        print("Glass was uninstalled. Projects, logs and user settings were kept.", flush=True)
