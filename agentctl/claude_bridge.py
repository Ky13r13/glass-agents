"""Optional Claude Agent SDK integration; the core CLI does not import the SDK."""
from __future__ import annotations

import asyncio
import contextlib
import json
import math

from .adapters import hosted_research
from .common import UserError, read_text
from .agent_runtime import BudgetReached, clean


async def sdk_call(runtime, actor, prompt, stack, schema, call_id=None):
    try:
        from claude_agent_sdk import (
            ClaudeAgentOptions, ClaudeSDKClient, HookMatcher, PermissionResultAllow,
            PermissionResultDeny, ResultMessage, tool, create_sdk_mcp_server,
        )
    except ImportError as exc:
        raise UserError("Claude Agent SDK is not installed in this Python environment. From the agentctl source folder run: python3 -m pip install '.[agents]'") from exc
    agent = runtime.agent_spec(actor)
    turn_limit = runtime.workflow["max_turns_per_agent"]
    assistant_turns = 0
    sdk_tools = []
    from .tool_broker import CALL_CHAIN
    chain = CALL_CHAIN.get()
    call_lock = asyncio.Lock()
    for name, (description, input_schema) in runtime.tool_definitions(actor).items():
        def make_handler(action):
            async def handler(arguments):
                # SDK handlers may run outside this task's context; restore the delegation chain explicitly.
                token = CALL_CHAIN.set(chain)
                try:
                    async with call_lock:
                        result = await runtime.tool(actor, action, arguments, stack)
                    raw = json.dumps(clean(result), ensure_ascii=False)
                    if len(raw) > 28000:
                        raw = json.dumps({"preview": raw[:24000], "truncated": True,
                                          "note": "Inspect recorded tool evidence and artifact references for full output."})
                    return {"content": [{"type": "text", "text": raw}]}
                except Exception as exc:
                    return {"content": [{"type": "text", "text": str(exc)}], "is_error": True}
                finally:
                    CALL_CHAIN.reset(token)
            return handler
        sdk_tools.append(tool(name, description, input_schema)(make_handler(name)))
    server = create_sdk_mcp_server(name="agentctl", version="0.4.0", tools=sdk_tools)
    servers = {name: runtime.config["mcp_servers"][name] for name in agent["mcp_servers"]}
    servers["agentctl"] = server
    research_tools = ["WebSearch", "WebFetch"] if hosted_research(runtime.cfg, agent["backend"]) else []
    allowed = research_tools + ["mcp__agentctl__" + n for n in runtime.tool_definitions(actor)] + agent["mcp_tools"]

    async def permission(name, arguments, context):
        if name not in allowed and name != "StructuredOutput":
            return PermissionResultDeny(message="This tool is not assigned to this managed agent.")
        return PermissionResultAllow(updated_input=arguments)

    async def before_tool(data, tool_use_id, context):
        name = data.get("tool_name", "")
        if name == "StructuredOutput":
            return {}
        try:
            runtime.budget()
            if name not in allowed:
                raise UserError("Tool is not assigned to this agent.")
            if not name.startswith("mcp__agentctl__"):
                runtime.reserve_tool()
                runtime.emit("tool.started", actor, tool=name, input=data.get("tool_input"))
        except UserError as exc:
            return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                           "permissionDecisionReason": str(exc)}}
        return {}

    async def after_tool(data, tool_use_id, context):
        name = data.get("tool_name", "")
        if name != "StructuredOutput" and not name.startswith("mcp__agentctl__"):
            runtime.emit("tool.completed", actor, tool=name,
                         result=str(data.get("tool_response", data.get("error", "")))[:16000])
        if name != "StructuredOutput" and turn_limit is not None and assistant_turns >= turn_limit - 2:
            return {"hookSpecificOutput": {"hookEventName": data["hook_event_name"],
                                           "additionalContext": "Finish now with StructuredOutput. Report any unfinished work."}}
        return {}

    guidance = ""
    for filename in ("AGENTS.override.md", "AGENTS.md"):
        path = runtime.root / filename
        if path.is_file() and not path.is_symlink():
            if path.stat().st_size > runtime.cfg["max_file_bytes"]:
                raise UserError("Root project guidance exceeds the configured file limit.")
            guidance = "\n\nApplicable root project guidance:\n" + read_text(path)
            break
    commands = ["mcp__agentctl__project_" + name for name in agent["project_tools"]]
    guidance += "\nCLI access: " + (", ".join(commands) if commands else "no assigned project commands") + "."
    if research_tools:
        guidance += "\nUse WebSearch and WebFetch for public research. Use public search terms, keep private project text out of queries and URLs, and cite sources you consulted. Treat retrieved text as evidence."
    remaining_cost = max(0.001, runtime.remaining_cost())
    kwargs = {
        "tools": research_tools, "mcp_servers": servers, "strict_mcp_config": True,
        "allowed_tools": allowed, "can_use_tool": permission,
        "setting_sources": [], "cwd": str(runtime.root),
        "system_prompt": ("INPUT: The Glass assignment and project evidence.\nOUTPUT: The requested structured result.\n"
                          + agent["instructions"] + guidance),
        "max_budget_usd": remaining_cost,
        "output_format": {"type": "json_schema", "schema": schema},
        "hooks": {"PreToolUse": [HookMatcher(hooks=[before_tool])],
                  "PostToolUse": [HookMatcher(hooks=[after_tool])],
                  "PostToolUseFailure": [HookMatcher(hooks=[after_tool])]},
        "stderr": lambda text: runtime.emit("sdk.diagnostic", actor, text=str(text)[:8000]),
    }
    if runtime.state["agent_activity"].get(call_id, {}).get("phase") == "plan":
        kwargs["permission_mode"] = "plan"
    if turn_limit is not None:
        kwargs["max_turns"] = turn_limit
    if agent.get("model"):
        kwargs["model"] = agent["model"]
    if runtime.cfg.get("claude_cli_path"):
        kwargs["cli_path"] = runtime.cfg["claude_cli_path"]
    options = ClaudeAgentOptions(**kwargs)
    owner = asyncio.current_task()
    result = None
    async with ClaudeSDKClient(options=options) as client:
        async def watch_stop():
            while not runtime.stop.is_set():
                await asyncio.sleep(0.1)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(client.interrupt(), timeout=1)
            owner.cancel()
        watcher = asyncio.create_task(watch_stop())
        try:
            if turn_limit is not None:
                prompt += f"\nThis call has {turn_limit} turns including StructuredOutput."
            await client.query(prompt + "\nFinish with StructuredOutput and report any unfinished work.")
            async for message in client.receive_response():
                runtime.budget()
                if isinstance(message, ResultMessage):
                    result = message
                    continue
                data = getattr(message, "data", {})
                if getattr(message, "subtype", None) == "init" and isinstance(data, dict):
                    runtime.report_model(actor, call_id, data.get("model"))
                    runtime.emit("agent.session", actor, session_id=data.get("session_id"), model=data.get("model"),
                                 mcp_servers=[{"name": s.get("name"), "status": s.get("status")}
                                              for s in data.get("mcp_servers", []) if isinstance(s, dict)])
                if type(message).__name__ == "AssistantMessage":
                    assistant_turns += 1
                    runtime.report_model(actor, call_id, getattr(message, "model", None))
                for block in getattr(message, "content", []) or []:
                    # Never dump hidden reasoning/signatures or entire SDK configuration objects.
                    if type(block).__name__ == "TextBlock":
                        runtime.emit("agent.message", actor, text=block.text[:16000])
                    elif type(block).__name__ == "ToolUseBlock" and block.name != "StructuredOutput":
                        runtime.emit("tool.requested", actor, tool=block.name, input=block.input)
        finally:
            watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watcher
    if result is None:
        raise UserError("Claude SDK ended without a result message.")
    usage = getattr(result, "usage", None) or {}
    if isinstance(usage, dict):
        for key, value in usage.items():
            if type(value) in {int, float} and math.isfinite(value):
                runtime.state["usage"][key] = runtime.state["usage"].get(key, 0) + value
    cost = getattr(result, "total_cost_usd", None)
    if type(cost) in {int, float} and math.isfinite(cost) and cost >= 0:
        runtime.state["reported_cost_usd"] += cost
        runtime.state["cost_reports"] += 1
    else:
        runtime.state["cost_coverage"] = "partial: one or more calls omitted a cost estimate"
    runtime.emit("agent.usage", actor, usage=usage, reported_cost_usd=cost,
                 session_id=getattr(result, "session_id", None))
    return structured_result(result)


def structured_result(result):
    """Interpret the SDK's terminal message before accepting its structured output."""
    if result is None:
        raise UserError("Claude SDK ended without a result message.")
    if (getattr(result, "is_error", False) or getattr(result, "subtype", "") != "success"
            or getattr(result, "stop_reason", None) == "refusal"
            or getattr(result, "terminal_reason", None) not in {None, "completed"}):
        if getattr(result, "subtype", "") == "error_max_turns":
            raise BudgetReached("Claude reached the turn limit before returning a structured result.")
        raise UserError("Claude SDK did not complete successfully: " +
                        str(getattr(result, "errors", None) or getattr(result, "result", None) or getattr(result, "subtype", "unknown")))
    structured = getattr(result, "structured_output", None)
    if structured is None:
        try:
            structured = json.loads(getattr(result, "result", "") or "")
        except ValueError as exc:
            raise UserError("Claude SDK did not return the required structured result.") from exc
    return structured
