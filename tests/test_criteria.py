"""Operator policy, evidence matching and continuity of criterion IDs."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from agentctl.agent_config import initialize_agents, validate_config
from agentctl.common import Store, UserError, write_json
from agentctl.criteria import evaluate, proposals
from agentctl.requirements import validate_requirements
from test_workflows import BaseWorkspace


BRIEF = {"deliverable": "CSV export", "boundary": "src and tests"}
CSV = {"id": "AC-1", "text": "Comma round-trips.", "check": "csv", "require_tests": True}
WORKFLOW = {"type": "feedback", "planner": "advisor", "required_checks": ["csv"]}


class CriterionPolicy(unittest.TestCase):
    def test_csv_examples_are_compatible(self):
        examples = Path(__file__).resolve().parents[1] / "examples"
        config = validate_config(json.loads((examples / "agents-csv.json").read_text(encoding="utf-8")))
        rows = json.loads((examples / "criteria-csv.json").read_text(encoding="utf-8"))
        brief = dict(BRIEF, criteria=rows)
        self.assertEqual(validate_requirements(brief, workflow=config["workflows"]["default"]), brief)

    def test_validate_operator_mapping(self):
        brief = dict(BRIEF, criteria=[CSV])
        self.assertEqual(validate_requirements(brief, workflow=WORKFLOW), brief)
        invalid = [None, [], [None], [dict(CSV, id="1")], [dict(CSV, text=" ")],
                   [CSV, dict(CSV, id="ac-1")], [dict(CSV, require_tests=1)],
                   [dict(CSV, human=True)], [dict(CSV, argv=["command"])], [dict(CSV, check="extra")],
                   [dict(CSV, id=f"test{i}") for i in range(13)]]
        for rows in invalid:
            with self.subTest(rows=rows), self.assertRaises(UserError):
                validate_requirements(dict(BRIEF, criteria=rows), workflow=WORKFLOW)
        with self.assertRaises(UserError):
            validate_requirements(dict(brief, acceptance="another policy"))
        with self.assertRaises(UserError):
            validate_requirements(brief, workflow=dict(WORKFLOW, type="single"))
        for path in ("/absolute", "../secret", "src/**", ".agentctl/config.toml", "C:/file", ".git/HEAD"):
            with self.subTest(path=path), self.assertRaises(UserError):
                validate_requirements(dict(BRIEF, criteria=[{"id": "src", "text": "Show it", "source": path}]))

    def test_only_current_matching_citation_qualifies_for_inspection(self):
        row = {"id": "AC-2", "text": "Locate exporter.", "source": "src/export.py"}
        brief = dict(BRIEF, criteria=[row])
        item = {"path": row["source"], "criterion_id": "AC-2", "status": "source located", "line": 3,
                "finding": "Entry point", "excerpt": "def export():", "sha256": "abc"}
        def status(**change):
            return evaluate(brief, [], [dict(item, **change)], {row["source"]: "abc"})[0]["status"]
        self.assertEqual(status(), "inspect")
        self.assertEqual(status(sha256="old"), "stale")
        for change in ({"path": "other"}, {"criterion_id": "AC-1"}, {"line": 0}, {"status": "unverified"}):
            self.assertEqual(status(**change), "missing")

    def test_no_inferred_passes_or_planner_permissions(self):
        brief = dict(BRIEF, criteria=[CSV])
        plan = "Inspect [AC-1 -> unauthorized]. Test [unknown -> csv]."
        self.assertEqual(proposals(plan, [CSV], ["csv"]), {})
        first = {"tool": "csv", "status": "passed", "call_id": "a", "tests_passed": 2}
        for count, expected in ((None, "missing"), (True, "missing"), (0, "failed"), (1, "passed")):
            second = dict(first, call_id="b", tests_passed=count)
            row, = evaluate(brief, [first, second], [], {})
            self.assertEqual(row["check_ids"], ["a", "b"])
            self.assertEqual(row["status"], expected)
        row, = evaluate(dict(BRIEF, acceptance="Check CSV"), [first], [], {})
        self.assertEqual((row["kind"], row["status"]), ("workflow", "inspect"))


class CriterionContinuation(BaseWorkspace):
    def test_prepare_resume_and_replace_criteria_without_running_anything(self):
        initialize_agents(self.root)
        rows = [{"id": "sheet", "text": "Inspect spreadsheet.", "human": True}]
        write_json(self.root / "brief.json", rows)
        store = Store(self.root)

        def prepare(*args):
            with patch("agentctl.runner.stream_process", side_effect=AssertionError("unexpected dispatch")):
                code, _, err = self.cli(*args, "--prepare-only")
            self.assertEqual(code, 0, err)
            return store.get()

        first = prepare("agents", "run", "Fix CSV", "--deliverable", "CSV", "--boundary", "src",
                        "--criteria", "brief.json")
        self.assertEqual(first["requirements"]["criteria"], rows)
        write_json(self.root / "brief.json", [dict(rows[0], id="different")])
        second = prepare("resume", "--run", first["id"])
        self.assertEqual(second["requirements"], first["requirements"])
        third = prepare("resume", "--run", second["id"], "--acceptance", "Inspect export.")
        self.assertNotIn("criteria", third["requirements"])
        final = prepare("resume", "--run", third["id"], "--criteria", "brief.json")
        self.assertNotIn("acceptance", final["requirements"])
        self.assertEqual(final["requirements"]["criteria"][0]["id"], "different")
