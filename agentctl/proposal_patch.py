"""Reconstruct proposed edits independently and apply only the reviewed diff."""
from __future__ import annotations

from difflib import unified_diff
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from .agent_config import _sandbox_path
from .common import UserError, safe_git
from .processes import managed_process
from .project import redact


MAX_EDITS = 12
MAX_FRAGMENT = 64 * 1024
MAX_FILE = 256 * 1024
MAX_PATCH = 2 * 1024 * 1024
_INSTRUCTIONS = {"agents.md", "agents.override.md", "claude.md", "gemini.md"}
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069\ud800-\udfff]|\r(?!\n)")


def _text(value, limit):
    if not isinstance(value, str) or _CONTROL.search(value):
        raise UserError("Proposal requires UTF-8 text without binary data or control characters.")
    if len(value.encode("utf-8")) > limit:
        raise UserError(f"Proposal text exceeds the {limit} byte limit.")
    if redact(value) != value:
        raise UserError("Proposal text may contain credentials. Remove sensitive data before continuing.")


def validate_writable(files, writable):
    """Preflight the exact files selected by the operator before requesting edits."""
    if not isinstance(files, dict) or not isinstance(writable, list) or not 1 <= len(writable) <= MAX_EDITS:
        raise UserError(f"Select 1–{MAX_EDITS} existing files to edit.")
    seen = set()
    for name in writable:
        if (not _sandbox_path(name) or name not in files or name.casefold() in seen
                or name.split("/")[-1].casefold() in _INSTRUCTIONS):
            raise UserError("Select distinct manifest files outside private paths and project instructions.")
        seen.add(name.casefold())
        value = files[name]
        _text(value, MAX_FILE)
        if "\r\n" in value and re.search(r"(?<!\r)\n", value):
            raise UserError("Normalize mixed line endings before requesting edits.")


def replay(files, writable, edits):
    """Evaluate ordered, exact substitutions on the approved text, without filesystem writes."""
    validate_writable(files, writable)
    if not isinstance(edits, list) or not 1 <= len(edits) <= MAX_EDITS:
        raise UserError(f"An isolated writer must return 1–{MAX_EDITS} edits.")
    result = {}
    for edit in edits:
        if not isinstance(edit, dict) or set(edit) != {"path", "find", "replace"}:
            raise UserError("Each proposed edit needs exactly path, find and replace.")
        name = edit["path"]
        if not isinstance(name, str) or name not in writable:
            raise UserError("An edit is outside the selected write scope.")
        source = result.get(name, files[name])
        eol = "\r\n" if "\r\n" in files[name] else "\n"
        for field in ("find", "replace"):
            _text(edit[field], MAX_FRAGMENT)
        old, new = (edit[field].replace("\r\n", "\n").replace("\n", eol) for field in ("find", "replace"))
        at = source.find(old)
        if not old or old == new:
            raise UserError("Proposed edits need nonempty search text and must change it.")
        if at < 0 or source.find(old, at + 1) >= 0:
            raise UserError(f"Find text must match exactly once in {name}.")
        result[name] = source[:at] + new + source[at + len(old):]
        _text(result[name], MAX_FILE)
    if any(value == files[name] for name, value in result.items()):
        raise UserError("Each edited file must have a change to review.")
    return result


def make_patch(originals, changed):
    """Generate Git-compatible unified text from validated bytes, never model-supplied headers."""
    if not isinstance(changed, dict):
        raise UserError("Missing proposed file contents.")
    names = list(changed)
    validate_writable(originals, names)
    validate_writable(changed, names)
    patch = bytearray()
    for name in sorted(names):
        before, after = originals[name], changed[name]
        if before == after:
            raise UserError("Cannot propose an unchanged file.")
        # A trailing tab delimits paths containing spaces. difflib omits Git's
        # newline marker for unterminated lines, including unchanged context.
        for line in unified_diff(before.splitlines(True), after.splitlines(True),
                                 fromfile=f"a/{name}\t", tofile=f"b/{name}\t"):
            patch.extend(line.encode("utf-8"))
            if not line.endswith("\n"):
                patch.extend(b"\n\\ No newline at end of file\n")
            if len(patch) > MAX_PATCH:
                raise UserError("Proposal exceeds the 2 MiB patch limit.")
    return bytes(patch)


def _git(root, env, args, data=b""):
    command = safe_git(["git", *args])
    executable = shutil.which("git.exe" if os.name == "nt" else "git")
    if not executable or Path(executable).resolve().is_relative_to(root):
        raise UserError("A Git executable outside the project is required.")
    command[0] = str(Path(executable).resolve())
    try:
        with managed_process(command, cwd=root, env=env, stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE) as (process, stop):
            try:
                output, errors = process.communicate(data, timeout=30)
            except BaseException:
                stop(1)
                raise
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UserError("Could not complete the Git proposal operation.") from exc
    if process.returncode:
        detail = redact(errors.decode("utf-8", errors="replace"))[:400]
        raise UserError(f"Git refused the proposal. Check the repository and current source. {detail}")
    return output


def check_patch(root, patch, *, apply=False):
    """Check a freshly regenerated make_patch result. The caller owns scope and freshness."""
    if not isinstance(patch, bytes) or not patch or len(patch) > MAX_PATCH:
        raise UserError("Expected a nonempty proposal patch up to 2 MiB.")
    root = Path(root).resolve()
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ATTR_NOSYSTEM="1")
    top = _git(root, env, ["rev-parse", "--show-toplevel"]).decode("utf-8").rstrip("\r\n")
    if Path(top).resolve() != root:
        raise UserError("Run isolated proposals from the Git worktree root.")

    # Even git apply --check can execute repository clean filters. Use a
    # separate Git directory and override conversions for exact working bytes.
    with tempfile.TemporaryDirectory(prefix="glass-patch-") as directory:
        metadata = Path(directory).resolve()
        if metadata.is_relative_to(root):
            raise UserError("Patch validation needs temporary storage outside the project.")
        _git(root, env, ["init", "-q", "--bare", "--template=", str(metadata)])
        (metadata / "info").mkdir(exist_ok=True)
        (metadata / "info/attributes").write_bytes(b"* -text -ident -filter -crlf -eol -working-tree-encoding\n")
        args = [f"--git-dir={metadata}", f"--work-tree={root}", "-c", "core.autocrlf=false",
                "apply", "--whitespace=nowarn"]
        _git(root, env, [*args, "--check", "-"], patch)
        if apply:
            _git(root, env, [*args, "-"], patch)
