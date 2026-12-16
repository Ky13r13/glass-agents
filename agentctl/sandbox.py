"""Disposable Docker execution for approved, static controller checks."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time
import uuid

from .common import UserError, digest, read_text
from .project import allowed, ignore_patterns, redact
from .recovery import fingerprint

LIMITS = "1 CPU, 512 MiB RAM, 64 processes, 64 MiB workspace, 16 MiB temporary storage"
MAX_INPUT_BYTES = 16 * 1024 * 1024
LOCAL_ENGINE = "npipe:////./pipe/docker_engine" if os.name == "nt" else "unix:///var/run/docker.sock"

# Run as PID 1 in the approved Linux Python image. The alarm survives loss of
# the launcher. Exiting PID 1 terminates descendants, and Docker removes the
# container. Materialize the selected files only after the isolation checks.
_BOOTSTRAP = r"""
import json, os, signal, socket, subprocess, sys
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

request = json.load(sys.stdin.buffer)
for name, source in request['files'].items():
    path = Path(name)
    require(not path.is_absolute() and '..' not in path.parts, 'relative input path')
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('xb') as f:
        f.write(source.encode('utf-8'))
child = subprocess.run(request['argv'], stdin=subprocess.DEVNULL)
sys.exit(child.returncode if child.returncode >= 0 else 128 - child.returncode)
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


def manifest_digest(policy, observed):
    return fingerprint({name: observed["files"][name] for name in policy["files"]})


def matches(receipt, policy, observed):
    """Only a completed sandbox invocation against this manifest can supply evidence."""
    if not policy:
        return receipt is None
    try:
        return (isinstance(receipt, dict) and receipt.get("completed") is True
                and receipt.get("backend") == "docker" and receipt.get("image") == policy["image"]
                and receipt.get("file_count") == len(policy["files"])
                and receipt.get("manifest_sha256") == manifest_digest(policy, observed))
    except (KeyError, TypeError):
        return False


def _payload(root, spec, observed):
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
    return json.dumps({"files": files, "argv": spec["argv"]}, ensure_ascii=False).encode("utf-8")


def _run_args(image, operation, token, seconds):
    return [
        "run", "--rm", "--interactive", "--pull=never", "--name", "glass-" + token,
        "--label", "glass.operation=" + operation, "--label", "glass.execution=" + token,
        "--user=65534:65534", "--network=none", "--read-only", "--ipc=none",
        "--cap-drop=ALL", "--security-opt=no-new-privileges", "--no-healthcheck", "--log-driver=none",
        "--cpus=1", "--memory=512m", "--memory-swap=512m", "--pids-limit=64",
        "--tmpfs", "/workspace:rw,noexec,nosuid,nodev,size=64m,mode=1777",
        "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777",
        "--workdir=/workspace", "--env=HOME=/tmp", "--entrypoint=python3",
        image, "-I", "-S", "-B", "-c", _BOOTSTRAP, str(seconds),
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


def run_check(root, operation, spec, observed, folder, timeout, stop, on_start, receipt, inspected):
    """Run an approved check without passing a host directory or the host tool input."""
    from .runner import stream_process
    deadline = time.monotonic() + timeout
    policy = spec["sandbox"]
    if policy["image"] not in inspected:
        inspect_image(root, policy["image"], timeout, stop)
        inspected.add(policy["image"])
    token = uuid.uuid4().hex
    with _local_client(root) as (base, tmp, env):
        payload = _payload(root, spec, observed)
        receipt.update(manifest_sha256=manifest_digest(policy, observed), execution=token)
        seconds = _remaining(deadline)
        args = _run_args(policy["image"], operation, token, seconds)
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
            raise UserError(f"Docker check could not run (exit {code}). {detail}")
        receipt.update(completed=True, file_count=len(policy["files"]))
        return code
