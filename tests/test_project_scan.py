"""Portable scanner checks with no model, project command or Git dependencies."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agentctl.common import DEFAULTS
from agentctl.project import allowed, changed_since, command_candidates, snapshot


class ProjectScan(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows path rules")
    def test_windows_accepts_ordinary_paths_and_rejects_reserved_components(self):
        root = Path(__file__).resolve().parent
        self.assertTrue(allowed(root, "test_project_scan.py", []))
        for path in ("NUL.txt", "aux/index.py", "src/COM1.md", "data:stream", "dir./a.txt", "dir /b.txt"):
            with self.subTest(path=path):
                self.assertFalse(allowed(root, path, []))

    def test_invalid_packages_do_not_hide_valid_commands(self):
        files = [{"path": f"bad{i}/package.json", "text": text} for i, text in enumerate((
            "{", "null", '{"scripts":null}', '{"scripts":false}', '{"scripts":[{}]}',
        ))]
        files.append({"path": "web/package.json",
                      "text": '{"scripts":{"test":"run-tests","lint":null,"build":"  ","typecheck":42}}'})
        self.assertEqual(command_candidates({"files": files}),
                         [{"cwd": "web", "command": "npm run test", "source": "web/package.json"}])

    @patch("agentctl.project.run_command", return_value=None)
    def test_scan_limit_displacement_only_reports_actual_edits(self, _command):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cfg = dict(DEFAULTS, max_files=1)
            (root / "b.py").write_text("x = 1")
            before = snapshot(root, cfg)
            (root / "a.py").write_text("y = 2")
            after = snapshot(root, cfg)
            self.assertIn("b.py", before["files"])
            self.assertIn("b.py", after["observed"])
            self.assertEqual(changed_since(before, after)["added"], ["a.py"])
            self.assertEqual(changed_since(before, after)["changed"], [])
            self.assertEqual(changed_since(after, before)["changed"], [])
            (root / "b.py").write_text("x = 3")
            self.assertEqual(changed_since(before, snapshot(root, cfg))["changed"], ["b.py"])
