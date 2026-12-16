"""Offline checks for the disposable sandbox configuration and approval surface."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agentctl.agent_config import starter_config, validate_config
from agentctl.common import UserError
from agentctl.trust import execution_surface, grant_trust, require_trust, trust_status


IMAGE = "sha256:" + "a" * 64
FILES = ["src/export.py", "tests/test export.py"]
POLICY = {"backend": "docker", "image": IMAGE, "files": FILES}
ARGV = ["python3", "-m", "unittest"]


def config(**overrides):
    data = starter_config()
    data["tools"]["csv"] = {"argv": ARGV, "sandbox": POLICY, **overrides}
    data["workflows"]["default"]["required_checks"] = ["csv"]
    return data


class SandboxPolicy(unittest.TestCase):
    def test_validation_is_offline_and_preserves_the_manifest(self):
        with patch("subprocess.Popen", side_effect=AssertionError("Unexpected command")):
            approved = validate_config(config())
            self.assertEqual(approved["tools"]["csv"]["sandbox"], POLICY)
            self.assertEqual(validate_config(approved), approved)
            many = [f"file{i}.py" for i in range(256)]
            validate_config(config(sandbox=dict(POLICY, files=many)))

    def test_invalid_sandbox_cannot_become_a_host_tool(self):
        for policy in (None, False, "docker", {}, {"backend": "docker"}, dict(POLICY, network=True),
                       dict(POLICY, backend="host"), dict(POLICY, backend=[]), dict(POLICY, image=None),
                       dict(POLICY, image="python:latest"), dict(POLICY, image=IMAGE[:-1]),
                       dict(POLICY, image=IMAGE.upper()), dict(POLICY, image="repository@" + IMAGE)):
            with self.subTest(policy=policy), self.assertRaisesRegex(UserError, "sandbox"):
                validate_config(config(sandbox=policy))

    def test_manifest_excludes_private_ambiguous_and_nonportable_paths(self):
        paths = ["", "../a", "a/../b", "a//b", "/a", "./a", "a/", "C:foo", r"C:\abc", r"a\b", "a:b",
                 "a/*", "?.py", "[0].txt", "src/{name}.py", "a\tb", "c\x00b", "a\r\nb", "a\u202eb",
                 "b" * 256, "a/COM1.txt", "nul/ordinary", "a./a", "a /b", "a/.git/config",
                 ".agentctl/runs/one/result.json", ".env", "secrets/test.py", "id_rsa", "auth.json",
                 "src/private.key", "credentials/a.py", "node_modules/app.py", "build/out.py"]
        for files in [None, "a", [], [42], ["a", "a"], ["A", "a"], ["root.py", "ROOT.py/app.py"],
                      [f"f{i}.py" for i in range(257)], *([p] for p in paths)]:
            with self.subTest(files=files), self.assertRaisesRegex(UserError, "sandbox"):
                validate_config(config(sandbox=dict(POLICY, files=files)))

    def test_controller_only_with_fixed_arguments(self):
        for edit in ({"cwd": "src"}, {"context": {"key": "not sent"}}, {"allow_option_like_inputs": True},
                     {"input_schema": {"type": "object", "properties": {"task": {"type": "string"}}}},
                     {"argv": ["python", "{input.file}"]}, {"argv": ["python", "{project_root}/main.py"]},
                     {"argv": ["python", "--output={output_dir}"]}):
            with self.subTest(edit=edit), self.assertRaisesRegex(UserError, "sandbox"):
                validate_config(config(**edit))
        cfg = config()
        cfg["agents"]["worker"]["project_tools"] = ["csv"]
        with self.assertRaisesRegex(UserError, "controller"):
            validate_config(cfg)

    def test_host_approval_shape_is_unchanged(self):
        data = config(timeout_seconds=30)
        del data["tools"]["csv"]["sandbox"]
        data["agents"]["worker"]["project_tools"] = ["csv"]
        self.assertEqual(execution_surface(validate_config(data)),
                         {"tools": {"csv": {"argv": ARGV, "cwd": "."}}, "mcp_servers": {}})

    def test_approval_covers_image_manifest_timeout_and_execution_target(self):
        with (tempfile.TemporaryDirectory() as folder, patch("agentctl.trust.user_config_dir", return_value=Path(folder)),
              patch("subprocess.Popen", side_effect=AssertionError("Approving a tool cannot run it"))):
            root = Path(folder) / "project"
            root.mkdir()
            selected = validate_config(config(timeout_seconds=37))
            shown = trust_status(root, selected)
            for value in ("Docker", IMAGE, *FILES, "no host mounts", "no host fallback", "Network disabled", "37s", "1 CPU"):
                self.assertIn(value, shown["description"])
            grant_trust(root, selected, shown["sha256"])
            self.assertTrue(require_trust(root, selected)["trusted"])
            with patch("agentctl.sandbox.LIMITS", "changed resource limits"), self.assertRaises(UserError):
                require_trust(root, selected)
            host = config(timeout_seconds=37)
            del host["tools"]["csv"]["sandbox"]
            for edited in (host, config(timeout_seconds=38),
                           config(timeout_seconds=37, sandbox=dict(POLICY, files=["different.py"])),
                           config(timeout_seconds=37, sandbox=dict(POLICY, image="sha256:" + "b" * 64))):
                updated = validate_config(edited)
                with self.subTest(tool=edited["tools"]["csv"]), self.assertRaises(UserError):
                    require_trust(root, updated)
                with self.assertRaisesRegex(UserError, "changed after you reviewed"):
                    grant_trust(root, updated, shown["sha256"])
