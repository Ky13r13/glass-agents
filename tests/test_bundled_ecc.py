import json
import unittest
from zipfile import ZipFile

from agentctl.agent_config import starter_config, validate_config
from agentctl.common import UserError
from agentctl.skills import CATALOG, ECC, ECC_BUNDLE, draft_catalog, read_skill, read_skill_page
from test_agents import RuntimeWorkspace


class CatalogTests(unittest.TestCase):
    def test_every_entry_and_declared_asset_is_packaged(self):
        self.assertEqual(len(ECC), 328)
        self.assertEqual(set(CATALOG), {"ponytail", *ECC})
        with ECC_BUNDLE.open("rb") as stream, ZipFile(stream) as archive:
            self.assertIsNone(archive.testzip())
            self.assertIn("Affaan Mustafa", archive.read("LICENSE").decode())
            for name, entry in ECC.items():
                with self.subTest(skill=name):
                    self.assertTrue(entry["description"])
                    self.assertIn("SKILL.md", entry["resources"])
                    for path in entry["resources"]:
                        archive.read(name + "/" + path).decode("utf-8-sig")
                    self.assertTrue(read_skill(name).strip())

    def test_planner_shortlist_and_explicit_assignment(self):
        shortlist = draft_catalog("Use python-patterns and rust-testing to review this parser.")
        self.assertTrue({"ponytail", "python-patterns", "rust-testing"} <= shortlist.keys())
        self.assertLess(len(json.dumps(shortlist)), 4000)
        config = starter_config()
        config["agents"]["worker"]["skills"] = ["python-patterns", "rust-testing"]
        validate_config(config)


class AssignedECC(RuntimeWorkspace):
    def test_agent_can_read_instructions_and_resources_only_for_assigned_skills(self):
        config = starter_config()
        config["agents"]["worker"]["skills"] = ["python-patterns", "taste-application"]
        rt = self.make_runtime(config=config)
        def call(tool, **args):
            return self.run_async(rt.tool("worker", tool, args))
        self.assertIn("Python Development Patterns", call("read_skill", name="python-patterns"))
        self.assertEqual(call("read_skill_page", name="python-patterns", path="SKILL.md", page=2),
                         read_skill_page("python-patterns", "SKILL.md", 2))
        path = "scripts/HANDOFF-TEMPLATE.md"
        self.assertIn(path, call("read_skill", name="taste-application"))
        self.assertTrue(call("read_skill_page", name="taste-application", path=path, page=1))
        for name, path in [("rust-testing", "SKILL.md"), ("python-patterns", "../LICENSE")]:
            with self.assertRaises(UserError):
                call("read_skill_page", name=name, path=path, page=1)
