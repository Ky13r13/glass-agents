from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import socket
import signal
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from agentctl.adapters import connection_info, event_summary, process_connections, public_url
from agentctl.agent_config import starter_config, validate_config
from agentctl.cli import dispatch, parser
from agentctl.common import Store, UserError, lock, state_dir, write_json
from agentctl.dashboard import Dashboard, DashboardServer, TERMINAL
from agentctl.dashboard_teams import agent_file, preview_swarm_example, team_state
from agentctl.runner import execute_run, prepare_run
from test_workflows import BaseWorkspace

FAKE_OPENCODE = r'''#!/usr/bin/env python3
import json, sys, time
from pathlib import Path
args = sys.argv
if "--version" in args:
    print("opencode-fixture 2.0")
    raise SystemExit()
if "--help" in args:
    print("--standalone --format --agent --file --model")
    raise SystemExit()
assert args[1] == "run"
assert "--standalone" in args
assert "--auto" not in args
assert args[args.index("--format") + 1] == "json"
assert sys.stdin.read() == ""
packet = Path(args[args.index("--file") + 1]).read_text()
assert packet.startswith("INPUT:")
print(json.dumps({"type":"step_start", "sessionID":"ses_fixture", "part":{}}), flush=True)
if "SIM_SLEEP" in packet:
    time.sleep(10)
if "SIM_ERROR" in packet:
    print(json.dumps({"type":"error","error":{"message":"fixture failure"}}), flush=True)
else:
    print(json.dumps({"type":"tool_use","part":{"type":"tool","tool":"bash","state":{"status":"completed","input":{"command":"git status"},"output":"clean"}}}), flush=True)
    print(json.dumps({"type":"text","part":{"type":"text","text":"Fixture answer; not an actual provider."}}), flush=True)
    print(json.dumps({"type":"step_finish","part":{"reason":"stop","tokens":{"input":30,"output":7,"reasoning":2,"cache":{"read":9,"write":0}},"cost":0.001}}), flush=True)
'''


class BrowserLaunch(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows socket ownership")
    def test_live_dashboards_cannot_share_a_port(self):
        with DashboardServer(("127.0.0.1", 0)) as first:
            with self.assertRaises(OSError), DashboardServer(first.server_address):
                pass

    def test_browser_opens_project_picker_after_sign_in(self):
        server = DashboardServer(("127.0.0.1", 0))
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        self.addCleanup(conn.close)
        link = server.launch_url().split(str(server.server_port), 1)[1]
        conn.request("GET", link, headers={"Accept": "text/html,application/xhtml+xml"})
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        self.assertIn(b'content="0;url=/"', response.read())
        cookie = response.getheader("Set-Cookie")
        self.assertIn("SameSite=Strict", cookie)
        conn.request("GET", "/", headers={"Cookie": cookie.split(";", 1)[0]})
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        self.assertIn(b"choose-project.js", response.read())
        conn.request("GET", link)
        self.assertEqual(conn.getresponse().status, 403)


class DashboardWorkspace(BaseWorkspace):
    def setUp(self):
        super().setUp()
        self.opencode = self.base / "fake-opencode"
        self.opencode.write_text(FAKE_OPENCODE)
        self.opencode.chmod(0o755)
        self.cfg["opencode_bin"] = str(self.opencode)
        self.dashboard = None

    def tearDown(self):
        if self.dashboard:
            self.dashboard.close()
        super().tearDown()

    def manager(self):
        self.dashboard = Dashboard(self.root, self.cfg)
        return self.dashboard

    def wait_job(self, manager, ident, timeout=7):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with manager.guard:
                job = dict(manager.find(ident))
            if job["status"] in TERMINAL:
                return job
            time.sleep(0.025)
        self.fail("Task did not finish: " + str(manager.find(ident)))

    def wait_running(self, manager, ident):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            with manager.guard:
                job = dict(manager.find(ident))
            if job.get("run_id"):
                rec = Store(self.root).get(job["run_id"])
                if rec.get("pid"):
                    return rec
            time.sleep(0.025)
        self.fail("Task did not start.")

    def test_web_research_setting_changes_review_for_hosted_runs_only(self):
        manager = self.manager()
        def access(backend):
            return manager.access_review("/api/jobs", {"backend": backend})["roles"][0]
        self.assertEqual(access("codex")["web"], "Live web search")
        local = access("codex-local")
        self.assertIn("sandbox", local["shell"])
        self.assertIn("disabled", local["web"])
        manager.update_settings({"web_research": "off"})
        self.assertIn("disabled", access("codex")["web"])
        self.assertEqual(access("codex-local"), local)
        with self.assertRaisesRegex(UserError, "on or off"):
            manager.update_settings({"web_research": "invalid"})

    def test_swarm_example_preview_and_save_do_not_launch(self):
        manager = self.manager()
        path = self.root / ".agentctl/agents.json"
        preview = preview_swarm_example(self.root)
        self.assertEqual(preview["checks"], {})
        self.assertFalse(path.exists())
        saved = manager.save_team({"revision": preview["revision"]}, swarm_example=True)
        spec = saved["workflows"]["compare"]
        self.assertEqual(spec["candidates"], ["swarm-minimal", "swarm-alternative"])
        self.assertEqual(spec["critics"], ["swarm-critic"])
        self.assertFalse(spec["apply_winner"])
        self.assertEqual(spec["max_rounds"], 2)
        config = json.loads(path.read_text())
        self.assertEqual(config["agents"]["swarm-critic"]["write_scope"], [])
        before = path.read_bytes()
        with self.assertRaisesRegex(UserError, "changed"):
            manager.save_team({"revision": preview["revision"]}, swarm_example=True)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(manager.jobs, [])

    def test_swarm_example_preserves_existing_names_and_checks(self):
        path = self.root / ".agentctl/agents.json"
        config = starter_config()
        config["agents"]["swarm-minimal"] = config["agents"]["advisor"].copy()
        config["workflows"]["compare"] = {"type": "single", "agent": "swarm-minimal"}
        config["tools"]["test"] = {"description": "Run tests", "argv": ["python3", "-m", "unittest"]}
        config["workflows"]["default"]["required_checks"] = ["test"]
        write_json(path, config)
        before = validate_config(config)
        preview = preview_swarm_example(self.root)
        self.assertEqual(preview["checks"], {"test": ["python3", "-m", "unittest"]})
        self.assertIn("swarm-minimal-2", preview["workflows"]["compare-2"]["candidates"])
        self.manager().save_team({"revision": preview["revision"]}, swarm_example=True)
        after = json.loads(path.read_text())
        for section in ("agents", "workflows", "tools"):
            for key, value in before[section].items():
                self.assertEqual(after[section][key], value)
        self.assertEqual(after["workflows"]["compare-2"]["required_checks"], ["test"])
        self.assertFalse(team_state(self.root)["trust"]["trusted"])

    def test_swarm_launch_requires_dedicated_action_even_when_default(self):
        config = json.loads((Path(__file__).resolve().parents[1] / "examples/agents-swarm.json").read_text())
        config["workflows"]["default"] = config["workflows"].pop("converge")
        write_json(self.root / ".agentctl/agents.json", config)
        self.approve_commands()
        dashboard = self.manager()
        revision = team_state(self.root)["revision"]
        body = {"workflow": "default", "revision": revision, "goal": "Compare two test strategies"}
        with dashboard.guard:
            self.assertNotIn("default", dashboard.state()["managed"]["workflows"])
            with self.assertRaisesRegex(UserError, "Select Swarm"):
                dashboard.launch_team(body)
            with self.assertRaisesRegex(UserError, "Select Swarm"):
                dashboard.enqueue({"backend": "claude-sdk", "permission": "workspace-write", "goal": body["goal"]})
            self.assertTrue(dashboard.access_review("/api/swarm", body)["roles"])
            job = dashboard.launch_team(body, swarm=True)
            self.assertTrue(job["swarm"])
            dashboard.cancel(job["id"])
            with self.assertRaisesRegex(UserError, "Select Swarm"):
                dashboard.followup(job["id"], {"goal": "Try again"})
        args = ("--config", ".agentctl/agents.json", "--prepare-only")
        self.assertNotEqual(self.cli("agents", "run", "Compare tests", *args)[0], 0)
        self.assertEqual(self.cli("agents", "run", "Compare tests", "--workflow", "default", *args)[0], 0)

    def test_saved_local_model_applies_across_projects(self):
        from agentctl.common import load_config
        dashboard = self.manager()
        before = dashboard.config()["codex_bin"]
        dashboard.update_settings({"local_model": "fixture:latest"})
        self.assertEqual(dashboard.state()["settings"]["local_model"], "fixture:latest")
        self.assertEqual(dashboard.config()["codex_bin"], before)
        self.assertEqual(load_config(self.base / "another project")["local_model"], "fixture:latest")
        self.assertEqual(self.cli("settings", "--local-model", "")[0], 0)
        self.assertNotEqual(load_config(self.root)["local_model"], "fixture:latest")

    def test_opencode_uses_existing_runner_records_usage_and_command(self):
        rec = prepare_run(self.root, self.cfg, "Inspect source", "opencode", "workspace-write")
        rec = execute_run(self.root, self.cfg, rec, quiet=True)
        self.assertEqual(rec["status"], "completed")
        self.assertEqual(rec["thread_id"], "ses_fixture")
        self.assertEqual(rec["usage"]["cache_read_tokens"], 9)
        self.assertEqual(rec["usage"]["input_tokens"], 30)
        self.assertEqual(rec["reported_cost_usd"], 0.001)
        self.assertEqual(rec["commands_observed"][0]["command"], "git status")
        self.assertIn("Fixture answer", rec["answer_excerpt"])
        self.assertTrue(rec["pid"] > 0)

    def test_opencode_error_with_zero_exit_is_failure(self):
        rec = prepare_run(self.root, self.cfg, "SIM_ERROR", "opencode", "workspace-write")
        rec = execute_run(self.root, self.cfg, rec, quiet=True)
        self.assertEqual(rec["status"], "failed")
        self.assertIn("fixture failure", str(rec["provider_error"]))

    def test_opencode_cannot_be_mislabeled_a_sandboxed_reader(self):
        with self.assertRaisesRegex(UserError, "CLI-managed"):
            prepare_run(self.root, self.cfg, "Inspect", "opencode", "read-only")

    def test_queue_prepares_fresh_source_after_writer_and_passes_dependency_results(self):
        manager = self.manager()
        with manager.guard:
            a = manager.enqueue({"goal":"SIM_WRITE add result", "permission":"workspace-write"})
            b = manager.enqueue({"goal":"Inspect the written result", "depends_on":[a["id"]]})
        first = self.wait_job(manager, a["id"])
        second = self.wait_job(manager, b["id"])
        self.assertEqual(first["status"], "completed")
        self.assertEqual(second["status"], "completed")
        packet = manager.artifact(b["id"], "PACKET.md")
        self.assertIn("result.py", packet)
        self.assertIn("Inspected the supplied task", packet)
        events = manager.events(b["id"])
        self.assertTrue(any(x["kind"] == "message" for x in events["events"]))
        self.assertEqual(manager.events(b["id"], events["offset"])["events"], [])

    def test_readers_overlap_writers_remain_exclusive(self):
        trace = self.base / "trace.jsonl"
        os.environ["AGENTCTL_TEST_TRACE"] = str(trace)
        self.addCleanup(lambda: os.environ.pop("AGENTCTL_TEST_TRACE", None))
        manager = self.manager()
        with manager.guard:
            a = manager.enqueue({"goal":"SIM_PAUSE reader one"})
            b = manager.enqueue({"goal":"SIM_PAUSE reader two"})
            c = manager.enqueue({"goal":"SIM_WRITE writer", "permission":"workspace-write"})
        for job in (a,b,c):
            self.assertEqual(self.wait_job(manager, job["id"])["status"], "completed")
        rows = [json.loads(x) for x in trace.read_text().splitlines()]
        times = {(r["goal"],r["stage"]):r["time"] for r in rows}
        self.assertLess(times[("SIM_PAUSE reader two","start")], times[("SIM_PAUSE reader one","end")])
        self.assertGreater(times[("SIM_WRITE writer","start")], times[("SIM_PAUSE reader two","end")])

    def test_missing_executable_is_visible_and_blocks_dependent_job(self):
        self.cfg["codex_bin"] = "/missing/cli"
        manager = self.manager()
        with manager.guard:
            a = manager.enqueue({"goal":"Inspect"})
            b = manager.enqueue({"goal":"Review", "depends_on":[a["id"]]})
        first = self.wait_job(manager,a["id"])
        self.assertEqual(first["status"], "failed")
        self.assertIn("executable", first["error"])
        self.assertEqual(self.wait_job(manager,b["id"])["status"], "blocked")
        rec = Store(self.root).get(first["run_id"])
        self.assertEqual(rec["status"], "failed")

    def test_unsuccessful_managed_outcomes_block_dependents_before_preparation(self):
        manager = self.manager()
        with patch("agentctl.dashboard.prepare_run") as prepare:
            for outcome in ("rejected", "checks_failed", "limit_reached"):
                with self.subTest(outcome=outcome):
                    Store(self.root).save({"id": outcome, "created": "2026-01-01", "backend": "claude-sdk",
                                           "status": "completed", "loop_outcome": outcome})
                    with manager.guard:
                        manager.jobs.append({"id": outcome, "name": "Build", "run_id": outcome,
                                             "status": "completed", "depends_on": []})
                        job = manager.enqueue({"goal": "Publish report", "depends_on": [outcome]})
                    result = self.wait_job(manager, job["id"])
                    self.assertEqual(result["status"], "blocked")
                    self.assertIn(outcome, result["error"])
            prepare.assert_not_called()

    def test_cancellation_stops_process_and_followup_carries_previous_result(self):
        manager = self.manager()
        job = manager.enqueue({"goal":"SIM_SLEEP"})
        rec = self.wait_running(manager,job["id"])
        manager.cancel(job["id"])
        self.assertEqual(self.wait_job(manager,job["id"])["status"], "cancelled")
        with self.assertRaises(ProcessLookupError):
            os.kill(rec["pid"], 0)
        ok = manager.enqueue({"goal":"Inspect source"})
        self.wait_job(manager,ok["id"])
        follow = manager.followup(ok["id"],{"goal":"Explain the next step"})
        self.assertEqual(self.wait_job(manager,follow["id"])["status"], "completed")
        packet = manager.artifact(follow["id"],"PACKET.md")
        self.assertIn("Previous task: Inspect source",packet)
        self.assertIn("Inspected the supplied task",packet)

    def test_workflow_reuses_catalog_and_dependencies(self):
        manager = self.manager()
        job = manager.launch_workflow({"workflow":"bugfix","goal":"Inspect and repair the export"})
        finished = self.wait_job(manager, job["id"])
        self.assertEqual(finished["status"], "completed", finished.get("error"))
        record = Store(self.root).get(finished["run_id"])
        state = json.loads((Path(record["folder"]) / "loop/state.json").read_text())
        self.assertEqual([a["name"] for a in state["agent_activity"].values()], ["diagnose", "implement", "review"])
        with self.assertRaises(UserError):
            manager.launch_workflow({"workflow":"bugfix","goal":"Fix","backend":"local"})
        self.assertEqual(len(manager.jobs), 1)

    def test_team_builder_saves_mixed_roster_and_queues_saved_workflow(self):
        manager = self.manager()
        manager.setup(agents=True)
        original = team_state(self.root)
        roster = original["agents"] + [
            {"name": f"peer-{i}", "backend": ("claude-sdk", "codex", "local")[i % 3],
             "model": None, "instructions": "Analyze the assigned task.", "write_scope": [],
             "peers": ["worker"]} for i in range(17)
        ]
        roster[0]["peers"].append("peer-2")
        roster[0].update(backend="codex", model="gpt-fixture")
        body = {"revision": original["revision"], "agents": roster,
                "workflow": {"name": "mixed", "lead": "worker", "reviewer": "reviewer", "reserve_agents": ["peer-3"]}}
        saved = manager.save_team(body)
        self.assertEqual(len(saved["agents"]), 20)
        self.assertIn("default", saved["workflows"])
        self.assertIn("peer-2", saved["agents"][0]["peers"])
        self.assertEqual(saved["workflows"]["mixed"]["reserve_agents"], ["peer-3"])
        self.assertIn("peer-3", saved["workflows"]["mixed"]["members"])
        self.assertNotIn("peer-3", saved["workflows"]["default"]["members"])
        with self.assertRaisesRegex(UserError, "changed"):
            manager.save_team(body)
        with manager.guard:
            job = manager.launch_team({"revision": saved["revision"], "workflow": "mixed", "goal": "Inspect source"})
            self.assertEqual(job["agent_workflow"], "mixed")
            self.assertEqual(job["lead"], {"name": "worker", "backend": "codex", "model": "gpt-fixture"})
            self.assertEqual(job["permission"], "workspace-write")
            self.assertEqual(manager.find(job["id"])["team_revision"], saved["revision"])
            manager.cancel(job["id"])

    def test_saved_team_launch_excludes_unrelated_starter_agents(self):
        from agentctl.agent_config import prepare_feedback, starter_config
        config = starter_config()
        config["agents"]["builder"] = dict(config["agents"]["worker"], peers=["analyst"])
        config["agents"]["analyst"] = dict(config["agents"]["advisor"], peers=[])
        config["agents"]["tester"] = dict(config["agents"]["advisor"], peers=[])
        config["workflows"]["project-team"] = {"type": "single", "agent": "builder", "reserve_agents": ["tester"]}
        write_json(self.root / ".agentctl/agents.json", config)
        team = team_state(self.root)
        self.assertEqual(team["workflows"]["project-team"]["members"], ["builder", "analyst", "tester"])
        record = prepare_feedback(self.root, self.cfg, "Inspect", "project-team")
        self.assertEqual(record["agent_names"], ["builder", "analyst", "tester"])
        self.assertEqual(record["lead"]["name"], "builder")
        self.assertIn("worker", team_state(self.root)["workflows"]["default"]["members"])

    def test_removing_one_agent_from_a_team_keeps_it_available_elsewhere(self):
        from agentctl.agent_config import prepare_feedback, validate_config
        manager = self.manager()
        manager.setup(agents=True)
        original = team_state(self.root)
        worker, reviewer, _ = original["agents"]
        saved = manager.save_team({"revision": original["revision"], "agents": [worker, reviewer],
                                   "workflow": {"name": "focused", "lead": "worker", "reviewer": "reviewer",
                                                "excluded_agents": ["advisor"]}})
        self.assertEqual(saved["workflows"]["focused"]["members"], ["worker", "reviewer"])
        self.assertIn("advisor", saved["workflows"]["default"]["members"])
        self.assertIn("advisor", [agent["name"] for agent in saved["agents"]])
        record = prepare_feedback(self.root, self.cfg, "Inspect", "focused")
        frozen = validate_config(json.loads((Path(record["folder"]) / "agents-config.json").read_bytes()))
        self.assertEqual(list(frozen["agents"]), ["worker", "reviewer"])
        self.assertEqual(frozen["agents"]["worker"]["peers"], [])

    def test_portable_agent_saves_without_a_team_and_can_be_copied_to_another_project(self):
        portable = agent_file({"version": 1, "name": "researcher", "agent": {
            "backend": "claude-sdk", "instructions": "Summarize evidence.", "model": "fixture-model",
            "write_scope": [], "skills": ["ponytail"]}})
        with self.assertRaisesRegex(UserError, "Glass agent JSON"):
            agent_file(dict(portable, agent=dict(portable["agent"], peers=["other-agent"])))
        agent = dict(portable["agent"], name=portable["name"], peers=[])
        manager = self.manager()
        saved = manager.save_team({"revision": None, "agents": [agent], "workflow": None})
        self.assertEqual(saved["workflows"], {})
        destination = self.root / "other project"
        destination.mkdir()
        other = Dashboard(destination)
        self.addCleanup(other.close)
        copied = other.save_team({"revision": None, "agents": [agent],
                                  "workflow": {"name": "research", "lead": agent["name"]}})
        self.assertEqual(copied["agents"], saved["agents"])
        self.assertEqual(copied["workflows"]["research"]["members"], ["researcher"])

    def test_prompt_drafts_and_saves_200_roles_without_touching_project_files(self):
        self.cfg["codex_bin"] = str(self.base / "fake-planner")
        planner = Path(self.cfg["codex_bin"])
        planner.write_text("""#!/usr/bin/env python3
import json, sys
from pathlib import Path
args = sys.argv
assert args[args.index("--sandbox") + 1] == "read-only"
assert Path.cwd().name.startswith("agentctl-team-draft-")
prompt = sys.stdin.read()
assert "working inventory app" in prompt and "ponytail" in prompt
roles = [dict(name=f"role-{i}", backend="local", instructions=f"Analyze inventory requirement {i}.",
              write_scope=[], peers=[], skills=[]) for i in range(199)]
lead = dict(name="lead", backend="codex", instructions="Build the project using delegated input.",
            write_scope=["**"], peers=[role["name"] for role in roles], skills=["ponytail"])
Path(args[args.index("--output-last-message") + 1]).write_text(json.dumps(
    dict(lead="lead", reviewer="role-0", summary="Fixture-generated proposal.", agents=[lead, *roles])))
""")
        planner.chmod(0o755)
        manager = self.manager()
        draft = manager.draft_team({"goal": "Build a working inventory app.", "mode": "scaffold",
                                   "backends": ["codex", "local"]})
        self.assertEqual(len(draft["agents"]), 200)
        self.assertIn("minimal runnable project", draft["agents"][0]["instructions"])
        self.assertFalse((state_dir(self.root) / "agents.json").exists())
        self.assertEqual(manager.jobs, [])
        saved = manager.save_team(draft)
        self.assertEqual(len(saved["agents"]), 200)
        from agentctl.agent_config import load_agents
        definitions, _ = load_agents(self.root)
        self.assertEqual(definitions["agents"]["lead"]["skills"], ["ponytail"])
        self.assertEqual(team_state(self.root)["agents"][0]["skills"], ["ponytail"])
        workflow = definitions["workflows"][draft["workflow"]["name"]]
        self.assertEqual(workflow["reviewer"], "role-0")
        self.assertIsNone(workflow["max_agent_calls"])
        self.assertIsNone(workflow["max_tool_calls"])
        self.assertIsNone(workflow["max_turns_per_agent"])
        self.assertGreaterEqual(workflow["timeout_seconds"], 120 * 200)

    def test_scaffold_draft_requires_a_reviewer(self):
        from agentctl.team_draft import normalize_draft
        proposal = {"summary": "One developer role", "lead": "lead", "reviewer": "", "agents": [
            {"name": "lead", "backend": "codex", "instructions": "Create the app.", "write_scope": ["**"],
             "peers": [], "skills": []}]}
        with self.assertRaisesRegex(UserError, "scaffold draft needs a distinct, read-only reviewer"):
            normalize_draft(proposal, {"agents": {}, "tools": {}, "workflows": {}}, ["codex"], 5, "scaffold")
        proposal["agents"][0]["instructions"] = "  "
        with self.assertRaisesRegex(UserError, "empty instructions for lead"):
            normalize_draft(proposal, {"agents": {}, "tools": {}, "workflows": {}}, ["codex"], 5, "build")

    def test_external_operation_lock_holds_queue_and_queued_tasks_can_cancel(self):
        manager = self.manager()
        with lock(state_dir(self.root)/"operation.lock"):
            job = manager.enqueue({"goal":"Wait"})
            time.sleep(0.3)
            self.assertEqual(manager.find(job["id"])["status"],"queued")
            manager.cancel(job["id"])
        self.assertEqual(self.wait_job(manager,job["id"])["status"],"cancelled")

    def test_standalone_access_change_restarts_after_original_stops(self):
        manager = self.manager()
        job = manager.enqueue({"goal": "SIM_SLEEP"})
        self.wait_running(manager, job["id"])
        with self.assertRaisesRegex(UserError, "Confirm"):
            manager.run_access(job["id"], {"scope": ["src/**"]})
        with manager.guard:
            change = manager.run_access(job["id"], {"scope": ["src/**"], "restart": True})
            replacement = manager.find(change["job_id"])
            self.assertEqual(replacement["wait_for_stop"], job["id"])
            self.assertEqual(replacement["status"], "queued")
            self.assertEqual(replacement["write_scope"], ["src/**"])
            self.assertEqual(manager.find(job["id"])["status"], "stopping")
        self.assertEqual(self.wait_job(manager, job["id"])["status"], "cancelled")
        self.wait_running(manager, replacement["id"])
        manager.cancel(replacement["id"])
        self.assertEqual(self.wait_job(manager, replacement["id"])["status"], "cancelled")

    def test_second_dashboard_cannot_interrupt_first_dashboard_records(self):
        manager = self.manager()
        job = manager.enqueue({"goal":"SIM_SLEEP"})
        self.wait_running(manager,job["id"])
        with self.assertRaises(UserError):
            Dashboard(self.root,self.cfg)
        self.assertEqual(manager.find(job["id"])["status"],"running")
        manager.cancel(job["id"])
        self.wait_job(manager,job["id"])

    def test_installed_zipapp_serves_real_static_assets_from_another_directory(self):
        executable = self.base/"agentctl-installed"
        package_root = Path(__file__).resolve().parents[1]
        subprocess.run([sys.executable,str(package_root/"scripts/install.py"),"--output",str(executable)],check=True,capture_output=True)
        proc = subprocess.Popen([sys.executable,str(executable),"-C",str(self.root),"dashboard","--no-browser","--port","0"],
                                cwd=self.base,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            self.assertRegex(proc.stdout.readline().strip(), r"^agentctl \S+ dashboard$")
            link = proc.stdout.readline().strip()
            prefix = "Open (single-use link): "
            self.assertTrue(link.startswith(prefix))
            url = urlsplit(link.removeprefix(prefix))
            self.assertEqual((url.scheme, url.hostname, url.path), ("http", "127.0.0.1", "/"))
            self.assertGreater(url.port, 0)
            self.assertTrue(url.query.startswith("token="))
            conn = http.client.HTTPConnection(url.hostname, url.port, timeout=3)
            conn.request("GET","/");response=conn.getresponse();response.read()
            self.assertEqual(response.status,401)
            conn.request("GET", url.path + "?" + url.query)
            response = conn.getresponse()
            response.read()
            self.assertEqual(response.status,303)
            cookie=response.getheader("Set-Cookie").split(";",1)[0]
            conn.request("GET","/",headers={"Cookie":cookie});response=conn.getresponse()
            self.assertEqual(response.status,200);self.assertIn("/portraits.js",response.read().decode())
            for path,expected in [("/app.js","loadEvents"),("/teams.js","/api/team/launch"),
                                  ("/portraits.js","agentPortrait"),("/style.css",".workspace-grid")]:
                conn.request("GET",path);response=conn.getresponse()
                self.assertEqual(response.status,200)
                self.assertIn(expected,response.read().decode())
            for path in ("/flux.webp", "/droplets.webp"):
                with self.subTest(path=path):
                    conn.request("GET", path)
                    response = conn.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.getheader("Content-Type"), "image/webp")
                    image = response.read()
                    self.assertEqual(image[:4], b"RIFF")
                    self.assertEqual(image[8:12], b"WEBP")
            conn.close()
        finally:
            proc.send_signal(signal.SIGINT)
            try:
                _,err=proc.communicate(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill();proc.communicate();raise
        self.assertEqual(proc.returncode,0,err)

    def test_pre_cancelled_runner_never_launches_the_cli(self):
        cancelled=threading.Event();cancelled.set()
        rec=prepare_run(self.root,self.cfg,"SIM_WRITE must not execute")
        rec=execute_run(self.root,self.cfg,rec,stop=cancelled,quiet=True)
        self.assertEqual(rec["status"],"cancelled")
        self.assertNotIn("pid",rec)
        self.assertFalse((self.root/"result.py").exists())

    def test_restart_does_not_automatically_relaunch_interrupted_work(self):
        self.cfg["codex_bin"]="/missing"
        write_json(state_dir(self.root)/"dashboard-jobs.json",[
            {"id":"saved-job","status":"queued","created":"2026-01-01","name":"Old task","goal":"Do work","backend":"codex","permission":"read-only","run_id":None}
        ])
        manager=self.manager()
        self.assertEqual(manager.find("saved-job")["status"],"interrupted")
        self.assertIn("explicitly retry",manager.find("saved-job")["error"])

    def test_verification_uses_recorded_command_and_is_cancellable_at_shutdown(self):
        manager=self.manager()
        job=manager.enqueue({"goal":"Inspect"})
        self.wait_job(manager,job["id"])
        manager.check(job["id"], shlex_quote(sys.executable) + ' -c "import time; time.sleep(30)"')
        time.sleep(0.15)
        manager.close()
        self.assertFalse(manager.verifying)
        rec=manager.run_record(job["id"])
        self.assertEqual(rec["checks"][-1]["exit_code"],130)
        self.dashboard=None

    def test_artifact_traversal_and_bad_event_offsets_rejected(self):
        manager=self.manager()
        job=manager.enqueue({"goal":"Inspect"})
        self.wait_job(manager,job["id"])
        with self.assertRaises(UserError): manager.artifact(job["id"],"../../README.md")
        with self.assertRaises(UserError): manager.events(job["id"],-1)
        with self.assertRaises(UserError): manager.events(job["id"],10**10)
        with self.assertRaises(UserError): manager.enqueue({"goal":"Inspect","includes":["../outside"]})

    def test_http_requires_session_token_and_local_host_and_origin(self):
        manager=self.manager()
        server=DashboardServer(("127.0.0.1",0),manager)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        def request(path,headers=None,body=None):
            conn=http.client.HTTPConnection("127.0.0.1",server.server_port)
            conn.request("POST" if body is not None else "GET",path,body=json.dumps(body) if body is not None else None,headers=headers or {})
            response=conn.getresponse(); data=response.read();status=response.status;conn.close()
            return status,data
        self.assertEqual(request("/api/state")[0],403)
        # Without a session the page must not reveal the API token, and the token alone is not enough.
        status,html=request("/")
        self.assertEqual(status,401);self.assertNotIn(server.token.encode(),html)
        self.assertEqual(request("/api/state",{"X-Agentctl-Token":server.token})[0],403)
        self.assertEqual(request("/?token=wrong")[0],403)
        link=server.launch_url().split(str(server.server_port),1)[1]
        conn=http.client.HTTPConnection("127.0.0.1",server.server_port)
        conn.request("GET",link);response=conn.getresponse();response.read();conn.close()
        self.assertEqual(response.status,303)
        set_cookie=response.getheader("Set-Cookie")
        self.assertIn("HttpOnly",set_cookie);self.assertIn("SameSite=Strict",set_cookie)
        cookie=set_cookie.split(";",1)[0]
        self.assertEqual(request(link)[0],403,"launch links are single-use")
        auth={"X-Agentctl-Token":server.token,"Cookie":cookie}
        self.assertEqual(request("/api/state",{"Cookie":cookie})[0],403)
        self.assertEqual(request("/api/state",auth)[0],200)
        self.assertEqual(request("/api/state",{**auth,"Host":"evil.example"})[0],403)
        self.assertEqual(request("/api/jobs",{**auth,"Origin":"https://evil.example"},{"goal":"Bad origin"})[0],403)
        status,html=request("/",{"Cookie":cookie})
        self.assertEqual(status,200);self.assertIn(server.token.encode(),html)
        self.assertIn(b'data-view="docs"', html)
        self.assertIn(b'id="docs-security"', html)
        self.assertIn(b'id="docs-uninstall"', html)
        self.assertEqual(request("/app.js")[0],200)
        self.assertEqual(request("/style.css")[0],200)
        spec = {"goal": "HTTP task"}
        self.assertEqual(request("/api/jobs", auth, spec)[0], 400)
        status, data = request("/api/access-review", auth, {"route": "/api/jobs", "spec": spec})
        self.assertEqual(status, 200)
        review = json.loads(data)
        self.assertEqual(review["project"], str(self.root))
        self.assertIn("cannot establish a project-only read boundary", review["roles"][0]["read"])
        self.assertEqual(request("/api/jobs", auth, {"goal": "Different task", "review": review["token"]})[0], 400)
        status,data=request("/api/jobs",auth,{**spec, "review":review["token"]})
        self.assertEqual(status,200)
        job=json.loads(data);self.assertEqual(self.wait_job(manager,job["id"])["status"],"completed")

    def test_windows_dashboard_opens_without_a_project_unless_directory_is_explicit(self):
        with patch("agentctl.cli.sys.platform", "win32"), \
             patch("agentctl.cli.project_root", return_value=self.root) as resolve, \
             patch("agentctl.dashboard.serve_dashboard") as serve:
            dispatch(parser().parse_args(["dashboard"]))
            resolve.assert_not_called()
            serve.assert_called_once_with(None, 8765, True, False)
            dispatch(parser().parse_args(["-C", str(self.root), "dashboard"]))
            resolve.assert_called_once_with(str(self.root))
            serve.assert_called_with(self.root, 8765, True, False)

    def test_project_picker_initializes_only_the_confirmed_folder(self):
        folder = self.root / "My project"
        folder.mkdir()
        guidance = folder / "AGENTS.md"
        guidance.write_text("# Existing project guidance\n", encoding="utf-8")
        server = DashboardServer(("127.0.0.1", 0))

        def cleanup():
            server.shutdown()
            server.server_close()

        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(cleanup)
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        self.addCleanup(conn.close)
        body = json.dumps({"folder": str(folder)})
        headers = {"X-Agentctl-Token": server.token, "Content-Type": "application/json"}

        def request(method, path, payload=None):
            conn.request(method, path, payload, headers=headers)
            response = conn.getresponse()
            return response.status, response.read(), response.headers

        self.assertEqual(request("POST", "/api/project/open", body)[0], 403)
        status, _, login = request("GET", f"/?token={server.launch_token}")
        self.assertEqual(status, 303)
        headers["Cookie"] = login["Set-Cookie"].split(";", 1)[0]
        self.assertIn(b"Open a project in Glass", request("GET", "/")[1])
        self.assertEqual(request("GET", "/api/state")[0], 409)
        picker = "dashboard_macos" if sys.platform == "darwin" else "dashboard_windows"
        with patch(f"agentctl.{picker}.choose_folder", return_value=str(folder)):
            status, result, _ = request("POST", "/api/project/browse", "{}")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(result)["folder"], str(folder))
        self.assertEqual(request("POST", "/api/project/open", '{"folder":"relative"}')[0], 400)
        self.assertFalse((folder / ".agentctl").exists())
        copied_path = json.dumps({"folder": f'"{folder}"'})
        self.assertEqual(request("POST", "/api/project/open", copied_path)[0], 200)
        # DashboardWorkspace releases the project lock before deleting its temp tree.
        self.dashboard = server.dashboard
        self.assertTrue((folder / ".agentctl" / "config.toml").is_file())
        self.assertEqual(guidance.read_text(encoding="utf-8"), "# Existing project guidance\n")
        self.assertEqual(server.dashboard.root, folder.resolve())
        self.assertIn(b"Glass home", request("GET", "/")[1])
        self.assertEqual(request("GET", "/api/state")[0], 200)
        self.assertEqual(request("POST", "/api/project/open", body)[0], 400)

    def test_connection_info_exposes_public_fields_without_credentials(self):
        (self.home/"config.toml").write_text('model_provider="localtest"\nmodel="test"\n[model_providers.localtest]\nbase_url="http://user:password@127.0.0.1:1234/v1?token=private"\napi_key="DO_NOT_RETURN"\n[mcp_servers.docs]\nurl="https://docs.example/mcp?api_key=private"\n')
        info=connection_info(self.root,"codex")
        encoded=json.dumps(info)
        self.assertEqual(info["endpoint"],"http://127.0.0.1:1234/v1")
        self.assertNotIn("password",encoded);self.assertNotIn("private",encoded);self.assertNotIn("DO_NOT_RETURN",encoded)
        self.assertEqual(info["integrations"][0]["state"],"configured, not probed")

    def test_socket_observation_is_scoped_to_owned_process(self):
        listener=socket.socket(); listener.bind(("127.0.0.1",0));listener.listen()
        client=socket.socket();client.connect(listener.getsockname())
        accepted,_=listener.accept()
        try:
            endpoints=process_connections(os.getpid())
            self.assertTrue(any(x["port"]==listener.getsockname()[1] for x in endpoints))
        finally:
            accepted.close();client.close();listener.close()


def shlex_quote(text):
    import shlex
    return shlex.quote(text)


if __name__ == "__main__":
    unittest.main()
