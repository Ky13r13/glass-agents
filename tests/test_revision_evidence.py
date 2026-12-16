"""Retry prompts keep actionable evidence without copying command logs."""
import json
import unittest

from agentctl.revision_evidence import failure_key, revision_evidence


def receipt(tool, ident, *, status="passed", code=0, output="", **extras):
    return {"tool": tool, "call_id": ident, "status": status, "exit_code": code,
            "actor": "controller", "folder": "/private/project/.agentctl/runs/example",
            "fingerprint": "private-metadata", "result": output, **extras}


class RevisionEvidence(unittest.TestCase):
    def test_retry_is_available_after_source_or_diagnostics_change(self):
        source = {"files": {"export.py": "hash"}, "observed": {}, "protected": {},
                  "git": {"commit": "base", "branch": "main"}}
        check = receipt("quote", "one", status="failed", code=1, output="Error: embedded quote")
        rows = [{"id": "AC-quote", "status": "failed", "reason": "Check failed."}]
        first = failure_key([check], rows, source)
        self.assertEqual(first, failure_key([dict(check, call_id="two")], rows, source))
        self.assertNotEqual(first, failure_key([dict(check, result="Error: new case")], rows, source))
        self.assertNotEqual(first, failure_key([check], rows, dict(source, files={"export.py": "new"})))
        self.assertIsNone(failure_key([check], [], source))

    def test_large_pass_cannot_hide_failed_quote_or_leak_output(self):
        checks = [receipt("comma", "ran-comma", output="passing noise " * 10_000),
                  receipt("quote", "ran-quote", status="failed", code=1,
                          output="." * 5000 + "AssertionError: embedded quote password=hunter2 /private/test.py\n")]
        unmet = [{"id": "AC-quote", "status": "failed", "check_ids": ["ran-quote"],
                  "reason": "Required check quote is failed."}]
        original = json.dumps(checks)
        prompt = revision_evidence(checks, unmet)
        self.assertEqual(json.dumps(checks), original)
        self.assertLess(len(prompt), 500)
        self.assertLess(prompt.index("ran-quote"), prompt.index("ran-comma"))
        for expected in ("AC-quote", "failed", "exit=1", "embedded quote", "[REDACTED]", "get_tool_result"):
            self.assertIn(expected, prompt)
        for hidden in ("passing noise", "/private", "hunter2", "fingerprint", "private-metadata"):
            self.assertNotIn(hidden, prompt)

    def test_exit_zero_with_missing_test_evidence_stays_visible(self):
        checks = [receipt("compile", f"ok-{i}") for i in range(200)]
        checks.append(receipt("tests", "empty-suite", tests_passed=0, output="PASSING OUTPUT"))
        unmet = [{"id": "regression", "status": "failed", "tool": "tests", "check_ids": ["empty-suite"],
                  "reason": "The command reported zero passing tests."}]
        prompt = revision_evidence(checks, unmet)
        for expected in ("regression", "zero passing tests", "empty-suite", "exit=0",
                         "tests_passed=0", "list_tool_results", "get_tool_result"):
            self.assertIn(expected, prompt)
        self.assertNotIn("PASSING OUTPUT", prompt)
        self.assertLessEqual(len(prompt), 4000)

    def test_all_twelve_ids_survive_long_reasons_and_large_failures(self):
        unmet, checks = [], []
        for i in range(12):
            ident = f"20260101-123456-{i:08d}"
            checks.append(receipt("tool" + "x" * 36, ident, status="failed", code=2,
                                  output={"error": "failure " * 2500, "other": "internal fields"}))
            unmet.append({"id": f"AC-{i:037d}", "status": "failed", "tool": "tool" + "x" * 36, "check_ids": [ident],
                          "reason": "api_key=private " + "long reason " * 500})
        prompt = revision_evidence(checks, unmet)
        self.assertLessEqual(len(prompt), 4000)
        self.assertNotIn("internal fields", prompt)
        self.assertNotIn("private", prompt)
        for row, check in zip(unmet, checks):
            self.assertIn(row["id"], prompt)
            self.assertEqual(prompt.count(check["call_id"]), 1)

    def test_missing_source_needs_no_receipt_and_no_extra_boilerplate(self):
        self.assertEqual(revision_evidence([], []), "")
        prompt = revision_evidence([], [{"id": "source", "status": "missing", "reason": "Cite a scanned line."}])
        self.assertIn("source", prompt)
        self.assertIn("Cite a scanned line.", prompt)
        self.assertNotIn("get_tool_result", prompt)

    def test_short_receipts_share_one_copy_and_preserve_contract_errors(self):
        checks = [receipt("schema", "bad-json", status="failed", code=0, error="Bad field auth_token=hidden")]
        unmet = [{"id": name, "check_ids": ["bad-json"], "status": "failed"} for name in ("first", "second")]
        prompt = revision_evidence(checks, unmet)
        self.assertIn("Bad field", prompt)
        self.assertNotIn("hidden", prompt)
        self.assertIn("failed exit=0", prompt)
        self.assertEqual(prompt.count("bad-json"), 1)
        self.assertLess(len(prompt), len(json.dumps(checks)))
