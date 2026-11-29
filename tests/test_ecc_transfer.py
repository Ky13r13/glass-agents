import json
from pathlib import Path
import tempfile
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from agentctl.common import UserError, digest
from agentctl.continuity import load_continuity, save_continuity
from agentctl.ecc_handoff import validate_projection


class ContinuityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.data = {"Snapshot": ["Authorization: Bearer private-token"], "Done (recent)": [],
                     "Working set": ["b.md", "a.md"], "Receipts": ["b check", "a check"]}

    def test_save_reload_order_redaction_and_revision(self):
        self.assertIsNone(load_continuity(self.root))
        with patch("agentctl.continuity.os.fsync", wraps=__import__("os").fsync) as sync:
            record = save_continuity(self.root, self.data, "missing")
            self.assertTrue(sync.called)
        self.assertEqual(load_continuity(self.root), record)
        self.assertNotIn("private-token", str(record))
        self.assertEqual(record["sections"]["Working set"], ["a.md", "b.md"])
        self.data["Receipts"].reverse()
        self.assertEqual(save_continuity(self.root, self.data, record["revision"]), record)
        with self.assertRaises(UserError):
            save_continuity(self.root, self.data, "missing")

    def test_validation_and_lock_do_not_clobber(self):
        record = save_continuity(self.root, self.data, "missing")
        (self.root / "alias").symlink_to(self.root, target_is_directory=True)
        for key, values in [("Working set", ["alias/file"]), ("Working set", ["../file"]),
                            ("Working set", ["/etc/file"]), ("Snapshot", ["x"] * 26),
                            ("Snapshot", ["bad\u200b"]), ("Snapshot", ["bad\0"])]:
            with self.subTest(values=values), self.assertRaises(UserError):
                save_continuity(self.root, dict(self.data, **{key: values}), record["revision"])
        (self.root / ".glass-continuity.lock").touch()
        with self.assertRaisesRegex(UserError, "lock"):
            save_continuity(self.root, self.data, record["revision"])
        self.assertEqual(load_continuity(self.root), record)

    def test_secret_forms_and_invalid_optional_context(self):
        secrets = ["Bearer sample123", "postgres://alice:sample123@host/db", "Cookie: session=sample123",
                   "AWS_SECRET_ACCESS_KEY=sample123", "-----BEGIN PRIVATE KEY-----\nsample123\n-----END PRIVATE KEY-----"]
        record = save_continuity(self.root, dict(self.data, Snapshot=secrets), "missing")
        self.assertNotIn("sample123", str(record))
        self.assertNotIn("sample123", (self.root / "CONTINUITY.md").read_text())
        (self.root / "CONTINUITY.md").write_text("Owner's existing notes.")
        self.assertIsNone(load_continuity(self.root))
        with self.assertRaises(UserError):
            save_continuity(self.root, self.data, record["revision"])
        self.assertEqual((self.root / "CONTINUITY.md").read_text(), "Owner's existing notes.")

    def test_post_write_revalidation_detects_replacement(self):
        replace = os.replace
        def conflict(source, dest):
            self.assertEqual(Path(source).parent, self.root)
            replace(source, dest)
            Path(dest).write_text("Owner changed this immediately after commit.")
        with patch("agentctl.continuity.os.replace", side_effect=conflict), self.assertRaisesRegex(UserError, "Post-write"):
            save_continuity(self.root, self.data, "missing")
        self.assertFalse((self.root / ".glass-continuity.lock").exists())


class ProjectionTests(unittest.TestCase):
    def test_requires_proposal_flags_and_provenance(self):
        h = digest("fixture")
        resources = [dict(path="skills/demo/SKILL.md", bytes=2, digest=h)]
        row = dict(id="skill:demo", name="demo", description="Demo", ownerModuleId="demo-module",
                   sourcePath="skills/demo/SKILL.md", requiredResources=[], resources=resources,
                   contentDigest=digest(json.dumps(resources, separators=(",", ":"), sort_keys=True)))
        record = dict(schemaVersion="glass.ecc-handoff.v1", status="planned", activation="unobserved",
                      disposition="proposed", active=False, nativeSupport="unobserved",
                      profileId="lean@1", selectionMode="manual", target="codex",
                      selectedIds=["skill:demo"], entries=[row], sourceDigests=[dict(path="manifest.json", digest=h)],
                      **{key: h for key in ("registryDigest", "planDigest", "adapterDigest", "profileDigest",
                                           "compilerDigest", "carrierDigest")})
        before = json.dumps(record)
        validate_projection(record)
        self.assertEqual(json.dumps(record), before)
        for changes in [dict(active=True), dict(nativeSupport="verified"), dict(planDigest=None),
                        dict(schemaVersion="other"), dict(entries=[]), dict(sourceDigests=None),
                        dict(entries=[dict(row, resources=[])])]:
            with self.subTest(changes=changes), self.assertRaises(UserError):
                validate_projection(dict(record, **changes))

    @unittest.skipUnless(os.environ.get("GLASS_TEST_ECC"), "Set GLASS_TEST_ECC to a trusted checkout for live metadata inspection")
    def test_real_projection_is_repeatable_and_keeps_receiver_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".mcp.json").write_text("{}")
            (root / ".claude").mkdir()
            (root / ".claude/settings.json").write_text('{"hooks":{}}')
            def snapshot():
                return {p.relative_to(root): p.read_bytes() if p.is_file() else None for p in root.rglob("*")}
            before = snapshot()
            cmd = [sys.executable, "-m", "agentctl", "-C", tmp, "agents", "ecc-handoff",
                   os.environ["GLASS_TEST_ECC"], "--node", os.environ.get("GLASS_TEST_NODE", "node")]
            a = subprocess.check_output(cmd)
            self.assertEqual(subprocess.check_output(cmd), a)
            result = json.loads(a)
            self.assertEqual(set(result["selectedIds"]), {"skill:configure-ecc", "skill:context-budget", "skill:ecc-guide"})
            self.assertEqual(result["active"], False)
            self.assertEqual(snapshot(), before)
