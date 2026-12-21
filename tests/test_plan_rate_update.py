"""Offline CLI exercise with scripted edits and real checks in disposable directories."""
import json
import subprocess
import sys
import tempfile

from agentctl import sandbox
from agentctl.common import write_json
from test_execution_plan import response
import test_proposals as fixture


# Each service has a separate zone tariff in cents. The express revision
# depends on the standard revision. Check all rates present at each stage.
STANDARD = "src/standard.py"
EXPRESS = "src/express.py"
BASE_ASSERTION = """from src.standard import rates as standard
assert standard == [525, 625, 725, 825, 925, 1025, 1125]
"""
STANDARD_CHECK = BASE_ASSERTION + """print('{"tests_passed":1}')
"""
CHECK = BASE_ASSERTION + """from src.express import rates as express
assert express == [950, 1050, 1150, 1250, 1350, 1450]
print('{"tests_passed":2}')
"""
HELPER = """import json, sys
from pathlib import Path
def require(ok, reason):
    if not ok:
        raise ValueError(reason)
"""


class RateUpdate(fixture.OfflineWorkspace):
    def client(self, argv, cwd, stdin, folder, timeout, consume, *args, input_data, **kwargs):
        if argv[5] != "run":
            return super().client(argv, cwd, stdin, folder, timeout, consume, *args,
                                  input_data=input_data, **kwargs)
        request = json.loads(input_data)
        self.runs.append(request)
        # Only run this test's fixed scripts and interpreter, never a supplied command.
        with tempfile.TemporaryDirectory() as directory:
            program = HELPER + sandbox._STAGE
            if "edits" in request:
                program += sandbox._EDIT
            else:
                script = request["argv"][-1]
                self.assertIn(script, ("check.py", "standard_check.py"))
                expected = CHECK if script == "check.py" else STANDARD_CHECK
                self.assertEqual(request["files"][script], expected)
                program += "\nsys.path.insert(0, '.')\n" + expected
            proc = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", program],
                                  input=input_data, cwd=directory, capture_output=True, timeout=10)
        (folder / "events.jsonl").write_bytes(proc.stdout)
        (folder / "stderr.log").write_bytes(proc.stderr)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.returncode

    def test_update_thirteen_zone_rates_and_apply_once(self):
        original, revised, replies = {}, {}, []
        for name, start, count, increase in [(STANDARD, 500, 7, 25), (EXPRESS, 900, 6, 50)]:
            rates = [start + i * 100 for i in range(count)]
            original[name] = f"rates = {rates}\n"
            revised[name] = f"rates = {[v + increase for v in rates]}\n"
            (self.root / name).write_text(original[name], encoding="utf-8")
            replies.append(response([dict(path=name, find=str(v), replace=str(v + increase)) for v in rates]))
        self.model.side_effect = replies
        (self.root / "check.py").write_text(CHECK, encoding="utf-8")
        (self.root / "standard_check.py").write_text(STANDARD_CHECK, encoding="utf-8")
        verify = self.config["tools"]["verify"]
        verify["sandbox"]["files"] = [STANDARD, EXPRESS, "check.py", "standard_check.py"]
        self.config["tools"]["standard"] = dict(verify, argv=["python3", "-B", "standard_check.py"])
        self.config["workflows"]["default"]["required_checks"] = ["verify", "standard"]
        write_json(self.definitions, self.config)
        self.approve_commands()
        write_json(self.root / ".agentctl/criteria.json", [
            dict(id="Base", text="Standard rates increase by 25 cents", check="standard", require_tests=True),
            dict(id="Both", text="Express rates increase by 50 cents", check="verify", require_tests=True)])
        write_json(self.root / ".agentctl/steps.json", [
            dict(id="base", goal="Update standard rates", write=[STANDARD], criteria=["Base"]),
            dict(id="rush", goal="Update express rates", write=[EXPRESS], criteria=["Both"], needs=["base"])])
        rc, out, err = self.cli("agents", "propose", "Update shipping zone tariffs", "--model", "fixture",
                                "--write", STANDARD, "--write", EXPRESS, "--criteria", ".agentctl/criteria.json",
                                "--plan", ".agentctl/steps.json")
        self.assertEqual(rc, 0, err + out)
        report = json.loads(out)
        self.assertEqual([len(r["edits"]) for r in self.runs if "edits" in r], [7, 13])
        self.assertEqual(report["status"], "proposed")
        for name in original:
            self.assertEqual((self.root / name).read_text(), original[name])
        self.assertEqual(self.apply(report)["status"], "applied")
        self.assertEqual(self.model.call_count, 2)
        self.assertEqual(sum("argv" in r for r in self.runs), 6)
        for name in revised:
            self.assertEqual((self.root / name).read_text(), revised[name])
        subprocess.run([sys.executable, "-B", "check.py"], cwd=self.root, check=True, capture_output=True, timeout=10)
        self.assertIn("already applied", self.apply(report, 2))
