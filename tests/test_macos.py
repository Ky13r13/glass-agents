"""Exercise macOS dispatch without opening a dialog or requiring a model."""
import errno
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from agentctl import cli, dashboard, dashboard_macos, local, retention, sandbox, uninstall
from agentctl.common import DEFAULTS, UserError


class MacIntegration(unittest.TestCase):
    def setUp(self):
        platform = patch.object(sys, "platform", "darwin")
        platform.start()
        self.addCleanup(platform.stop)

    def test_dashboard_uses_picker_or_explicit_project(self):
        with patch.object(dashboard, "serve_dashboard") as serve, patch.object(cli, "project_root") as root:
            cli.dispatch(cli.parser().parse_args(["dashboard"]))
            serve.assert_called_once_with(None, 8765, True, False)
            cli.dispatch(cli.parser().parse_args(["dashboard", "--demo", "--no-browser"]))
            serve.assert_called_with(None, 8765, False, True)
            root.assert_not_called()
            cli.dispatch(cli.parser().parse_args(["-C", "My project", "dashboard"]))
            root.assert_called_once_with("My project")
            serve.assert_called_with(root.return_value, 8765, True, False)

    def test_loopback_startup_does_not_wait_for_dns(self):
        with patch.object(dashboard.socket, "getfqdn", side_effect=AssertionError("unexpected DNS lookup")), \
                dashboard.DashboardServer(("127.0.0.1", 0)) as server:
            self.assertEqual(server.server_name, "127.0.0.1")
            self.assertGreater(server.server_port, 0)
            self.assertEqual(server.server_port, server.socket.getsockname()[1])

    def test_signed_in_picker_uses_fixed_script_and_handles_cancel(self):
        folder = "/Users/Fixture/Équipe A/"
        with dashboard.DashboardServer(("127.0.0.1", 0)) as server, \
                patch.object(dashboard_macos.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, (folder + "\n").encode())
            self.assertEqual(server.browse_project(), {"folder": folder})
            self.assertEqual(run.call_args.args[0], ["/usr/bin/osascript", "-e", dashboard_macos._FOLDER_DIALOG])
            self.assertEqual(run.call_args.kwargs["timeout"], 180)
            run.return_value = subprocess.CompletedProcess([], 0, b"\n")
            self.assertEqual(server.browse_project(), {"folder": None})
            run.side_effect = subprocess.TimeoutExpired("osascript", 180)
            with self.assertRaisesRegex(UserError, "timed out"):
                server.browse_project()
            run.side_effect = FileNotFoundError()
            with self.assertRaisesRegex(UserError, "full folder path"):
                server.browse_project()
            self.assertIsNone(server.dashboard)

    def test_default_port_falls_back_but_custom_port_is_respected(self):
        busy = OSError(errno.EADDRINUSE, "busy")
        server = MagicMock(server_port=42000, uninstall_path=None, dashboard=None)
        with patch.object(dashboard, "DashboardServer", side_effect=[busy, server, busy]) as listen, \
                patch.object(dashboard.webbrowser, "open") as launch, patch("builtins.print"):
            dashboard.serve_dashboard(None)
            self.assertEqual([c.args[0] for c in listen.call_args_list], [("127.0.0.1", 8765), ("127.0.0.1", 0)])
            launch.assert_called_once_with(server.launch_url.return_value)
            with self.assertRaises(OSError):
                dashboard.serve_dashboard(None, port=9123)

    def test_finder_opens_only_the_run_directory(self):
        with tempfile.TemporaryDirectory(prefix="Glass folder ") as tmp:
            root = Path(tmp)
            (root / ".agentctl").mkdir()
            with patch.object(retention.subprocess, "Popen") as start:
                result = retention.open_folder(root)
            self.assertEqual(result["folder"], str(root / ".agentctl" / "runs"))
            self.assertEqual(start.call_args.args[0], ["/usr/bin/open", result["folder"]])

    def test_hardware_reports_memory_and_display_names_only(self):
        profile = {"SPDisplaysDataType": [{"sppci_model": "Apple M5", "display_serial": "private"}]}
        with patch.object(local, "run_command", side_effect=[
                subprocess.CompletedProcess([], 0, b"17179869184\n"),
                subprocess.CompletedProcess([], 0, json.dumps(profile).encode()), None]) as run, \
                patch.object(local, "Ollama", side_effect=UserError("offline")):
            result = local.doctor(DEFAULTS)
        self.assertEqual(result["ram_gib"], 16)
        self.assertEqual(result["gpus"], [{"name": "Apple M5"}])
        self.assertNotIn("nvidia-smi", str(run.call_args_list))
        self.assertNotIn("private", str(result))

    def test_missing_telemetry_is_unknown(self):
        result = {"gpus": [], "notes": []}
        with patch.object(local, "run_command", side_effect=[None, subprocess.CompletedProcess([], 0, b"invalid")]):
            local._mac_hardware(result)
        self.assertIsNone(result["ram_gib"])
        self.assertEqual(result["gpus"], [])

    def test_desktop_socket_and_legacy_cleanup(self):
        with patch.object(Path, "is_socket", return_value=True):
            self.assertEqual(sandbox._local_engine(), "unix://" + str(Path.home() / ".docker/run/docker.sock"))
        with patch.object(uninstall, "user_config_dir") as config:
            uninstall.remove_schedules()
            config.assert_not_called()
