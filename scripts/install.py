"""Install a standalone zipapp or link a command to the current checkout."""
import argparse
from pathlib import Path
import os
import shutil
import sys
import tempfile
import zipapp


def make_launcher(root, destination):
    destination.write_text(
        "#!/usr/bin/env python3\n"
        "from pathlib import Path\n"
        "import sys\n\n"
        f"root = Path({str(root)!r})\n"
        "if not (root / 'agentctl' / '__init__.py').is_file():\n"
        "    raise SystemExit(f'Glass source not found at {root}. Run bash install.sh --link --replace from the new checkout.')\n"
        "sys.path.insert(0, str(root))\n"
        "from agentctl.cli import main\n"
        "raise SystemExit(main())\n",
        encoding="utf-8",
    )


def make_archive(root, destination):
    with tempfile.TemporaryDirectory(prefix="agentctl-install-") as temp:
        staging = Path(temp)
        shutil.copytree(root / "agentctl", staging / "agentctl", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        (staging / "__main__.py").write_text("from agentctl.cli import main\nraise SystemExit(main())\n", encoding="utf-8")
        zipapp.create_archive(staging, destination, interpreter="/usr/bin/env python3", compressed=True)


def main():
    if sys.version_info < (3, 11):
        raise SystemExit("agentctl requires Python 3.11 or newer.")
    p = argparse.ArgumentParser()
    p.add_argument("--output", default=str(Path.home() / ".local/bin/agentctl"))
    p.add_argument("--replace", action="store_true", help="Replace an existing executable at the selected path.")
    p.add_argument("--link", action="store_true", help="Use the current checkout on every launch instead of copying it.")
    args = p.parse_args()
    out = Path(args.output).expanduser().absolute()
    if (out.exists() or out.is_symlink()) and not args.replace:
        raise SystemExit(f"{out} already exists. Choose --output or use --replace to update it.")
    out.parent.mkdir(parents=True, exist_ok=True)
    root = Path(__file__).resolve().parent.parent
    fd, name = tempfile.mkstemp(prefix=".agentctl-install-", dir=out.parent)
    os.close(fd)
    temporary = Path(name)
    try:
        (make_launcher if args.link else make_archive)(root, temporary)
        temporary.chmod(0o755)
        os.replace(temporary, out)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"Installed {out}")
    if args.link:
        print(f"Uses the checkout at {root}")
    print(f"Run: {out} --help")
    if str(out.parent) not in os.environ.get("PATH", "").split(os.pathsep):
        print('Add ~/.local/bin to PATH, for example: export PATH="$HOME/.local/bin:$PATH"')


if __name__ == "__main__":
    main()
