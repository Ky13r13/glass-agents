"""Stdio MCP server that relays one native agent's Glass tool calls to its controller.

Launched by Codex or OpenCode for a single managed invocation (see tool_broker). It holds
no state and makes no decisions: it lists the tools the controller assigned to this agent
and forwards each call over loopback. Requires the official `mcp` package.
"""
from __future__ import annotations

import asyncio
import json
import sys

READ_LIMIT = 8 * 1024 * 1024


async def relay(session, payload):
    reader, writer = await asyncio.open_connection(session["host"], session["port"], limit=READ_LIMIT)
    try:
        writer.write((json.dumps({"token": session["token"], **payload}) + "\n").encode())
        await writer.drain()
        line = await reader.readline()
    finally:
        writer.close()
    if not line:
        return {"ok": False, "error": "The Glass controller closed the connection; the run may have ended."}
    return json.loads(line)


def build_server(session):
    import mcp.types as types
    from mcp.server.lowlevel import Server

    async def list_tools(ctx, params):
        response = await relay(session, {"op": "list"})
        if not response.get("ok"):
            raise RuntimeError(response.get("error", "Glass controller unavailable."))
        return types.ListToolsResult(tools=[types.Tool(name=t["name"], description=t["description"],
                                                       input_schema=t["input_schema"]) for t in response["tools"]])

    async def call_tool(ctx, params):
        response = await relay(session, {"op": "call", "name": params.name, "arguments": params.arguments or {}})
        if response.get("ok"):
            return types.CallToolResult(content=[types.TextContent(type="text", text=response["text"])])
        return types.CallToolResult(content=[types.TextContent(type="text", text=response.get("error", "Tool failed."))],
                                    is_error=True)

    return Server("glass", version="1.0",
                  instructions=f"Glass managed-agent tools for {session.get('agent', 'this agent')}: delegate to peers, "
                               "exchange messages, load skills and run assigned project commands.",
                  on_list_tools=list_tools, on_call_tool=call_tool)


async def serve(session):
    from mcp.server.stdio import stdio_server
    server = build_server(session)
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def main(session_path):
    try:
        with open(session_path, encoding="utf-8") as handle:
            session = json.load(handle)
    except (OSError, ValueError) as exc:
        print(f"glass mcp bridge: cannot read session file: {exc}", file=sys.stderr)
        return 2
    try:
        import anyio
        anyio.run(serve, session)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
