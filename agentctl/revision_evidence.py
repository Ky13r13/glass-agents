"""Compact retry context for a structured brief. Full receipts stay in tool_results."""
import json
import re

from .project import redact
from .recovery import fingerprint, source_stamp


LIMIT = 4_000
_FAILURE = re.compile(r"\b(?:assertionerror|error|fail(?:ed|ure)?|expected|exception)\b", re.I)
_ABSOLUTE_PATH = re.compile(r"""(?<![\w.])(?:[A-Za-z]:[\\/]|/|\\\\)[^\s"']+""")


def _short(value, size):
    text = _ABSOLUTE_PATH.sub("[path]", " ".join(redact(value).split()))
    return text if len(text) <= size else text[:size - 1] + "…"


def _failure_excerpt(check):
    # Only expose diagnostics. Structured results can contain unrelated data.
    text = check.get("error") or check.get("result")
    if isinstance(text, dict):
        text = next((text[k] for k in ("error", "message", "failure", "detail", "summary")
                     if isinstance(text.get(k), str) and text[k]), None)
    if not isinstance(text, str):
        return ""
    if check.get("folder"):
        text = text.replace(check["folder"], "[path]")
    lines = [line for line in redact(text).splitlines() if line.strip()]
    for line in lines:
        match = _FAILURE.search(line)
        if match:
            # Keep the failure itself when a runner prints a long progress prefix.
            return line[max(0, match.start() - 80):]
    return lines[-1] if lines else ""


def failure_key(checks, unmet, current):
    """Exclude per-invocation IDs and timing. Changed inputs or diagnostics allow a new attempt."""
    if not unmet:
        return None
    problems = [(row["id"], row["status"], row["reason"]) for row in unmet]
    outcomes = [(c["tool"], c["status"], c["exit_code"], c.get("tests_passed"), _failure_excerpt(c)
                 if c["status"] == "failed" else None) for c in checks]
    return fingerprint([source_stamp(current), problems, outcomes])


def revision_evidence(checks, unmet):
    """Keep all 12 criterion IDs first, then prioritize receipts over excerpts."""
    lines = []
    if unmet:
        lines.append("Unmet criteria")
        for row in unmet:
            reason = _short(row.get("reason") or row["status"], 100)
            if row.get("tool") and row["tool"] not in reason.split():
                reason = f"{row['tool']} · {reason}"
            lines.append(f"- {row['id']} · {reason}")
    if not checks:
        return "\n".join(lines)

    linked = {ident for row in unmet for ident in row.get("check_ids", [])}

    def priority(check):
        # An exit-zero command can still lack evidence that any tests passed.
        related = check["call_id"] in linked
        failed = check["status"] != "passed" or check.get("source_changed_during_check")
        if related and (failed or not check.get("tests_passed")):
            return 0 if failed else 1
        return 2 if failed else 3 if related else 4

    lines.append("Required checks")
    lookup = "Use get_tool_result(call_id) for full receipts."
    more = "More checks in list_tool_results. "
    remaining = LIMIT - len("\n".join(lines)) - len(lookup) - len(more) - 1
    failures = []
    for check in sorted(checks, key=priority):
        status = "stale" if check.get("source_changed_during_check") else check["status"]
        code = check.get("exit_code")
        line = f"- {check['tool']} [{check['call_id']}] {status} exit={code if code is not None else 'unknown'}"
        if "tests_passed" in check:
            line += f" tests_passed={check['tests_passed']}"
        # Leave space for a useful diagnostic even with hundreds of receipts.
        if len(line) + 1 > remaining - (350 if failures else 0):
            lookup = more + lookup
            break
        if check["status"] == "failed":
            failures.append((len(lines), check))
        lines.append(line)
        remaining -= len(line) + 1

    for index, check in failures:
        if remaining < 40:
            break
        text = _failure_excerpt(check)
        if text:
            excerpt = " · " + json.dumps(_short(text, min(300, remaining - 5)), ensure_ascii=False)
            if len(excerpt) <= remaining:
                lines[index] += excerpt
                remaining -= len(excerpt)
    return "\n".join([*lines, lookup])
