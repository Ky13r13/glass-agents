"""Validated project configuration edits for the local Team Builder."""
import json

from .agent_config import MAX_MANAGED_AGENTS, config_path, valid_name, validate_config, workflow_members
from .common import UserError, digest, is_link, read_text, state_dir, write_json, write_text
from .skills import CATALOG


EDITABLE = ("backend", "model", "instructions", "write_scope", "peers")
PORTABLE = ("backend", "model", "instructions", "write_scope", "skills", "tool_transport")


def agent_file(body):
    """Normalize a portable agent file without resolving any project bindings."""
    name, agent = body.get("name"), body.get("agent")
    if (set(body) != {"version", "name", "agent"} or type(body["version"]) is not int
            or body["version"] != 1 or not valid_name(name)
            or not isinstance(agent, dict) or set(agent) - set(PORTABLE)
            or "backend" not in agent):
        raise UserError("Choose a Glass agent JSON file (version 1).")
    checked = validate_config({"version": 1, "agents": {name: agent}, "tools": {}, "workflows": {}})
    return {"version": 1, "name": name, "agent": {field: checked["agents"][name].get(field) for field in PORTABLE}}


def read_team_config(root):
    path = config_path(root)
    if not path.exists():
        return {"version": 1, "agents": {}, "tools": {}, "workflows": {}}, None
    if not path.is_file() or path.stat().st_size > 512 * 1024:
        raise UserError("Agent configuration must be a file of at most 512 KiB.")
    raw = read_text(path)
    return validate_config(json.loads(raw)), digest(raw)


def team_state(root):
    config, revision = read_team_config(root)
    from .trust import trust_status
    trust = trust_status(root, config)
    return {
        "revision": revision,
        "trust": {key: trust[key] for key in ("required", "trusted", "sha256", "description")},
        "max_agents": MAX_MANAGED_AGENTS,
        "available_skills": CATALOG,
        "available_tools": {name: spec["description"] for name, spec in config["tools"].items()},
        "agents": [{"name": name, "skills": agent["skills"], "project_tools": agent["project_tools"],
                    "tool_transport": agent["tool_transport"], **{field: agent.get(field) for field in EDITABLE}}
                   for name, agent in config["agents"].items()],
        "workflows": {name: {"members": workflow_members(config, name),
                             **{key: spec[key] for key in ("type", "agent", "worker", "reviewer", "prerequisites",
                                                         "reserve_agents", "excluded_agents")
                                if key in spec}}
                      for name, spec in config["workflows"].items()},
    }


def save_team(root, body):
    config, revision = read_team_config(root)
    if "revision" not in body or revision != body["revision"]:
        raise UserError("Agent definitions changed. Reopen Teams to reload them before saving.")
    roster, workflow = body.get("agents"), body.get("workflow")
    if not isinstance(roster, list):
        raise UserError("Supply a list of agents to save.")
    agents = {}
    for row in roster:
        if not isinstance(row, dict) or not valid_name(row.get("name")) or row["name"] in agents:
            raise UserError("Agents need unique names beginning with a letter.")
        agent = config["agents"].get(row["name"], {}).copy()
        agent.update({field: row[field] for field in EDITABLE})
        for field in ("skills", "project_tools", "tool_transport"):
            if field in row:
                agent[field] = row[field]
        agents[row["name"]] = agent
    config["agents"].update(agents)
    if workflow is not None:
        if not isinstance(workflow, dict) or not valid_name(workflow.get("name")):
            raise UserError("Supply a team name using letters, numbers, underscores or hyphens.")
        name = workflow["name"]
        previous = config["workflows"].get(name, {})
        if previous.get("type") == "swarm":
            raise UserError("Choose a different name. This workflow is a swarm.")
        definition = {key: value for key, value in previous.items() if key not in {"type", "agent", "worker", "reviewer"}}
        for key in ("reserve_agents", "excluded_agents"):
            if key in workflow:
                definition[key] = workflow[key]
        excluded = definition.get("excluded_agents", [])
        if isinstance(excluded, list) and "prerequisites" in definition:
            definition["prerequisites"] = [agent for agent in definition["prerequisites"] if agent not in excluded]
        if workflow.get("reviewer"):
            definition.update(type="feedback", worker=workflow.get("lead"), reviewer=workflow["reviewer"])
        else:
            definition.update(type="single", agent=workflow.get("lead"))
        config["workflows"][name] = definition
    validated = validate_config(config)
    if workflow is not None and not previous:
        count = len(workflow_members(validated, name))
        if count > 12:
            validated["workflows"][name].update(max_agent_calls=3 * count, max_tool_calls=4 * count,
                                                max_turns_per_agent=2 * count, timeout_seconds=120 * count)
    if len((json.dumps(validated, indent=2, ensure_ascii=False) + "\n").encode()) > 512 * 1024:
        raise UserError("Agent configuration exceeds 512 KiB.")
    write_json(config_path(root), validated)
    # Match agents init when Glass created the default ignore file.
    ignore = state_dir(root) / ".gitignore"
    if revision is None and not is_link(ignore) and ignore.is_file() and read_text(ignore) == "*\n":
        write_text(ignore, "*\n!agents.json\n")
    return team_state(root)
