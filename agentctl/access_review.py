"""Build a credential-free summary of the access Glass can establish."""
import json
from pathlib import Path
import shutil

from .adapters import connection_info, runtime_access
from .agent_config import workflow_members
from .common import UserError, digest
from .dashboard_teams import read_team_config
from .project import redact
from .trust import trust_status
from .workflows import template_config


BOUNDARIES = {
    "local": "The model receives a prepared context packet. This runtime has no direct file or shell tools.",
    "claude-sdk": "Glass file tools read scanned project text. Assigned commands, MCP servers and peers can extend access.",
    "codex": "Codex controls filesystem and network access. Glass cannot establish a project-only read boundary.",
    "codex-local": "Codex controls filesystem and network access. Glass cannot establish a project-only read boundary.",
    "opencode": "OpenCode controls filesystem and network access. Glass cannot establish a project-only read boundary.",
}


def fingerprint(plan):
    return digest(json.dumps(plan, sort_keys=True))


def review(root, cfg, spec):
    backend = spec.get("backend", "codex")
    revision = None
    workflow = None
    config = {"agents": {}, "tools": {}, "mcp_servers": {}}
    roles = []
    if spec.get("template"):
        workflow = spec["template"]
        config = template_config(workflow, spec.get("template_backend", "codex"), model=spec.get("model"))
        names = workflow_members(config, workflow)
    elif backend == "claude-sdk":
        config, revision = read_team_config(root)
        if "agent" in spec:
            name = spec["agent"]
            if not isinstance(name, str) or name not in config["agents"]:
                raise UserError("Choose a saved agent to review.")
            names = [name]
        else:
            workflow = spec.get("agent_workflow") or "default"
            if not isinstance(workflow, str) or workflow not in config["workflows"]:
                raise UserError("Choose a saved workflow to review.")
            names = workflow_members(config, workflow)
    else:
        names = []
    for name in names:
        agent = config["agents"][name]
        model = spec.get("model") if agent["backend"] == "claude-sdk" else None
        scope = agent["write_scope"]
        roles.append(role(root, cfg, name, agent["backend"], model or agent.get("model"),
                          scope, agent["project_tools"], agent["mcp_servers"]))
    if not roles:
        scope = (spec.get("write_scope") or ["**"]) if spec.get("permission") == "workspace-write" else []
        roles.append(role(root, cfg, "Agent", backend, spec.get("model"), scope, [], []))
    trust = trust_status(root, config)
    from .requirements import QUESTIONS
    selected = config.get("workflows", {}).get(workflow, {})
    checks = selected.get("required_checks", [])
    fields = {}
    sandboxes = {}
    for name in dict.fromkeys(checks):
        tool = config["tools"][name]
        if "sandbox" in tool:
            sandboxes[name] = {**tool["sandbox"], "timeout_seconds": tool["timeout_seconds"]}
    if sandboxes:
        from .sandbox import LIMITS
        fields.update(check_sandboxes=sandboxes, sandbox_limits=LIMITS)
    if selected.get("planner"):
        fields.update(requirement_questions=QUESTIONS, supports_criteria=selected.get("type") == "feedback")
    return {**fields, "project": str(root), "roles": roles, "revision": revision,
            "includes": spec.get("includes", []), "commands_approved": trust["trusted"],
            "required_checks": checks}


def role(root, cfg, name, backend, model, scope, tools, servers):
    if not isinstance(backend, str) or backend not in BOUNDARIES:
        raise UserError("Choose a supported runtime to review.")
    connection = connection_info(root, backend, model, cfg)
    key = {"codex": "codex_bin", "codex-local": "codex_bin", "opencode": "opencode_bin",
           "claude-sdk": "claude_cli_path"}.get(backend)
    executable = cfg.get(key)
    resolved = (shutil.which(executable) or executable) if executable else None
    shell, research = runtime_access(cfg, backend)
    return {"name": name, "backend": backend, "shell": shell, "web": research, "read": BOUNDARIES[backend], "write": scope,
            "provider": redact(str(connection["provider"])), "model": redact(str(connection["model"])),
            "endpoint": redact(connection["endpoint"]) if connection["endpoint"] else None,
            "executable": resolved, "tools": tools, "servers": servers,
            "runtime_integrations": [redact(item["name"]) for item in connection.get("integrations", [])]}
