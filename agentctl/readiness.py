"""Evaluate a recorded handoff against a fresh project snapshot, without executing work."""
from __future__ import annotations

import json
from pathlib import Path
import re

from . import criteria
from .agent_config import config_path
from .common import Store, UserError, digest, new_id, now, read_text, state_dir
from .project import changed_since, redact
from .recovery import fingerprint as signature, source_stamp
from .requirements import format_requirements, validate_requirements
from .trust import require_trust


def _check_status(check, fingerprint):
    if check is None:
        return "missing"
    if check.get("exit_code") != 0 or check.get("contract_passed") is not True:
        return "failed"
    if (not fingerprint or check.get("fingerprint") != fingerprint
            or check.get("source_changed_during_check") is not False):
        return "stale"
    return "passed"


def _definitions(record):
    """Read only the operator's original definitions and the exact frozen workflow."""
    root = Path(record["root"])
    folder = state_dir(root) / "runs" / record["id"]
    if Path(record["folder"]) != folder:
        raise UserError("The run folder moved.")
    source = config_path(root, record["agents_config_source"])
    frozen = config_path(root, folder / "agents-config.json")
    raw = read_text(frozen)
    if digest(raw) != record["frozen_agents_sha256"] or digest(read_text(source)) != record["agents_config_sha256"]:
        raise UserError("The check definitions changed.")
    config = json.loads(raw)
    workflow = config["workflows"][record["agent_workflow"]]
    if (workflow["required_checks"] != record["review_policy"]["required_checks"]
            or workflow["reviewer"] != record["review_policy"]["reviewer"]):
        raise UserError("The review policy changed.")
    require_trust(root, config)
    return {name: config["tools"][name] for name in workflow["required_checks"]}


def _receipt_matches(record, receipt):
    ident = receipt["call_id"]
    if not isinstance(ident, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", ident):
        return False
    try:
        folder = Path(record["folder"]) / "loop" / "tools" / ident
        path = config_path(Path(record["root"]), folder / "result.json")
        if not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
            return False
        saved = json.loads(read_text(path))
        return (isinstance(saved, dict) and saved.pop("receipt_sha256", None) == receipt.get("receipt_sha256")
                and signature(saved) == receipt.get("receipt_sha256") and saved.get("actor") == "controller"
                and saved.get("status") == "passed" and saved.get("folder") == str(folder)
                and all(saved.get(k) == receipt.get(k) for k in (
                    "call_id", "tool", "tool_sha256", "argv", "exit_code", "source_changed_during_check",
                    "fingerprint", "source_stamp", "tests_passed", "sandbox")))
    except (OSError, UserError, ValueError):
        return False


def _required_checks(tools, ids, receipts, fingerprint, *, record, definitions, stamp):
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
        status = _check_status(check, fingerprint)
        if status == "passed" and stamp is not None:
            from .sandbox import matches
            definition = (definitions or {}).get(tool)
            if (check.get("source_stamp") != stamp or not definition
                    or check.get("tool_sha256") != signature(definition)
                    or not matches(check.get("sandbox"), definition.get("sandbox"), record.get("after"))):
                status = "stale"
            elif not _receipt_matches(record, check):
                status = "missing"
        yield {"tool": tool, "call_id": ident, "status": status,
               **({"sandbox": check["sandbox"]} if check and check.get("sandbox") else {}),
               "tests_passed": check.get("tests_passed") if check else None}


def _binding(record, decision):
    return signature([record["id"], record["requirements"], record["final_review"], record["frozen_agents_sha256"],
                      source_stamp(record["after"]), {k: v for k, v in decision.items() if k != "binding"}])


def _decisions(record):
    decisions, seen = {}, set()
    previous = None
    for entry in record.get("criterion_decisions", []):
        if (not isinstance(entry, dict) or not entry.get("id") or entry["id"] in seen
                or entry.get("decision") not in ("approved", "rejected")
                or entry.get("previous") != previous
                or entry.get("binding") != _binding(record, entry)):
            raise UserError("A human decision no longer matches this run. Inspect the decision history.")
        previous = entry["binding"]
        seen.add(entry["id"])
        decisions[entry["criterion_id"]] = entry
    if previous != record.get("last_decision_binding"):
        raise UserError("The decision history is incomplete. Inspect the run.")
    return decisions


def _redact_brief(brief):
    result = {k: redact(v) for k, v in brief.items() if k != "criteria"}
    if "criteria" in brief:
        result["criteria"] = [dict(row, text=redact(row["text"])) for row in brief["criteria"]]
    return result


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

    before_freshness = len(reasons)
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

    definitions = stamp = None
    structured = "criteria" in brief
    if structured or (record.get("agents_config_source") and brief):
        try:
            definitions = _definitions(record)
        except (UserError, OSError, ValueError, TypeError, KeyError):
            reasons.append("The check definitions, review policy or command approval changed or cannot be confirmed.")
    if structured or any("sandbox" in spec for spec in (definitions or {}).values()):
        try:
            stamp = source_stamp(current)
            reviewed = source_stamp(after)
        except (KeyError, TypeError):
            reviewed = None
        if not reviewed or reviewed != stamp:
            reasons.append("The checkout no longer matches the reviewed commit and files.")
    if (structured or review.get("brief_sha256")) and review.get("brief_sha256") != signature(brief):
        reasons.append("The final review does not match the operator's criteria.")
    stale = len(reasons) != before_freshness
    tools = policy.get("required_checks") or []
    ids = review.get("check_ids") or []
    receipts = record.get("checks", [])
    if not tools:
        reasons.append("Configure at least one required project check for this workflow.")
    if len(ids) != len(tools):
        reasons.append("The final review does not account for every required check.")
    checks = list(_required_checks(tools, ids, receipts, fingerprint, record=record, definitions=definitions, stamp=stamp))
    for check in checks:
        if check["status"] != "passed":
            reasons.append(f"Required check {check['tool']} is {check['status']}. Inspect the run and repeat the workflow.")

    # Manual verification can reveal a regression after acceptance. It cannot
    # substitute for controller checks or change which attempt the reviewer saw.
    manual = {json.dumps(c["argv"]): c for c in receipts if not c.get("origin") and c.get("argv")}
    if any(c.get("exit_code") != 0 or c.get("source_changed_during_check") is not False
           or c.get("fingerprint") != fingerprint for c in manual.values()):
        reasons.append("An explicit verification failed or is stale. Rerun it on the current source.")

    decisions = {}
    if structured and after and (record.get("criterion_decisions") or record.get("last_decision_binding")):
        try:
            decisions = _decisions(record)
        except (UserError, KeyError, TypeError):
            reasons.append("The decision history is invalid or belongs to another run.")
            stale = True
    rows = criteria.evaluate(brief, checks, record.get("evidence", []), current.get("files", {}),
                             decisions=decisions, suggestions=review.get("proposals"), stale=stale)
    for row in rows:
        if row["status"] not in {"passed", "inspect", "approved"}:
            reasons.append(f"{row['id']} is {row['status']}. " + (row.get("reason") or row.get("note", "")))
    return {
        "version": 1, "run_id": record["id"], "ready": not reasons, "reasons": reasons,
        "objective": redact(record.get("objective") or record.get("goal", "")),
        "requirements": _redact_brief(brief), "criteria": rows,
        "status": record.get("status"), "outcome": record.get("loop_outcome"),
        "review": {key: review.get(key) for key in ("reviewer", "decision", "iteration")},
        "checks": [{k: c[k] for k in ("tool", "call_id", "status", "sandbox") if k in c} for c in checks],
        "source_fingerprint": fingerprint,
    }


def format_report(report):
    verdict = "Ready for human review" if report["ready"] else "Not ready for human review"
    lines = [f"{verdict} ({report['run_id']})", report["objective"]]
    if report["requirements"]:
        lines.append(format_requirements({k: v for k, v in report["requirements"].items() if k != "criteria"}))
    lines.extend(criteria.report_lines(report["criteria"]))
    review = report["review"]
    if review["reviewer"]:
        lines.append(f"Review {review['iteration']} by {review['reviewer']}: {review['decision']}")
    for check in report["checks"]:
        target = " · Docker " + check["sandbox"]["image"] if check.get("sandbox") else ""
        lines.append(f"- {check['tool']}: {check['status']} ({check['call_id'] or 'no receipt'})" + target)
    lines.extend(f"- {reason}" for reason in report["reasons"])
    lines.append("Review the diff and acceptance condition before merging. Checks cover only their tested behavior.")
    return "\n".join(lines)


def decide(root, cfg, run_id, criterion_id, approve, note):
    """Record an explicit operator decision while the caller holds the project lock."""
    from .project import snapshot
    from .runner import checkpoint
    if not 1 <= len(note.strip()) <= 800:
        raise UserError("Provide a decision note of 1–800 characters.")
    store = Store(root)
    record = store.get(run_id)
    current = snapshot(root, cfg)
    report = assess(record, current)
    row = next((c for c in report["criteria"] if c["id"] == criterion_id), None)
    if not row or row["kind"] != "human":
        raise UserError("Choose a human criterion from this run's readiness report.")
    review = record.get("final_review") or {}
    if (record["status"] != "completed" or record.get("loop_outcome") != "accepted"
            or record.get("loop_demo") or not review.get("accepted") or row["status"] == "stale"
            or review.get("brief_sha256") != signature(record["requirements"])):
        raise UserError("A human decision requires a current, accepted feedback run with an unchanged brief.")
    _definitions(record)
    _decisions(record)
    decision = {"id": new_id(), "created": now(), "criterion_id": criterion_id,
                "previous": record.get("last_decision_binding"),
                "decision": "approved" if approve else "rejected", "note": redact(note.strip())}
    decision["binding"] = _binding(record, decision)
    record.setdefault("criterion_decisions", []).append(decision)
    record["last_decision_binding"] = decision["binding"]
    store.save(record)
    handoff = state_dir(root) / "handoff.json"
    try:
        if handoff.is_file():
            previous = json.loads(read_text(handoff))
            if not isinstance(previous, dict):
                raise ValueError("Invalid handoff.")
            if previous.get("run_id") == run_id:
                checkpoint(root, cfg, record, previous.get("note", ""), previous.get("next_action", ""))
    except (OSError, UserError, ValueError, TypeError):
        return dict(decision, warning="Decision saved. The handoff could not be refreshed.")
    return decision
