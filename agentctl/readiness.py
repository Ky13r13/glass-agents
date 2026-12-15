"""Evaluate a recorded handoff against a fresh project snapshot, without executing work."""
from __future__ import annotations

import json

from .common import UserError
from .project import changed_since, redact
from .requirements import format_requirements, validate_requirements


def _check_status(check, fingerprint):
    if check is None:
        return "missing"
    if check.get("exit_code") != 0 or check.get("contract_passed") is not True:
        return "failed"
    if (not fingerprint or check.get("fingerprint") != fingerprint
            or check.get("source_changed_during_check") is not False):
        return "stale"
    return "passed"


def _required_checks(tools, ids, receipts, fingerprint):
    """Match by invocation, not argv. A workflow can require the same tool twice."""
    by_id = {}
    for receipt in receipts:
        if receipt.get("origin") == "managed_workflow":
            ident = receipt.get("call_id")
            if ident:
                # Even identical duplicate receipts make the match ambiguous.
                by_id[ident] = receipt if ident not in by_id else None
    for i, tool in enumerate(tools):
        ident = ids[i] if i < len(ids) else None
        check = by_id.pop(ident, None)
        if check and check.get("tool") != tool:
            check = None
        yield {"tool": tool, "call_id": ident, "status": _check_status(check, fingerprint)}


def assess(record, current):
    """A point-in-time review recommendation, never authorization to merge or deploy."""
    reasons = []
    policy = record.get("review_policy") or {}
    review = record.get("final_review") or {}
    after = record.get("after") or {}
    fingerprint = current.get("fingerprint")
    if record.get("workflow_type") != "feedback" or record.get("backend") != "claude-sdk":
        reasons.append("Use a planned feedback workflow with an independent reviewer.")
    if record.get("loop_demo"):
        reasons.append("Demo results cannot qualify as engineering work.")
    if record.get("status") != "completed" or record.get("loop_outcome") != "accepted":
        reasons.append("The run needs a completed execution and an accepted feedback outcome.")
    try:
        brief = validate_requirements(record.get("requirements"))
    except UserError:
        brief = {}
        reasons.append("Supply a deliverable, scope boundary and acceptance condition when starting a planned run.")

    if not policy:
        reasons.append("No saved review policy. Start a new run with this version of Glass.")
    if (not policy.get("reviewer") or review.get("reviewer") != policy["reviewer"]
            or review.get("decision") != "accept" or review.get("accepted") is not True
            or review.get("checks_pass") is not True or not record.get("loop_iteration")
            or review.get("iteration") != record["loop_iteration"]):
        reasons.append("The final iteration needs a recorded acceptance from the configured reviewer.")

    if after.get("observed_omitted") or current.get("observed_omitted"):
        reasons.append("The workspace exceeded the observation limit. Reduce the file set and run again.")
    if not fingerprint or after.get("fingerprint") != fingerprint:
        reasons.append("The final source snapshot is missing or stale. Run the workflow on the current source.")
    elif "protected" not in after or after["protected"] != current.get("protected"):
        reasons.append("Protected configuration changed or was not recorded. Review access and run again.")
    else:
        delta = changed_since(after, current)
        if any(delta[k] for k in ("added", "changed", "removed")):
            reasons.append("Observed project files changed after review. Inspect the changes and run again.")

    tools = policy.get("required_checks") or []
    ids = review.get("check_ids") or []
    receipts = record.get("checks", [])
    if not tools:
        reasons.append("Configure at least one required project check for this workflow.")
    if len(ids) != len(tools):
        reasons.append("The final review does not account for every required check.")
    checks = list(_required_checks(tools, ids, receipts, fingerprint))
    for check in checks:
        if check["status"] != "passed":
            reasons.append(f"Required check {check['tool']} is {check['status']}. Inspect the run and repeat the workflow.")

    # Manual verification can reveal a regression after acceptance. It cannot
    # substitute for controller checks or change which attempt the reviewer saw.
    manual = {json.dumps(c["argv"]): c for c in receipts if not c.get("origin") and c.get("argv")}
    if any(c.get("exit_code") != 0 or c.get("source_changed_during_check") is not False
           or c.get("fingerprint") != fingerprint for c in manual.values()):
        reasons.append("An explicit verification failed or is stale. Rerun it on the current source.")

    return {
        "version": 1, "run_id": record["id"], "ready": not reasons, "reasons": reasons,
        "objective": redact(record.get("objective") or record.get("goal", "")),
        "requirements": {k: redact(v) for k, v in brief.items()},
        "status": record.get("status"), "outcome": record.get("loop_outcome"),
        "review": {key: review.get(key) for key in ("reviewer", "decision", "iteration")},
        "checks": checks, "source_fingerprint": fingerprint,
    }


def format_report(report):
    verdict = "Ready for human review" if report["ready"] else "Not ready for human review"
    lines = [f"{verdict} ({report['run_id']})", report["objective"]]
    if report["requirements"]:
        lines.append(format_requirements(report["requirements"]))
    review = report["review"]
    if review["reviewer"]:
        lines.append(f"Review {review['iteration']} by {review['reviewer']}: {review['decision']}")
    lines.extend(f"- {c['tool']}: {c['status']} ({c['call_id'] or 'no receipt'})" for c in report["checks"])
    lines.extend(f"- {reason}" for reason in report["reasons"])
    lines.append("Review the diff and acceptance condition before merging. Checks cover only their tested behavior.")
    return "\n".join(lines)
