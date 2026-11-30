"""Install Glass into a per-user Windows environment and register its command."""
import ctypes
import os
from pathlib import Path
import subprocess
import sys


def main():
    if sys.platform != "win32" or sys.version_info < (3, 11):
        raise SystemExit("Run this installer on Windows with Python 3.11 or newer.")
    import winreg

    checkout = Path(__file__).resolve().parent.parent
    environment = Path(os.environ["LOCALAPPDATA"]) / "Glass" / "venv"
    scripts = environment / "Scripts"
    subprocess.run([sys.executable, "-m", "venv", str(environment)], check=True)
    python = str(scripts / "python.exe")
    subprocess.run([python, "-m", "pip", "install", ".[agents]"],
                   cwd=checkout, check=True)
    subprocess.run([python, "-I", "-c", "from agentctl.dashboard_windows import install_shortcut; install_shortcut()"],
                   cwd=environment, check=True)

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, "Environment", access=winreg.KEY_READ | winreg.KEY_WRITE) as key:
        try:
            path, kind = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            path, kind = "", winreg.REG_EXPAND_SZ
        existing = {os.path.normcase(os.path.normpath(os.path.expandvars(entry.strip('"'))))
                    for entry in path.split(";") if entry}
        if os.path.normcase(str(scripts)) not in existing:
            winreg.SetValueEx(key, "Path", 0, kind, f"{scripts};{path}" if path else str(scripts))

    # Tell Explorer to refresh the environment inherited by newly opened terminals.
    ctypes.windll.user32.SendMessageTimeoutW(0xffff, 0x001A, 0, ctypes.c_wchar_p("Environment"), 0x0002, 1000, None)
    print("Open Glass from the Windows Start menu.")


if __name__ == "__main__":
    main()
