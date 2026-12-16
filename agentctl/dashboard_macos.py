"""Native macOS folder selection for the signed-in dashboard."""
from pathlib import Path
import subprocess

from .common import UserError


# The dialog runs only on Browse. No browser-supplied text enters AppleScript.
_FOLDER_DIALOG = """
try
    set projectFolder to choose folder with prompt "Choose the folder to use with Glass"
    return POSIX path of projectFolder
on error number -128
    return ""
end try
"""


def choose_folder():
    try:
        result = subprocess.run(
            ["/usr/bin/osascript", "-e", _FOLDER_DIALOG],
            cwd=Path.home(), stdin=subprocess.DEVNULL, capture_output=True, timeout=180,
        )
    except subprocess.TimeoutExpired as exc:
        raise UserError("The folder picker timed out. Choose a folder again or enter its full path.") from exc
    except OSError as exc:
        raise UserError("Could not start the macOS folder picker. Enter the full folder path.") from exc
    if result.returncode:
        raise UserError("macOS could not open the folder picker. Enter the full folder path.")
    return result.stdout.decode("utf-8").rstrip("\r\n") or None
