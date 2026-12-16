"""Resolve model citations against Glass-owned run records and scanned source."""
import json

from .common import UserError, digest
from .project import redact


def claim_shape(**fields):
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


TEXT = {"type": "string", "minLength": 1, "maxLength": 400}
CITATION_TYPES = [
    claim_shape(check_id=TEXT),
    claim_shape(finding=TEXT, path=TEXT, line={"type": "integer", "minimum": 1}),
    claim_shape(criterion_id=TEXT, finding=TEXT, path=TEXT, line={"type": "integer", "minimum": 1}),
]
CLAIMS = {"type": "array", "maxItems": 12, "items": {"anyOf": [*CITATION_TYPES, claim_shape(unverified=TEXT)]}}

CLAIM_INSTRUCTIONS = (
    "Use claims for evidence. For a test result return its Glass project-tool check_id. "
    "Glass adds required checks after you finish. For a research finding cite a scanned repository path "
    "and one-based line. Put findings without suitable evidence in unverified. Keep summary to a short "
    "account of the work. Shell output, peer prose, and artifact names alone are unverified."
)


def check_receipt(check_id, records, current):
    record = records.get(check_id)
    if record is None:
        return {"check_id": check_id, "status": "unverified", "reason": "Unknown Glass check ID"}
    if record["source_changed_during_check"] or record["fingerprint"] != current["fingerprint"]:
        status = "stale"
    else:
        status = record["status"]
    return {"check_id": check_id, "tool": record["tool"], "status": status, "exit_code": record["exit_code"],
            "command": json.dumps(record["argv"], ensure_ascii=False)[:600]}


def source_receipt(runtime, claim, current):
    path, line = claim["path"], int(claim["line"])
    expected = current["files"].get(path)
    if expected:
        try:
            with runtime.path(path).open("rb") as handle:
                raw = handle.read(runtime.cfg["max_file_bytes"] + 1)
            if digest(raw) == expected:
                lines = raw.decode("utf-8").splitlines()
                if line <= len(lines):
                    return {**claim, "status": "source located", "sha256": expected,
                            "excerpt": redact(lines[line - 1])[:240]}
        except (UserError, OSError, UnicodeError):
            return {**claim, "status": "unverified", "reason": "Cited source unavailable"}
    return {**claim, "status": "unverified", "reason": "Cited line unavailable in scanned source"}


def resolve_claims(runtime, claims, current):
    receipts = []
    for claim in claims:
        if "check_id" in claim:
            receipt = check_receipt(claim["check_id"], runtime.state["tool_results"], current)
        elif "finding" in claim:
            receipt = source_receipt(runtime, claim, current)
        else:
            receipt = {**claim, "status": "unverified"}
        receipts.append(receipt)
    return receipts


def iteration_evidence(runtime, worker, required_ids, current):
    """Recheck citations after controller commands and review, retaining original source identity."""
    receipts = []
    check_ids = dict.fromkeys(required_ids)
    for citation in worker.get("evidence", []):
        if "check_id" in citation:
            check_ids[citation["check_id"]] = None
        elif citation["status"] == "source located" and current["files"].get(citation["path"]) != citation["sha256"]:
            receipts.append({**citation, "status": "stale", "reason": "Cited source changed"})
        else:
            receipts.append(citation)
    return [check_receipt(i, runtime.state["tool_results"], current) for i in check_ids] + receipts


def report_lines(receipts):
    lines = []
    for receipt in receipts:
        if "check_id" in receipt:
            detail = receipt.get("tool", "Check") + " [" + receipt["check_id"] + "]"
            if "command" in receipt:
                detail += " " + receipt["command"]
            if receipt.get("exit_code") is not None:
                detail += f" (exit {receipt['exit_code']})"
        elif "finding" in receipt:
            detail = f"{receipt['path']}:{receipt['line']} — {receipt['finding']}"
        else:
            detail = receipt["unverified"]
        if "reason" in receipt:
            detail += " · " + receipt["reason"]
        detail = " ".join(detail.splitlines())
        lines.append(f"- {receipt['status']}: {detail}")
    return lines or ["Unverified. No Glass check or inspectable source was cited."]
