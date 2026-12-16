"""Only explicit application of a rechecked proposal can write the checkout."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
import time

from . import criteria, proposal_model, proposal_patch, sandbox
from .agent_config import load_agents
from .agent_runtime import AgentRuntime
from .common import UserError, digest, is_link, local_lock, new_id, now, state_dir, write_json
from .project import in_scope, redact, snapshot
from .recovery import fingerprint, source_stamp
from .requirements import read_criteria, validate_criteria
from .trust import require_trust, trust_status
from .worktree import repository


def _artifact(folder, name, limit):
    path = folder / name
    if is_link(path) or not path.is_file() or path.stat().st_nlink != 1 or path.stat().st_size > limit:
        raise UserError(f"Missing, linked or oversized proposal artifact: {name}.")
    return path.read_bytes()


class Plan:
    """Resolve all permissions and inputs from the current project on both propose and apply."""

    def __init__(self, root, cfg, config_path, workflow, writable, conditions):
        self.root = Path(root).resolve()
        self.cfg = cfg
        if repository(self.root)[0] != self.root:
            raise UserError("Run proposals from the Git project root.")
        self.config, path = load_agents(self.root, config_path)
        self.path = path.relative_to(self.root).as_posix()
        self.name = workflow
        self.workflow = self.config["workflows"].get(workflow)
        if not self.workflow or self.workflow["type"] not in {"feedback", "single"}:
            raise UserError("Select a feedback or single workflow for the proposed change.")
        role = "worker" if self.workflow["type"] == "feedback" else "agent"
        self.worker = self.config["agents"][self.workflow[role]]
        self.names = self.workflow["required_checks"]
        if not self.names or any("sandbox" not in self.config["tools"][key] for key in self.names):
            raise UserError("Proposals need at least one required check. Every required check must use Docker.")
        if self.workflow["max_tool_calls"] is not None and len(self.names) > self.workflow["max_tool_calls"]:
            raise UserError("The workflow tool budget cannot cover the required checks.")
        self.writer = self.config["tools"][self.names[0]]
        self.conditions = validate_criteria(conditions) if conditions is not None else None
        if self.conditions and any(row.get("check") not in self.names for row in self.conditions):
            raise UserError("Proposal criteria must name required Docker checks. Review the diff separately.")
        self.observed = snapshot(self.root, cfg, include_status=False)
        self.files = sandbox.read_inputs(self.root, self.writer, self.observed)
        for name in set(self.names[1:]) - {self.names[0]}:
            sandbox.read_inputs(self.root, self.config["tools"][name], self.observed)
        proposal_patch.validate_writable(self.files, writable)
        for name in writable:
            if not in_scope(name, self.worker["write_scope"]) or name.casefold() == self.path.casefold():
                raise UserError(f"File outside the worker's permitted source scope: {name}")
        self.writable = writable
        self.guidance = self.guidance_hash()
        self.binding = fingerprint([str(self.root), self.path, self.config, workflow, writable,
                                    self.conditions, source_stamp(self.observed), self.guidance, sandbox.LIMITS])
        self.deadline = time.monotonic() + min(self.workflow["timeout_seconds"], cfg["timeout_seconds"])

    def remaining(self):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise UserError("The proposal exhausted its time budget.")
        return left

    def preview(self, model, endpoint, guidance):
        tools = self.config["tools"]
        return {"status": "preview", "model": model, "endpoint": endpoint,
                "write": self.writable, "source": list(self.files), "workflow": self.name,
                "guidance": list(guidance),
                "commands_approved": trust_status(self.root, self.config)["trusted"],
                "checks": [{"tool": key, "argv": [redact(arg) for arg in tools[key]["argv"]],
                            "timeout_seconds": tools[key]["timeout_seconds"], **tools[key]["sandbox"]}
                           for key in self.names],
                "criteria": self.conditions, "limits": sandbox.LIMITS}

    def guidance_hash(self):
        # Applicable nested instructions can be ignored by Git and absent from the source scan.
        return fingerprint(proposal_model.project_guidance(self.root, self.writable, 3 * self.cfg["local_context_budget"]))

    def fresh(self):
        self.remaining()
        current, _ = load_agents(self.root, self.path)
        require_trust(self.root, current)
        observed = snapshot(self.root, self.cfg, include_status=False)
        if (current != self.config or source_stamp(observed) != source_stamp(self.observed)
                or self.guidance_hash() != self.guidance):
            raise UserError("Checkout, guidance or configuration changed. Prepare a new proposal.")
        # Recheck links and actual bytes even when file metadata came from the scan cache.
        sandbox.read_inputs(self.root, self.writer, self.observed)

    def start(self, folder, goal):
        require_trust(self.root, self.config)
        runtime = AgentRuntime(self.root, self.cfg, folder, self.config, self.name, goal)
        runtime.deadline = self.deadline
        for name in dict.fromkeys(self.names):
            spec = self.config["tools"][name]
            image = spec["sandbox"]["image"]
            if image not in runtime.inspected_images:
                sandbox.inspect_image(self.root, image, min(spec["timeout_seconds"], self.remaining()), runtime.stop)
                runtime.inspected_images.add(image)
        return runtime

    async def check(self, runtime, changed, conditions=None):
        names = self.names if conditions is None else list(dict.fromkeys(c["check"] for c in conditions))
        conditions = self.conditions if conditions is None else conditions
        receipts = []
        for name in names:
            policy = self.config["tools"][name]["sandbox"]
            selected = {path: changed[path] for path in policy["files"] if path in changed}
            check = await runtime.project_tool("controller", name, {}, candidate=selected)
            receipt = {k: check[k] for k in ("tool", "call_id", "status", "exit_code", "tests_passed",
                                              "error", "sandbox", "receipt_sha256", "candidate_sha256") if k in check}
            receipts.append(receipt)
            if not check["sandbox"]["completed"]:
                break
            if (check["source_changed_during_check"] or check["source_stamp"] != source_stamp(self.observed)
                    or check["sandbox"]["image"] != policy["image"]
                    or check["candidate_sha256"] != fingerprint(selected)
                    or check["sandbox"]["manifest_sha256"] != sandbox.manifest_digest(
                        policy, self.observed, overrides=selected)):
                raise UserError("Check receipt does not match the proposal inputs.")
        rows = criteria.evaluate({"criteria": conditions}, receipts, [], {}) if conditions else []
        passed = (len(receipts) == len(names) and all(c["status"] == "passed" for c in receipts)
                  and all(row["status"] == "passed" for row in rows))
        runtime.state.update(status="checks_passed" if passed else "checks_failed", finished=now())
        runtime.save()
        self.fresh()
        return {"checks": receipts, "criteria": rows, "checks_passed": passed}


def propose(root, cfg, args):
    if not args.goal.strip():
        raise UserError("Describe the intended change.")
    endpoint = proposal_model.validate_target(cfg, args.model)
    conditions = read_criteria(root, args.criteria) if args.criteria else None
    plan = Plan(root, cfg, args.config, args.workflow, args.write, conditions)
    if getattr(args, "plan", None):
        from .execution_plan import execute
        return execute(plan, args, endpoint)
    instructions = plan.worker["instructions"]
    if plan.conditions:
        instructions += "\nCheck criteria " + json.dumps(plan.conditions, ensure_ascii=False)
    model_args = (plan.files, plan.writable, instructions)
    if args.prepare_only:
        prompt = proposal_model.build_prompt(plan.root, cfg, args.goal, *model_args)
        return plan.preview(args.model, endpoint, json.loads(prompt)["project_guidance"])

    ident = new_id()
    folder = state_dir(plan.root) / "proposals" / ident
    folder.mkdir(mode=0o700, parents=True)
    runtime = plan.start(folder, args.goal)
    with local_lock():
        edits, usage = proposal_model.plan_edits(plan.root, cfg, args.goal, args.model, *model_args,
                                                timeout=plan.remaining())
    plan.fresh()
    changed, writer = run_edits(plan, runtime, edits)
    return finish(plan, runtime, args, edits, changed, writer, usage)


def run_edits(plan, runtime, edits):
    folder = runtime.folder
    expected = proposal_patch.replay(plan.files, plan.writable, edits)
    writer_dir = folder / "writer"
    writer_dir.mkdir()
    writer = {}
    changed = sandbox.run_writer(plan.root, folder.name, plan.writer, plan.observed, writer_dir,
                                 min(plan.writer["timeout_seconds"], plan.remaining()),
                                 runtime.stop, writer, runtime.inspected_images, writable=plan.writable, edits=edits)
    if (changed != expected or not writer.get("completed")
            or writer.get("image") != plan.writer["sandbox"]["image"]
            or writer.get("manifest_sha256") != sandbox.manifest_digest(plan.writer["sandbox"], plan.observed)):
        raise UserError("Docker output disagrees with the independently replayed edits.")
    plan.fresh()
    return changed, writer


def finish(plan, runtime, args, edits, changed, writer, usage, **extra):
    folder = runtime.folder
    ident = folder.name
    patch = proposal_patch.make_patch(plan.files, changed)
    proposal_patch.check_patch(plan.root, patch)
    patch_file = folder / "candidate.patch"
    with patch_file.open("xb") as out:
        out.write(patch)
    result = asyncio.run(plan.check(runtime, changed))
    report = {"id": ident, "created": now(), "status": "proposed" if result["checks_passed"] else "checks_failed",
              "config": plan.path, "workflow": plan.name, "goal": args.goal, "model": args.model, "usage": usage,
              "conditions": plan.conditions, "write": plan.writable, "changed": sorted(changed), "base": plan.binding,
              "patch_sha256": digest(patch), "writer": writer, **result, **extra}
    write_json(folder / "proposal.json", dict(report, edits=edits))
    if result["checks_passed"]:
        report["approval_sha256"] = digest(_artifact(folder, "proposal.json", 8 * 1024 * 1024))
    return dict(report, patch=str(patch_file))


def verify_receipts(folder, checks):
    for saved in checks:
        if not re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{8}", saved["call_id"]):
            raise UserError("Invalid proposal receipt ID.")
        directory = folder / "loop" / "tools" / saved["call_id"]
        if any(is_link(p) for p in [folder, directory, directory.parent, directory.parent.parent]):
            raise UserError("Refusing linked proposal receipts.")
        receipt = json.loads(_artifact(directory, "result.json", 2 * 1024 * 1024))
        if (not isinstance(receipt, dict) or receipt.pop("receipt_sha256", None) != saved["receipt_sha256"]
                or fingerprint(receipt) != saved["receipt_sha256"]):
            raise UserError("A reviewed check receipt changed. Prepare a new proposal.")


def apply_proposal(root, cfg, ident, approval):
    """Only regenerated bytes from an explicitly approved, freshly rechecked proposal can reach Git."""
    if not re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{8}", ident) or not re.fullmatch("[0-9a-f]{64}", approval):
        raise UserError("Provide a proposal ID and the full approval SHA-256.")
    folder = state_dir(root) / "proposals" / ident
    if is_link(folder) or not folder.is_dir() or (folder / "applied.json").exists():
        raise UserError("Proposal unavailable or already applied.")
    raw = _artifact(folder, "proposal.json", 8 * 1024 * 1024)
    if digest(raw) != approval:
        raise UserError("Approval does not match the saved proposal.")
    report = json.loads(raw)
    if report.get("id") != ident or report.get("status") != "proposed" or report.get("checks_passed") is not True:
        raise UserError("Only a proposal with passing checks can be applied.")
    plan = Plan(root, cfg, report["config"], report["workflow"], report["write"], report["conditions"])
    if plan.binding != report["base"]:
        raise UserError("The reviewed checkout, guidance or configuration changed. Prepare a new proposal.")
    verify_receipts(folder, report["checks"])
    for step in report.get("steps", []):
        for attempt in step["history"]:
            if not re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{8}", attempt["folder"]):
                raise UserError("Invalid step attempt ID.")
            verify_receipts(folder / attempt["folder"], attempt["checks"])
    changed = proposal_patch.replay(plan.files, plan.writable, report["edits"])
    patch = proposal_patch.make_patch(plan.files, changed)
    if digest(patch) != report["patch_sha256"] or patch != _artifact(folder, "candidate.patch", 2 * 1024 * 1024):
        raise UserError("The proposed patch changed. Inspect it and create a new proposal.")
    proposal_patch.check_patch(plan.root, patch)
    attempt = folder / new_id()
    attempt.mkdir(mode=0o700)
    runtime = plan.start(attempt, report["goal"])
    result = asyncio.run(plan.check(runtime, changed))
    if not result["checks_passed"]:
        return dict(result, status="checks_failed", id=ident, folder=str(attempt))
    proposal_patch.check_patch(plan.root, patch, apply=True)
    applied = dict(result, id=ident, status="applied", changed=sorted(changed), applied=now(),
                   approval_sha256=approval, folder=str(attempt))
    try:
        write_json(folder / "applied.json", applied)
    except (OSError, UserError) as exc:
        raise UserError(f"Git applied the patch but saving the record failed. Inspect the checkout. {exc}") from exc
    return applied
