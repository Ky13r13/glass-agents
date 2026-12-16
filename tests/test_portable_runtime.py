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
    def test_running_event_feed_skips_complete_large_lines_only(self):
        dashboard = Dashboard(self.root)
        self.addCleanup(dashboard.close)
        folder = self.root / ".agentctl" / "runs" / "fixture"
        folder.mkdir(parents=True)
        path = folder / "events.jsonl"
        record = {"folder": str(folder), "status": "running"}
        with patch.object(dashboard, "run_record", return_value=record):
            path.write_bytes(b'{"text":"' + b"x" * (1024 * 1024))
            pending = dashboard.events("fixture")
            self.assertEqual((pending["events"], pending["offset"]), ([], 0))
            with path.open("ab") as log:
                log.write(b'"}\n{"type":"turn.completed"}\n')
                partial = log.tell()
                log.write(b'{"type":"pending"')
            page = dashboard.events("fixture")
            self.assertEqual(page["events"][0]["label"], "Large event")
            self.assertEqual(page["events"][1]["raw_type"], "turn.completed")
            self.assertEqual(page["offset"], partial)
            with path.open("ab") as log:
                log.write(b'}\n')
            tail = dashboard.events("fixture", page["offset"])
            self.assertEqual([event["raw_type"] for event in tail["events"]], ["pending"])
            self.assertEqual(tail["offset"], path.stat().st_size)

    def test_codex_local_keeps_large_role_out_of_packet(self):
        import asyncio
        from unittest.mock import Mock
        from agentctl.common import DEFAULTS
        from agentctl.context import build_packet
        from agentctl.native_peer import run_turn

        runtime = Mock(root=self.root, loop_folder=self.root / ".agentctl", cfg=DEFAULTS)
        runtime.loop_folder.mkdir()
        runtime.agent_spec.return_value = {"backend": "codex-local", "write_scope": []}
        role = "Check the behavior against requirements.\n" * 100
        with patch("agentctl.native_peer.prepare_run", side_effect=UserError("fixture stop")) as prepare:
            with self.assertRaisesRegex(UserError, "fixture stop"):
                asyncio.run(run_turn(runtime, "peer", "Review", role, {}, 1, "fixture"))
        kwargs = prepare.call_args.kwargs
        packet = kwargs["managed_contract"]
        path, = runtime.loop_folder.glob("peer-task-*.md")
        self.assertIn(str(path), packet)
        self.assertEqual(path.read_text(encoding="utf-8"), role)
        manifest = build_packet(self.root, DEFAULTS, "Review", runtime.loop_folder, "codex-local",
                                permission="read-only", budget=kwargs["budget"], managed_contract=packet)
        self.assertEqual(manifest["budget"], DEFAULTS["local_context_budget"])

    def test_codex_planner_receives_inline_request(self):
        import asyncio
        from unittest.mock import Mock
        from agentctl.codex_plan import codex_plan

        runtime = Mock(root=self.root, loop_folder=self.root / ".agentctl",
                       cfg={"codex_bin": "codex"}, stop=threading.Event(), state={"usage": {}})
        runtime.loop_folder.mkdir()
        runtime.agent_spec.return_value = {}
        prompt = "INPUT: Review β5\nOUTPUT: Provide numbered steps.\n" + "x" * 30000
        server = """
import json, sys
def receive():
    return json.loads(input())
def send(**fields):
    print(json.dumps(fields), flush=True)
receive()
send(id=1, result={})
receive()
assert receive()['params']['sandbox'] == 'read-only'
send(id=2, result=dict(thread=dict(id='t'), sandbox=dict(type='readOnly'), model='fixture'))
text = receive()['params']['input'][0]['text']
assert '.agentctl' not in text and 'plan-request-' not in text
assert 'INPUT: Review β5' in text and 'OUTPUT: Provide numbered steps.' in text
assert 'x' * 30000 in text
send(id=3, result=dict(turn=dict(id='turn')))
send(method='item/completed', params=dict(threadId='t', turnId='turn', item=dict(type='plan', text='Review')))
send(method='turn/completed', params=dict(threadId='t', turn=dict(id='turn', status='completed')))
"""
        with patch("agentctl.codex_plan.provider_argv", return_value=[sys.executable, "-c", server]):
            result = asyncio.run(codex_plan(runtime, "lead", prompt, "fixture"))
        self.assertEqual(result, {"plan": "Review"})
        self.assertEqual((runtime.loop_folder / "plan-request-fixture.md").read_text(encoding="utf-8"), prompt)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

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
        if sys.platform.startswith("linux") or sys.platform == "darwin":
            from agentctl.uninstall import installation
            with patch.object(sys, "argv", [str(launch)]):
                self.assertEqual(installation(), launch)

        for message in ["Old UI", "Updated UI from checkout"]:
            cli.write_text(f"def main():\n    print({message!r})\n", encoding="utf-8")
            result = subprocess.run([sys.executable, str(launch), "dashboard"], cwd=self.root,
                                    check=True, capture_output=True, text=True)
            self.assertEqual(result.stdout.strip(), message)

    @unittest.skipUnless(sys.platform.startswith("linux") or sys.platform == "darwin", "POSIX installed launcher")
    def test_installed_dashboard_uninstalls_only_after_authenticated_confirmation(self):
        import re
        import select

        source = Path(__file__).resolve().parents[1]
        launcher = self.root / "bin" / "agentctl"
        profile = self.root / "glass-profile"
        project = self.root / "project"
        project.mkdir()
        profile.mkdir()
        preserved = profile / "config.toml"
        preserved.write_text("# Keep user settings\n", encoding="utf-8")
        subprocess.run([sys.executable, str(source / "scripts/install.py"), "--output", str(launcher)],
                       capture_output=True, check=True)
        child = subprocess.Popen([str(launcher), "-C", str(project), "dashboard", "--port", "0", "--no-browser"],
                                 cwd=self.root, env=dict(os.environ, GLASS_CONFIG_HOME=str(profile)),
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

        def cleanup():
            if child.poll() is None:
                child.terminate()
            child.communicate(timeout=10)

        self.addCleanup(cleanup)
        self.assertTrue(select.select([child.stdout], [], [], 10)[0], "Dashboard did not announce its port.")
        child.stdout.readline()
        link = child.stdout.readline().decode()
        match = re.search(r"127\.0\.0\.1:(\d+)(/\?token=[-\w]+)", link)
        self.assertIsNotNone(match, link)
        port, launch = match.groups()

        def request(method, path, headers=None, body=None):
            conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=5)
            try:
                conn.request(method, path, body=body, headers=headers or {})
                response = conn.getresponse()
                return response.status, response.headers, response.read()
            finally:
                conn.close()

        payload = json.dumps({"confirm": "Uninstall Glass"})
        self.assertEqual(request("POST", "/api/uninstall", body=payload)[0], 403)
        status, headers, _ = request("GET", launch)
        self.assertEqual(status, 303)
        cookie = {"Cookie": headers["Set-Cookie"].split(";", 1)[0]}
        _, _, page = request("GET", "/", cookie)
        token = re.search(rb'name="agentctl-token" content="([^"]+)"', page)[1].decode()
        auth = dict(cookie, **{"X-Agentctl-Token": token})
        self.assertEqual(request("POST", "/api/uninstall", auth, "{}")[0], 400)
        self.assertTrue(launcher.is_file())
        self.assertEqual(request("POST", "/api/uninstall", auth, payload)[0], 200)
        self.assertEqual(child.wait(timeout=10), 0)
        self.assertFalse(launcher.exists())
        self.assertTrue((project / ".agentctl" / "config.toml").is_file())
        self.assertTrue(preserved.is_file())

    def test_direct_local_packet_excludes_guidance_outside_the_selected_project(self):
        from agentctl.common import load_config, read_text
        from agentctl.runner import prepare_run

        project = self.root / "local"
        home = self.root / "codex-home"
        project.mkdir()
        home.mkdir()
        (home / "AGENTS.md").write_text("User-wide guidance outside the project.", encoding="utf-8")
        (project / "AGENTS.md").write_text("Project-specific guidance.", encoding="utf-8")
        initialize(project)
        with patch.dict(os.environ, {"CODEX_HOME": str(home)}):
            record = prepare_run(project, load_config(project), "Inspect local project", "local", "read-only")
        folder = Path(record["folder"])
        packet = read_text(folder / "PACKET.md")
        self.assertIn("Project-specific guidance.", packet)
        self.assertNotIn("User-wide guidance", packet)
        if os.name == "posix":
            self.assertEqual(folder.stat().st_mode & 0o777, 0o700)

    def test_uninstall_removes_owned_schedules_and_preserves_their_files(self):
        from agentctl.common import write_json
        from agentctl.scheduled_task import task_id
        from agentctl.uninstall import remove_schedules

        directory = self.root / "profile" / "schedules"
        project = self.root / "project"
        ident = task_id(directory, project, "writer")
        job = {"root": str(project), "agent": "writer"}
        saved = directory / (ident + ".json")
        write_json(saved, job)
        write_json(directory / ("0" * 32 + ".json"), job)
        write_json(directory / (ident + "-result.json"), {"detail": "Keep this result."})
        with patch.dict(os.environ, {"GLASS_CONFIG_HOME": str(directory.parent)}), \
             patch("agentctl.uninstall.task_request", return_value={"state": "Running"}) as scheduler:
            if sys.platform == "darwin":
                remove_schedules()
                scheduler.assert_not_called()
                self.assertEqual(len(list(directory.glob("*.json"))), 3)
                return
            with self.assertRaisesRegex(UserError, "finish"):
                remove_schedules()
            scheduler.assert_called_once_with(ident, "status")
            scheduler.reset_mock(return_value=True)
            scheduler.return_value = {"state": "Ready"}
            remove_schedules()
            self.assertEqual([call.args for call in scheduler.call_args_list],
                             [(ident, "status"), (ident, "pause"), (ident, "status"), (ident, "remove")])
        self.assertEqual(len(list(directory.glob("*.json"))), 3)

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
    async def query(self, prompt): assert "Compose a demo" in prompt and "StructuredOutput" in prompt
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
        self.assertTrue((project / ".agentctl" / "config.toml").is_file())
        self.assertFalse((project / ".agentctl" / "agents.json").exists())

    def test_managed_cli_prepares_a_project_with_only_agent_definitions(self):
        from agentctl.agent_config import starter_config
        from agentctl.common import write_json
        write_json(self.root / ".agentctl" / "agents.json", starter_config())
        command = [sys.executable, "-m", "agentctl", "-C", str(self.root)]
        checked = subprocess.run(command + ["agents", "validate"], capture_output=True, text=True)
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertFalse((self.root / ".agentctl" / "config.toml").exists())
        prepared = subprocess.run(command + ["agents", "run", "Review project", "--prepare-only"],
                                  capture_output=True, text=True)
        self.assertEqual(prepared.returncode, 0, prepared.stderr)
        self.assertIn("No agents launched", prepared.stdout)
        self.assertTrue((self.root / ".agentctl" / "config.toml").is_file())

    def test_windows_picker_submits_the_fixed_script_as_one_argument(self):
        from base64 import b64decode
        from agentctl.dashboard_windows import _FOLDER_DIALOG, choose_folder
        result = subprocess.CompletedProcess([], 0, stdout="C:\\Projets\\Équipe\r\n".encode("utf-8"), stderr=b"")
        with patch("agentctl.dashboard_windows.sys.platform", "win32"), \
             patch.dict(os.environ, {"SystemRoot": r"C:\Windows"}), \
             patch("agentctl.dashboard_windows.subprocess.CREATE_NO_WINDOW", 0, create=True), \
             patch("agentctl.dashboard_windows.subprocess.run", return_value=result) as run:
            self.assertEqual(choose_folder(), r"C:\Projets\Équipe")
        argv = run.call_args.args[0]
        self.assertEqual(argv[-3:-1], ["-STA", "-EncodedCommand"])
        self.assertEqual(b64decode(argv[-1]).decode("utf-16-le"), _FOLDER_DIALOG)

    def test_legacy_schedule_still_requires_approved_job_and_revision(self):
        from agentctl import scheduled_task as tasks
        from agentctl.common import write_json
        from agentctl.dashboard_teams import read_team_config

        # Windows TEMP may use a short path. Saved jobs require the canonical
        # project path used by the dashboard when the operator approved it.
        project = self.root.resolve() / "project"
        project.mkdir()
        initialize(project)
        initialize_agents(project)
        config, revision = read_team_config(project)
        profile = self.root / "profile"
        directory = profile / "schedules"
        path = directory / (tasks.task_id(directory, project, "worker") + ".json")
        job = {"root": str(project), "agent": "worker", "goal": "Inspect files", "revision": revision,
               "access": tasks.schedule_access(project, "worker")}
        write_json(path, job)
        with patch.dict(os.environ, {"GLASS_CONFIG_HOME": str(profile)}), patch.object(tasks, "execute_run",
                side_effect=lambda *args, **kwargs: dict(args[2], status="completed", loop_outcome="completed")) as run:
            self.assertEqual(tasks.run_job(path, "stale"), 1)
            run.assert_not_called()
            status = tasks.run_job(path, tasks.job_digest(job))
            result = json.loads(tasks.job_path(directory, path.stem, "-result.json").read_text(encoding="utf-8"))
            self.assertEqual(status, 0, result["detail"])
            self.assertEqual(run.call_args.args[1]["web_research"], "off")
            config["agents"]["worker"]["instructions"] = "Changed after approval."
            write_json(project / ".agentctl/agents.json", config)
            self.assertEqual(tasks.run_job(path, tasks.job_digest(job)), 1)
            run.assert_called_once()

    def test_retention_expires_only_finished_runs_and_preserves_other_project_files(self):
        from agentctl import retention
        from agentctl.common import new_id

        project = self.root / "project"
        project.mkdir()
        initialize(project)
        store = Store(project)

        def record(status, created):
            ident = new_id()
            folder = project / ".agentctl" / "runs" / ident
            folder.mkdir(parents=True)
            (folder / "stderr.log").write_bytes(b"fixture")
            store.save({"id": ident, "status": status, "created": created, "folder": str(folder), "goal": "Fixture task"})
            return ident, folder

        old = "2020-01-01T00:00:00+00:00"
        expired, expired_folder = record("completed", old)
        active, active_folder = record("running", old)
        with patch.dict(os.environ, {"GLASS_CONFIG_HOME": str(self.root / "profile")}):
            self.assertEqual(retention.summary(project)["artifact_bytes"], 14)
            retention.save_policy(project, 30)
            self.assertEqual(retention.prune(project, keep=[expired]), [])
            with self.assertRaisesRegex(UserError, "Active runs"):
                retention.prune(project, ids=[expired, active])
            self.assertEqual(retention.prune(project), [expired])
            self.assertFalse(expired_folder.exists())
            self.assertTrue(active_folder.exists())
            self.assertEqual(store.ids(), {active})
            self.assertTrue((project / "AGENTS.md").is_file())

    def test_legacy_linux_task_cleanup_preserves_other_units(self):
        from agentctl import scheduled_task_linux as linux

        with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.root)}), patch.object(linux, "systemctl") as manager:
            directory = linux.unit_directory()
            directory.mkdir(parents=True)
            service = directory / "glass-agent-fixture.service"
            timer = service.with_suffix(".timer")
            other = directory / "another.timer"
            for path in (service, timer, other):
                path.touch()
            linux.task_request("fixture", "remove")
            self.assertEqual(list(directory.iterdir()), [other])
            manager.assert_any_call("disable", "--now", "--", timer.name)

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
        if getattr(self.options, "permission_mode", None) == "plan":
            assert "mcp__agentctl__write_file" not in self.options.allowed_tools
            yield ResultMessage({"plan": "Run the scoped fixture and review its result."})
            return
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
            yield ResultMessage({"summary": "Fixture completed.", "artifacts": [], "claims": []})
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
            job = manager.enqueue({"goal": "Run a controlled scope fixture",
                                   "requirements": {"deliverable": "Scope report", "boundary": "Fixture only",
                                                    "acceptance": "Second worker has read-only access."}, "backend": "claude-sdk",
                                   "permission": "workspace-write"})
            wait_until((project / ".agentctl" / "fixture-ready").exists)
            with self.assertRaisesRegex(UserError, "Invalid run access token"):
                manager.worker_scope(job["id"], "worker", "wrong-token")
            manager.run_access(job["id"], {"agent": "worker", "scope": []})
            from agentctl.recovery import Journal
            self.assertTrue(Journal.load(project, manager.find(job["id"])["run_id"]).data["access_changed"])
            (project / ".agentctl" / "fixture-release").touch()
            wait_until(lambda: manager.find(job["id"])["status"] in {"completed", "failed"})
        record = Store(project).get(manager.find(job["id"])["run_id"])
        self.assertEqual(record["status"], "completed", record.get("error"))
        worker_scopes = [call["write_scope"] for call in record["agent_activity"].values() if call["name"] == "worker"]
        self.assertEqual(worker_scopes, [["**"], []])
        request = Path(record["folder"]) / "feedback-request.json"
        self.assertNotIn("operator_access", json.loads(request.read_text(encoding="utf-8")))
