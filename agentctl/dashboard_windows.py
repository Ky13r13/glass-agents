"""Open the Windows folder picker from the signed-in dashboard."""
from base64 import b64encode
import os
from pathlib import Path
import subprocess
import sys

from .common import UserError, safe_terminal


_FOLDER_DIALOG = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$owner = New-Object System.Windows.Forms.Form
$owner.TopMost = $true
$owner.ShowInTaskbar = $false
$owner.Opacity = 0
$dialog = New-Object System.Windows.Forms.FolderBrowserDialog
$dialog.Description = 'Choose the folder to use with Glass'
try {
    $owner.Show()
    $owner.Activate()
    if ($dialog.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) {
        [Console]::WriteLine($dialog.SelectedPath)
    }
} finally {
    $dialog.Dispose()
    $owner.Dispose()
}
"""


def powershell_command(script, *flags):
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    return [str(powershell), "-NoProfile", *flags, "-EncodedCommand",
            b64encode(script.encode("utf-16-le")).decode("ascii")]


def windows_request(script, body, label):
    import json
    try:
        result = subprocess.run(
            powershell_command(script, "-NonInteractive"), input=json.dumps(body).encode("ascii"),
            cwd=Path.home(), capture_output=True, timeout=25, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UserError(f"{label} could not finish: {exc}") from exc
    if result.returncode:
        detail = safe_terminal(result.stderr.decode(errors="replace").strip())[:1200]
        raise UserError(f"{label} failed." + (f" {detail}" if detail else ""))
    return result.stdout.decode("utf-8-sig").strip()


def install_shortcut():
    if sys.platform != "win32":
        raise UserError("The Start menu shortcut requires Windows.")
    exe = Path(sys.executable).with_name("agentctl.exe")
    if not exe.is_file():
        raise UserError(f"Could not find the installed launcher at {exe}.")
    windows_request(r"""
$ErrorActionPreference = 'Stop'
$job = [Console]::In.ReadToEnd() | ConvertFrom-Json
$shell = New-Object -ComObject WScript.Shell
$programs = $shell.SpecialFolders.Item('Programs')
$link = $shell.CreateShortcut((Join-Path $programs 'Glass.lnk'))
$link.TargetPath = $job.exe
$link.Arguments = 'dashboard'
$link.WorkingDirectory = [Environment]::GetFolderPath('UserProfile')
$link.Description = 'Open the Glass agent dashboard'
$link.Save()
""", {"exe": str(exe)}, "Glass Start menu shortcut")


def choose_folder():
    if sys.platform != "win32":
        raise UserError("The Windows folder picker is unavailable. Enter the full folder path.")
    try:
        result = subprocess.run(
            powershell_command(_FOLDER_DIALOG, "-STA"),
            cwd=Path.home(), capture_output=True, timeout=180,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        raise UserError("The folder picker timed out. Choose a folder again.") from exc
    except OSError as exc:
        raise UserError(f"Windows could not start the folder picker: {exc}") from exc
    if result.returncode:
        diagnostic = result.stderr.decode(errors="replace").strip()
        if diagnostic:
            print(f"Glass folder picker: {diagnostic[:2000]}", file=sys.stderr, flush=True)
        raise UserError("Windows could not open the folder picker. Enter the full folder path or check the terminal for details.")
    return result.stdout.decode("utf-8").rstrip("\r\n") or None
