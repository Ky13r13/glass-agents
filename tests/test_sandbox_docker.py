"""Opt-in checks against a trusted local Python 3 Linux image. No provider calls."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import time
import unittest
import uuid

from agentctl import sandbox
from agentctl.agent_config import starter_config, validate_config
from agentctl.agent_runtime import AgentRuntime
from agentctl.common import new_id
from agentctl.sandbox import LOCAL_ENGINE
from agentctl.trust import grant_trust
from test_workflows import BaseWorkspace


IMAGE = os.environ.get("GLASS_TEST_DOCKER_IMAGE")
WAIT = "import time\nprint('started', flush=True)\ntime.sleep(60)\n"


@unittest.skipUnless(IMAGE, "Set GLASS_TEST_DOCKER_IMAGE to a trusted local Python 3 image ID")
class DockerChecks(BaseWorkspace):
    def runtime(self, script, *, timeout=30, output="text"):
        (self.root / "check.py").write_text(script, encoding="utf-8")
        config = starter_config()
        config["tools"]["probe"] = {
            "argv": ["python3", "-B", "check.py", "one argument"],
            "format": output, "timeout_seconds": timeout,
            "sandbox": {"backend": "docker", "image": IMAGE, "files": ["check.py", "src/export.py"]},
        }
        config["workflows"]["default"]["required_checks"] = ["probe"]
        config = validate_config(config)
        grant_trust(self.root, config)
        folder = self.root / ".agentctl/runs" / new_id()
        runtime = AgentRuntime(self.root, self.cfg, folder, config, "default", "Check the disposable workspace")
        self.addCleanup(self.assert_removed, runtime)
        return runtime

    def docker(self, *args):
        result = subprocess.run(["docker", "--host", LOCAL_ENGINE, *args],
                                capture_output=True, text=True, check=True, timeout=5)
        return result.stdout.strip()

    def containers(self, runtime):
        return self.docker("ps", "-aq", "--filter", f"label=glass.operation={runtime.folder.name}")

    def assert_removed(self, runtime):
        deadline = time.monotonic() + 5
        while remaining := self.containers(runtime):
            if time.monotonic() >= deadline:
                self.fail(f"Docker containers remained after the check: {remaining}")
            time.sleep(0.1)

    def test_only_selected_inputs_reach_a_fresh_disposable_workspace(self):
        marker = self.base / "host-only.txt"
        marker.write_text("local")
        os.environ["GLASS_HOST_MARKER"] = "local"
        source = self.root / "src/export.py"
        original = source.read_bytes()
        runtime = self.runtime(f"""
import errno, os, socket, sys
from pathlib import Path
assert Path.cwd() == Path('/workspace') and os.geteuid() == 65534
assert os.statvfs('/').f_flag & os.ST_RDONLY
assert sys.argv[1:] == ['one argument']
assert 'GLASS_HOST_MARKER' not in os.environ
assert not Path({str(marker)!r}).exists()
assert not any(Path(p).exists() for p in ('README.md', '.git', '.agentctl', 'scratch'))
assert [name for _, name in socket.if_nameindex()] == ['lo']
# A UDP route lookup sends no payload. The destination is reserved for documentation.
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
    assert probe.connect_ex(('192.0.2.1', 9)) == errno.ENETUNREACH
assert Path('src/export.py').read_bytes() == {original!r}
Path('scratch').write_text('temporary')
Path('src/export.py').write_text('changed copy')
print('diagnostic' * 12000, file=sys.stderr)
print('{{"tests_passed": 1}}')
""", output="json")
        runtime.requirements = {"criteria": [{"id": "AC", "text": "Check isolation.",
                                              "check": "probe", "require_tests": True}]}
        for _ in range(2):
            receipt = asyncio.run(runtime.project_tool("controller", "probe", {}))
            stderr = Path(receipt["folder"]) / "stderr.log"
            self.assertEqual(receipt["status"], "passed", receipt["error"] or stderr.read_text()[-1000:])
            self.assertIn("diagnostic" * 12000, stderr.read_text())
            self.assertEqual(receipt["tests_passed"], 1)
            self.assertEqual(receipt["sandbox"]["image"], IMAGE)
            self.assertEqual(receipt["sandbox"]["file_count"], 2)
            self.assertFalse(receipt["source_changed_during_check"])
            self.assertEqual(source.read_bytes(), original)
            self.assertFalse((self.root / "scratch").exists())

    def test_nonzero_exit_is_preserved(self):
        runtime = self.runtime("print('check failed')\nraise SystemExit(7)\n")
        receipt = asyncio.run(runtime.project_tool("controller", "probe", {}))
        self.assertEqual((receipt["status"], receipt["exit_code"]), ("failed", 7), receipt)
        self.assertIn("check failed", receipt["result"])

    def test_timeout_stops_the_container(self):
        runtime = self.runtime(WAIT, timeout=5)
        receipt = asyncio.run(runtime.project_tool("controller", "probe", {}))
        self.assertEqual(receipt["status"], "failed")
        self.assertIn("started", (Path(receipt["folder"]) / "events.jsonl").read_text())
        if receipt["exit_code"] != 124:
            self.assertRegex(receipt["error"] or "", r"(?i)time limit|timed out|timeout")

    def test_abandoned_workspace_expires_without_a_controller(self):
        # Keep stdin open but never send the manifest. The container's own
        # deadline must stop it even when no launcher is left to clean up.
        runtime = self.runtime(WAIT)
        args = sandbox._run_args(IMAGE, runtime.folder.name, uuid.uuid4().hex, 3)
        ident = self.docker("run", "--detach", *args[1:])
        self.assertRegex(ident, r"^[a-f0-9]{64}$")
        self.assertIn(ident[:12], self.containers(runtime))
        self.assert_removed(runtime)

    def test_cancellation_stops_the_running_container(self):
        runtime = self.runtime(WAIT)

        async def cancel():
            task = asyncio.create_task(runtime.project_tool("controller", "probe", {}))
            try:
                async with asyncio.timeout(15):
                    while not any("started" in p.read_text() for p in runtime.loop_folder.glob("tools/*/events.jsonl")):
                        if task.done():
                            self.fail(f"Check stopped before cancellation: {task.result()}")
                        await asyncio.sleep(0.05)
                ident = await asyncio.to_thread(self.containers, runtime)
                self.assertTrue(ident)
                raw = await asyncio.to_thread(self.docker, "inspect", "--format", "{{json .HostConfig}}", ident)
                policy = json.loads(raw)
                self.assertFalse(policy.get("Binds"))
                self.assertTrue(all(m["Type"] == "tmpfs" for m in policy.get("Mounts") or []))
                self.assertEqual(policy["NetworkMode"], "none")
                self.assertTrue(policy["ReadonlyRootfs"])
                self.assertFalse(policy["Privileged"])
                for resource in ("Memory", "NanoCpus", "PidsLimit"):
                    self.assertGreater(policy[resource], 0, resource)
                self.assertFalse(task.done(), "Check stopped before cancellation")
            finally:
                if not task.done():
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task

        asyncio.run(cancel())
