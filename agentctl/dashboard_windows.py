"""Open the Windows folder picker from the signed-in dashboard."""
import os
from pathlib import Path
import subprocess
import sys

from .common import UserError


_FOLDER_DIALOG = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$owner = New-Object System.Windows.Forms.Form
$owner.TopMost = $true
$dialog = New-Object System.Windows.Forms.FolderBrowserDialog
$dialog.Description = 'Choose the folder to use with Glass'
try {
    if ($dialog.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) {
        [Console]::WriteLine($dialog.SelectedPath)
    }
} finally {
    $dialog.Dispose()
    $owner.Dispose()
}
"""


def choose_folder():
    if sys.platform != "win32":
        raise UserError("The Windows folder picker is unavailable. Enter the full folder path.")
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        result = subprocess.run(
            [str(powershell), "-NoProfile", "-STA", "-Command", _FOLDER_DIALOG],
            cwd=Path.home(), capture_output=True, timeout=180,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        raise UserError("The folder picker timed out. Choose a folder again.") from exc
    except OSError as exc:
        raise UserError(f"Windows could not start the folder picker: {exc}") from exc
    if result.returncode:
        raise UserError("Windows could not open the folder picker. Enter the full folder path.")
    return result.stdout.decode("utf-8").rstrip("\r\n") or None
