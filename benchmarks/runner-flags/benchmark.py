"""Run from the repository root with PYTHONPATH=. and a fresh output directory."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time

from agentctl import proposal_model, proposal_patch, sandbox
from agentctl.common import DEFAULTS, UserError, digest, new_id, now, write_json

HERE = Path(__file__).resolve().parent
REV = "f0843b8a81eaa14501210c36239cfb0e7308a631"
SOURCE = "agentctl/test_counts.py"
REGRESSION = "tests/test_test_counts.py"
MODEL = "qwen2.5-coder:7b"
IMAGE = "sha256:d53230baf257e695b3d3096b8bfe47bb24ebde171eb74b9d3c5164cf017849cf"


def run(out, root, compact, function, plain, control):
    out.mkdir()
    files = {path: subprocess.check_output(["git", "show", f"{REV}:{path}"]).decode()
             for path in (SOURCE, REGRESSION)}
    files["tests/test_flags.py"] = (HERE / "test_flags.py").read_text()
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(content)
    observed = {"files": {name: digest(content) for name, content in files.items()}}
    spec = {"argv": ["python3", "-B", "-m", "unittest", "discover", "-s", "tests", "-v"],
            "sandbox": {"backend": "docker", "image": IMAGE, "files": list(files)}}
    stop, inspected = threading.Event(), set()
    report = dict(started=now(), revision=REV, model=MODEL, inputs=observed, tool=spec)
    operation = new_id()

    def check(stage, candidate):
        folder = root / stage
        folder.mkdir()
        receipt = {}
        code = sandbox.run_check(root, operation, spec, observed, folder, 45, stop, None,
                                 receipt, inspected, overrides=candidate)
        log = (folder / "stderr.log").read_text()
        (out / f"{stage}.txt").write_text(log)
        report[stage] = dict(receipt, exit_code=code)
        write_json(out / "results.json", report)
        if "Ran 8 tests" not in log:
            raise RuntimeError(f"Incomplete {stage} run")
        return code

    if check("baseline", None) != 1:
        raise RuntimeError("Expected a failing baseline")
    cfg = dict(DEFAULTS, local_num_ctx=8192, local_num_predict=1536, local_context_budget=3000)
    report.update(local_num_ctx=cfg["local_num_ctx"], local_num_predict=cfg["local_num_predict"])
    instructions = "Preserve the public API. Use only the Python standard library."
    if compact:
        instructions += " Return a single concise edit. Match only the few lines you need to change. Do not reproduce the whole file."
    args = (root, cfg, (HERE / "issue.txt").read_text(), {SOURCE: files[SOURCE]}, [SOURCE],
            instructions)
    if not (function or plain or control):
        write_json(out / "prompt.json", dict(system=proposal_model.SYSTEM,
                                            user=json.loads(proposal_model.build_prompt(*args))))
    start = time.monotonic()
    try:
        if control:
            from control import edits as reference
            report.update(model=None, author="benchmark evaluator")
            edits, usage = reference(SOURCE), None
        elif function or plain:
            from function_mode import generate
            edits, usage = generate(out, cfg, MODEL, args[2], SOURCE, files[SOURCE], plain)
        else:
            edits, usage = proposal_model.plan_edits(*args[:3], MODEL, *args[3:], timeout=180)
    except UserError as exc:
        report.update(passed=False, stage="generation", error=str(exc), finished=now())
        write_json(out / "results.json", report)
        raise
    report.update(usage=usage, model_seconds=None if control else round(time.monotonic() - start, 3), edits=edits)
    write_json(out / "results.json", report)
    try:
        expected = proposal_patch.replay(files, [SOURCE], edits)
    except UserError as exc:
        report.update(passed=False, stage="replay", error=str(exc), finished=now())
        write_json(out / "results.json", report)
        raise
    folder = root / "writer"
    folder.mkdir()
    report["writer"] = {}
    changed = sandbox.run_writer(root, operation, spec, observed, folder, 45, stop, report["writer"],
                                 inspected, writable=[SOURCE], edits=edits)
    if expected != changed:
        raise RuntimeError("Writer and replay disagree")
    (out / "candidate.patch").write_bytes(proposal_patch.make_patch(files, changed))
    code = check("candidate", changed)
    report.update(finished=now(), passed=code == 0)
    write_json(out / "results.json", report)
    return code


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--compact", action="store_true")
    mode.add_argument("--function", action="store_true")
    mode.add_argument("--plain", action="store_true")
    mode.add_argument("--control", action="store_true")
    options = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        raise SystemExit(run(options.output, Path(directory), options.compact, options.function, options.plain, options.control))
