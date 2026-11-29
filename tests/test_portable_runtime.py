"""Portable dashboard and process tests using Python executables instead of shell fixtures."""
import http.client
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from agentctl.agent_config import initialize_agents
from agentctl.common import Store, UserError, lock
from agentctl.dashboard import Dashboard, DashboardServer
from agentctl.processes import split_command
from agentctl.project import initialize
from agentctl.runner import stream_process


PLANNER = """
import json, sys, time
from pathlib import Path
prompt = sys.stdin.read()
print(json.dumps({"type": "thread.started"}), flush=True)
if 'cancel-this-draft' in prompt:
    time.sleep(30)
result = dict(summary="Portable fixture", lead="builder", reviewer="review", agents=[
    dict(name="builder", backend="codex", instructions="Build the fixture.", write_scope=["**"], peers=[], skills=["ponytail"]),
    dict(name="review", backend="codex", instructions="Review the scaffold.", write_scope=[], peers=[], skills=[])])
Path(sys.argv[1]).write_text(json.dumps(result), encoding="utf-8")
"""


class PortableRuntime(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_linked_command_uses_current_checkout_from_another_directory(self):
        source = self.root / "glass checkout"
        package = source / "agentctl"
        package.mkdir(parents=True)
        (source / "scripts").mkdir()
        installer = source / "scripts" / "install.py"
        shutil.copyfile(Path(__file__).resolve().parents[1] / "scripts" / "install.py", installer)
        (package / "__init__.py").touch()
        cli = package / "cli.py"
        launch = self.root / "bin" / "agentctl"
        subprocess.run([sys.executable, str(installer), "--link", "--output", str(launch)],
                       check=True, capture_output=True)

        for message in ["Old UI", "Updated UI from checkout"]:
            cli.write_text(f"def main():\n    print({message!r})\n", encoding="utf-8")
            result = subprocess.run([sys.executable, str(launch), "dashboard"], cwd=self.root,
                                    check=True, capture_output=True, text=True)
            self.assertEqual(result.stdout.strip(), message)

    def test_workspace_lock_is_exclusive_and_reusable(self):
        path = self.root / "state.lock"
        with lock(path):
            with self.assertRaises(UserError):
                with lock(path):
                    self.fail("Workspace lock was granted twice.")
        with lock(path):
            self.assertTrue(path.exists())

    def test_process_drains_both_pipes_and_times_out_when_no_output_arrives(self):
        packet = self.root / "stdin"
        packet.write_text("", encoding="utf-8")
        cmd = [sys.executable, "-c", "import sys; print('event'); sys.stderr.write('detail' * 20000)"]
        events = []
        self.assertEqual(stream_process(cmd, self.root, packet, self.root, 10, events.append), 0)
        self.assertEqual([event.rstrip(b"\r\n") for event in events], [b"event"])
        self.assertEqual((self.root / "stderr.log").stat().st_size, 120000)
        events.clear()
        self.assertEqual(stream_process([sys.executable, "-c", "import sys; print(len(sys.stdin.buffer.read()))"],
                                        self.root, packet, self.root, 10, events.append, input_data=b"x" * 150000), 0)
        self.assertEqual([event.strip() for event in events], [b"150000"])
        with self.assertRaisesRegex(UserError, "time limit"):
            stream_process([sys.executable, "-c", "import time; time.sleep(30)"],
                           self.root, packet, self.root, 0.25, events.append)

    @unittest.skipUnless(sys.platform == "win32", "Windows command line semantics")
    def test_windows_verification_command_keeps_backslashes_and_spaces(self):
        argv = [r"C:\Program Files\Python\python.exe", r"C:\Projects\hello world.py"]
        self.assertEqual(split_command(r'"C:\Program Files\Python\python.exe" "C:\Projects\hello world.py"'), argv)

    def test_dashboard_draft_progress_cancellation_and_completion(self):
        initialize(self.root)
        manager = Dashboard(self.root)
        self.addCleanup(manager.close)
        server = DashboardServer(("127.0.0.1", 0), manager)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        cookie = f"{server.cookie_name}={server.redeem(server.launch_token)}"

        def request(path, body=None):
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                conn.request("GET" if body is None else "POST", path,
                             body=None if body is None else json.dumps(body),
                             headers={"X-Agentctl-Token": server.token, "Cookie": cookie})
                result = conn.getresponse()
                payload = json.loads(result.read())
                self.assertEqual(result.status, 200, payload)
                return payload
            finally:
                conn.close()

        def wait_for(predicate):
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                value = request("/api/team/draft")
                if predicate(value):
                    return value
                time.sleep(0.05)
            self.fail(f"Draft did not reach expected state: {value}")

        def command(cfg, root, output, permission, **kwargs):
            self.assertEqual(permission, "read-only")
            return [sys.executable, "-c", PLANNER, str(output)]

        with patch("agentctl.team_draft.codex_command", side_effect=command):
            path = "/api/team/draft"
            started = request(path, {"goal": "cancel-this-draft", "mode": "build", "backends": ["codex"]})
            self.assertEqual(started["stage"], "starting")
            observed = wait_for(lambda draft: draft["events"] > 0)
            self.assertEqual(observed["stage"], "drafting")
            self.assertEqual(request(path + "/cancel", {"id": started["id"]})["status"], "cancelling")
            wait_for(lambda draft: draft["status"] == "cancelled")
            if manager.drafts.thread:
                manager.drafts.thread.join(timeout=3)
            request(path, {"goal": "build fixture", "mode": "scaffold", "backends": ["codex"]})
            result = wait_for(lambda draft: draft["status"] in {"completed", "failed"})
            self.assertEqual(result["status"], "completed", result)
            self.assertEqual(result["stage"], "validating")
            self.assertEqual(result["result"]["workflow"]["lead"], "builder")
            self.assertEqual(result["result"]["workflow"]["reviewer"], "review")

    def test_claude_can_draft_without_codex_or_project_tools(self):
        project = self.root / "project"
        project.mkdir()
        initialize(project)
        sdk = self.root / "claude_agent_sdk.py"
        sdk.write_text("""
from pathlib import Path

class ClaudeAgentOptions:
    def __init__(self, **kwargs):
        assert kwargs["tools"] == []
        assert kwargs["allowed_tools"] == []
        assert kwargs["setting_sources"] == []
        assert kwargs["mcp_servers"] == {}
        assert kwargs["output_format"]["type"] == "json_schema"
        assert "max_turns" not in kwargs
        assert kwargs["model"] == "claude-fixture-model"
        assert Path.cwd().name.startswith("agentctl-team-draft-")

class ResultMessage:
    subtype = "success"
    structured_output = dict(summary="Claude fixture", lead="builder", reviewer="review", agents=[
        dict(name="builder", backend="claude-sdk", instructions="Build the fixture.", write_scope=["**"], peers=[], skills=["ponytail"]),
        dict(name="review", backend="claude-sdk", instructions="Review the scaffold.", write_scope=[], peers=[], skills=[])])

class ClaudeSDKClient:
    def __init__(self, options): self.options = options
    async def __aenter__(self): return self
    async def __aexit__(self, *args): return None
    async def query(self, prompt): assert "Compose a demo" in prompt
    async def receive_response(self): yield ResultMessage()
""", encoding="utf-8")
        with patch.dict(os.environ, {"PYTHONPATH": str(self.root)}):
            manager = Dashboard(project)
            self.addCleanup(manager.close)
            manager.settings["codex_bin"] = "missing-codex-executable"
            result = manager.draft_team({"provider": "claude-sdk", "goal": "Compose a demo",
                                         "mode": "scaffold", "model": "claude-fixture-model",
                                         "backends": ["claude-sdk"]})
        self.assertEqual(result["summary"], "Claude fixture")
        self.assertEqual(result["agents"][0]["backend"], "claude-sdk")
        self.assertFalse((project / ".agentctl" / "agents.json").exists())

    def test_managed_worker_reads_updated_scope_through_authenticated_dashboard(self):
        project = self.root / "project"
        project.mkdir()
        initialize(project)
        initialize_agents(project)
        (self.root / "claude_agent_sdk.py").write_text("""
import asyncio
from pathlib import Path

class Options:
    def __init__(self, **kwargs): self.__dict__.update(kwargs)
ClaudeAgentOptions = HookMatcher = PermissionResultAllow = PermissionResultDeny = Options
def create_sdk_mcp_server(**kwargs): return {}
def tool(*args): return lambda handler: handler

class ResultMessage:
    subtype = "success"
    def __init__(self, value): self.structured_output = value

class ClaudeSDKClient:
    workers = reviews = 0
    def __init__(self, options): self.options = options
    async def __aenter__(self): return self
    async def __aexit__(self, *args): return None
    async def query(self, prompt): return None
    async def receive_response(self):
        cls = type(self)
        if "decision" in self.options.output_format["schema"]["properties"]:
            cls.reviews += 1
            yield ResultMessage({"decision": "revise" if cls.reviews == 1 else "accept", "feedback": "Fixture review"})
        else:
            cls.workers += 1
            writable = "mcp__agentctl__write_file" in self.options.allowed_tools
            assert writable == (cls.workers == 1)
            if cls.workers == 1:
                state = Path(self.options.cwd) / ".agentctl"
                (state / "fixture-ready").touch()
                for _ in range(300):
                    if (state / "fixture-release").exists(): break
                    await asyncio.sleep(0.025)
                else:
                    raise RuntimeError("Fixture timed out waiting for the access update.")
            yield ResultMessage({"summary": "Fixture completed.", "artifacts": []})
""", encoding="utf-8")
        manager = Dashboard(project)
        self.addCleanup(manager.close)
        server = DashboardServer(("127.0.0.1", 0), manager)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        def wait_until(predicate):
            deadline = time.monotonic() + 10
            while not predicate():
                if time.monotonic() >= deadline:
                    self.fail("Managed run did not reach the expected fixture state.")
                time.sleep(0.025)

        with patch.dict(os.environ, {"PYTHONPATH": str(self.root)}):
            job = manager.enqueue({"goal": "Run a controlled scope fixture", "backend": "claude-sdk",
                                   "permission": "workspace-write"})
            wait_until((project / ".agentctl" / "fixture-ready").exists)
            with self.assertRaisesRegex(UserError, "Invalid run access token"):
                manager.worker_scope(job["id"], "worker", "wrong-token")
            manager.run_access(job["id"], {"agent": "worker", "scope": []})
            (project / ".agentctl" / "fixture-release").touch()
            wait_until(lambda: manager.find(job["id"])["status"] in {"completed", "failed"})
        record = Store(project).get(manager.find(job["id"])["run_id"])
        self.assertEqual(record["status"], "completed", record.get("error"))
        worker_scopes = [call["write_scope"] for call in record["agent_activity"].values() if call["name"] == "worker"]
        self.assertEqual(worker_scopes, [["**"], []])
        request = Path(record["folder"]) / "feedback-request.json"
        self.assertNotIn("operator_access", json.loads(request.read_text(encoding="utf-8")))
