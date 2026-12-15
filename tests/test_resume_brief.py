"""CLI continuations use the operator's selected workflow, brief and scope."""
import json
from pathlib import Path
from unittest.mock import patch

from agentctl.agent_config import initialize_agents, starter_config
from agentctl.common import Store, read_text, write_json
from agentctl.workflows import prepare_template
from test_agents import BRIEF, BRIEF_FLAGS
from test_workflows import BaseWorkspace


class ResumeBrief(BaseWorkspace):
    def setUp(self):
        super().setUp()
        self.path = Path(initialize_agents(self.root)["path"])
        self.store = Store(self.root)

    def prepare(self, *args):
        with patch("agentctl.cli.execute_run") as launch, patch("builtins.input", side_effect=AssertionError):
            rc, _, error = self.cli(*args, "--prepare-only")
        self.assertEqual(rc, 0, error)
        launch.assert_not_called()
        return self.store.get()

    def test_planned_resume_preserves_brief_and_applies_only_explicit_overrides(self):
        first = self.prepare("agents", "run", "Inspect CSV", *BRIEF_FLAGS)
        self.assertEqual(first["review_policy"], {"reviewer": "reviewer", "required_checks": []})
        second = self.prepare("resume", "--run", first["id"], "--acceptance", "Show a failing example.")
        self.assertEqual(second["requirements"], dict(BRIEF, acceptance="Show a failing example."))
        self.assertEqual(self.store.get(first["id"])["requirements"], BRIEF)
        third = self.prepare("resume", "--run", second["id"], "--agents-config", ".agentctl/agents.json")
        self.assertEqual(third["requirements"], second["requirements"])
        self.assertEqual((third["parent"], third["objective"]), (second["id"], "Inspect CSV"))

    def test_changed_source_rejects_continuation_before_preparation(self):
        first = self.prepare("agents", "run", "Inspect CSV", *BRIEF_FLAGS)
        config = json.loads(read_text(self.path))
        config["agents"]["worker"]["instructions"] = "New assignment."
        write_json(self.path, config)
        rc, _, error = self.cli("resume", "--run", first["id"], "--prepare-only")
        self.assertEqual(rc, 2)
        self.assertIn("definitions changed", error)
        self.assertEqual(self.store.ids(), {first["id"]})

    def test_explicit_switch_does_not_inherit_another_workflows_brief(self):
        config = json.loads(read_text(self.path))
        config["workflows"]["alternate"] = config["workflows"]["default"]
        write_json(self.path, config)
        write_json(self.root / "other.json", config)
        first = self.prepare("agents", "run", "Inspect CSV", *BRIEF_FLAGS)
        for flag, value in [("--agent-workflow", "alternate"), ("--agents-config", "other.json")]:
            with self.subTest(flag=flag), patch("sys.stdin.isatty", return_value=False):
                opts = ("resume", "--run", first["id"], flag, value)
                rc, _, error = self.cli(*opts, "--prepare-only")
                self.assertEqual(rc, 2)
                self.assertIn("--deliverable", error)
                self.assertEqual(self.prepare(*opts, *BRIEF_FLAGS)["requirements"], BRIEF)

    def test_ask_resume_keeps_narrowed_roles_and_checks_and_rechecks_trust(self):
        config = starter_config()
        config["tools"]["smoke"] = {"argv": ["fixture-only"]}
        config["workflows"]["agentctl-ask"] = config["workflows"]["default"]
        write_json(self.path, config)
        self.approve_commands()
        parent = self.prepare("agents", "ask", "worker", "Inspect CSV", "--in", "src", "--check", "smoke")
        for _ in range(2):
            parent = self.prepare("resume", "--run", parent["id"])
            frozen = Path(parent["folder"]) / "agents-config.json"
            saved = json.loads(read_text(frozen))
            self.assertEqual(saved["agents"]["worker"]["write_scope"], ["src/**"])
            self.assertEqual(saved["workflows"]["agentctl-ask"]["required_checks"], ["smoke"])
            self.assertEqual(Path(parent["agents_config_source"]), self.path)
        with patch("agentctl.trust.load_store", return_value={"projects": {}}):
            rc, _, error = self.cli("resume", "--run", parent["id"], "--prepare-only")
        self.assertEqual(rc, 2)
        self.assertIn("not been approved", error)
        saved["agents"]["worker"]["write_scope"] = ["**"]
        write_json(frozen, saved)
        rc, _, error = self.cli("resume", "--run", parent["id"], "--prepare-only")
        self.assertEqual(rc, 2)
        self.assertIn("definitions changed", error)

    def test_template_resume_keeps_its_own_frozen_definition(self):
        first = prepare_template(self.root, self.cfg, "bugfix", "Fix CSV", write_scope=["src"])
        self.assertEqual(Path(first["root"]), self.root.resolve())
        self.assertTrue(Path(first["agents_config_source"]).is_relative_to(self.root.resolve()))
        second = self.prepare("resume", "--run", first["id"])
        frozen = Path(second["folder"]) / "agents-config.json"
        self.assertEqual(Path(second["agents_config_source"]), frozen)
        self.assertEqual(json.loads(read_text(frozen))["agents"]["implement"]["write_scope"], ["src"])
