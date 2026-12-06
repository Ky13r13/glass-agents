"""Serve a native agent's Glass tools to its CLI over MCP, inside one provider session.

Codex and OpenCode are MCP clients. For each managed invocation the controller opens a
short-lived loopback endpoint (ToolSession) and the CLI launches agentctl.mcp_bridge, a
stdio MCP server that relays tool calls to that endpoint. Every call still runs through
AgentRuntime.tool(), so budgets, delegation depth, recursion checks, write-scope
containment, events and evidence are unchanged. The controller remains the authority;
MCP only removes the need to restart the CLI after every action.

The endpoint listens on 127.0.0.1 with a random per-session token. The token is written
to a 0600 file whose path is the bridge's only argument, so it never appears on a
command line.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import importlib.util
import json
import os
from pathlib import Path
import secrets
import sys

from .common import UserError, new_id
from .processes import wait_for_cleanup

# Call IDs of the managed invocations that led to the current code path, outermost first.
CALL_CHAIN = contextvars.ContextVar("glass_call_chain", default=())

# Tools a native CLI already has in its own, sandboxed form. Exposing Glass's versions
# would add a second, differently-scoped way to touch files.
NATIVE_FILE_TOOLS = {"list_files", "read_file", "write_file"}
MCP_BACKENDS = {"codex", "codex-local", "opencode"}
MAX_REQUEST_BYTES = 4 * 1024 * 1024
MAX_RESULT_CHARS = 28000


class ActionGuard:
    """Serializes workspace actions (file writes, project commands, native CLI turns).

    A native CLI turn holds the guard for its whole session. While it waits on a tool call,
    work done on its behalf (a project command, a delegated peer, that peer's own tools)
    must be able to proceed, or the session would deadlock on itself. So a holder's
    delegation chain may enter; everyone else waits. Each transport serializes calls
    within one session so sibling requests cannot enter the guard together.
    """

    def __init__(self):
        self._lock = asyncio.Lock()
        self.owner = None

    def locked(self):
        return self._lock.locked()

    @contextlib.asynccontextmanager
    async def hold(self):
        chain = CALL_CHAIN.get()
        if self.owner is not None and self.owner in chain:
            yield
            return
        owner = chain[-1] if chain else object()
        async with self._lock:
            self.owner = owner
            try:
                yield
            finally:
                self.owner = None


def bridge_available():
    """The bridge runs under this interpreter; it needs the official mcp package."""
    return importlib.util.find_spec("mcp") is not None


def delegates_to_local(actor, agents):
    if agents[actor]["backend"] != "codex-local":
        return False
    pending = list(agents[actor]["peers"])
    seen = {actor}
    while pending:
        peer = pending.pop()
        if peer in seen:
            continue
        seen.add(peer)
        if agents[peer]["backend"] in {"local", "codex-local"}:
            return True
        pending.extend(agents[peer]["peers"])
    return False


def uses_mcp(actor, agents):
    agent = agents[actor]
    transport = agent.get("tool_transport", "auto")
    if transport == "turns" or agent["backend"] not in MCP_BACKENDS or delegates_to_local(actor, agents):
        return False
    if transport == "mcp" and not bridge_available():
        raise UserError("tool_transport is mcp but the mcp package is not installed. "
                        "Install it with: python3 -m pip install '.[agents]'")
    return bridge_available()


def bridge_command(session_file):
    """argv the CLI uses to launch the bridge, independent of the CLI's working directory and environment."""
    package_root = str(Path(__file__).resolve().parent.parent)
    bootstrap = ("import sys; sys.path.insert(0, sys.argv[1]); "
                 "from agentctl.mcp_bridge import main; raise SystemExit(main(sys.argv[2]))")
    return [sys.executable, "-c", bootstrap, package_root, str(session_file)]


def write_private(path, data):
    path = Path(path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle)


class ToolSession:
    """One native invocation's tool endpoint. Use as an async context manager."""

    def __init__(self, runtime, actor, stack, folder, limit):
        self.runtime, self.actor, self.stack = runtime, actor, stack
        self.chain = CALL_CHAIN.get()
        self.folder = Path(folder)
        self.limit = limit
        self.calls = 0
        self.token = secrets.token_urlsafe(32)
        self.server = None
        self.tasks = set()
        self.call_lock = asyncio.Lock()
        self.closing = False
        self.session_file = self.folder / ("mcp-session-" + new_id() + ".json")

    def definitions(self):
        return {name: spec for name, spec in self.runtime.tool_definitions(self.actor).items()
                if name not in NATIVE_FILE_TOOLS}

    async def __aenter__(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        self.server = await asyncio.start_server(self.accept, "127.0.0.1", 0, limit=MAX_REQUEST_BYTES, start_serving=False)
        port = self.server.sockets[0].getsockname()[1]
        try:
            write_private(self.session_file, {"host": "127.0.0.1", "port": port, "token": self.token, "agent": self.actor})
        except OSError:
            self.server.close()
            await self.server.wait_closed()
            raise
        try:
            await self.server.start_serving()
        except (OSError, asyncio.CancelledError):
            await self.__aexit__()
            raise
        return self

    async def __aexit__(self, *exc):
        self.closing = True
        self.server.close()
        # A call still running when the CLI exits (cancelled, timed out) must not outlive the turn.
        pending = list(self.tasks)
        for task in pending:
            task.cancel()
        try:
            await wait_for_cleanup(*pending)
        finally:
            try:
                await self.server.wait_closed()
            finally:
                with contextlib.suppress(FileNotFoundError):
                    self.session_file.unlink()

    async def accept(self, reader, writer):
        task = asyncio.current_task()
        self.tasks.add(task)
        try:
            if self.closing:
                return
            line = await reader.readline()
            response = await self.respond(line)
            writer.write((json.dumps(response, ensure_ascii=False, default=str) + "\n").encode())
            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError, ValueError):
            return
        finally:
            self.tasks.discard(task)
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def respond(self, line):
        try:
            request = json.loads(line)
        except ValueError:
            return {"ok": False, "error": "Invalid request."}
        if not isinstance(request, dict) or not isinstance(request.get("token"), str) \
                or not secrets.compare_digest(request["token"].encode(), self.token.encode()):
            return {"ok": False, "error": "Invalid session token."}
        definitions = self.definitions()
        if request.get("op") == "list":
            return {"ok": True, "tools": [{"name": name, "description": spec[0], "input_schema": spec[1]}
                                          for name, spec in definitions.items()]}
        if request.get("op") != "call":
            return {"ok": False, "error": "Unknown operation."}
        name, arguments = request.get("name"), request.get("arguments") or {}
        if name not in definitions:
            return {"ok": False, "error": f"Tool {name} is not assigned to {self.actor}."}
        self.calls += 1
        if self.limit is not None and self.calls > self.limit:
            return {"ok": False, "error": f"{self.actor} reached its limit of {self.limit} Glass tool calls for this invocation. "
                                          "Finish with your final response."}
        token = CALL_CHAIN.set(self.chain)
        try:
            async with self.call_lock:
                result = await self.runtime.tool(self.actor, name, arguments, self.stack)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            CALL_CHAIN.reset(token)
        text = json.dumps(result, ensure_ascii=False, default=str)
        if len(text) > MAX_RESULT_CHARS:
            text = json.dumps({"preview": text[:MAX_RESULT_CHARS - 2000], "truncated": True,
                               "note": "Use get_tool_result or artifact paths for full output."})
        return {"ok": True, "text": text}
