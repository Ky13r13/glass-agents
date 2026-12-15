"""Bounded, line-local repairs of a managed build plan."""
import json

from .common import UserError, write_text
from .evidence import CITATION_TYPES, CLAIMS, TEXT, claim_shape, iteration_evidence
from .project import redact, snapshot
from .task_contract import PLAN_MAX_CHARS


class PlanBlocked(UserError):
    """The worker cannot continue under the current plan."""


class ClarificationNeeded(UserError):
    """The planning lead needs an operator decision."""


PLAN_SCHEMA = claim_shape(plan={"type": "string", "minLength": 1, "maxLength": PLAN_MAX_CHARS, "pattern": r"\S"})
BLOCKER = claim_shape(step={"type": "integer", "minimum": 1, "maximum": PLAN_MAX_CHARS},
                      blocked={**TEXT, "pattern": r"\S"}, evidence={"anyOf": CITATION_TYPES})
BUILD_CLAIMS = {**CLAIMS, "items": {"anyOf": [*CLAIMS["items"]["anyOf"], BLOCKER]}}
BLOCK_INSTRUCTIONS = (
    'If a plan assumption fails, stop at the first blocked step. Return a claims array containing only '
    '{"step":N,"blocked":"the failed assumption","evidence":{...}}. Use the affected step number. '
    "Cite one Glass check_id or a finding, path and line. "
    "Include the step number and its instruction in every delegated brief. Summarize any partial work. "
    "If a peer reports blocked, finish your call so the planning lead can correct the plan."
)
REPAIR_OUTPUT = (
    "Return only the replacement instruction on one line for the supplied step. "
    "Preserve the operator requirements and build scope. "
    "If the evidence does not justify a correction or a decision is needed, return CLARIFY: and a question."
)


async def request_plan(runtime, task, output):
    response = await runtime.call_agent(runtime.workflow["planner"], task, schema=PLAN_SCHEMA,
                                        planning=True, plan_output=output)
    text = redact(response["plan"]).strip().replace("\r\n", "\n")
    if text.startswith("CLARIFY:"):
        raise ClarificationNeeded("Planner needs clarification. " + text[8:].strip())
    return text


def step_reports(blocker):
    return [blocker, *blocker.get("additional_reports", [])]


def queue_blocker(state, blocker):
    """Collect all reports for a step before spending its one correction."""
    if "active_blocker" not in state:
        state["active_blocker"] = blocker
        return True
    for step in [state["active_blocker"], *state.get("pending_blockers", [])]:
        if step["step"] != blocker["step"]:
            continue
        if any(r["assumption"] == blocker["assumption"] and r["evidence"] == blocker["evidence"]
               for r in step_reports(step)):
            return False
        step.setdefault("additional_reports", []).append(blocker)
        return True
    state.setdefault("pending_blockers", []).append(blocker)
    return True


def blocker_evidence(runtime, blocker, *, require_current=False):
    current = snapshot(runtime.root, runtime.cfg)
    evidence = []
    for report in step_reports(blocker):
        receipts = iteration_evidence(runtime, report, [], current)
        if require_current and (len(receipts) != 1 or receipts[0]["status"] not in {"source located", "passed", "failed"}):
            raise PlanBlocked("A current Glass check or inspectable source line is needed for: " + report["assumption"])
        evidence.extend(receipts)
    return evidence


async def repair_step(runtime, blocker):
    plan = runtime.state["plan"]
    lines = plan.split("\n")
    number = blocker["step"]
    if number > len(lines) or not lines[number - 1].strip():
        raise PlanBlocked(f"Worker cited an unavailable plan step ({number}): " + blocker["assumption"])
    original = lines[number - 1]
    changes = runtime.state.setdefault("plan_revisions", [])
    if any(change["line"] == number for change in changes):
        raise PlanBlocked(f"Corrected step {number} is still blocked: " + blocker["assumption"])
    detail = ""
    for report in step_reports(blocker):
        citation = report["evidence"][0]
        if "check_id" in citation:
            check = runtime.state["tool_results"][citation["check_id"]]
            detail += f"\nRecorded check output ({citation['check_id']}): " + json.dumps(
                check["error"] or check["result"], ensure_ascii=False)[:800]
    task = (f"Blocked step {number}: {original}\nBuild scope: {json.dumps(runtime.agent_spec(runtime.lead)['write_scope'])}"
            f"\nWorker report: {json.dumps(blocker, ensure_ascii=False)}" + detail)
    try:
        replacement = await request_plan(runtime, task, REPAIR_OUTPUT)
    except ClarificationNeeded as exc:
        raise PlanBlocked(str(exc)) from exc
    if len(replacement.splitlines()) != 1 or replacement == original.strip():
        raise PlanBlocked(f"Planning lead did not supply a changed, single-line instruction for step {number}.")
    lines[number - 1] = replacement
    revised = "\n".join(lines)
    if len(revised) > PLAN_MAX_CHARS:
        raise PlanBlocked(f"Corrected plan has {len(revised)} characters. The limit is {PLAN_MAX_CHARS}.")
    check_blocker(runtime, blocker)
    change = {"line": number, "before": original, "after": replacement, **blocker}
    write_text(runtime.loop_folder / "plan.md", revised)
    changes.append(change)
    runtime.state["plan"] = revised
    del runtime.state["active_blocker"]
    runtime.emit("plan.revised", runtime.workflow["planner"], **change)
    if runtime.state.get("pending_blockers"):
        runtime.state["active_blocker"] = runtime.state["pending_blockers"].pop(0)
        if not runtime.state["pending_blockers"]:
            del runtime.state["pending_blockers"]
    runtime.save()


def check_blocker(runtime, blocker):
    blocker_evidence(runtime, blocker, require_current=True)


async def build(runtime, actor, task):
    if not runtime.workflow.get("planner"):
        return await runtime.call_agent(actor, task)
    assignment = task
    while True:
        runtime.budget()
        runtime.build_active = True
        try:
            result = await runtime.call_agent(actor, assignment)
        finally:
            runtime.build_active = False
        blocker = runtime.state.get("active_blocker")
        if blocker is None:
            return result
        if runtime.state["integrity_failure"]:
            raise UserError(runtime.state.get("integrity_error") or "Source-scope integrity check failed.")
        while blocker is not None:
            runtime.budget()
            check_blocker(runtime, blocker)
            await repair_step(runtime, blocker)
            blocker = runtime.state.get("active_blocker")
        assignment = (task + "\nResume from the current workspace using the corrected plan. Inspect partial work "
                      "before repeating it. Worker’s prior account: " + result["summary"][:800])
