"""Validate operator scopes and read live permissions from the owning dashboard."""
import http.client
import json
from pathlib import PureWindowsPath

from .common import UserError


def write_scopes(value):
    if not isinstance(value, list) or len(value) > 30:
        raise UserError("Enter up to 30 project-relative paths or globs.")
    scopes = []
    for item in value:
        if not isinstance(item, str):
            raise UserError("Write scopes must be project-relative paths or globs.")
        scope = item.strip()
        path = PureWindowsPath(scope)
        if (not scope or len(scope) > 300 or path.anchor or ".." in path.parts or not path.parts
                or ":" in scope or any(ord(c) < 32 for c in scope)):
            raise UserError("Write scopes must be project-relative paths or globs.")
        clean = path.as_posix()
        if clean not in scopes:
            scopes.append(clean)
    return scopes


def validate_agent_access(config, workflow, actor, scopes):
    agent = config["agents"].get(actor)
    if agent is None:
        raise UserError("Choose an agent in this run.")
    kind = config["workflows"][workflow]
    if scopes and (kind.get("reviewer") == actor or agent["backend"] in {"local", "codex-local"}):
        raise UserError("Reviewers and Ollama agents must stay read-only.")
    if scopes and actor in kind.get("prerequisites", []):
        raise UserError("Prerequisite agents must stay read-only.")
    if agent["backend"] == "opencode":
        raise UserError("OpenCode access is managed by its own CLI.")


def read_operator_scope(control, actor):
    connection = http.client.HTTPConnection("127.0.0.1", control["port"], timeout=3)
    try:
        from urllib.parse import urlencode
        query = urlencode({"id": control["id"], "agent": actor})
        connection.request("GET", "/internal/run-access?" + query,
                           headers={"X-Glass-Worker": control["token"]})
        response = connection.getresponse()
        if response.status != 200:
            raise UserError("Could not confirm the current operator write scope.")
        result = json.loads(response.read(16384))
        return None if result is None else write_scopes(result)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise UserError("The dashboard could not confirm the current operator write scope.") from exc
    finally:
        connection.close()
