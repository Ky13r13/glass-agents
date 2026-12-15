"""Native agents (Codex, OpenCode) using Glass tools over MCP inside one provider session.

The fixture CLIs are real MCP clients (official SDK). They find the bridge exactly where
the real CLIs do: Codex in `-c mcp_servers.glass.*` overrides, OpenCode in
OPENCODE_CONFIG_CONTENT.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import stat
import sys
import threading
import unittest
from unittest.mock import patch

from agentctl.agent_config import prepare_feedback, starter_config, validate_config
from agentctl.agent_runtime import read_mail
from agentctl.common import UserError, write_json
from agentctl.runner import codex_command, execute_run, opencode_mcp_env
from agentctl.tool_broker import CALL_CHAIN, ActionGuard, ToolSession, bridge_available, bridge_command, uses_mcp
from test_agents import RuntimeWorkspace

MCP_CLI = r'''
import json, os, sys
from pathlib import Path
import anyio
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

def argument(flag):
    return sys.argv[sys.argv.index(flag) + 1]

if "--help" in sys.argv:
    print("--standalone")
    sys.exit(0)
codex = "exec" in sys.argv
if codex:
    conf = {}
    for index, value in enumerate(sys.argv):
        if value == "-c" and sys.argv[index + 1].startswith("mcp_servers.glass."):
            key, raw = sys.argv[index + 1][len("mcp_servers.glass."):].split("=", 1)
            conf[key] = json.loads(raw)
    bridge = [conf["command"], *conf["args"]]
    packet = sys.stdin.read()
else:
    bridge = json.loads(os.environ["OPENCODE_CONFIG_CONTENT"])["mcp"]["glass"]["command"]
    packet = Path(argument("--file")).read_text()
contract = packet.split("## Managed role and response contract\n", 1)[1]
assert "Read the full role and response contract in " not in contract
name = contract.split("Your name: ", 1)[1].split("\n", 1)[0]
log = Path(os.environ["GLASS_FIXTURE_LOG"])

def record(event, **data):
    with log.open("a") as handle:
        handle.write(json.dumps({"agent": name, "pid": os.getpid(), "event": event, **data}) + "\n")

async def main():
    params = StdioServerParameters(command=bridge[0], args=bridge[1:])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = sorted(t.name for t in (await session.list_tools()).tools)
            record("start", tools=tools)

            async def call(tool, arguments):
                result = await session.call_tool(tool, arguments)
                text = result.content[0].text
                if result.is_error:
                    raise RuntimeError(text)
                return json.loads(text)

            if name == "worker":
                assert "write_file" not in tools and "read_file" not in tools, tools
                task = {"agent": "advisor", "task": "Which text should I use?"}
                held = await call("call_agent", dict(task, decision={"choice": "split", "route": "review",
                                                                     "reason": "Need to check which piece is independent."}))
                assert held["dispatched"] is False
                kept = await call("call_agent", {"agent": None, "task": None,
                                                  "decision": {"choice": "keep", "route": "auto", "reason": "I own the final edit."}})
                assert kept["dispatched"] is False
                advice = await call("call_agent", dict(task, decision={"choice": "split", "route": "auto",
                                                                       "reason": "The wording is an independent question."}))
                mail = await call("read_messages", {})
                assert mail["messages"][-1]["body"] == "Use lowercase.", mail
                command = await call("project_echo", {})
                assert command["status"] == "passed", command
                Path("note.txt").write_text(advice["summary"].split()[-1].rstrip(".").lower() + "\n")
                final = {"summary": "Wrote the requested note.", "artifacts": ["note.txt"]}
            elif name == "advisor":
                assert argument("--sandbox") == "read-only"
                await call("send_message", {"agent": "worker", "message": "Use lowercase."})
                final = {"summary": "Write cobalt.", "artifacts": []}
            else:
                skill = await call("read_skill", {"name": "python-patterns"})
                assert "Python Development Patterns" in json.dumps(skill)
                final = {"decision": "accept", "feedback": "Checked the note and the evidence."}
    record("end")
    return final

final = anyio.run(main)
if codex:
    Path(argument("--output-last-message")).write_text(json.dumps(final))
    print(json.dumps({"type": "thread.started", "thread_id": "fixture"}))
    print(json.dumps({"type": "turn.completed", "model": "gpt-fixture", "usage": {"output_tokens": 2}}))
else:
    print(json.dumps({"type": "step_start"}))
    print(json.dumps({"type": "text", "part": {"text": json.dumps(final)}}))
    print(json.dumps({"type": "step_finish", "part": {"reason": "stop", "tokens": {"output": 3}, "cost": 0.01}}))
'''


@unittest.skipUnless(bridge_available(), "the mcp package is not installed")
class McpSessions(RuntimeWorkspace):
    def setUp(self):
        super().setUp()
        self.fake.write_text(f"#!{sys.executable}\n" + MCP_CLI)
        self.cfg["opencode_bin"] = str(self.fake)
        self.log = self.base / "fixture-log.jsonl"
        os.environ["GLASS_FIXTURE_LOG"] = str(self.log)  # restored by the workspace's environment patch

    def entries(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_inline_codex_contract_with_mcp_delegation(self):
        config = starter_config()
        for role in config["agents"].values():
            role.update(backend="codex", tool_transport="mcp")
        config["agents"]["advisor"].update(peers=["worker"])
        config["agents"]["reviewer"].update(skills=["python-patterns"])
        config["agents"]["worker"].update(project_tools=["echo"])
        config["tools"]["echo"] = {"argv": [sys.executable, "-c", "print('ok')"]}
        runtime = self.make_runtime(config=config, driver=None)
        runtime.cfg.update(_demo_script=str(self.fake), codex_bin=sys.executable)
        runtime.goal = "Build the note. " * 550
        state = self.run_async(runtime.run())
        self.assertEqual(state["status"], "accepted", state["error"])
        self.assertEqual((self.root / "note.txt").read_text().strip(), "cobalt")
        self.assertEqual([e["agent"] for e in self.entries() if e["event"] == "start"],
                         ["worker", "advisor", "reviewer"])

    def test_one_session_per_agent_with_delegation_messages_commands_and_skills(self):
        config = starter_config()
        config["agents"]["worker"].update(backend="opencode", write_scope=["note.txt"], project_tools=["echo"])
        config["agents"]["advisor"].update(backend="codex", peers=["worker"])
        config["agents"]["reviewer"].update(backend="codex", skills=["python-patterns"])
        config["tools"]["echo"] = {"argv": [sys.executable, "-c", "print('ok')"]}
        check = "from pathlib import Path; assert Path('note.txt').read_text() == 'cobalt\\n'"
        config["tools"]["note"] = {"argv": [sys.executable, "-c", check]}
        config["workflows"]["default"]["required_checks"] = ["note"]
        write_json(self.root / ".agentctl/agents.json", config)
        self.approve_commands()
        record = execute_run(self.root, self.cfg, prepare_feedback(self.root, self.cfg, "Write the advisor's text"), quiet=True)
        folder = Path(record["folder"])
        state = json.loads((folder / "loop/state.json").read_text())
        self.assertEqual(record["loop_outcome"], "accepted", state["error"])
        self.assertEqual((self.root / "note.txt").read_text(), "cobalt\n")
        self.assertEqual(read_mail(folder, "worker")[-1]["from"], "advisor")

        log = self.entries()
        starts = [e for e in log if e["event"] == "start"]
        # One provider process per invocation; the turn protocol needed six for the same exchange.
        self.assertEqual([e["agent"] for e in starts], ["worker", "advisor", "reviewer"])
        worker_end = next(i for i, e in enumerate(log) if e["agent"] == "worker" and e["event"] == "end")
        advisor_start = next(i for i, e in enumerate(log) if e["agent"] == "advisor" and e["event"] == "start")
        self.assertLess(advisor_start, worker_end, "the worker's session stayed open while its peer ran")
        self.assertIn("project_echo", starts[0]["tools"])

        events = [json.loads(line) for line in (folder / "events.jsonl").read_text().splitlines()]
        transports = {e["actor"] for e in events if e.get("type") == "agentctl.peer.transport" and e.get("transport") == "mcp"}
        self.assertEqual(transports, {"worker", "advisor", "reviewer"})
        decisions = [e for e in events if e.get("type") == "agentctl.delegation.decision"]
        self.assertEqual([(e["choice"], e["route"], e["dispatch_allowed"]) for e in decisions],
                         [("split", "review", False), ("keep", "auto", False), ("split", "auto", True)])
        tools_run = [(e["actor"], e["tool"]) for e in events if e.get("type") == "agentctl.tool.completed"]
        for expected in [("worker", "call_agent"), ("advisor", "send_message"), ("worker", "read_messages"),
                         ("worker", "project_echo"), ("reviewer", "read_skill")]:
            self.assertIn(expected, tools_run)
        self.assertFalse(list((folder / "loop/mcp").glob("mcp-session-*.json")), "session files are removed")

    def test_agents_without_actions_keep_a_plain_single_turn(self):
        from agentctl.native_peer import native_call
        config = validate_config(starter_config())
        config["agents"]["advisor"].update(backend="codex", skills=[])
        runtime = self.make_runtime(config=config)
        calls = []

        async def fake_turn(*args, **kwargs):
            calls.append(kwargs)
            answer = self.base / "answer.md"
            answer.write_text(json.dumps({"summary": "done", "artifacts": []}))
            return answer
        with patch("agentctl.native_peer.run_turn", fake_turn):
            asyncio.run(native_call(runtime, "advisor", runtime.goal, "Task", ("advisor",),
                                    {"type": "object"}, False, "call-1"))
        self.assertEqual(calls, [{}], "no MCP bridge is attached when the agent has no Glass actions")


class Plumbing(RuntimeWorkspace):
    def test_codex_and_opencode_receive_the_bridge_without_the_token_on_a_command_line(self):
        session_file = self.base / "mcp-session.json"
        bridge = bridge_command(session_file)
        cmd = codex_command(self.cfg, self.root, self.base / "answer.md", "read-only", mcp_bridge=bridge, tool_timeout=600)
        overrides = [cmd[i + 1] for i, value in enumerate(cmd) if value == "-c" and cmd[i + 1].startswith("mcp_servers.glass.")]
        self.assertIn("mcp_servers.glass.tool_timeout_sec=600", overrides)
        self.assertEqual(json.loads(overrides[0].split("=", 1)[1]), bridge[0])
        self.assertEqual(json.loads(overrides[1].split("=", 1)[1]), bridge[1:])
        os.environ["OPENCODE_CONFIG_CONTENT"] = json.dumps({"mcp": {"docs": {"type": "remote", "url": "https://x"}}, "theme": "t"})
        content = json.loads(opencode_mcp_env(bridge, 600)["OPENCODE_CONFIG_CONTENT"])
        self.assertEqual(set(content["mcp"]), {"docs", "glass"}, "existing per-run OpenCode config is preserved")
        self.assertEqual(content["mcp"]["glass"]["command"], bridge)
        self.assertEqual(content["theme"], "t")

    def test_tool_transport_is_validated(self):
        config = starter_config()
        config["agents"]["advisor"]["tool_transport"] = "smoke-signals"
        with self.assertRaisesRegex(UserError, "tool_transport"):
            validate_config(config)
        config["agents"]["advisor"]["tool_transport"] = "mcp"  # claude-sdk already has native tools
        with self.assertRaisesRegex(UserError, "needs a codex"):
            validate_config(config)

    def test_codex_local_avoids_mcp_when_a_local_peer_is_reachable(self):
        config = starter_config()
        agents = config["agents"]
        agents["advisor"].update(backend="codex-local", peers=["reviewer"])
        agents["reviewer"].update(backend="codex", peers=["local-reader"])
        agents["local-reader"] = {"backend": "local", "instructions": "Read the packet."}
        agents = validate_config(config)["agents"]
        with patch("agentctl.tool_broker.bridge_available", return_value=True):
            self.assertFalse(uses_mcp("advisor", agents))
            self.assertTrue(uses_mcp("reviewer", agents))
        config["agents"]["advisor"]["tool_transport"] = "mcp"
        with self.assertRaisesRegex(UserError, "delegate to another local agent"):
            validate_config(config)


class Sessions(RuntimeWorkspace):
    def request(self, session, payload):
        async def send():
            data = json.loads(self.session_file.read_text())
            reader, writer = await asyncio.open_connection(data["host"], data["port"])
            try:
                writer.write((json.dumps(payload) + "\n").encode())
                await writer.drain()
                line = await reader.readline()
            finally:
                writer.close()
            return json.loads(line) if line else {"ok": False, "error": "closed"}
        return send()

    def test_default_mcp_session_accepts_calls_past_twelve(self):
        runtime = self.make_runtime()
        limit = runtime.workflow["max_turns_per_agent"]
        session = ToolSession(runtime, "worker", ("worker",), self.base / "mcp", limit)
        request = json.dumps({"op": "call", "name": "read_messages", "token": session.token})

        async def scenario():
            for _ in range(14):
                result = await session.respond(request)
                self.assertTrue(result["ok"], result)
        asyncio.run(scenario())
        self.assertEqual(runtime.state["tool_calls"], 14)

    def test_endpoint_requires_the_token_enforces_assignment_and_limits(self):
        config = validate_config(starter_config())
        config["agents"]["advisor"]["peers"] = ["worker"]
        runtime = self.make_runtime(config=config)

        async def scenario():
            async with ToolSession(runtime, "advisor", ("advisor",), self.base / "mcp", limit=2) as session:
                self.session_file = session.session_file
                if os.name != "nt":
                    self.assertEqual(stat.S_IMODE(session.session_file.stat().st_mode), 0o600)
                token = json.loads(session.session_file.read_text())["token"]
                results = [await self.request(session, {"token": "wrong", "op": "list"}),
                           await self.request(session, {"token": token, "op": "list"}),
                           await self.request(session, {"token": token, "op": "call", "name": "write_file",
                                                        "arguments": {"path": "x", "content": "y"}}),
                           await self.request(session, {"token": token, "op": "call", "name": "read_messages"}),
                           await self.request(session, {"token": token, "op": "call", "name": "list_agents"}),
                           await self.request(session, {"token": token, "op": "call", "name": "read_messages"})]
            return results, session.session_file.exists()

        (bad, listed, file_tool, first, second, third), file_left = asyncio.run(scenario())
        self.assertEqual(bad["error"], "Invalid session token.")
        names = {t["name"] for t in listed["tools"]}
        self.assertIn("call_agent", names)
        self.assertFalse(names & {"read_file", "write_file", "list_files"})
        self.assertIn("not assigned", file_tool["error"])
        self.assertTrue(first["ok"] and second["ok"])
        self.assertIn("limit of 2", third["error"])
        self.assertFalse(file_left)

    def test_concurrent_calls_in_one_session_are_serialized(self):
        runtime = self.make_runtime()

        async def scenario():
            session = ToolSession(runtime, "worker", ("worker",), self.base / "mcp", limit=5)
            started = asyncio.Event()
            release = asyncio.Event()
            calls = []

            async def tool(actor, name, args, stack):
                calls.append(name)
                if name == "read_messages":
                    started.set()
                    await release.wait()
                return {}

            runtime.tool = tool
            def request(name):
                return session.respond(json.dumps({"token": session.token, "op": "call", "name": name}))

            first = asyncio.create_task(request("read_messages"))
            await asyncio.wait_for(started.wait(), 1)
            second = asyncio.create_task(request("list_agents"))
            await asyncio.sleep(0)
            try:
                self.assertEqual(calls, ["read_messages"])
            finally:
                release.set()
                await asyncio.gather(first, second)
            self.assertEqual(calls, ["read_messages", "list_agents"])

        asyncio.run(scenario())

    def test_session_exit_signals_and_joins_project_command(self):
        config = starter_config()
        config["tools"]["slow"] = {"argv": [sys.executable, "-V"]}
        config["agents"]["worker"]["project_tools"] = ["slow"]
        runtime = self.make_runtime(config=validate_config(config))
        exited = threading.Event()

        async def scenario():
            loop = asyncio.get_running_loop()
            started = asyncio.Event()

            def run(argv, cwd, input_path, folder, timeout, consume, stop, **kwargs):
                loop.call_soon_threadsafe(started.set)
                try:
                    if not stop.wait(2):
                        raise AssertionError("The command's stop event was never signalled.")
                    raise UserError("Run cancelled.")
                finally:
                    exited.set()

            with patch("agentctl.runner.stream_process", side_effect=run):
                async with ToolSession(runtime, "worker", ("worker",), self.base / "mcp", limit=5) as session:
                    self.session_file = session.session_file
                    pending = asyncio.create_task(self.request(session, {"token": session.token, "op": "call", "name": "project_slow"}))
                    await asyncio.wait_for(started.wait(), 5)
                self.assertTrue(exited.is_set(), "the command worker must exit before session cleanup returns")
                self.assertFalse(runtime.stop.is_set())
                await asyncio.wait_for(pending, 5)

        asyncio.run(scenario())


class Guard(unittest.TestCase):
    def test_only_the_holders_delegation_chain_can_enter(self):
        async def scenario():
            guard, order = ActionGuard(), []
            CALL_CHAIN.set(("outer",))
            async with guard.hold():
                async def delegate():
                    CALL_CHAIN.set(("outer", "inner"))
                    async with guard.hold():
                        order.append("delegate entered")

                async def stranger():
                    CALL_CHAIN.set(("other",))
                    async with guard.hold():
                        order.append("stranger entered")
                waiting = asyncio.create_task(stranger())
                await asyncio.wait_for(delegate(), 1)
                await asyncio.sleep(0.05)
                order.append("holder releasing")
            await asyncio.wait_for(waiting, 1)
            return order
        self.assertEqual(asyncio.run(scenario()), ["delegate entered", "holder releasing", "stranger entered"])
