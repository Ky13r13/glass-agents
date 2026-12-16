from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import tempfile
import threading
import tomllib
import uuid


class UserError(Exception):
    """An actionable error that does not need a traceback."""


_store_init_guard = threading.Lock()


DEFAULTS = {
    "context_budget": 6000,
    "local_context_budget": 1200,
    "max_file_bytes": 98304,
    "max_files": 5000,
    "max_scan_bytes": 25000000,
    "max_workers": 2,
    "timeout_seconds": 1800,
    "codex_bin": "codex",
    "opencode_bin": "opencode",
    "ollama_url": "http://127.0.0.1:11434",
    "local_model": "agentctl-helper:latest",
    "local_base_model": "qwen2.5-coder:3b-instruct-q4_K_M",
    "local_num_ctx": 4096,
    "local_num_predict": 512,
}

CONFIG_TEXT = '''# agentctl 0.1 -- Linux / GTX 1050 Ti 4 GB starting profile.
# Budgets are approximate prompt estimates, not model or billing limits.
context_budget = 6000
local_context_budget = 1200
max_file_bytes = 98304
max_files = 5000
max_scan_bytes = 25000000
max_workers = 2
timeout_seconds = 1800
# Executable paths (codex_bin, opencode_bin, claude_cli_path) live in the user-level
# Glass config, not here: see `agentctl settings`.
ollama_url = "http://127.0.0.1:11434"
local_model = "agentctl-helper:latest"
local_num_ctx = 4096
local_num_predict = 512
'''


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def new_id():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]


def tokens(text):
    # Deliberately dependency-free. This is NOT a model tokenizer.
    return math.ceil(len(text.encode("utf-8")) / 3)


def digest(data):
    if isinstance(data, str):
        data = data.encode()
    return hashlib.sha256(data).hexdigest()


def write_text(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if is_link(path):
        raise UserError(f"Refusing to overwrite a symlink: {path}")
    fd, name = tempfile.mkstemp(prefix=".agentctl-tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def write_json(path, obj):
    write_text(path, json.dumps(obj, indent=2, ensure_ascii=False) + "\n")


def read_text(path):
    return Path(path).read_text(encoding="utf-8", errors="replace")


# Repository-local Git configuration can name programs that Git runs during ordinary
# read commands (core.fsmonitor on status/ls-files, hooks, external diff drivers).
# A cloned/extracted repository or a tampering agent controls that file, so every
# Git command Glass runs disables those settings.
GIT_SAFE_CONFIG = ["-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}",
                   "-c", "diff.external=", "-c", "core.sshCommand=", "-c", "protocol.ext.allow=never"]


def safe_git(argv):
    """Insert GIT_SAFE_CONFIG after the git executable in an argv."""
    argv = list(argv)
    if argv and Path(argv[0]).name in {"git", "git.exe"}:
        return [argv[0], *GIT_SAFE_CONFIG, *argv[1:]]
    return argv


def package_env():
    """Environment for `python -m agentctl.*` workers: this checkout first on the import path."""
    env = dict(os.environ, PYTHONUTF8="1")
    package = str(Path(__file__).resolve().parent.parent)
    env["PYTHONPATH"] = package + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env


def run_command(argv, cwd=None, timeout=15, check=False):
    from .processes import native_argv
    argv = safe_git(argv)
    try:
        p = subprocess.run(native_argv(argv), cwd=cwd, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        if check:
            raise UserError(f"Could not run {argv[0]}: {exc}") from exc
        return None
    if check and p.returncode:
        raise UserError(p.stderr.decode(errors="replace").strip() or f"{argv[0]} exited {p.returncode}")
    return p


def project_root(path):
    path = Path(path).expanduser().resolve()
    if not path.is_dir():
        raise UserError(f"Not a directory: {path}")
    for parent in [path, *path.parents]:
        if any((parent / ".agentctl" / name).is_file() for name in ("config.toml", "agents.json")):
            return parent
    result = run_command(["git", "rev-parse", "--show-toplevel"], path)
    if result and result.returncode == 0:
        return Path(result.stdout.decode().strip()).resolve()
    return path


def is_link(path):
    if os.name != "nt":
        return path.is_symlink()
    try:
        return bool(path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except (FileNotFoundError, NotADirectoryError):
        return False


def state_dir(root):
    result = root / ".agentctl"
    if is_link(result):
        raise UserError(".agentctl must be a real directory, not a symlink.")
    for name in ("runs", "plans", "teams", "benchmarks", "proposals", "state.sqlite3", "HANDOFF.md", "handoff.json", "config.toml", "operation.lock",
                 "feedback.lock", "dashboard.lock", "dashboard-jobs.json", "dashboard-settings.json"):
        if is_link(result / name):
            raise UserError(f"agentctl state must not contain symlinked storage: {name}")
    return result


# Settings that name a program to run. A project file must not choose these: a cloned or
# downloaded repository could otherwise make Glass execute a script it ships.
EXECUTABLE_KEYS = ("codex_bin", "opencode_bin", "claude_cli_path")

USER_SETTING_KEYS = (*EXECUTABLE_KEYS, "local_model", "web_research")


def user_config_dir():
    override = os.environ.get("GLASS_CONFIG_HOME")
    if override:
        return Path(override)
    if os.name == "nt":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "glass"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "glass"


def user_config_path():
    return user_config_dir() / "config.toml"


def executable_setting(key, value):
    """Accept a command name resolved on PATH, or an absolute path. Reject relative paths."""
    if not isinstance(value, str) or not value.strip() or len(value) > 1000 or "\x00" in value:
        raise UserError(f"{key} must be a command name or an absolute path of at most 1000 characters.")
    value = value.strip()
    if not Path(value).is_absolute() and ("/" in value or "\\" in value or value.startswith(".")):
        raise UserError(f"{key} must be a command name on PATH or an absolute path, not a relative path: {value}")
    return value


def user_setting(key, value):
    if key == "web_research":
        if value not in ("on", "off"):
            raise UserError("Choose on or off for hosted web research.")
        return value
    if key == "local_model":
        if not isinstance(value, str) or not value.strip() or len(value) > 200 or not value.isprintable():
            raise UserError("Choose a local model ID of at most 200 printable characters.")
        return value.strip()
    return executable_setting(key, value)


def load_user_config():
    path = user_config_path()
    if not path.is_file():
        return {}
    try:
        supplied = tomllib.loads(read_text(path))
    except tomllib.TOMLDecodeError as exc:
        raise UserError(f"Invalid {path}: {exc}") from exc
    unknown = set(supplied) - set(USER_SETTING_KEYS)
    if unknown:
        raise UserError(f"Unknown keys in {path}: {', '.join(sorted(unknown))}")
    return {key: user_setting(key, value) for key, value in supplied.items()}


def save_user_settings(updates):
    """Merge settings into the user config. An empty value removes the key."""
    values = load_user_config()
    for key, value in updates.items():
        if key not in USER_SETTING_KEYS:
            raise UserError(f"Unknown setting: {key}")
        if value is None or (isinstance(value, str) and not value.strip()):
            values.pop(key, None)
        else:
            values[key] = user_setting(key, value)
    lines = ["# Glass user settings. Executable paths are kept here, outside projects,",
             "# so a repository cannot choose what Glass runs.", ""]
    lines += [f"{key} = {json.dumps(values[key])}" for key in USER_SETTING_KEYS if key in values]
    write_text(user_config_path(), "\n".join(lines) + "\n")
    return values


def load_config(root):
    cfg = DEFAULTS.copy()
    path = state_dir(root) / "config.toml"
    if path.exists():
        try:
            supplied = tomllib.loads(read_text(path))
        except tomllib.TOMLDecodeError as exc:
            raise UserError(f"Invalid {path}: {exc}") from exc
        unknown = set(supplied) - set(DEFAULTS)
        if unknown:
            raise UserError(f"Unknown configuration keys: {', '.join(sorted(unknown))}")
        for key in EXECUTABLE_KEYS:
            if key not in supplied:
                continue
            # Older generated configs contain the default command names; those are harmless.
            if supplied[key] == DEFAULTS.get(key):
                del supplied[key]
                continue
            raise UserError(
                f"{key} in {path} is no longer read: an executable path in a project file lets the repository "
                f"choose what Glass runs. Delete that line and run `agentctl settings --{key.replace('_', '-')} PATH` "
                f"(saved in {user_config_path()}), or set it in the dashboard under Connections.")
        cfg.update(supplied)
    cfg["web_research"] = "on"
    cfg.update(load_user_config())
    cfg.setdefault("claude_cli_path", None)
    for key, value in DEFAULTS.items():
        if isinstance(value, int):
            if type(cfg[key]) is not int or cfg[key] < 1:
                raise UserError(f"{key} must be a positive integer.")
        elif not isinstance(cfg[key], str) or not cfg[key]:
            raise UserError(f"{key} must be a non-empty string.")
    if cfg["max_workers"] > 8:
        raise UserError("max_workers must be <= 8. Start with 2 on this machine.")
    if cfg["local_context_budget"] + cfg["local_num_predict"] + 512 > cfg["local_num_ctx"]:
        raise UserError("Local prompt budget + output allowance + 512 must fit local_num_ctx.")
    return cfg


def require_init(root):
    if not (state_dir(root) / "config.toml").exists():
        raise UserError("Run `agentctl init` in this project first.")


@contextlib.contextmanager
def lock(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise UserError(f"Another operation holds {path}. Wait for it to finish.") from exc
        except PermissionError as exc:
            if os.name != "nt":
                raise
            raise UserError(f"Could not lock {path}. Check permissions and other running operations.") from exc
        try:
            # A feedback worker may outlive the launcher that owned operation.lock.
            # Probe while holding the project lock so another writer cannot enter.
            if path.name == "operation.lock" and path.with_name("feedback.lock").exists():
                with lock(path.with_name("feedback.lock")):
                    pass
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def local_lock():
    base = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state")))
    return lock(base / "agentctl" / "local-model.lock")


class Store:
    def __init__(self, root):
        self.root = root
        self.path = state_dir(root) / "state.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Serialize first-time WAL/table setup across simultaneous reader starts.
        with _store_init_guard:
            with self.connect() as db:
                db.execute("CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, created TEXT NOT NULL, data TEXT NOT NULL)")
                # Scan newest first without sorting every run's large snapshot JSON.
                db.execute("CREATE INDEX IF NOT EXISTS runs_created ON runs(created)")
                db.execute("CREATE TABLE IF NOT EXISTS feedback_journal "
                           "(id TEXT PRIMARY KEY, attempt INTEGER NOT NULL, data TEXT NOT NULL, "
                           "access_changed INTEGER NOT NULL DEFAULT 0)")
                db.execute("CREATE TABLE IF NOT EXISTS criterion_history "
                           "(run_id TEXT, criterion TEXT, finished TEXT, status TEXT, PRIMARY KEY(run_id, criterion))")
                db.execute("CREATE INDEX IF NOT EXISTS criterion_recent ON criterion_history(criterion, finished)")

    @contextlib.contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        try:
            db.execute("PRAGMA journal_mode=WAL")
            with db:
                yield db
        finally:
            db.close()

    def save(self, record):
        with self.connect() as db:
            db.execute("INSERT INTO runs VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
                       (record["id"], record["created"], json.dumps(record)))
            if (record.get("requirements") or {}).get("criteria"):
                from .criterion_memory import remember
                remember(db, record)

    def delete(self, run_id):
        with self.connect() as db:
            db.execute("DELETE FROM criterion_history WHERE run_id=?", (run_id,))
            db.execute("DELETE FROM feedback_journal WHERE id=?", (run_id,))
            db.execute("DELETE FROM runs WHERE id=?", (run_id,))

    def ids(self):
        with self.connect() as db:
            return {row[0] for row in db.execute("SELECT id FROM runs")}

    def get(self, run_id=None):
        with self.connect() as db:
            if run_id:
                row = db.execute("SELECT data FROM runs WHERE id=?", (run_id,)).fetchone()
            else:
                row = db.execute("SELECT data FROM runs ORDER BY created DESC, rowid DESC LIMIT 1").fetchone()
        if not row:
            raise UserError("No matching run. Use `agentctl start` first.")
        return json.loads(row[0])

    def latest_task(self):
        """Select an operator task, skipping internal native peer turns."""
        with self.connect() as db:
            # Older native turns predate run_kind but have an output schema.
            # A parent alone is ambiguous because follow-ups have one too.
            for (data,) in db.execute("SELECT data FROM runs ORDER BY created DESC, rowid DESC"):
                record = json.loads(data)
                if record.get("run_kind") != "peer" and not record.get("output_schema_file"):
                    return record
        raise UserError("No matching task. Use `agentctl start` first.")

    # Per-file snapshot maps make records large; listings that only display runs can omit them.
    SNAPSHOT_FIELDS = ("before", "after")

    def list(self, limit=20, summary=False):
        query = "SELECT data FROM runs ORDER BY created DESC, rowid DESC LIMIT ?"
        with self.connect() as db:
            if summary:
                try:
                    paths = ", ".join("'$." + name + "'" for name in self.SNAPSHOT_FIELDS)
                    rows = db.execute(f"SELECT json_remove(data, {paths}) FROM runs ORDER BY created DESC, rowid DESC LIMIT ?",
                                      (limit,)).fetchall()
                    return [json.loads(row[0]) for row in rows]
                except sqlite3.OperationalError:
                    pass  # SQLite without JSON support: drop the fields after parsing.
            rows = db.execute(query, (limit,)).fetchall()
        records = [json.loads(row[0]) for row in rows]
        if summary:
            for record in records:
                for name in self.SNAPSHOT_FIELDS:
                    record.pop(name, None)
        return records


def safe_terminal(text):
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", str(text))
