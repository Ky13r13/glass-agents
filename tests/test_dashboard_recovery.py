"""The dashboard can preview CLI recovery but never resumes a run on its own."""
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from agentctl.common import Store, lock, state_dir, write_json
from agentctl.dashboard import Dashboard, DashboardServer


class DashboardRecovery(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Store(self.root)
        self.record = {"id": "build", "goal": "Fix a bug", "created": "2026-01-01", "backend": "claude-sdk",
                       "agent_workflow": "default", "workflow_type": "feedback", "permission": "workspace-write",
                       "status": "running"}
        self.store.save(self.record)

    def test_restart_leaves_cli_run_intact_and_displays_its_final_status(self):
        write_json(state_dir(self.root) / "dashboard-jobs.json",
                   [dict(self.record, id="job", run_id="build", name="Build")])
        with lock(state_dir(self.root) / "operation.lock"):
            dashboard = Dashboard(self.root)
            self.addCleanup(dashboard.close)
            self.assertEqual(dashboard.find("job")["status"], "interrupted")
            self.assertEqual(self.store.get("build"), self.record)
            self.store.save(dict(self.record, status="completed", finished="2026-01-02"))
        job, = dashboard.state()["jobs"]
        self.assertEqual(job["status"], "completed")
        self.assertEqual(job["finished"], "2026-01-02")
        self.assertIsNone(job["error"])

    def test_only_an_explicit_authenticated_preview_inspects_recovery(self):
        dashboard = Dashboard(self.root)
        self.addCleanup(dashboard.close)
        server = DashboardServer(("127.0.0.1", 0), dashboard)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        connection = http.client.HTTPConnection(*server.server_address, timeout=5)
        self.addCleanup(connection.close)
        session = server.redeem(server.launch_token)
        auth = {"Cookie": f"{server.cookie_name}={session}", "X-Agentctl-Token": server.token}

        def get(path, headers=auth):
            connection.request("GET", path, headers=headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())

        self.store.save(dict(self.record, id="done", status="completed"))
        self.store.save(dict(self.record, id="single", workflow_type="single"))
        self.store.save(dict(self.record, id="other", backend="codex"))
        report = {"run_id": "build", "recoverable": True, "phase": "review", "action": "Resume review.",
                  "reasons": []}
        with patch("agentctl.recovery.preview", return_value=report) as preview:
            self.assertEqual(get("/api/state")[0], 200)
            for key in auth:
                self.assertEqual(get("/api/recovery?id=build", {key: auth[key]})[0], 403)
            connection.request("POST", "/api/recovery?id=build", body='{"continue":true}', headers=auth)
            with connection.getresponse() as response:
                self.assertEqual(response.status, 404)
                response.read()
            for ident in ("done", "single", "other", "missing", ""):
                self.assertEqual(get("/api/recovery?id=" + ident)[0], 400)
            preview.assert_not_called()
            for status in ("running", "interrupted"):
                record = dict(self.record, status=status)
                self.store.save(record)
                self.assertEqual(get("/api/recovery?id=build"), (200, report))
                self.assertEqual(get("/api/state")[0], 200)
                preview.assert_called_once_with(dashboard.root, dashboard.config(), record)
                preview.reset_mock()
                self.assertEqual(self.store.get("build"), record)
