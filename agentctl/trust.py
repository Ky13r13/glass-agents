"""Operator approval for the commands a project's agent configuration can make Glass run.

agents.json is meant to be committed, so a cloned or downloaded repository can ship one.
Its project tools (argv) and MCP servers (commands or URLs) are executable. Glass runs
them only after the operator has approved that exact set on this computer, for this
project folder. Approvals are stored outside every project, in the user config directory.
"""
from __future__ import annotations

import json
from pathlib import Path

from .common import UserError, digest, lock, now, read_text, user_config_dir, write_json
from .project import redact

MAX_APPROVALS_PER_PROJECT = 20


def execution_surface(config):
    """The parts of an agent configuration that start processes or contact servers."""
    tools = {}
    for name, spec in sorted(config.get("tools", {}).items()):
        # Keep existing approvals for unchanged host tools. Switching execution targets
        # or changing the sandbox inputs, limits or image requires fresh approval.
        tool = {"argv": spec["argv"], "cwd": spec.get("cwd", ".")}
        if spec.get("pass_env"):
            tool["pass_env"] = sorted(spec["pass_env"])
        if spec.get("allow_option_like_inputs"):
            tool["allow_option_like_inputs"] = True
        if "sandbox" in spec:
            from .sandbox import LIMITS
            tool.update(sandbox=spec["sandbox"], timeout_seconds=spec.get("timeout_seconds", 120), limits=LIMITS)
        tools[name] = tool
    servers = {name: spec for name, spec in sorted(config.get("mcp_servers", {}).items())}
    return {"tools": tools, "mcp_servers": servers}


def surface_digest(surface):
    return digest(json.dumps(surface, sort_keys=True, separators=(",", ":"), ensure_ascii=False))


def store_path():
    return user_config_dir() / "trusted-commands.json"


def project_key(root):
    return str(Path(root).resolve())


def load_store():
    path = store_path()
    if not path.is_file() or path.is_symlink():
        return {"version": 1, "projects": {}}
    try:
        data = json.loads(read_text(path))
    except ValueError as exc:
        raise UserError(f"Invalid trust store {path}: {exc}. Fix or delete it, then approve again.") from exc
    if not isinstance(data, dict) or not isinstance(data.get("projects"), dict):
        raise UserError(f"Invalid trust store {path}. Fix or delete it, then approve again.")
    return data


def describe(surface):
    """A readable, redacted listing for the operator to review."""
    lines = []
    for name, spec in surface["tools"].items():
        target = "Disposable Docker" if "sandbox" in spec else "Project host"
        lines.append(f"  tool {name} · {target} · {json.dumps(spec['argv'], ensure_ascii=False)} (cwd {spec['cwd']})")
        if spec.get("pass_env"):
            lines.append("    Additional host variables: " + ", ".join(spec["pass_env"]))
        if spec.get("allow_option_like_inputs"):
            lines.append("    Allows option-like input arguments")
        if "sandbox" in spec:
            policy = spec["sandbox"]
            lines += [f"    Local image {policy['image']}", "    Network disabled · no host mounts · no host fallback",
                      f"    {spec['limits']} · {spec['timeout_seconds']}s timeout",
                      f"    Input files {json.dumps(policy['files'], ensure_ascii=False)}"]
    for name, spec in surface["mcp_servers"].items():
        lines.append(f"  MCP server {name}: {json.dumps(spec, ensure_ascii=False, sort_keys=True)}")
    return redact("\n".join(lines))


def trust_status(root, config):
    surface = execution_surface(config)
    required = bool(surface["tools"] or surface["mcp_servers"])
    sha = surface_digest(surface)
    approved = load_store()["projects"].get(project_key(root), {}).get("approvals", []) if required else []
    trusted = not required or any(isinstance(a, dict) and a.get("sha256") == sha for a in approved)
    return {"required": required, "trusted": trusted, "sha256": sha, "surface": surface,
            "description": describe(surface), "store": str(store_path())}


def require_trust(root, config):
    status = trust_status(root, config)
    if not status["trusted"]:
        count = len(status["surface"]["tools"]) + len(status["surface"]["mcp_servers"])
        raise UserError(
            f"This project's agent configuration defines {count} command(s) or MCP server(s) that Glass would run, "
            "and they have not been approved on this computer. A repository can ship agents.json, so review them first: "
            "run `agentctl agents trust`, or open Teams in the dashboard.\n" + status["description"])
    return status


def grant_trust(root, config, expected_sha=None):
    """Approve the current command set. expected_sha guards against approving something other than what was shown."""
    status = trust_status(root, config)
    if expected_sha is not None and expected_sha != status["sha256"]:
        raise UserError("The configured commands changed after you reviewed them. Reload and review them again.")
    if not status["required"] or status["trusted"]:
        return status
    with lock(user_config_dir() / "trusted-commands.lock"):
        data = load_store()
        entry = data["projects"].setdefault(project_key(root), {})
        approvals = [a for a in entry.get("approvals", []) if isinstance(a, dict) and a.get("sha256") != status["sha256"]]
        approvals.append({"sha256": status["sha256"], "approved": now(), "summary": status["description"][:4000]})
        entry["approvals"] = approvals[-MAX_APPROVALS_PER_PROJECT:]
        write_json(store_path(), data)
    return dict(status, trusted=True)
