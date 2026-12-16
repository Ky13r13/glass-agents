"""Project-local definitions for tools, managed agents and feedback workflows."""
from __future__ import annotations

import copy
import fnmatch
import json
import ntpath
from pathlib import Path, PureWindowsPath
import re

from .common import UserError, digest, is_link, read_text, state_dir, write_json
from .project import SKIP_DIRS, SKIP_FILES, secret_path
from .skills import validate_names
from .tool_broker import delegates_to_local

NAME = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]{0,39}")
BACKENDS = {"claude-sdk", "codex", "opencode", "local", "codex-local"}
MAX_MANAGED_AGENTS = 250
LIMITS = {"max_iterations": None, "max_agent_calls": None, "max_tool_calls": None,
          "max_depth": 3, "timeout_seconds": 3600, "max_turns_per_agent": None,
          "max_reported_cost_usd": 10.0}


def config_path(root, path=None):
    root = Path(root).resolve()
    target = Path(path or ".agentctl/agents.json")
    if not target.is_absolute():
        target = root / target
    if not target.resolve().is_relative_to(root):
        raise UserError("Agent configuration must be inside the project.")
    relative = target.relative_to(root)
    if any(is_link(root.joinpath(*relative.parts[:i])) for i in range(1, len(relative.parts) + 1)):
        raise UserError("Agent configuration must not use symlinks.")
    return target


def starter_config():
    return {
        "version": 1,
        "agents": {
            "worker": {"backend": "claude-sdk", "instructions": "Complete the operator's task in the existing project. Reuse existing code. Use project tools and ask advisor for focused help when useful. Respond to review feedback with a focused revision. Preserve unrelated files and project guidance.",
                       "write_scope": ["**"], "peers": ["advisor"], "project_tools": [], "skills": ["ponytail"]},
            "reviewer": {"backend": "claude-sdk", "instructions": "Independently inspect the worker's result against the operator's task and actual project evidence. Return accept, revise, or reject with concrete feedback. Do not claim checks ran without tool evidence.",
                         "write_scope": [], "peers": [], "project_tools": [], "skills": ["ponytail"]},
            "advisor": {"backend": "claude-sdk", "instructions": "Inspect the requested narrow question and return concise evidence, file paths and uncertainties. Do not edit files.",
                        "write_scope": [], "peers": [], "project_tools": [], "skills": ["ponytail"]},
        },
        "tools": {},
        "mcp_servers": {},
        "workflows": {"default": {"worker": "worker", "reviewer": "reviewer",
                                   "required_checks": [], **LIMITS}},
    }


def schema_dependencies():
    try:
        from jsonschema import Draft202012Validator
        return Draft202012Validator
    except ImportError as exc:
        raise UserError("Agent tools need jsonschema. Install the optional runtime: python3 -m pip install '.[agents]' from the agentctl source folder.") from exc


def validate_schema(schema):
    if not isinstance(schema, dict):
        raise UserError("Tool schemas must be JSON Schema objects.")
    def visit(value):
        if isinstance(value, dict):
            if "$ref" in value and (not isinstance(value["$ref"], str) or not value["$ref"].startswith("#")):
                raise UserError("Tool schemas must be self-contained; external $ref values are not supported.")
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    visit(schema)
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        return
    try:
        Draft202012Validator.check_schema(schema)
    except Exception as exc:
        raise UserError(f"Invalid tool JSON Schema: {exc.message}") from exc


def validate_value(value, schema):
    validator = schema_dependencies()(schema)
    error = next(validator.iter_errors(value), None)
    if error:
        location = ".".join(str(p) for p in error.path) or "value"
        if error.validator == "maxLength" and location == "plan":
            raise UserError(f"Invalid plan: {len(error.instance)} characters exceeds the limit of "
                            f"{error.validator_value}. Ask the planner for shorter steps.")
        raise UserError(f"Invalid {location}: {error.message}")


def unconstrained(schema, where="input"):
    """Return the first location where a schema accepts open-ended text, or None if fully constrained."""
    if not isinstance(schema, dict):
        return where
    if "enum" in schema or "const" in schema:
        return None
    for key in ("anyOf", "oneOf"):
        if key in schema:
            options = schema[key]
            if not isinstance(options, list) or not options:
                return where
            return next((p for i, o in enumerate(options) if (p := unconstrained(o, f"{where}.{key}[{i}]"))), None)
    kind = schema.get("type")
    if kind in {"integer", "number", "boolean", "null"}:
        return None
    if kind == "string":
        pattern = schema.get("pattern")
        return None if isinstance(pattern, str) and pattern.startswith("^") and pattern.endswith("$") else where
    if kind == "array":
        return unconstrained(schema.get("items"), where + "[]")
    if kind == "object":
        if schema.get("additionalProperties", True) is not False or "patternProperties" in schema:
            return where
        properties = schema.get("properties", {})
        if not isinstance(properties, dict):
            return where
        return next((p for key, value in properties.items() if (p := unconstrained(value, f"{where}.{key}"))), None)
    return where


def valid_name(value):
    return isinstance(value, str) and bool(NAME.fullmatch(value))


def _sandbox_path(path):
    """Reject ambiguous and private manifest entries on every platform, before reading files."""
    if (not isinstance(path, str) or not path.isprintable() or len(path) > 400
            or re.search(r'[\\:*?"<>|\[\]{}]', path) or secret_path(path)):
        return False
    parts = path.split("/")
    for part in parts:
        if (not part or part.startswith(".") or part.endswith((" ", ".")) or part.lower() in SKIP_DIRS
                or len(part.encode("utf-8")) > 255):
            return False
        reserved = ntpath.isreserved(part) if hasattr(ntpath, "isreserved") else PureWindowsPath(part).is_reserved()
        if reserved:
            return False
    return parts[-1] not in SKIP_FILES


def validate_sandbox(name, spec):
    """Only a fixed controller command can request a disposable workspace."""
    policy = spec["sandbox"]
    if not isinstance(policy, dict) or set(policy) != {"backend", "image", "files"} or policy["backend"] != "docker":
        raise UserError(f"Tool {name} sandbox needs exactly backend=docker, image and files.")
    if not isinstance(policy["image"], str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", policy["image"]):
        raise UserError(f"Tool {name} sandbox needs a full local Docker image ID (sha256: and 64 lowercase hex digits).")
    files = policy["files"]
    if not isinstance(files, list) or not 1 <= len(files) <= 256:
        raise UserError(f"Tool {name} sandbox needs 1–256 explicit project files.")
    seen = set()
    for path in files:
        if not _sandbox_path(path) or path.casefold() in seen:
            raise UserError(f"Tool {name} sandbox needs distinct, non-private project paths with forward slashes.")
        seen.add(path.casefold())
    if any(parent.as_posix().casefold() in seen for path in files for parent in Path(path).parents):
        raise UserError(f"Tool {name} sandbox cannot use one path as both a file and a folder.")
    if spec.get("cwd", ".") != "." or spec.get("context", {}) != {}:
        raise UserError(f"Tool {name} sandbox requires cwd='.' and an empty context.")
    schema = spec.get("input_schema")
    if schema is not None and {"properties": {}, "required": [], **schema} != {
            "type": "object", "additionalProperties": False, "properties": {}, "required": []}:
        raise UserError(f"Tool {name} sandbox accepts no agent inputs. Omit input_schema.")
    if spec.get("allow_option_like_inputs") or any(re.search(r"\{(?:project_root\}|output_dir\}|input\.)", arg)
                                                  for arg in spec["argv"]):
        raise UserError(f"Tool {name} sandbox needs fixed argv without Glass placeholders or dynamic inputs.")


def validate_config(supplied):
    if not isinstance(supplied, dict) or supplied.get("version") != 1:
        raise UserError("Agent configuration needs version=1.")
    unknown = set(supplied) - {"version", "agents", "tools", "workflows", "mcp_servers", "claude_cli_path"}
    if unknown:
        raise UserError("Unknown agent configuration fields: " + ", ".join(sorted(unknown)))
    config = copy.deepcopy(supplied)
    agents, tools, workflows = (config.get(k) for k in ("agents", "tools", "workflows"))
    if not isinstance(agents, dict) or not 1 <= len(agents) <= MAX_MANAGED_AGENTS:
        raise UserError(f"Define between 1 and {MAX_MANAGED_AGENTS} managed agents.")
    if not isinstance(tools, dict) or len(tools) > 40:
        raise UserError("tools must be an object with at most 40 configured commands.")
    if not isinstance(workflows, dict):
        raise UserError("workflows must be an object.")
    servers = config.setdefault("mcp_servers", {})
    if not isinstance(servers, dict) or not all(valid_name(n) and n != "agentctl" for n in servers):
        raise UserError("MCP servers need valid names; agentctl is reserved.")
    if "claude_cli_path" in config:
        from .common import user_config_path
        raise UserError("claude_cli_path is no longer read from agents.json: a project file must not choose which program "
                        "Glass runs. Remove it and run `agentctl settings --claude-cli-path PATH` "
                        f"(saved in {user_config_path()}).")
    for name, spec in servers.items():
        if not isinstance(spec, dict) or spec.get("type") not in {"stdio", "http", "sse"}:
            raise UserError(f"MCP server {name} needs type stdio, http, or sse.")
        if spec["type"] == "stdio" and not isinstance(spec.get("command"), str):
            raise UserError(f"MCP server {name} needs a command.")
        if spec["type"] != "stdio" and not isinstance(spec.get("url"), str):
            raise UserError(f"MCP server {name} needs a URL.")
    for name, spec in tools.items():
        if not valid_name(name) or not isinstance(spec, dict):
            raise UserError("Each project tool needs a short name and an object definition.")
        argv = spec.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(s, str) and s and "\x00" not in s for s in argv):
            raise UserError(f"Tool {name} needs a nonempty argv string array; no shell interpolation is performed.")
        if "{input." in argv[0] or "{output_dir}" in argv[0]:
            raise UserError(f"Tool {name} needs a fixed executable. Put dynamic arguments after argv[0].")
        variables = spec.get("pass_env", [])
        if (not isinstance(variables, list) or len(variables) > 32
                or not all(isinstance(key, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", key)
                           for key in variables) or len(set(variables)) != len(variables)):
            raise UserError(f"Tool {name} pass_env must list up to 32 distinct environment variable names.")
        if variables and "sandbox" in spec:
            raise UserError(f"Tool {name} cannot pass host variables into a disposable workspace.")
        spec.setdefault("description", name)
        spec.setdefault("input_schema", {"type": "object", "additionalProperties": False})
        spec.setdefault("format", "text")
        spec.setdefault("timeout_seconds", 120)
        spec.setdefault("context", {})
        spec.setdefault("cwd", ".")
        if not isinstance(spec["description"], str) or not spec["description"]:
            raise UserError(f"Tool {name} description must be text.")
        if spec["format"] not in {"text", "json"}:
            raise UserError(f"Tool {name} format must be text or json.")
        if type(spec["timeout_seconds"]) is not int or not 1 <= spec["timeout_seconds"] <= 3600:
            raise UserError(f"Tool {name} timeout_seconds must be between 1 and 3600.")
        if (not isinstance(spec["cwd"], str) or not spec["cwd"] or "\x00" in spec["cwd"]
                or Path(spec["cwd"]).anchor or ".." in Path(spec["cwd"]).parts):
            raise UserError(f"Tool {name} cwd must stay inside the project.")
        validate_schema(spec["input_schema"])
        if not isinstance(spec.setdefault("allow_option_like_inputs", False), bool):
            raise UserError(f"Tool {name} allow_option_like_inputs must be true or false.")
        if "sandbox" in spec:
            validate_sandbox(name, spec)
        if "output_schema" in spec:
            if spec["format"] != "json":
                raise UserError(f"Tool {name} output_schema requires format=json.")
            validate_schema(spec["output_schema"])
    for name, agent in agents.items():
        if not valid_name(name) or name == "controller" or not isinstance(agent, dict):
            raise UserError("Each agent needs a short name and an object definition.")
        agent.setdefault("backend", "claude-sdk")
        agent.setdefault("write_scope", [])
        agent.setdefault("peers", [])
        agent.setdefault("project_tools", [])
        agent.setdefault("mcp_servers", [])
        agent.setdefault("mcp_tools", [])
        agent.setdefault("skills", [])
        if agent["backend"] not in BACKENDS:
            raise UserError(f"Unknown backend for {name}.")
        if not isinstance(agent.get("instructions"), str) or not agent["instructions"].strip() or len(agent["instructions"]) > 12000:
            raise UserError(f"Agent {name} needs instructions of at most 12000 characters.")
        agent.setdefault("tool_transport", "auto")
        if agent["tool_transport"] not in {"auto", "mcp", "turns"}:
            raise UserError(f"Agent {name} tool_transport must be auto, mcp or turns.")
        if agent["tool_transport"] == "mcp" and agent["backend"] not in {"codex", "codex-local", "opencode"}:
            raise UserError(f"Agent {name} tool_transport mcp needs a codex, codex-local or opencode backend.")
        if agent.get("model") is not None and not isinstance(agent["model"], str):
            raise UserError(f"Agent {name} model must be a string.")
        for field in ("write_scope", "peers", "project_tools", "mcp_servers", "mcp_tools", "skills"):
            if not isinstance(agent[field], list) or not all(isinstance(s, str) for s in agent[field]):
                raise UserError(f"Agent {name} {field} must be a string array.")
        validate_names(agent["skills"])
        for scope in agent["write_scope"]:
            if not scope or Path(scope).is_absolute() or ".." in Path(scope).parts:
                raise UserError(f"Agent {name} write scopes must be relative project paths or globs.")
        if any(peer not in agents or peer == name for peer in agent["peers"]):
            raise UserError(f"Agent {name} peers must name other configured agents.")
        if any(tool not in tools for tool in agent["project_tools"]):
            raise UserError(f"Agent {name} references an unknown project tool.")
        if any("sandbox" in tools[tool] for tool in agent["project_tools"]):
            raise UserError(f"Agent {name} cannot call sandbox tools. Use them as controller required_checks.")
        if any(server not in servers for server in agent["mcp_servers"]):
            raise UserError(f"Agent {name} references an unknown MCP server.")
        if any(not any(tool.startswith("mcp__" + server + "__") for server in agent["mcp_servers"]) for tool in agent["mcp_tools"]):
            raise UserError(f"Agent {name} mcp_tools must belong to its configured MCP servers.")
        if agent["backend"] in {"local", "codex-local"} and agent["write_scope"]:
            raise UserError("Local peers are read-only.")
        if agent["backend"] in {"local", "codex-local"}:
            # Small local models are easily steered by text in the files they read, so every
            # value they can pass to a command must be limited to an explicit enum or anchored pattern.
            for tool in agent["project_tools"]:
                problem = unconstrained(tools[tool]["input_schema"])
                if problem:
                    raise UserError(f"Local agent {name} cannot use tool {tool}: its input_schema allows free text at {problem}. "
                                    "Restrict every string with enum, const or an anchored pattern (^...$), and set "
                                    "additionalProperties to false on objects.")
        if agent["backend"] == "opencode" and not agent["write_scope"]:
            raise UserError("OpenCode peers use CLI-managed permissions; give them an explicit write scope or use Codex/Claude SDK for readers.")
    for name, agent in agents.items():
        if agent["tool_transport"] == "mcp" and delegates_to_local(name, agents):
            raise UserError(f"Agent {name} needs tool_transport turns to delegate to another local agent.")
    for name, workflow in workflows.items():
        if not valid_name(name) or not isinstance(workflow, dict):
            raise UserError("Each workflow needs a short name and an object definition.")
        kind = workflow.setdefault("type", "feedback")
        if kind == "feedback":
            for role in ("worker", "reviewer"):
                if workflow.get(role) not in agents:
                    raise UserError(f"Workflow {name} needs a configured {role}.")
            if workflow["worker"] == workflow["reviewer"]:
                raise UserError("Worker and reviewer must be distinct managed agents.")
            reviewer = agents[workflow["reviewer"]]
            if reviewer["write_scope"]:
                raise UserError("The feedback reviewer must be configured read-only.")
        elif kind == "single":
            if workflow.get("agent") not in agents:
                raise UserError(f"Workflow {name} needs a configured agent.")
        elif kind == "swarm":
            validate_swarm(name, workflow, agents)
        else:
            raise UserError(f"Workflow {name} type must be feedback, single, or swarm.")
        if "planner" in workflow:
            planner = workflow["planner"]
            if (kind == "swarm" or not valid_name(planner) or planner not in agents
                    or agents[planner]["backend"] not in {"claude-sdk", "codex"}):
                raise UserError(f"Workflow {name} planner must be a Claude SDK or Codex agent in a single or feedback workflow.")
        prerequisites = workflow.get("prerequisites", [])
        main_roles = (workflow.get("agent"), workflow.get("worker"), workflow.get("reviewer"), workflow.get("planner"))
        if (not isinstance(prerequisites, list) or (kind == "swarm" and prerequisites)
                or any(not isinstance(a, str) or a not in agents or a in main_roles or agents[a]["write_scope"]
                       for a in prerequisites) or len(set(prerequisites)) != len(prerequisites)):
            raise UserError(f"Workflow {name} prerequisites must be distinct read-only agents outside the main roles of a single or feedback workflow.")
        reserve = workflow.get("reserve_agents", [])
        if (not isinstance(reserve, list) or (kind == "swarm" and reserve)
                or any(not isinstance(a, str) or a not in agents or a in main_roles or a in prerequisites
                       for a in reserve) or len(set(reserve)) != len(reserve)):
            raise UserError(f"Workflow {name} reserve_agents must be distinct configured agents outside its lead, reviewer, and prerequisites.")
        excluded = workflow.get("excluded_agents", [])
        if (not isinstance(excluded, list) or (kind == "swarm" and excluded)
                or any(not isinstance(a, str) or a not in agents or a in main_roles or a in prerequisites or a in reserve
                       for a in excluded) or len(set(excluded)) != len(excluded)):
            raise UserError(f"Workflow {name} exclusions must name distinct agents outside its assigned roles.")
        if reserve:
            lead = workflow.get("worker") or workflow["agent"]
            if any(not covered(scope, agents[lead]["write_scope"]) for a in reserve for scope in agents[a]["write_scope"]):
                raise UserError(f"Workflow {name} reserve agents need write scopes within the lead's scope.")
            effective = workflow_agents(agents, workflow)
            for actor, agent in effective.items():
                if agent["tool_transport"] == "mcp" and delegates_to_local(actor, effective):
                    raise UserError(f"Agent {actor} needs tool_transport turns to delegate to another local agent in workflow {name}.")
        for key, default in LIMITS.items():
            workflow.setdefault(key, default)
            value = workflow[key]
            if default is None and value is None:
                continue
            if key == "max_reported_cost_usd":
                if type(value) not in {int, float} or not 0 < value <= 10000:
                    raise UserError("max_reported_cost_usd must be a positive finite number <= 10000.")
            elif type(value) is not int or not 1 <= value <= (86400 if key == "timeout_seconds" else 1000):
                raise UserError(f"{key} must be a positive bounded integer.")
        workflow.setdefault("required_checks", [])
        if not isinstance(workflow["required_checks"], list) or any(not isinstance(t, str) or t not in tools for t in workflow["required_checks"]):
            raise UserError("required_checks must name configured project tools.")
    return config


SWARM_WRITERS = {"claude-sdk", "codex", "opencode"}
SWARM_LIMITS = {"replicas": (1, 1, 10), "max_rounds": (3, 1, 20), "max_parallel": (4, 1, 16),
                "max_finalists": (3, 1, 16), "min_accepts": (1, 1, 16), "stable_rounds": (1, 1, 20)}
MAX_SWARM_SLOTS = 16


def validate_swarm(name, workflow, agents):
    candidates, critics = workflow.get("candidates"), workflow.get("critics")
    for field, value in (("candidates", candidates), ("critics", critics)):
        if not isinstance(value, list) or not value or len(set(value)) != len(value) or any(a not in agents for a in value):
            raise UserError(f"Swarm {name} {field} must be a nonempty list of distinct configured agents.")
    for agent in candidates:
        if agents[agent]["backend"] not in SWARM_WRITERS or not agents[agent]["write_scope"]:
            raise UserError(f"Swarm candidate {agent} needs a write scope and a claude-sdk, codex or opencode backend.")
    for agent in critics:
        if agents[agent]["write_scope"] or agent in candidates:
            raise UserError(f"Swarm critic {agent} must be a read-only agent that is not also a candidate.")
    for key, (default, low, high) in SWARM_LIMITS.items():
        workflow.setdefault(key, default)
        if type(workflow[key]) is not int or not low <= workflow[key] <= high:
            raise UserError(f"Swarm {name} {key} must be an integer from {low} to {high}.")
    if len(candidates) * workflow["replicas"] > MAX_SWARM_SLOTS:
        raise UserError(f"Swarm {name} has more than {MAX_SWARM_SLOTS} candidate workspaces (candidates × replicas).")
    if workflow["min_accepts"] > len(critics):
        raise UserError(f"Swarm {name} min_accepts cannot exceed the number of critics.")
    if workflow["stable_rounds"] > workflow["max_rounds"]:
        raise UserError(f"Swarm {name} stable_rounds cannot exceed max_rounds.")
    workflow.setdefault("mode", "independent")
    if workflow["mode"] not in {"independent", "adopt_leader"}:
        raise UserError(f"Swarm {name} mode must be independent or adopt_leader.")
    for flag in ("apply_winner", "keep_worktrees"):
        workflow.setdefault(flag, False)
        if not isinstance(workflow[flag], bool):
            raise UserError(f"Swarm {name} {flag} must be true or false.")


def covered(scope, patterns):
    if not any(char in scope for char in "*?["):
        return any(fnmatch.fnmatch(scope, p) or scope.startswith(p.rstrip("/") + "/") for p in patterns)
    # Matching the text of one glob against another does not prove containment.
    for pattern in patterns:
        if scope == pattern:
            return True
        if not any(char in pattern for char in "*?[") and scope.startswith(pattern.rstrip("/") + "/"):
            return True
        wildcard = re.fullmatch(r"([^*?\[]*)\*+([^*?\[\]]*)", pattern)
        if wildcard and scope.startswith(wildcard[1]) and scope.endswith(wildcard[2]):
            return True
    return False


def ask_config(config, agent, folder=None, scopes=(), read_only=False, checks=(), limits_from="default",
               delegate=True):
    """Derive a one-agent workflow; scopes and folders can only narrow configured permissions."""
    config = copy.deepcopy(config)
    if agent not in config["agents"]:
        raise UserError(f"Unknown managed agent: {agent}. Run agents list to see configured names.")
    spec = config["agents"][agent]
    if not delegate:
        spec["peers"] = []
    requested = [s.strip() for s in scopes]
    if folder:
        clean = Path(folder).as_posix().strip("/")
        if not clean or clean == "." or Path(clean).is_absolute() or ".." in Path(clean).parts:
            raise UserError("--in must be a relative folder inside the project.")
        requested.append(clean + "/**")
        spec["instructions"] += f"\n\nOperator constraint: work inside the project folder {clean}/ and do not change files elsewhere."
    if read_only:
        narrowed = []
    elif requested:
        if not spec["write_scope"]:
            raise UserError(f"Agent {agent} is read-only in agents.json; a command-line scope cannot grant write access.")
        for scope in requested:
            if not scope or Path(scope).is_absolute() or ".." in Path(scope).parts or not covered(scope, spec["write_scope"]):
                raise UserError(f"Scope {scope} is not inside {agent}'s configured write_scope {spec['write_scope']}; it can only be narrowed.")
        narrowed = requested
    else:
        narrowed = spec["write_scope"]
    if narrowed != spec["write_scope"]:
        spec["write_scope"] = narrowed
        # Delegated writers cannot exceed the narrowed caller.
        for peer in list(spec["peers"]):
            peer_scopes = config["agents"][peer]["write_scope"]
            if peer_scopes:
                shared = [s for s in peer_scopes if covered(s, narrowed)]
                shared.extend(s for s in narrowed if s not in shared and covered(s, peer_scopes))
                if shared:
                    config["agents"][peer]["write_scope"] = shared
                else:
                    spec["peers"].remove(peer)
    base = config["workflows"].get(limits_from, {})
    workflow = {"type": "single", "agent": agent, "required_checks": list(checks)}
    workflow.update({k: base[k] for k in LIMITS if k in base})
    config["workflows"]["agentctl-ask"] = workflow
    return validate_config(config)


def load_agents(root, path=None, *, expected_digest=None):
    target = config_path(root, path)
    if not target.is_file():
        raise UserError("No agent configuration found. Run agentctl agents init in this project.")
    try:
        if target.stat().st_size > 512 * 1024:
            raise UserError("Agent configuration exceeds 512 KiB.")
        raw = read_text(target)
        if expected_digest is not None and digest(raw) != expected_digest:
            raise UserError("Agent definitions changed. Review the current configuration before launching again.")
        return validate_config(json.loads(raw)), target
    except json.JSONDecodeError as exc:
        raise UserError(f"Invalid agent configuration JSON: {exc}") from exc


def initialize_agents(root):
    path = config_path(root)
    if path.exists():
        return {"path": str(path), "created": False, "message": "Existing agent definitions preserved."}
    config = starter_config()
    config["workflows"]["default"]["planner"] = "advisor"
    write_json(path, config)
    ignore = state_dir(root) / ".gitignore"
    if ignore.is_file() and not ignore.is_symlink() and read_text(ignore) == "*\n":
        from .common import write_text
        write_text(ignore, "*\n!agents.json\n")
    return {"path": str(path), "created": True, "agents": list(config["agents"]),
            "next": "Review agent scopes and add your project's commands to tools before running a workflow."}


def run_succeeded(record, interactive_ok=False):
    """Exit-status rule: managed runs need an accepted loop (or a completed single-agent task with passing checks)."""
    statuses = {"completed", "interactive_closed"} if interactive_ok else {"completed"}
    if record["status"] not in statuses:
        return False
    return record["backend"] != "claude-sdk" or record.get("loop_outcome") in {"accepted", "completed"}


def exclude_agents(agents, names):
    if not names:
        return agents
    excluded = set(names)
    return {name: dict(agent, peers=[peer for peer in agent["peers"] if peer not in excluded])
            for name, agent in agents.items() if name not in excluded}


def workflow_agents(agents, workflow):
    """Apply team-specific peer exclusions and give the lead access to its reserves."""
    agents = exclude_agents(agents, workflow.get("excluded_agents", []))
    reserve = workflow.get("reserve_agents", [])
    if not reserve:
        return agents
    lead = workflow.get("worker") or workflow["agent"]
    peers = list(dict.fromkeys(agents[lead]["peers"] + reserve))
    return {**agents, lead: dict(agents[lead], peers=peers)}


def workflow_members(config, name):
    workflow = config["workflows"][name]
    if workflow["type"] == "swarm":
        pending = workflow["candidates"] + workflow["critics"]
    elif workflow["type"] == "single":
        pending = [workflow["agent"]]
    else:
        pending = [workflow["worker"], workflow["reviewer"]]
    if workflow.get("planner"):
        pending.append(workflow["planner"])
    pending.extend(workflow.get("prerequisites", []))
    agents = workflow_agents(config["agents"], workflow)
    members = set()
    while pending:
        agent = pending.pop()
        if agent not in members:
            members.add(agent)
            pending.extend(agents[agent]["peers"])
    return [agent for agent in config["agents"] if agent in members]


def prepare_feedback(root, cfg, goal, workflow="default", path=None, includes=(), demo=False, carry="", extra="", parent=None, model=None, budget=None,
                     ask=None, replicas=None, rounds=None, template=None, expected_agent_digest=None, allow_swarm=True,
                     requirements=None, interactive_requirements=False, resume_from=None):
    from .runner import prepare_run
    if template is not None:
        # A built-in template is Glass-owned and defines no project commands, so it needs no approval.
        config, source = template, None
    else:
        same_workflow = (resume_from and resume_from.get("agent_workflow") == workflow
                         and resume_from.get("agents_config_source")
                         and config_path(root, path).resolve() == Path(resume_from["agents_config_source"]).resolve())
        if same_workflow:
            expected_agent_digest = resume_from["agents_config_sha256"]
        config, source = load_agents(root, path, expected_digest=expected_agent_digest)
        if same_workflow:
            previous = dict(resume_from.get("requirements", {}))
            if requirements and ("criteria" in requirements or "acceptance" in requirements):
                previous.pop("criteria", None)
                previous.pop("acceptance", None)
            requirements = {**previous, **(requirements or {})}
            frozen = Path(resume_from["folder"]) / "agents-config.json"
            if source.resolve() == frozen.resolve():
                # A built-in template has no project definition. Give its continuation
                # its own source so pruning the parent won't break the new run.
                source = expected_agent_digest = None
            elif workflow == "agentctl-ask":
                # The project defines the original agent, not the per-task scope,
                # check list and delegation settings selected with agents ask.
                config, _ = load_agents(root, frozen, expected_digest=resume_from["frozen_agents_sha256"])
    if template is None and not demo:
        # Project tools and MCP servers run only after the operator approved this exact set.
        from .trust import require_trust
        require_trust(root, config)
    if ask:
        config = ask_config(config, limits_from=workflow, **ask)
        workflow = "agentctl-ask"
    if workflow not in config["workflows"]:
        raise UserError("Unknown feedback workflow: " + workflow)
    if config["workflows"][workflow]["type"] == "swarm" and not allow_swarm:
        raise UserError("Select Swarm in Teams or explicitly name the swarm workflow on the command line.")
    if replicas is not None or rounds is not None:
        spec = config["workflows"][workflow]
        if spec["type"] != "swarm":
            raise UserError("--replicas and --rounds apply to swarm workflows only.")
        if replicas is not None:
            spec["replicas"] = replicas
        if rounds is not None:
            spec["max_rounds"] = rounds
            spec["stable_rounds"] = min(spec["stable_rounds"], rounds)
        config = validate_config(config)
    spec = config["workflows"][workflow].copy()
    if spec.get("planner"):
        from .requirements import validate_requirements
        requirements = validate_requirements(requirements, interactive=interactive_requirements, workflow=spec)
    elif requirements:
        raise UserError("Requirements flags apply to workflows with a planning lead.")
    available = exclude_agents(config["agents"], spec.pop("excluded_agents", []))
    config["agents"] = {name: available[name] for name in workflow_members(config, workflow)}
    config["workflows"] = {workflow: spec}
    if model:
        for agent in config["agents"].values():
            if agent["backend"] == "claude-sdk":
                agent["model"] = model
    from .project import ensure_initialized
    ensure_initialized(root)
    record = prepare_run(root, cfg, goal, "claude-sdk", "workspace-write", includes=includes,
                         carry=carry, extra=extra, parent=parent, model=model, budget=budget)
    # Freeze the per-run path once, so revisions and required checks use the same scopes.
    if any("{run_id}" in scope for agent in config["agents"].values() for scope in agent["write_scope"]):
        for agent in config["agents"].values():
            agent["write_scope"] = [scope.replace("{run_id}", record["id"]) for scope in agent["write_scope"]]
            agent["instructions"] = agent["instructions"].replace("{run_id}", record["id"])
    frozen = Path(record["folder"]) / "agents-config.json"
    from .adapters import lead_identity
    write_json(frozen, config)
    source = source or frozen
    record.update(agent_workflow=workflow, workflow_type=config["workflows"][workflow]["type"], agents_config_source=str(source),
                  agents_config_sha256=expected_agent_digest or digest(read_text(source)), frozen_agents_sha256=digest(read_text(frozen)),
                  agent_names=list(config["agents"]), lead=lead_identity(root, cfg, config, workflow), loop_demo=demo)
    from .common import Store
    if requirements:
        record["requirements"] = requirements
    if spec["type"] == "feedback":
        record["review_policy"] = {"reviewer": spec["reviewer"], "required_checks": list(spec["required_checks"])}
    Store(root).save(record)
    return record
