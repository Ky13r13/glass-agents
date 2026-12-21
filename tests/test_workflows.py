from __future__ import annotations

from contextlib import redirect_stdout, redirect_stderr
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from agentctl.cli import main
from agentctl.common import DEFAULTS, Store, UserError, load_config, lock, write_json, write_text
from agentctl.context import build_packet
from agentctl.local import Ollama
from agentctl.project import guidance_sources, initialize, inventory, snapshot
from agentctl.runner import execute_run, prepare_run, verification_state, verify


FAKE_CODEX = r'''#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
if "--version" in sys.argv:
    print("codex-test-fixture 0.1")
    raise SystemExit(0)
args = sys.argv
text = sys.stdin.read()
cwd = Path(args[args.index("--cd") + 1])
assert args[args.index("--sandbox") + 1] in ("read-only", "workspace-write")
assert "features.multi_agent=false" in args
assert "--dangerously-bypass-approvals-and-sandbox" not in args
assert text.startswith("INPUT:")
trace = os.environ.get("AGENTCTL_TEST_TRACE")
ident = text.splitlines()[0].removeprefix("INPUT: ")
def log(stage):
    if trace:
        with open(trace, "a") as f:
            f.write(json.dumps({"stage":stage,"goal":ident,"time":time.time()}) + "\n")
log("start")
print(json.dumps({"type":"thread.started", "thread_id":"test-thread-123"}), flush=True)
if "SIM_SLEEP" in ident:
    time.sleep(4)
if "SIM_PAUSE" in ident:
    time.sleep(0.25)
if "SIM_FAIL" in ident:
    print(json.dumps({"type":"turn.failed", "error":{"message":"simulated failure"}}), flush=True)
    raise SystemExit(0)
if "SIM_WRITE" in ident:
    (cwd / "result.py").write_text("answer = 42\n")
if "SIM_FLOOD" in ident:
    sys.stderr.write("diagnostic\n" * 12000)
    sys.stderr.flush()
answer = "Inspected the supplied task. Verification has not been run."
if "--output-schema" in args:
    schema = json.loads(Path(args[args.index("--output-schema") + 1]).read_text())
    if "decision" in schema.get("properties", {}):
        answer = json.dumps({"decision": "accept", "feedback": "Fixture review."})
Path(args[args.index("--output-last-message") + 1]).write_text(answer)
print(json.dumps({"type":"item.completed", "item":{"type":"agent_message", "text":answer}}), flush=True)
print(json.dumps({"type":"turn.completed", "usage":{"input_tokens":200,"cached_input_tokens":50,"output_tokens":30}}), flush=True)
log("end")
'''


class BaseWorkspace(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.root = self.base / "project with spaces"
        self.root.mkdir()
        self.home = self.base / "codex-home"
        self.home.mkdir()
        # GLASS_CONFIG_HOME keeps user-level settings and command approvals out of the real home directory.
        self.env = patch.dict(os.environ, {"CODEX_HOME": str(self.home), "XDG_STATE_HOME": str(self.base / "state"),
                                           "GLASS_CONFIG_HOME": str(self.base / "glass-config")})
        self.env.start()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / "README.md").write_text("# Example\nCSV export lives in src/export.py.\n")
        (self.root / "src").mkdir()
        (self.root / "src/export.py").write_text("def export_csv(rows):\n    return ','.join(rows)\n")
        self.fake = self.base / "fake-codex"
        self.fake.write_text(FAKE_CODEX)
        self.fake.chmod(0o755)
        initialize(self.root)
        self.cfg = load_config(self.root)
        self.cfg["codex_bin"] = str(self.fake)

    def approve_commands(self):
        """Approve the project's agents.json commands, as an operator would with `agentctl agents trust`."""
        from agentctl.agent_config import load_agents
        from agentctl.trust import grant_trust
        grant_trust(self.root, load_agents(self.root)[0])

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = main(["-C", str(self.root), *args])
        return result, out.getvalue(), err.getvalue()


class Workspace(BaseWorkspace):
    def test_research_setting_controls_hosted_codex_and_preserves_sandbox(self):
        from agentctl.runner import codex_command
        for setting in ("on", "off"):
            rc, output, err = self.cli("settings", "--web-research", setting)
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(output)["web_research"], setting)
            cfg = load_config(self.root)
            for backend in ("codex", "codex-local"):
                argv = codex_command(cfg, self.root, self.base / "answer", "read-only", backend=backend)
                expected = "live" if backend == "codex" and setting == "on" else "disabled"
                self.assertIn(f'web_search="{expected}"', argv)
                self.assertEqual(argv[argv.index("--sandbox") + 1], "read-only")
        with (self.root / ".agentctl/config.toml").open("a") as project:
            project.write('\nweb_research = "on"\n')
        with self.assertRaisesRegex(UserError, "web_research"):
            load_config(self.root)

    def test_packets_describe_native_shell_and_managed_local_operations(self):
        for backend, contract, expected in (
            ("codex", None, "Codex shell under the selected sandbox"),
            ("opencode", None, "OpenCode shell under its configured permissions"),
            ("local", None, "no direct shell or file access"),
            ("local", "Choose a project command or final.", "Request assigned Glass operations"),
        ):
            with self.subTest(backend=backend, managed=bool(contract)):
                run = prepare_run(self.root, self.cfg, "Inspect CSV", backend,
                                  "workspace-write" if backend == "opencode" else "read-only",
                                  managed_contract=contract)
                packet = (Path(run["folder"]) / "PACKET.md").read_text()
                self.assertIn(expected, packet)
                if backend == "codex":
                    self.assertIn("Live web search", packet)

    def test_init_preserves_existing_guidance_and_is_idempotent(self):
        guide = self.root / "AGENTS.md"
        guide.write_text("User's exact guidance.\n")
        initialize(self.root)
        initialize(self.root)
        self.assertEqual(guide.read_text(), "User's exact guidance.\n")

    def test_override_prevents_extra_root_guidance(self):
        (self.root / "AGENTS.md").unlink()
        (self.root / "AGENTS.override.md").write_text("Override instructions.\n")
        initialize(self.root)
        self.assertFalse((self.root / "AGENTS.md").exists())

    def test_scan_excludes_gitignore_secrets_links_and_generated_files(self):
        (self.root / ".gitignore").write_text("ignored.py\n")
        for name in ["ignored.py", ".env", "secret.pem"]:
            (self.root / name).write_text("PRIVATE DATA")
        (self.root / "node_modules").mkdir()
        (self.root / "node_modules/leak.py").write_text("PRIVATE DATA")
        (self.base / "outside.py").write_text("PRIVATE DATA")
        (self.root / "link.py").symlink_to(self.base / "outside.py")
        paths = [x["path"] for x in inventory(self.root, self.cfg)["files"]]
        for name in ["ignored.py", ".env", "secret.pem", "node_modules/leak.py", "link.py"]:
            self.assertNotIn(name, paths)

    def test_packet_has_budget_sources_and_redacted_credentials(self):
        secret = "sk-" + "a" * 40
        (self.root / "src/export.py").write_text('API_KEY = "' + secret + '"\ndef export_csv(rows): return rows\n')
        r = prepare_run(self.root, self.cfg, "Explain CSV export", includes=["src/export.py"])
        text = (Path(r["folder"]) / "PACKET.md").read_text()
        self.assertNotIn(secret, text)
        self.assertIn("REDACTED", text)
        self.assertLessEqual(r["manifest"]["estimated_total_known_tokens"], 6000)
        self.assertTrue(any(x["path"] == "src/export.py" for x in r["manifest"]["selected"]))

    def test_explicit_include_cannot_escape_project(self):
        with self.assertRaises(UserError):
            prepare_run(self.root, self.cfg, "Read source", includes=["../outside.py"])

    def test_oversized_required_guidance_is_not_silently_truncated(self):
        (self.home / "AGENTS.md").write_text("Mandatory guidance. " * 2000)
        with self.assertRaisesRegex(UserError, "Required task/guidance"):
            prepare_run(self.root, self.cfg, "Read source", budget=1000)

    def test_nested_guidance_is_included(self):
        (self.root / "src/AGENTS.md").write_text("Use semicolon CSV delimiters in this folder.")
        rec = prepare_run(self.root, self.cfg, "Explain CSV export", includes=["src/export.py"])
        text = (Path(rec["folder"]) / "PACKET.md").read_text()
        self.assertIn("Use semicolon CSV delimiters", text)

    def test_run_records_real_process_events_and_keeps_completion_distinct_from_verification(self):
        rec = prepare_run(self.root, self.cfg, "SIM_WRITE add CSV result")
        rec = execute_run(self.root, self.cfg, rec, quiet=True)
        self.assertEqual(rec["status"], "completed")
        self.assertEqual(rec["thread_id"], "test-thread-123")
        self.assertEqual(rec["usage"]["input_tokens"], 200)
        self.assertIn("result.py", rec["changes"]["added"])
        self.assertIn("No explicit verification", verification_state(rec, snapshot(self.root, self.cfg)))
        self.assertTrue((self.root / ".agentctl/HANDOFF.md").is_file())

    def test_turn_failed_with_exit_zero_is_failure(self):
        rec = execute_run(self.root, self.cfg, prepare_run(self.root, self.cfg, "SIM_FAIL"), quiet=True)
        self.assertEqual(rec["status"], "failed")

    def test_timeout_terminates_child_and_records_failure(self):
        cfg = dict(self.cfg, timeout_seconds=1)
        started = time.monotonic()
        rec = execute_run(self.root, cfg, prepare_run(self.root, cfg, "SIM_SLEEP"), quiet=True)
        self.assertEqual(rec["status"], "failed")
        self.assertLess(time.monotonic() - started, 3)
        self.assertIn("time limit", rec["error"])

    def test_stderr_is_drained_without_deadlock(self):
        rec = execute_run(self.root, self.cfg, prepare_run(self.root, self.cfg, "SIM_FLOOD"), quiet=True)
        self.assertEqual(rec["status"], "completed")
        self.assertGreater((Path(rec["folder"]) / "stderr.log").stat().st_size, 64000)

    def test_prepared_context_refuses_stale_source(self):
        rec = prepare_run(self.root, self.cfg, "Explain CSV")
        (self.root / "src/export.py").write_text("# changed\n")
        with self.assertRaisesRegex(UserError, "changed since preparation"):
            execute_run(self.root, self.cfg, rec)

    def test_prepared_context_refuses_changed_global_guidance(self):
        rec = prepare_run(self.root, self.cfg, "Explain CSV")
        (self.home / "AGENTS.md").write_text("New instructions")
        with self.assertRaisesRegex(UserError, "guidance changed"):
            execute_run(self.root, self.cfg, rec)

    def test_write_scope_violation_is_reported(self):
        rec = prepare_run(self.root, self.cfg, "SIM_WRITE", write_scope=["src/**"])
        rec = execute_run(self.root, self.cfg, rec, quiet=True)
        self.assertEqual(rec["status"], "scope_violation")
        self.assertIn("result.py", rec["out_of_scope"])

    def test_readonly_detects_changed_source_even_if_provider_claims_success(self):
        rec = prepare_run(self.root, self.cfg, "SIM_WRITE", permission="read-only")
        rec = execute_run(self.root, self.cfg, rec, quiet=True)
        self.assertEqual(rec["status"], "scope_violation")

    def test_check_success_and_staleness_are_recorded(self):
        rec = execute_run(self.root, self.cfg, prepare_run(self.root, self.cfg, "SIM_WRITE"), quiet=True)
        proof = verify(self.root, self.cfg, rec["id"], [sys.executable, "-c", "import result; assert result.answer == 42"])
        self.assertEqual(proof["exit_code"], 0)
        rec = Store(self.root).get(rec["id"])
        self.assertIn("checks passed", verification_state(rec, snapshot(self.root, self.cfg)))
        (self.root / "result.py").write_text("answer = 0\n")
        self.assertIn("stale", verification_state(rec, snapshot(self.root, self.cfg)))

    def test_rattle_check_covers_only_changed_rattle_sources(self):
        rec = execute_run(self.root, self.cfg, prepare_run(self.root, self.cfg, "SIM_WRITE"), quiet=True)
        with self.assertRaisesRegex(UserError, "nothing to check"):
            verify(self.root, self.cfg, rec["id"], [], rattle=True)
        (self.root / "lib.rt").write_text("pub fn one() -> u32 { 1 }\n")
        (self.root / "shim.c").write_text("int two(void) { return 2; }\n")
        (self.root / "BUILD.bazel").write_text("# rattle_library(...)\n")
        with self.assertRaisesRegex(UserError, "skips proof"):
            verify(self.root, self.cfg, rec["id"], ["rattle", "build", "--unproved"], rattle=True)
        proof = verify(self.root, self.cfg, rec["id"], [sys.executable, "-c", "pass"], rattle=True)
        self.assertEqual((proof["verifier"], proof["rattle_checked"]), ("rattle", ["lib.rt"]))
        self.assertEqual(proof["not_covered_by_rattle"], ["BUILD.bazel", "result.py", "shim.c"])
        self.assertEqual(proof["proof_scope_changed"], ["BUILD.bazel"])
        state = verification_state(Store(self.root).get(rec["id"]), snapshot(self.root, self.cfg))
        self.assertIn("1 .rt file(s) against their own contracts; 3 changed file(s) are not covered", state)
        self.assertIn("review them", state)

    def test_failing_check_is_not_reported_as_passed(self):
        rec = prepare_run(self.root, self.cfg, "Read CSV")
        proof = verify(self.root, self.cfg, rec["id"], [sys.executable, "-c", "raise SystemExit(4)"])
        self.assertEqual(proof["exit_code"], 4)
        self.assertIn("failed", verification_state(Store(self.root).get(rec["id"]), snapshot(self.root, self.cfg)))

    def test_resume_uses_handoff_and_observes_new_changes(self):
        rec = execute_run(self.root, self.cfg, prepare_run(self.root, self.cfg, "Read CSV"), quiet=True)
        (self.root / "src/export.py").write_text("# changed since session\n")
        rc, out, err = self.cli("resume", "Check the new changes", "--prepare-only")
        self.assertEqual(rc, 0, err)
        latest = Store(self.root).get()
        self.assertEqual(latest["parent"], rec["id"])
        self.assertIn("src/export.py", (Path(latest["folder"]) / "PACKET.md").read_text())

    def test_repeated_resume_preserves_objective_model_and_readonly(self):
        rec = prepare_run(self.root, self.cfg, "Explain CSV", permission="read-only", model="chosen-model")
        rec = execute_run(self.root, self.cfg, rec, quiet=True)
        for _ in range(2):
            rc, _, err = self.cli("resume", "Continue analysis", "--run", rec["id"], "--prepare-only")
            self.assertEqual(rc, 0, err)
            rec = Store(self.root).get()
        self.assertEqual(rec["objective"], "Explain CSV")
        self.assertEqual(rec["goal"].count("Original task:"), 1)
        self.assertEqual(rec["permission"], "read-only")
        self.assertEqual(rec["model"], "chosen-model")

    def test_operation_lock_prevents_two_writers(self):
        with lock(self.root / ".agentctl/operation.lock"):
            rc, _, err = self.cli("context", "Read code")
        self.assertEqual(rc, 2)
        self.assertIn("Another operation", err)

    def test_state_symlink_is_rejected(self):
        (self.root / ".agentctl/runs").symlink_to(self.base)
        with self.assertRaises(UserError):
            load_config(self.root)


class LocalWorkspace(BaseWorkspace):
    draft_proposal = None

    def chat_answer(self, body):
        if self.draft_proposal is not None:
            return json.dumps(self.draft_proposal)
        return json.dumps({"result":15,"mutation":False}) if "format" in body else "Read-only fixture analysis."

    def setUp(self):
        super().setUp()
        self.requests = []
        requests = self.requests
        chat_answer = self.chat_answer
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                self.send_value({"models": []} if self.path == "/api/ps" else {"version":"fixture"})
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append(body)
                answer = chat_answer(body)
                self.send_value({"message":{"role":"assistant","content":answer},"done":True,"done_reason":"stop", "prompt_eval_count":30, "eval_count":12, "eval_duration":1000000000})
            def send_value(self, value):
                raw = json.dumps(value).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.cfg["ollama_url"] = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        super().tearDown()


class LocalAPI(LocalWorkspace):
    def test_local_worker_uses_context_limit_and_no_tools(self):
        self.cfg["local_num_ctx"] = 8192
        rec = prepare_run(self.root, self.cfg, "Explain CSV export", backend="local", permission="read-only")
        rec = execute_run(self.root, self.cfg, rec, quiet=True)
        self.assertEqual(rec["status"], "completed", rec.get("error"))
        self.assertEqual(rec["usage"]["output_tokens"], 12)
        self.assertEqual(self.requests[-1]["options"]["num_ctx"], 8192)
        self.assertNotIn("tools", self.requests[-1])

    def test_remote_endpoint_rejected(self):
        with self.assertRaises(UserError):
            Ollama(dict(self.cfg, ollama_url="https://example.com"))

    def test_ollama_can_draft_a_team_with_an_independent_execution_provider(self):
        from agentctl.dashboard import Dashboard
        from agentctl.agent_config import starter_config
        from agentctl.dashboard_teams import team_state
        config = starter_config()
        config["tools"]["inspect"] = {"description": "Inspect fixture output", "argv": ["secret-command-argument"]}
        write_json(self.root / ".agentctl/agents.json", config)
        self.draft_proposal = {"summary": "Ollama fixture", "lead": "builder", "reviewer": "review", "agents": [
            {"name": "builder", "backend": "codex", "instructions": "Build the fixture.",
             "write_scope": ["**"], "peers": [], "skills": ["taste-application"], "project_tools": ["inspect"]},
            {"name": "review", "backend": "codex", "instructions": "Review the scaffold.",
             "write_scope": [], "peers": [], "skills": [], "project_tools": []}]}
        manager = Dashboard(self.root, self.cfg)
        self.addCleanup(manager.close)
        result = manager.draft_team({"provider": "local", "goal": "Create a demo using taste-application",
                                     "mode": "scaffold", "model": "fixture-model:latest", "backends": ["codex"]})
        self.assertEqual(result["agents"][0]["backend"], "codex")
        request = self.requests[-1]
        prompt = request["messages"][-1]["content"]
        self.assertIn("# Draft a Glass team", prompt)
        self.assertIn("A scaffold draft requires one writing lead and a distinct read-only reviewer.", prompt)
        self.assertIn("HANDOFF-TEMPLATE.md", prompt)
        self.assertIn("Inspect fixture output", prompt)
        self.assertNotIn("secret-command-argument", prompt)
        result["agents"] = team_state(self.root)["agents"] + result["agents"]
        saved = manager.save_team(result)
        builder = next(role for role in saved["agents"] if role["name"] == "builder")
        self.assertEqual(builder["skills"], ["taste-application"])
        self.assertEqual(builder["project_tools"], ["inspect"])
        self.assertNotIn("tools", request)
        self.assertEqual(request["model"], "fixture-model:latest")
        self.assertEqual(request["format"]["properties"]["agents"]["items"]["properties"]["backend"]["enum"], ["codex"])

    def test_installed_zipapp_launches_local_worker_from_another_directory(self):
        source = Path(__file__).resolve().parents[1]
        installed = self.base / "bin/agentctl"
        result = subprocess.run([sys.executable, str(source / "scripts/install.py"), "--output", str(installed)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        config = self.root / ".agentctl/config.toml"
        config.write_text(config.read_text().replace("http://127.0.0.1:11434", self.cfg["ollama_url"]))
        result = subprocess.run([str(installed), "-C", str(self.root), "start", "Explain CSV", "--backend", "local"],
                                cwd=self.base, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("completed (local)", result.stdout)


if __name__ == "__main__":
    unittest.main()
