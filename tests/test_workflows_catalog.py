"""Built-in workflow templates, expressed and run as managed-agent workflows."""
import asyncio
import json
from pathlib import Path
from unittest.mock import patch

from test_workflows import BaseWorkspace
from agentctl.agent_config import prepare_feedback, validate_config
from agentctl.agent_runtime import AgentRuntime
from agentctl.common import UserError, new_id
from agentctl.project import in_scope, inventory
from agentctl.workflows import ROLES, WORKFLOWS, catalog, prepare_template, template_config


def load_preset(name):
    path = Path(__file__).resolve().parents[1] / "presets" / (name + ".json")
    return validate_config(json.loads(path.read_text(encoding="utf-8")))


class WorkflowCatalogTests(BaseWorkspace):
    def test_builtin_templates_are_valid_managed_workflows(self):
        self.assertEqual({item["name"] for item in catalog()}, {"bugfix", "code-review", "docs", "tests", "release-check"})
        for item in catalog():
            config = template_config(item["name"])
            workflow = config["workflows"][item["name"]]
            self.assertTrue(all("Do not send messages" in a["instructions"] for a in config["agents"].values()))
            if item["writes"]:
                self.assertEqual(workflow["type"], "feedback")
                self.assertEqual(workflow["prerequisites"], WORKFLOWS[item["name"]]["roles"][:1])
                self.assertEqual(config["agents"][workflow["reviewer"]]["write_scope"], [])
            else:
                self.assertEqual(workflow["type"], "single")
                self.assertTrue(all(not a["write_scope"] for a in config["agents"].values()))

    def test_backtest_template_reuses_framework_and_preserves_protocol(self):
        config = load_preset("backtest-research")
        writer = config["agents"]["experiment-run"]
        self.assertEqual(config["workflows"]["backtest-research"]["worker"], "experiment-run")
        self.assertEqual(config["workflows"]["backtest-research"]["prerequisites"], ["experiment-design"])
        self.assertEqual(writer["write_scope"], ["deliverables/backtest-research/{run_id}/**"])
        for text in ("EXISTING backtest/optimizer interface", "Preserve evaluator code", "Final holdout evaluation is outside"):
            self.assertIn(text, writer["instructions"])

    def test_release_check_runs_both_readers_before_its_lead(self):
        config = template_config("release-check")
        calls = []

        async def driver(runtime, actor, prompt, stack, reviewer):
            calls.append(actor)
            if actor == "review":
                self.assertIn("test-plan findings", prompt)
                self.assertIn("doc-audit findings", prompt)
            return {"summary": actor + " findings", "artifacts": []}

        folder = self.root / ".agentctl/runs" / new_id()
        runtime = AgentRuntime(self.root, self.cfg, folder, config, "release-check", "Review", driver=driver)
        self.assertEqual(asyncio.run(runtime.run_single())["status"], "completed")
        self.assertEqual(calls, ["test-plan", "doc-audit", "review"])

    def test_presets_validate_with_scoped_writers_and_read_only_reviewers(self):
        for name in ("backtest-research", "bom-audit", "quote-draft", "client-report"):
            with self.subTest(name=name):
                config = load_preset(name)
                workflow = config["workflows"][name]
                for role, agent in config["agents"].items():
                    expected = [f"deliverables/{name}/{{run_id}}/**"] if role == workflow["worker"] else []
                    self.assertEqual(agent["write_scope"], expected)

    def test_copied_presets_freeze_disjoint_output_paths_for_each_run(self):
        source = Path(__file__).resolve().parents[1] / "presets"
        for preset in sorted(source.glob("*.json")):
            with self.subTest(preset=preset.stem):
                path = self.root / preset.name
                original = preset.read_bytes()
                path.write_bytes(original)
                runs = [prepare_feedback(self.root, self.cfg, "Prepare a draft", preset.stem, path)
                        for _ in range(2)]
                for index, run in enumerate(runs):
                    config = json.loads((Path(run["folder"]) / "agents-config.json").read_text())
                    writer = config["workflows"][preset.stem]["worker"]
                    output = f"deliverables/{preset.stem}/{run['id']}"
                    sibling = f"deliverables/{preset.stem}/{runs[1 - index]['id']}"
                    for role, agent in config["agents"].items():
                        self.assertIn(output, agent["instructions"])
                        self.assertNotIn("{run_id}", agent["instructions"])
                        self.assertEqual(agent["write_scope"], [output + "/**"] if role == writer else [])
                    scope = config["agents"][writer]["write_scope"]
                    self.assertTrue(in_scope(output + "/result.md", scope))
                    self.assertFalse(in_scope(sibling + "/result.md", scope))
                self.assertEqual(path.read_bytes(), original)

    def test_cli_workflow_scope_options(self):
        for action in (("export", "bugfix"), ("run", "bugfix", "--goal", "Fix CSV", "--dry-run")):
            with self.subTest(action=action[0]):
                with self.assertRaises(SystemExit) as rejected:
                    self.cli("workflow", *action, "--output-dir", "out")
                self.assertEqual(rejected.exception.code, 2)
                rc, output, err = self.cli("workflow", *action, "--write-scope", "src/**")
                self.assertEqual(rc, 0, err)
                agents = json.loads(output)["agents"]
                self.assertEqual(agents["implement"]["write_scope"], ["src/**"])
                self.assertEqual(agents["review"]["write_scope"], [])

    def test_backend_choice_respects_runtime_limits(self):
        opencode = template_config("bugfix", "opencode", model="anthropic/example")["agents"]
        self.assertEqual(opencode["implement"]["backend"], "opencode")
        self.assertEqual({opencode["diagnose"]["backend"], opencode["review"]["backend"]}, {"codex"})
        self.assertEqual(opencode["implement"]["model"], "anthropic/example")
        self.assertNotIn("model", opencode["diagnose"])
        self.assertNotIn("model", opencode["review"])
        with self.assertRaisesRegex(UserError, "writing backend"):
            template_config("bugfix", "local")
        self.assertEqual(template_config("code-review", "local")["agents"]["review"]["backend"], "local")
        self.assertEqual(template_config("docs", model="gpt-x")["agents"]["doc-write"]["model"], "gpt-x")

    def test_cli_dry_run_prints_configuration_but_does_not_launch(self):
        fresh = self.base / "workflow preview"
        fresh.mkdir()
        with patch("agentctl.cli.execute_run", side_effect=AssertionError("must not run")):
            rc, output, err = self.cli("-C", str(fresh), "workflow", "run", "bugfix", "--goal", "Fix CSV output", "--dry-run")
        self.assertEqual(rc, 0, err)
        self.assertIn("No models launched", err)
        self.assertIn("implement", json.loads(output)["agents"])
        self.assertEqual(list(fresh.iterdir()), [])

    def test_cli_export_stdout_is_a_loadable_configuration(self):
        fresh = self.base / "workflow export"
        fresh.mkdir()
        rc, output, err = self.cli("-C", str(fresh), "workflow", "export", "bugfix")
        self.assertEqual(rc, 0, err)
        self.assertEqual(validate_config(json.loads(output))["workflows"]["bugfix"]["prerequisites"], ["diagnose"])
        self.assertEqual(list(fresh.iterdir()), [])

    def test_cli_workflow_run_initializes_the_project_before_execution(self):
        fresh = self.base / "fresh workflow"
        fresh.mkdir()
        guide = fresh / "AGENTS.md"
        guide.write_text("# Existing guidance\n", encoding="utf-8")

        def finish(root, cfg, record):
            self.assertEqual(root, fresh)
            self.assertTrue((fresh / ".agentctl" / "config.toml").is_file())
            self.assertEqual(record["agent_workflow"], "code-review")
            return dict(record, status="completed", loop_outcome="completed")

        with patch("agentctl.cli.execute_run", side_effect=finish) as execute:
            rc, output, err = self.cli("-C", str(fresh), "workflow", "run", "code-review", "--goal", "Review the CSV export")
        self.assertEqual(rc, 0, err)
        self.assertIn("completed", output)
        execute.assert_called_once()
        self.assertEqual(guide.read_text(encoding="utf-8"), "# Existing guidance\n")
        self.assertFalse((fresh / ".agentctl" / "agents.json").exists())

    def test_prepared_template_needs_no_project_agents_file(self):
        record = prepare_template(self.root, self.cfg, "code-review", "Review the CSV export")
        self.assertEqual(record["agent_workflow"], "code-review")
        self.assertEqual(record["agents_config_source"], record["folder"] + "/agents-config.json")
        self.assertFalse((self.root / ".agentctl/agents.json").exists())

    def test_read_only_review_templates_carry_the_maintainability_checklist(self):
        for name in ("code-review", "release-check"):
            config = template_config(name)
            lead = config["workflows"][name]["agent"]
            self.assertIn("Maintainability review for changed code and tests", config["agents"][lead]["instructions"])

    def test_template_passes_prerequisite_findings_to_worker_and_reviewer(self):
        config = template_config("bugfix")
        calls = []

        async def driver(runtime, actor, prompt, stack, reviewer):
            calls.append(actor)
            if actor != "diagnose":
                self.assertIn("diagnose done", prompt)
            if reviewer:
                return {"decision": "accept", "feedback": "Checked."}
            return {"summary": actor + " done", "artifacts": []}
        folder = self.root / ".agentctl/runs" / new_id()
        folder.mkdir(parents=True)
        state = asyncio.run(AgentRuntime(self.root, self.cfg, folder, config, "bugfix", "Fix CSV quoting", driver=driver).run())
        self.assertEqual(state["status"], "accepted")
        self.assertEqual(calls, ["diagnose", "implement", "review"])

    def test_failed_prerequisite_blocks_worker_and_reviewer(self):
        config = load_preset("backtest-research")
        calls = []

        async def driver(runtime, actor, prompt, stack, reviewer):
            calls.append(actor)
            raise UserError("Missing input data")

        folder = self.root / ".agentctl/runs" / new_id()
        runtime = AgentRuntime(self.root, self.cfg, folder, config, "backtest-research", "Research", driver=driver)
        state = asyncio.run(runtime.run())
        self.assertEqual(state["status"], "failed")
        self.assertEqual(state["error"], "Missing input data")
        self.assertEqual(calls, ["experiment-design"])

    def test_small_csv_and_tsv_can_be_selected_as_evidence(self):
        (self.root / "parts.csv").write_text("part,qty\nA,2\n")
        (self.root / "parts.tsv").write_text("part\tqty\nA\t2\n")
        names = [f["path"] for f in inventory(self.root, self.cfg)["files"]]
        self.assertIn("parts.csv", names)
        self.assertIn("parts.tsv", names)

    def test_every_role_contract_is_used(self):
        used = {role for spec in WORKFLOWS.values() for role in spec["roles"]}
        self.assertEqual(used, set(ROLES))
