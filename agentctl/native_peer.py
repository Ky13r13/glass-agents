"""Run native provider agents and route their peer requests through the Glass controller.

Codex and OpenCode get Glass's tools over MCP inside one provider session (mcp_call).
Ollama, and agents configured with tool_transport "turns", use the one-operation-per-turn
JSON protocol (native_call's loop): Glass runs the requested operation and starts a fresh
provider turn with recent exchanges.
"""
from __future__ import annotations

from collections import deque
import json
import math
from pathlib import Path
import time

from .adapters import event_summary
from .agent_config import validate_value
from .agent_runtime import BudgetReached, clean, object_schema, read_mail, steps
from .common import Store, UserError, digest, new_id, read_text, tokens, write_json, write_text
from .project import redact
from .delegation import InvalidPeerTask
from .processes import run_process_thread
from .runner import execute_run, prepare_run
from .tool_broker import NATIVE_FILE_TOOLS, ToolSession, bridge_command, uses_mcp


def turn_schema(runtime, actor, final_schema):
    tools = runtime.tool_definitions(actor)
    choices = [object_schema({"final": final_schema}, ["final"])]
    for name in ("list_agents", "send_message", "call_agent", "read_skill", "read_skill_page", "list_tool_results", "get_tool_result"):
        if name in tools:
            schema = tools[name][1]
            if name == "call_agent":
                schema = {"anyOf": schema["anyOf"]}
            choices.append(object_schema({name: schema}, [name]))
    # Configured input schemas can contain optional fields and local references outside the CLI schema subset.
    for name in runtime.agent_spec(actor)["project_tools"]:
        operation = "project_" + name
        arguments = object_schema({"input_json": {"type": "string"}}, ["input_json"])
        choices.append(object_schema({operation: arguments}, [operation]))
    return object_schema({"turn": {"anyOf": choices}}, ["turn"])


def account(runtime, record):
    for key, value in record.get("usage", {}).items():
        if type(value) in {int, float}:
            runtime.state["usage"][key] = runtime.state["usage"].get(key, 0) + value
    runtime.state["cost_coverage"] = "partial: CLI peer cost may be unavailable"
    cost = record.get("reported_cost_usd")
    if type(cost) in {int, float} and math.isfinite(cost) and cost >= 0:
        runtime.state["reported_cost_usd"] += cost
        runtime.state["cost_reports"] += 1


def preview(value, limit):
    text = json.dumps(clean(value), ensure_ascii=False)
    return text if len(text) <= limit else text[:limit] + " [truncated]"


async def run_turn(runtime, actor, goal, contract, schema, turn, call_id, mcp_bridge=None, tool_timeout=None):
    agent = runtime.agent_spec(actor)
    backend = agent["backend"]
    budget = None
    if backend in {"codex", "opencode"}:
        # The required role used to be a separate file. Deliver it in the
        # checked packet without consuming the project's excerpt allowance.
        contract = ("This is the approved execution phase. Follow the assigned role and operator requirements. "
                    "The full contract is inline. No separate peer-task file is needed. "
                    "If Glass navigation files are unavailable, use the supplied context and inspect project files.\n"
                    + contract)
        budget = runtime.cfg["context_budget"] + tokens(redact(contract))
    elif backend == "codex-local":
        # Keep the local model's bounded prompt independent of the role size.
        path = runtime.loop_folder / ("peer-task-" + new_id() + ".md")
        write_text(path, contract)
        contract = f"Read the full role and response contract in {path}. Follow it and return the required JSON."
    permission = "workspace-write" if agent["write_scope"] else "read-only"
    record = prepare_run(runtime.root, runtime.cfg, goal, backend, permission,
                         model=agent.get("model"), write_scope=agent["write_scope"], budget=budget,
                         parent=runtime.folder.name, managed_contract=contract, mcp_bridge=mcp_bridge,
                         tool_timeout=tool_timeout)
    schema_path = Path(record["folder"]) / "output-schema.json"
    write_json(schema_path, schema)
    record.update(output_schema_file=str(schema_path), output_schema_sha256=digest(read_text(schema_path)))
    Store(runtime.root).save(record)
    runtime.emit("peer.link", actor, run_id=record["id"], backend=backend, folder=record["folder"], turn=turn)

    def observe(child, event):
        runtime.report_model(actor, call_id, child.get("reported_model"))
        if event:
            runtime.emit("peer.event", actor, event=event_summary(event), run_id=child["id"])

    def run(stop):
        return execute_run(runtime.root, runtime.cfg, record, stop, False, True, observe)

    result = await run_process_thread(run, runtime.stop)
    account(runtime, result)
    if result["status"] == "scope_violation":
        runtime.state["integrity_failure"] = True
        changes = result.get("changes", {})
        paths = [p for field in ("protected", "added", "changed", "removed") for p in changes.get(field, [])]
        runtime.state.setdefault("integrity_error", f"Source-scope integrity check failed during {actor} "
                                 f"({permission}, {record['id']}). Observed changes: " + ", ".join(paths[:10]))
        runtime.emit("scope.violation", actor, paths=paths, run_id=record["id"])
    if result["status"] != "completed":
        raise UserError(f"Managed CLI peer {actor} did not complete: {result.get('error', result['status'])}")
    runtime.budget()
    return Path(result["folder"]) / "answer.md"


def parse_answer(answer, actor, *, allow_text=False):
    raw = read_text(answer)
    try:
        return json.loads(raw)
    except ValueError as exc:
        if not allow_text:
            raise UserError(f"Managed agent {actor} returned invalid JSON.") from exc
        # Existing single-turn native workers may report a plain-text summary.
        return {"summary": raw[:18000], "artifacts": [str(answer)]}


async def mcp_call(runtime, actor, goal, prompt, stack, final_schema, call_id):
    """One provider session; Glass tools are served over MCP and executed by the controller."""
    agent = runtime.agent_spec(actor)
    tools = sorted(name for name in runtime.tool_definitions(actor) if name not in NATIVE_FILE_TOOLS)
    limit = runtime.workflow["max_turns_per_agent"]
    role = f"{prompt}\n{agent['instructions']}\nWrite scope: {json.dumps(agent['write_scope'])}\n"
    if agent["peers"]:
        roster = {name: runtime.agent_spec(name)["backend"] for name in agent["peers"]}
        role += f"\nAssigned peers: {json.dumps(roster)}."
    if agent["project_tools"]:
        role += ("\nAssigned project commands: " +
                 json.dumps({n: runtime.config["tools"][n]["description"] for n in agent["project_tools"]}) +
                 " (tools named project_<name>).")
    role += ("\nGlass tools are available through the MCP server named glass: " + ", ".join(tools) + ". "
             "call_agent runs a peer now and returns its result; send_message queues a note for a peer; "
             "read_messages shows notes addressed to you; read_skill loads an assigned skill. "
             "Do not start nested agentctl runs.")
    if limit is not None:
        role += f" This session allows up to {limit} Glass tool calls."
    mail = read_mail(runtime.folder, actor)[-15:]
    role += f"\nRecent messages addressed to you: {json.dumps(clean(mail), ensure_ascii=False)}"
    role += f"\nWhen finished, return only JSON matching this schema:\n{json.dumps(final_schema)}"
    async with runtime.action_guard.hold():
        runtime.budget()
        # Relayed calls (including delegated peers) must finish before this session's deadline.
        timeout = max(30, int(runtime.deadline - time.monotonic()) + 30)
        async with ToolSession(runtime, actor, stack, runtime.loop_folder / "mcp", limit) as session:
            runtime.emit("peer.transport", actor, call_id=call_id, transport="mcp", tools=tools)
            answer = await run_turn(runtime, actor, goal, role, final_schema, 1, call_id,
                                    mcp_bridge=bridge_command(session.session_file), tool_timeout=timeout)
    return parse_answer(answer, actor)


async def native_call(runtime, actor, goal, prompt, stack, final_schema, reviewer, call_id):
    agent = runtime.agent_spec(actor)
    peers = agent["peers"]
    has_actions = bool(peers or agent["skills"] or agent["project_tools"])
    # A native Codex writer can continue editing during an in-session MCP
    # delegation. End its process before a peer takes a read-only snapshot.
    serial = (agent["backend"] == "codex" and agent.get("tool_transport", "auto") == "auto"
              and agent["write_scope"] and peers)
    if serial:
        runtime.emit("peer.transport", actor, call_id=call_id, transport="turns",
                     reason="Separate writable Codex turns from delegated agents.")
    elif has_actions and uses_mcp(actor, runtime.config["agents"]):
        return await mcp_call(runtime, actor, goal, prompt, stack, final_schema, call_id)
    schema = turn_schema(runtime, actor, final_schema) if has_actions else final_schema
    response_format = "Return only JSON matching the supplied output schema."
    if agent["backend"] not in {"local", "codex-local"}:
        response_format = f"Return only JSON matching this schema:\n{json.dumps(schema)}"
    role = f"{prompt}\n{agent['instructions']}\nWrite scope: {json.dumps(agent['write_scope'])}\n{response_format}"
    if agent["project_tools"]:
        specs = {name: {field: runtime.config["tools"][name][field] for field in ("description", "input_schema")}
                 for name in agent["project_tools"]}
        role += ("\nAssigned project commands: " + json.dumps(specs) +
                 ". To call one, select project_<name> and supply its arguments as a JSON string in input_json.")
    if peers:
        roster = {name: runtime.agent_spec(name)["backend"] for name in peers}
        role += (f"\nAssigned peers: {json.dumps(roster)}. Choose one operation per turn. "
                 "send_message queues a note. call_agent runs a peer now and returns its result. "
                 "Return a turn.call_agent JSON operation to delegate. Glass runs it after this process exits. "
                 "Use final to finish. Glass supplies recent exchanges on your next turn.")
    history = deque(maxlen=4)
    loaded_skills = {}
    limit = runtime.workflow["max_turns_per_agent"]
    for turn in steps(limit):
        async with runtime.action_guard.hold():
            runtime.budget()
            mail = read_mail(runtime.folder, actor)[-15:]
            contract = f"{role}\nRecent messages addressed to you: {json.dumps(clean(mail), ensure_ascii=False)}"
            if has_actions:
                position = f"{turn} of {limit}" if limit is not None else str(turn)
                contract += f"\nTurn {position}. Choose one operation or final.\n" + "\n".join(history)
            if loaded_skills:
                contract += "\nLoaded skill instructions:\n" + "\n\n".join(loaded_skills.values())
            answer = await run_turn(runtime, actor, goal, contract, schema, turn, call_id)
        response = parse_answer(answer, actor, allow_text=not (has_actions or reviewer))
        if not has_actions:
            return response
        validate_value(response, schema)
        operation, args = next(iter(response["turn"].items()))
        if operation == "final":
            return args
        if turn == limit:
            raise BudgetReached(f"Managed agent {actor} reached its {limit}-turn limit before a final response.")
        if operation.startswith("project_"):
            try:
                args = json.loads(args["input_json"])
            except ValueError as exc:
                raise UserError("Project command arguments must be valid JSON.") from exc
        try:
            result = await runtime.tool(actor, operation, args, stack)
        except InvalidPeerTask as exc:
            history.append(f"{operation} rejected: {exc}")
            continue
        if operation in {"read_skill", "read_skill_page"}:
            loaded_skills[args["name"]] = result
            continue
        if operation == "send_message":
            result = {"queued": result["id"]}
        history.append(f"{operation} {preview(args, 800)}\nResult: {preview(result, 3200)}")
