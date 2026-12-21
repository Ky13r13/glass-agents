"""Disposable Docker execution for isolated edits and approved controller checks."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import time
import uuid

from .common import UserError, digest, read_text
from .edit_limits import validate_edit_count
from .project import allowed, ignore_patterns, redact
from .recovery import fingerprint

LIMITS = "1 CPU, 512 MiB RAM, 64 processes, 64 MiB workspace, 16 MiB temporary storage"
MAX_INPUT_BYTES = 16 * 1024 * 1024
MAX_WRITABLE_BYTES = 256 * 1024


def _local_engine():
    if sys.platform == "linux" and not Path("/var/run/docker.sock").exists():
        # Use only the conventional rootless socket for this UID. Do not
        # accept a project-provided DOCKER_HOST or runtime directory.
        socket = Path(f"/run/user/{os.getuid()}/docker.sock")
        if socket.is_socket() and not socket.is_symlink() and socket.stat().st_uid == os.getuid():
            return "unix://" + str(socket)
    if sys.platform == "darwin":
        # Docker Desktop's system-wide socket link is optional on macOS.
        socket = Path.home() / ".docker/run/docker.sock"
        try:
            if socket.is_socket():
                return "unix://" + str(socket)
        except OSError:
            # A restricted home directory must not prevent unrelated CLI use.
            pass
    return "npipe:////./pipe/docker_engine" if os.name == "nt" else "unix:///var/run/docker.sock"


LOCAL_ENGINE = _local_engine()

# Run as PID 1 in the approved Linux Python image. The alarm survives loss of
# the launcher. Exiting PID 1 terminates descendants, and Docker removes the
# container. Materialize the selected files only after the isolation checks.
_ISOLATION = r"""
import json, os, signal, socket, sys
from pathlib import Path

def require(ok, description):
    if not ok:
        print('Glass sandbox could not confirm ' + description, file=sys.stderr)
        sys.exit(125)

signal.signal(signal.SIGALRM, lambda *args: os._exit(124))
signal.setitimer(signal.ITIMER_REAL, float(sys.argv[1]))
require(os.getpid() == 1 and os.getuid() == 65534 and os.getgid() == 65534, 'process isolation')
require(os.statvfs('/').f_flag & os.ST_RDONLY, 'read-only root')
require(all(name == 'lo' for _, name in socket.if_nameindex()), 'network isolation')
status = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
require(int(status['NoNewPrivs']) == 1 and int(status['CapEff'], 16) == 0, 'restricted privileges')
cgroup = Path('/sys/fs/cgroup')
for key, limit in [('memory.max', 512 * 1024**2), ('pids.max', 64)]:
    value = (cgroup / key).read_text().strip()
    require(value.isdigit() and int(value) <= limit, key)
quota, period = (cgroup / 'cpu.max').read_text().split()
require(quota.isdigit() and int(quota) <= int(period), 'CPU quota')
for path, size in [('/workspace', 64), ('/tmp', 16)]:
    info = os.statvfs(path)
    require(info.f_blocks * info.f_frsize <= size * 1024**2, path + ' quota')
"""

_STAGE = r"""
request = json.load(sys.stdin.buffer)
for name, source in request['files'].items():
    path = Path(name)
    require(not path.is_absolute() and '..' not in path.parts, 'relative input path')
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('xb') as f:
        f.write(source.encode('utf-8'))
"""

_BOOTSTRAP = _ISOLATION + _STAGE + r"""
import subprocess
child = subprocess.run(request['argv'], stdin=subprocess.DEVNULL)
sys.exit(child.returncode if child.returncode >= 0 else 128 - child.returncode)
"""

# This program receives edits as data. No check command or model-generated
# executable is available in the writer protocol.
_EDIT = r"""
def normalize(text):
    value = text.replace('\r\n', '\n')
    require('\r' not in value, 'consistent line endings')
    return value

changed = {}
for edit in request['edits']:
    name = edit['path']
    require(name in request['writable'] and name in request['files'], 'writable path')
    path = Path(name)
    original = request['files'][name]
    crlf = '\r\n' in original
    require(not crlf or '\n' not in original.replace('\r\n', ''), 'consistent line endings')
    source = normalize(path.read_bytes().decode('utf-8'))
    old, new = normalize(edit['find']), normalize(edit['replace'])
    start = source.find(old)
    require(old and old != new and start >= 0 and source.find(old, start + 1) < 0,
            'a single matching edit location in ' + name)
    result = source[:start] + new + source[start + len(old):]
    data = (result.replace('\n', '\r\n') if crlf else result).encode('utf-8')
    require(len(data) <= 256 * 1024, 'writer file size limit')
    path.write_bytes(data)
    changed[name] = path.read_bytes().decode('utf-8')
require(all(text != request['files'][name] for name, text in changed.items()), 'effective changes')
sys.stdout.buffer.write(json.dumps(changed, sort_keys=True, ensure_ascii=False).encode('utf-8') + b'\n')
"""


def _executable(root):
    # Never use a client in the project, a relative PATH entry or a Windows
    # shell shim. The working directory is also outside the checkout.
    for directory in os.get_exec_path():
        if not Path(directory).is_absolute():
            continue
        path = Path(directory) / ("docker.exe" if os.name == "nt" else "docker")
        if path.is_file() and os.access(path, os.X_OK):
            resolved = path.resolve()
            if not resolved.is_relative_to(root) and not path.is_relative_to(root):
                return str(resolved)
    raise UserError("Docker CLI unavailable. Install Docker and use a local Linux engine. No host check ran.")


def _environment(tmp):
    # No inherited DOCKER_HOST/context, proxy, credential helper, plugin config or user home.
    env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ}
    return dict(env, HOME=str(tmp), USERPROFILE=str(tmp), DOCKER_CONFIG=str(tmp))


@contextmanager
def _local_client(root):
    docker = _executable(root)
    with tempfile.TemporaryDirectory(prefix="glass-docker-") as directory:
        tmp = Path(directory).resolve()
        if tmp.is_relative_to(root):
            raise UserError("Docker client configuration needs a temporary directory outside the checkout.")
        yield [docker, "--config", str(tmp), "--host", LOCAL_ENGINE], tmp, _environment(tmp)


def _remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise UserError("Docker check exceeded its time limit.")
    return seconds


def _client(base, args, tmp, env, timeout, stop=None):
    from .runner import stream_process
    code = stream_process([*base, *args], tmp, None, tmp, timeout, lambda line: None,
                          stop, env, input_data=b"", termination_grace=1)
    if code:
        detail = redact(read_text(tmp / "stderr.log"))[:500].strip()
        raise UserError(f"Local Docker {args[0]} failed (exit {code}). {detail}")
    return read_text(tmp / "events.jsonl").strip()


def inspect_image(root, image, timeout, stop):
    # Image-declared VOLUMEs would introduce writable, unbounded storage.
    template = "{{.ID}} {{.Os}} {{if .Config.Volumes}}1{{else}}0{{end}}"
    with _local_client(root) as (base, tmp, env):
        detail = _client(base, ["image", "inspect", "--format", template, image], tmp, env, timeout, stop)
    if detail != f"{image} linux 0":
        raise UserError("Use the approved local Linux image ID with no declared volumes.")


def manifest_digest(policy, observed, *, overrides=None):
    hashes = {name: observed["files"][name] for name in policy["files"]}
    if overrides is not None:
        if not isinstance(overrides, dict) or not overrides.keys() <= hashes.keys():
            raise UserError("Candidate files must stay within the check's approved manifest.")
        hashes.update({name: digest(text) for name, text in overrides.items()})
    return fingerprint(hashes)


def matches(receipt, policy, observed):
    """Only a completed sandbox invocation against this manifest can supply evidence."""
    if not policy:
        return receipt is None
    try:
        return (isinstance(receipt, dict) and receipt.get("completed") is True
                and receipt.get("kind", "check") == "check"
                and receipt.get("backend") == "docker" and receipt.get("image") == policy["image"]
                and receipt.get("file_count") == len(policy["files"])
                and receipt.get("manifest_sha256") == manifest_digest(policy, observed))
    except (KeyError, TypeError):
        return False


def read_inputs(root, spec, observed):
    """Load only approved source files, preserving the bytes of the observed snapshot."""
    # Compare canonical paths on both sides, including Windows short temp paths.
    root = Path(root).resolve()
    files, total = {}, 0
    patterns = ignore_patterns(root)
    if observed.get("observed_omitted"):
        raise UserError("The workspace exceeds observation limits. Reduce the file set before sandbox execution.")
    for name in spec["sandbox"]["files"]:
        path = root / name
        expected = observed["files"].get(name)
        if (not expected or not allowed(root, name, patterns) or not path.resolve().is_relative_to(root)
                or not stat.S_ISREG(path.lstat().st_mode)):
            raise UserError(f"Sandbox input must be a scanned, unlinked source file: {name}")
        with path.open("rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise UserError(f"Sandbox input must be a regular file with no other links: {name}")
            data = source.read(MAX_INPUT_BYTES - total + 1)
        total += len(data)
        if total > MAX_INPUT_BYTES:
            raise UserError("Sandbox inputs exceed the 16 MiB limit.")
        if digest(data) != expected:
            raise UserError(f"Sandbox input changed after the source scan: {name}")
        files[name] = data.decode("utf-8")
    return files


def _valid_text(text, limit):
    try:
        return isinstance(text, str) and "\0" not in text and len(text.encode("utf-8")) <= limit
    except UnicodeError:
        return False


def _payload(root, spec, observed, *, overrides=None, writer=None):
    # Always verify the original bytes, including files the proposal replaces.
    files = read_inputs(root, spec, observed)
    if writer is not None:
        request = {"files": files, **writer}
    else:
        if overrides is not None:
            if not isinstance(overrides, dict) or not overrides.keys() <= files.keys():
                raise UserError("Candidate files must stay within the check's approved manifest.")
            if not all(_valid_text(value, MAX_WRITABLE_BYTES) for value in overrides.values()):
                raise UserError("Candidate files must contain bounded UTF-8 text.")
            files.update(overrides)
            if sum(len(text.encode("utf-8")) for text in files.values()) > MAX_INPUT_BYTES:
                raise UserError("Candidate inputs exceed the 16 MiB limit.")
        request = {"files": files, "argv": spec["argv"]}
    return json.dumps(request, ensure_ascii=False).encode("utf-8")


def _run_args(image, operation, token, seconds, *, writer=False):
    program = _ISOLATION + _STAGE + _EDIT if writer else _BOOTSTRAP
    return [
        "run", "--rm", "--interactive", "--pull=never", "--name", "glass-" + token,
        "--label", "glass.operation=" + operation, "--label", "glass.execution=" + token,
        "--user=65534:65534", "--network=none", "--read-only", "--ipc=none",
        "--cap-drop=ALL", "--security-opt=no-new-privileges", "--no-healthcheck", "--log-driver=none",
        "--cpus=1", "--memory=512m", "--memory-swap=512m", "--pids-limit=64",
        "--tmpfs", "/workspace:rw,noexec,nosuid,nodev,size=64m,mode=1777",
        "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777",
        "--workdir=/workspace", "--env=HOME=/tmp", "--entrypoint=python3",
        image, "-I", "-S", "-B", "-c", program, str(seconds),
    ]


def _cleanup(base, token, tmp, env):
    # A killed docker client can leave its container running. Remove only this
    # invocation by full ID, even when the caller is already cancelled.
    listing = ["container", "ls", "--all", "--quiet", "--no-trunc", "--filter", "label=glass.execution=" + token]
    ids = _client(base, listing, tmp, env, 3)
    if ids:
        if not re.fullmatch("[a-f0-9]{64}", ids):
            raise UserError(f"Cannot confirm ownership of Docker container glass-{token}.")
        try:
            _client(base, ["container", "rm", "--force", ids], tmp, env, 3)
        except UserError:
            # The daemon may already have auto-removed the stopped container.
            if _client(base, listing, tmp, env, 3):
                raise


def _execute(root, operation, spec, observed, folder, timeout, stop, on_start, receipt, inspected,
             *, overrides=None, writer=None):
    from .runner import stream_process
    deadline = time.monotonic() + timeout
    policy = spec["sandbox"]
    receipt.update(backend="docker", image=policy["image"], completed=False)
    if policy["image"] not in inspected:
        inspect_image(root, policy["image"], timeout, stop)
        inspected.add(policy["image"])
    token = uuid.uuid4().hex
    with _local_client(root) as (base, tmp, env):
        payload = _payload(root, spec, observed, overrides=overrides, writer=writer)
        receipt.update(manifest_sha256=manifest_digest(policy, observed, overrides=overrides), execution=token)
        seconds = _remaining(deadline)
        args = _run_args(policy["image"], operation, token, seconds, writer=writer is not None)
        try:
            code = stream_process([*base, *args], tmp, None, folder, seconds, lambda line: None,
                                  stop, env, on_start, 1, input_data=payload)
        finally:
            try:
                _cleanup(base, token, tmp, env)
            except UserError as exc:
                raise UserError(f"Could not confirm cleanup of glass-{token}. Inspect Docker. {exc}") from exc
        if code in {125, 126, 127}:
            detail = redact(read_text(folder / "stderr.log"))[:500].strip()
            action = "writer" if writer is not None else "check"
            raise UserError(f"Docker {action} could not run (exit {code}). {detail}")
        receipt["file_count"] = len(policy["files"])
        return code


def run_check(root, operation, spec, observed, folder, timeout, stop, on_start, receipt, inspected,
              *, overrides=None):
    """Check either the current snapshot or a validated candidate in a new container."""
    code = _execute(root, operation, spec, observed, folder, timeout, stop, on_start, receipt, inspected,
                    overrides=overrides)
    receipt["completed"] = True
    return code


def _unique_files(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise UserError("Docker writer returned duplicate file paths.")
    return result


def run_writer(root, operation, spec, observed, folder, timeout, stop, receipt, inspected, *, writable, edits):
    """Return untrusted changed texts for independent replay and validation by the controller."""
    receipt.update(kind="writer", completed=False)
    if (not isinstance(writable, (list, tuple, set)) or not writable
            or any(not isinstance(name, str) or name not in spec["sandbox"]["files"] for name in writable)
            or len(set(writable)) != len(writable)):
        raise UserError("Writable files must be distinct approved sandbox inputs.")
    validate_edit_count(edits, writable)
    edited = set()
    for edit in edits:
        if (not isinstance(edit, dict) or set(edit) != {"path", "find", "replace"}
                or not isinstance(edit["path"], str) or edit["path"] not in writable or not edit["find"]
                or not all(_valid_text(edit[k], 64 * 1024) for k in ("find", "replace"))):
            raise UserError("Each edit needs a writable path, nonempty search and bounded replacement.")
        edited.add(edit["path"])
    code = _execute(root, operation, spec, observed, folder, timeout, stop, None, receipt, inspected,
                    writer={"writable": list(writable), "edits": edits})
    if code:
        raise UserError(f"Docker writer failed (exit {code}). Inspect its stderr.log.")
    try:
        raw = (folder / "events.jsonl").read_bytes().decode("utf-8")
        changed = json.loads(raw, object_pairs_hook=_unique_files)
    except (ValueError, OSError, RecursionError) as exc:
        raise UserError("Docker writer did not return valid UTF-8 JSON.") from exc
    if (not isinstance(changed, dict) or changed.keys() != edited
            or any(not _valid_text(text, MAX_WRITABLE_BYTES) or digest(text) == observed["files"][name]
                   for name, text in changed.items())):
        raise UserError("Docker writer must return exactly the edited files with changed UTF-8 contents.")
    receipt["completed"] = True
    return changed
