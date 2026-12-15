"""Authenticated readiness requests should be the only trigger for a new snapshot."""
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from agentctl.common import Store
from agentctl.dashboard import Dashboard, DashboardServer


class DashboardReadiness(unittest.TestCase):
    def test_only_an_explicit_request_scans_a_finished_feedback_run(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        dashboard = Dashboard(Path(temporary.name))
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

        store = Store(dashboard.root)
        record = {"id": "build", "goal": "Review the change", "created": "2026-01-01",
                  "backend": "claude-sdk", "workflow_type": "feedback", "status": "completed"}
        store.save(record)
        store.save(dict(record, id="active", status="running"))
        store.save(dict(record, id="single", workflow_type="single"))
        with patch("agentctl.dashboard.snapshot", return_value={"fingerprint": "current"}) as scan:
            self.assertEqual(get("/api/state")[0], 200)
            self.assertEqual(get("/api/readiness?id=build", {})[0], 403)
            for ident in ("active", "single", "missing"):
                self.assertEqual(get("/api/readiness?id=" + ident)[0], 400)
            scan.assert_not_called()
            status, report = get("/api/readiness?id=build")
            self.assertEqual(status, 200)
            self.assertEqual(report["run_id"], "build")
            self.assertFalse(report["ready"])
            self.assertTrue(any("review policy" in reason for reason in report["reasons"]))
            self.assertEqual(get("/api/state")[0], 200)
            scan.assert_called_once_with(dashboard.root, dashboard.cfg)
