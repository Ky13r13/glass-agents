"""Project-local planning hints. No prior result is evidence for a new run."""
from .recovery import fingerprint


def _keys(record):
    if record.get("workflow_type") != "feedback" or record.get("loop_demo"):
        return
    scope = [record["root"], record["agent_workflow"], record["frozen_agents_sha256"]]
    for row in record["requirements"]["criteria"]:
        if "check" in row:
            yield row["id"], fingerprint([scope, row])


def remember(db, record):
    """Index once per operation, including recovered runs that reached a final review."""
    review = record.get("final_review") or {}
    if (record.get("status") not in {"completed", "blocked"} or not review.get("check_statuses")
            or review.get("iteration") != record.get("loop_iteration")
            or review.get("brief_sha256") != fingerprint(record["requirements"])):
        return
    for ident, key in _keys(record):
        status = review["check_statuses"].get(ident)
        if status in {"passed", "failed", "missing", "stale"}:
            db.execute("INSERT OR IGNORE INTO criterion_history VALUES (?, ?, ?, ?)",
                       (record["id"], key, record["finished"], status))


def planning_hint(store, record):
    """Read at most three indexed outcomes per selected check, never a past transcript."""
    issues = []
    with store.connect() as db:
        for ident, key in _keys(record):
            recent = db.execute("SELECT status FROM criterion_history WHERE criterion=? AND run_id!=? "
                                "ORDER BY finished DESC, rowid DESC LIMIT 3", (key, record["id"])).fetchall()
            misses = sum(status in {"failed", "stale", "missing"} for status, in recent)
            if misses:
                issues.append((misses, len(recent), ident))
    if not issues:
        return ""
    details = [f"{ident} ({count}/{total})" for count, total, ident in sorted(issues, reverse=True)[:5]]
    return ("Planning hint only. Recheck every criterion on this checkout. "
            "Checks without passing evidence in recent reviews " + ", ".join(details) + ".")
