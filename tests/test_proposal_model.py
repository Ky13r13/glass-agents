"""Tool-free edit planning against a local HTTP fixture. No model is launched."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from agentctl.common import DEFAULTS, UserError
from agentctl.proposal_model import build_prompt, plan_edits, validate_target


FILES = {"src/calc.py": "answer = 1\r\n", "test_calc.py": "assert answer == 2\n"}
EDIT = {"path": "src/calc.py", "find": "answer = 1", "replace": "answer = 2"}
WRITABLE = [EDIT["path"]]
RESULT = {"done": True, "message": {"content": json.dumps({"edits": [EDIT]})}}


class ProposalModel(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        (self.root / "src").mkdir()
        self.cfg = dict(DEFAULTS)

    def propose(self, model="fixture", timeout=3):
        return plan_edits(self.root, self.cfg, "Fix calculation", model, FILES, WRITABLE, "Small edits.",
                          timeout=timeout)

    def serve(self, redirect=False):
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                calls.append((self.path, payload))
                if redirect:
                    self.send_response(302)
                    self.send_header("Location", "/forbidden")
                else:
                    self.send_response(200)
                self.end_headers()
                if not redirect:
                    self.wfile.write(json.dumps(dict(RESULT, done_reason="stop", eval_count=12)).encode())

            def do_GET(self):
                calls.append((self.path, None))
                self.send_error(403)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.cfg["ollama_url"] = f"http://localhost:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return calls

    def test_preview_has_only_approved_inputs_and_applicable_guidance(self):
        (self.root / "AGENTS.md").write_text("Root guidance")
        (self.root / "src/AGENTS.md").write_text("Ordinary guidance")
        (self.root / "src/AGENTS.override.md").write_text("Scoped override")
        (self.root / "unrelated.md").write_text("other file")
        (self.root / "src/calc.py").write_text("post-scan data")
        with (patch("agentctl.local.Ollama.request", side_effect=AssertionError("model")),
              patch("subprocess.Popen", side_effect=AssertionError("child"))):
            prompt = build_prompt(self.root, self.cfg, "Goal", FILES, WRITABLE, "Task")
        packet = json.loads(prompt)
        self.assertEqual(packet["project_guidance"],
                         {"AGENTS.md": "Root guidance", "src/AGENTS.override.md": "Scoped override"})
        self.assertEqual(packet["source"], {"src/calc.py": "answer = 1\n", "test_calc.py": "assert answer == 2\n"})
        self.assertEqual(packet["writable"], WRITABLE)
        self.assertNotIn(str(self.root), prompt)

    def test_invalid_inputs_stop_before_inference(self):
        with patch("agentctl.local.Ollama.request", side_effect=AssertionError("unexpected request")):
            for edit in ({"local_context_budget": 1}, {"local_num_ctx": 300}):
                with self.subTest(edit=edit), self.assertRaisesRegex(UserError, "context"):
                    build_prompt(self.root, dict(self.cfg, **edit), "Goal", FILES, WRITABLE, "Task")
            with self.assertRaisesRegex(UserError, "time limit"):
                self.propose(timeout=0)
            for model in ("model:cloud", "model:7b-cloud", "model@cloud", "model:cloud "):
                with self.subTest(model=model), self.assertRaises(UserError):
                    self.propose(model)
            for endpoint in ("https://example.org", "http://loopback.invalid", "http://user@localhost",
                             "http://localhost:65536", "http://127.0.0.1/other"):
                self.cfg["ollama_url"] = endpoint
                with self.subTest(endpoint=endpoint), self.assertRaisesRegex(UserError, "loopback"):
                    self.propose()

    def test_preview_rejects_oversize_guidance_and_avoids_home_or_linked_files(self):
        self.assertEqual(validate_target(dict(self.cfg, ollama_url="http://localhost:11434/"), "fixture"),
                         "http://127.0.0.1:11434")
        self.assertEqual(validate_target(dict(self.cfg, ollama_url="http://[::1]:11434"), "fixture"),
                         "http://[::1]:11434")
        path = self.root / "AGENTS.md"
        path.write_text("x" * (3 * self.cfg["local_context_budget"] + 1))
        with self.assertRaisesRegex(UserError, "context"):
            build_prompt(self.root, self.cfg, "Goal", FILES, WRITABLE, "Task")
        path.write_text("Private home instructions")
        with patch.dict(os.environ, CODEX_HOME=str(self.root)):
            prompt = build_prompt(self.root / "src", self.cfg, "Goal", {"a.py": "x"}, ["a.py"], "Task")
            self.assertNotIn("Private home instructions", prompt)
        try:
            os.link(path, self.root / "src/AGENTS.md")
        except OSError as exc:
            self.skipTest(str(exc))
        with self.assertRaisesRegex(UserError, "unlinked"):
            build_prompt(self.root, self.cfg, "Goal", FILES, WRITABLE, "Task")

    def test_credentials_and_private_paths_are_excluded(self):
        fake = "password = " + "placeholder"
        for files in (dict(FILES, **{".env": "private"}), dict(FILES, other=fake)):
            with self.assertRaises(UserError):
                build_prompt(self.root, self.cfg, "Goal", files, WRITABLE, "Task")
        (self.root / "AGENTS.md").write_text(fake)
        with patch("agentctl.local.Ollama.request", side_effect=AssertionError("unexpected request")):
            with self.assertRaisesRegex(UserError, "credentials") as exc:
                self.propose()
        self.assertNotIn(fake, str(exc.exception))

    def test_one_scoped_request_no_tools_and_only_reported_usage(self):
        calls = self.serve()
        with patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:1", "NO_PROXY": ""}):
            edits, usage = self.propose()
        self.assertEqual(edits, [EDIT])
        self.assertEqual(usage["output_tokens"], 12)
        self.assertIsNone(usage["input_tokens"])
        (path, payload), = calls
        self.assertEqual(path, "/api/chat")
        self.assertNotIn("tools", payload)
        self.assertEqual(payload["model"], "fixture")
        self.assertFalse(payload["stream"])
        self.assertEqual(payload["options"]["num_predict"], self.cfg["local_num_predict"])
        self.assertEqual(payload["format"]["properties"]["edits"]["items"]["properties"]["path"]["enum"], WRITABLE)
        self.assertEqual(payload["messages"][1]["content"],
                         build_prompt(self.root, self.cfg, "Fix calculation", FILES, WRITABLE, "Small edits."))

    def test_local_api_cannot_redirect_the_prompt(self):
        calls = self.serve(redirect=True)
        with self.assertRaisesRegex(UserError, "redirected"):
            self.propose()
        self.assertEqual([path for path, _ in calls], ["/api/chat"])

    def test_incomplete_or_unsafe_proposals_are_rejected(self):
        invalid = [None, {}, dict(RESULT, done=False), dict(RESULT, done_reason="length"),
                   dict(RESULT, message=dict(RESULT["message"], tool_calls=[{}]))]
        texts = ["bad JSON", '{"edits":[],"edits":[]}', json.dumps({"edits": [EDIT], "argv": ["echo"]})]
        for edits in ([], [EDIT] * 13, [dict(EDIT, path="test_calc.py")], [dict(EDIT, find="")],
                      [dict(EDIT, command="ignored")], [dict(EDIT, replace=42)]):
            texts.append(json.dumps({"edits": edits}))
        invalid.extend(dict(RESULT, message={"content": text}) for text in texts)
        with patch("agentctl.local.Ollama.request") as request:
            for value in invalid:
                request.return_value = value
                with self.subTest(value=value), self.assertRaises(UserError):
                    self.propose()
            request.return_value = dict(RESULT, eval_count=True, total_duration=-10)
            _, usage = self.propose(model=None, timeout=1)
            self.assertEqual(request.call_args.kwargs["timeout"], 1)
            self.assertEqual(request.call_args.args[1]["model"], self.cfg["local_model"])
            self.assertTrue(all(n is None for n in usage.values()))
