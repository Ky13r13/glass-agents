"""Match an operator's criteria to evidence from one controller iteration."""
from __future__ import annotations

import re

from .project import redact
from .requirements import IDENTIFIER


def proposals(plan, criteria, tools):
    """An optional plan annotation can suggest a tool. It cannot select or execute one."""
    ids = {row["id"] for row in criteria}
    pattern = rf"\[({IDENTIFIER.pattern})\s*->\s*({IDENTIFIER.pattern})\]"
    return {key: tool for key, tool in re.findall(pattern, plan) if key in ids and tool in tools}


def _command(row, checks):
    matches = [c for c in checks if "check" not in row or c["tool"] == row["check"]]
    result = {"check_ids": [c["call_id"] for c in matches if c.get("call_id")]}
    if "check" in row:
        result["tool"] = row["check"]
    if not matches:
        return dict(result, status="missing", reason="No required check was recorded.")
    for check in matches:
        if check["status"] != "passed":
            return dict(result, status=check["status"], reason=f"Required check {check['tool']} is {check['status']}.")
    if row.get("require_tests"):
        counts = [c.get("tests_passed") for c in matches]
        if any(type(n) is not int or n < 0 for n in counts):
            return dict(result, status="missing", reason="No reliable count of passing tests was reported.")
        # If a command was required twice, both invocations must have exercised tests.
        result["tests_passed"] = min(counts)
        if not result["tests_passed"]:
            return dict(result, status="failed", reason="The command reported zero passing tests.")
    return dict(result, status="passed")


def _source(row, evidence, files):
    path = row["source"]
    candidates = [e for e in evidence if e.get("criterion_id") == row["id"] and e.get("path") == path]
    for item in candidates:
        if (item.get("status") == "source located" and item.get("sha256")
                and item["sha256"] == files.get(path) and type(item.get("line")) is int and item["line"] > 0):
            return {"status": "inspect", "path": path, "line": item["line"], "sha256": item["sha256"],
                    "excerpt": redact(item["excerpt"]), "finding": redact(item["finding"]),
                    "reason": "Inspect the cited source for relevance."}
    if any(c.get("status") == "stale" or c.get("status") == "source located" and c.get("sha256") != files.get(path)
           for c in candidates):
        return {"status": "stale", "path": path, "reason": "The cited file changed."}
    return {"status": "missing", "path": path, "reason": "No matching source line was located for this criterion."}


def evaluate(brief, checks, evidence, files, *, decisions=None, suggestions=None, stale=False):
    """Only the operator selects the evidence type. Preserve missing rows and failed receipts."""
    if not brief:
        return []
    criteria = brief.get("criteria") or [{"id": "AC-1", "text": brief["acceptance"]}]
    results = []
    for row in criteria:
        key = row["id"]
        if "human" in row:
            kind = "human"
            decision = (decisions or {}).get(key)
            if decision:
                result = {"status": decision["decision"], "decision_id": decision["id"], "note": redact(decision["note"])}
            else:
                result = {"status": "pending", "reason": "An operator decision is required."}
        elif "source" in row:
            kind = "source"
            result = _source(row, evidence, files)
        else:
            kind = "check" if "check" in row else "workflow"
            result = _command(row, checks)
            if kind == "workflow" and result["status"] == "passed":
                result["status"] = "inspect"
                result["reason"] = "Free-text brief. Inspect coverage of the full condition."
        result.update(id=key, text=redact(row["text"]), kind=kind)
        if key in (suggestions or {}):
            result["proposal"] = suggestions[key]
        if stale and result["status"] in {"passed", "inspect", "approved", "rejected", "pending"}:
            result.update(status="stale", reason="The checkout or workflow definition changed.")
        results.append(result)
    return results


def report_lines(rows, run_id=None):
    """Keep all criteria in the handoff, even when older command logs are collapsed."""
    lines = []
    for row in rows:
        details = [f"{row['id']} [{row['status']}] " + " ".join(row["text"].splitlines())]
        if row.get("tool"):
            details.append(row["tool"])
        for ident in row.get("check_ids", []):
            if run_id and all(re.fullmatch(r"[A-Za-z0-9_-]+", value) for value in (run_id, ident)):
                details.append(f"[{ident}](runs/{run_id}/loop/tools/{ident}/result.json)")
            else:
                details.append(ident)
        if "tests_passed" in row:
            n = row["tests_passed"]
            details.append(f"{n} test passed" if n == 1 else f"{n} tests passed")
        if "path" in row:
            details.append(row["path"] + (f":{row['line']}" if "line" in row else ""))
        if "decision_id" in row:
            details.append("Decision " + row["decision_id"])
        for key in ("finding", "note", "reason"):
            if row.get(key):
                details.append(" ".join(row[key].splitlines()))
        if row.get("proposal"):
            details.append("Planner suggested " + row["proposal"])
        lines.append("- " + " · ".join(details))
    return lines
