"""Managed tool policy, command preview and local process behavior."""
import asyncio
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

from agentctl.agent_config import prepare_feedback, starter_config, validate_config
from agentctl.agent_runtime import AgentRuntime
from agentctl.common import UserError, write_json
from agentctl.runner import execute_run
from agentctl.trust import grant_trust, store_path, trust_status
from test_workflows import BaseWorkspace


class ExecutionPolicy(BaseWorkspace):
    def setUp(self):
        super().setUp()
        self.config = starter_config()
        self.config["tools"]["report"] = {
            "argv": [sys.executable, "-c", "import json, os; print(json.dumps([os.path.basename(os.getcwd()), "
                     "os.getenv('GLASS_FIXTURE_COLOR'), os.getenv('GLASS_FIXTURE_SIZE')]))"],
            "cwd": "src", "format": "json", "pass_env": ["GLASS_FIXTURE_COLOR"]}
        self.config["agents"]["worker"]["project_tools"] = ["report"]
        self.config["workflows"]["default"]["required_checks"] = ["report"]
        self.config = validate_config(self.config)
        write_json(self.root / ".agentctl/agents.json", self.config)

    def test_preview_is_repeatable_and_leaves_approval_unchanged(self):
        with patch("agentctl.runner.stream_process", side_effect=AssertionError("preview must not run a command")):
            first = self.cli("agents", "trust", "--dry-run")
            self.assertEqual(first, self.cli("agents", "trust", "--dry-run"))
        self.assertEqual(first[0], 0, first[2])
        result = json.loads(first[1])
        self.assertFalse(result["trusted"])
        self.assertFalse(store_path().exists())
        self.assertEqual(result["default"], "DENIED")
        worker = result["agents"]["worker"]
        self.assertEqual(worker["read_file"], "READ_ONLY")
        self.assertEqual(worker["write_file"], "SAFE_MUTATION")
        self.assertEqual(worker["project_report"], "APPROVAL_REQUIRED")
        self.assertNotIn("write_file", result["agents"]["advisor"])
        self.assertIn("GLASS_FIXTURE_COLOR", result["description"])
        self.assertEqual(self.cli("agents", "trust", "--yes")[0], 0)
        self.assertTrue(json.loads(self.cli("agents", "trust", "--dry-run")[1])["trusted"])

    def test_host_command_receives_only_selected_fixture_settings(self):
        grant_trust(self.root, self.config)
        events = []
        runtime = AgentRuntime(self.root, self.cfg, self.base / "run", self.config,
                               "default", "Print settings", emit=events.append)
        with patch.dict(os.environ, GLASS_FIXTURE_COLOR="green", GLASS_FIXTURE_SIZE="medium"):
            first = asyncio.run(runtime.tool("worker", "project_report", {}))
            second = asyncio.run(runtime.project_tool("controller", "report", {}))
        for result in (first, second):
            self.assertEqual(result["status"], "passed", result.get("error"))
            self.assertEqual(result["result"], ["src", "green", None])
        self.assertEqual([e["policy"] for e in events if e["type"] == "agentctl.project_tool.started"],
                         ["APPROVAL_REQUIRED"] * 2)

    def test_environment_names_are_reviewed_as_a_set(self):
        spec = self.config["tools"]["report"]
        grant_trust(self.root, self.config)
        spec["pass_env"].append("GLASS_FIXTURE_SIZE")
        self.assertFalse(trust_status(self.root, self.config)["trusted"])
        grant_trust(self.root, self.config)
        spec["pass_env"].reverse()
        self.assertTrue(trust_status(self.root, self.config)["trusted"])
        spec["allow_option_like_inputs"] = True
        self.assertFalse(trust_status(self.root, self.config)["trusted"])

    def test_default_host_environment_omits_fixture_settings(self):
        del self.config["tools"]["report"]["pass_env"]
        grant_trust(self.root, self.config)
        runtime = AgentRuntime(self.root, self.cfg, self.base / "run", self.config, "default", "Print settings")
        with patch.dict(os.environ, GLASS_FIXTURE_COLOR="green", GLASS_FIXTURE_SIZE="medium"):
            result = asyncio.run(runtime.tool("worker", "project_report", {}))
        self.assertEqual(result["result"], ["src", None, None])

    def test_swarm_checks_approval_before_applying_a_patch(self):
        from agentctl.project import snapshot
        from agentctl.swarm import integrate
        from test_swarm import swarm_config

        config = swarm_config()
        config["tools"]["check"]["pass_env"] = ["GLASS_FIXTURE_COLOR"]
        config = validate_config(config)
        grant_trust(self.root, config)
        write_json(store_path(), {"version": 1, "projects": {}})
        baseline = snapshot(self.root, self.cfg)["fingerprint"]
        with patch("agentctl.swarm.worktree.apply_patch") as apply, self.assertRaisesRegex(UserError, "not been approved"):
            asyncio.run(integrate(self.root, self.cfg, self.base / "run", config, "default", baseline,
                                  self.base / "candidate.patch"))
        apply.assert_not_called()

    def test_request_limit_leaves_no_partial_command_folder(self):
        grant_trust(self.root, self.config)
        runtime = AgentRuntime(self.root, self.cfg, self.base / "run", self.config, "default", "Check limits")
        with patch("agentctl.agent_runtime.MAX_REQUEST_BYTES", 12), patch("agentctl.runner.stream_process") as launch:
            with self.assertRaisesRegex(UserError, "request exceeds"):
                asyncio.run(runtime.project_tool("controller", "report", {}))
        launch.assert_not_called()
        self.assertFalse((runtime.loop_folder / "tools").exists())

    def test_active_role_policy_matches_advertised_tools(self):
        events = []
        runtime = AgentRuntime(self.root, self.cfg, self.base / "run", self.config,
                               "default", "Read only", emit=events.append)
        runtime.active_specs["worker"] = dict(runtime.agent_spec("worker"), write_scope=[])
        self.assertNotIn("write_file", runtime.tool_definitions("worker"))
        with self.assertRaisesRegex(UserError, "not assigned"):
            asyncio.run(runtime.tool("worker", "write_file", {}))
        self.assertEqual(events[-1]["policy"], "DENIED")

    def test_invalid_configuration_is_reported_before_launch(self):
        for key, value in (("pass_env", "LANG"), ("pass_env", ["LANG", "LANG"]),
                           ("pass_env", ["missing name"]), ("cwd", ""), ("argv", ["{input.program}"])):
            with self.subTest(key=key, value=value), self.assertRaises(UserError):
                validate_config({**self.config, "tools": {"report": {**self.config["tools"]["report"], key: value}}})

    def test_prepared_run_requires_current_approval(self):
        grant_trust(self.root, self.config)
        record = prepare_feedback(self.root, self.cfg, "Print settings")
        write_json(store_path(), {"version": 1, "projects": {}})
        with patch("agentctl.runner.stream_process") as launch, self.assertRaisesRegex(UserError, "not been approved"):
            execute_run(self.root, self.cfg, record, quiet=True)
        launch.assert_not_called()
        self.assertFalse((Path(record["folder"]) / "feedback-request.json").exists())
