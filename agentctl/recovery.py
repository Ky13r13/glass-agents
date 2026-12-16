"""Durable boundaries for the exclusive, single-checkout feedback controller."""
from __future__ import annotations

import contextlib
import json
from pathlib import Path
import time

from .common import Store, UserError, digest, is_link, lock, read_text, state_dir
from .project import guidance_sources, snapshot
from .trust import require_trust


def fingerprint(value):
    return digest(json.dumps(value, sort_keys=True, separators=(",", ":")))


def source_stamp(observed):
    return fingerprint([observed["files"], observed["observed"], observed["protected"],
                        observed["git"]["commit"], observed["git"]["branch"], observed.get("observed_omitted")])


def definition(record, cfg):
    keys = ("id", "root", "folder", "backend", "permission", "write_scope", "goal", "requirements",
            "agent_workflow", "workflow_type", "review_policy", "agents_config_source", "agents_config_sha256",
            "frozen_agents_sha256", "manifest", "before", "loop_demo", "model")
    return fingerprint([cfg, {k: record.get(k) for k in keys}])


class Journal:
    """One atomic cursor per operation, independent of the launcher's pipe/event writes."""

    def __init__(self, store, ident, attempt, data):
        self.store, self.ident, self.attempt, self.data = store, ident, attempt, data

    @classmethod
    def start(cls, root, cfg, record, timeout, observed):
        started = time.time()
        data = {"version": 1, "phase": "prepare", "in_flight": False, "state": {}, "cursor": {},
                "started": started, "expires": started + timeout, "source": source_stamp(observed),
                "definition": definition(record, cfg), "transitions": []}
        journal = cls(Store(root), record["id"], 1, data)
        record.update(operation_id=record["id"], attempt=1)
        journal.save(initial_record=record)
        return journal

    @classmethod
    def load(cls, root, ident):
        store = Store(root)
        with store.connect() as db:
            row = db.execute("SELECT attempt, data, access_changed FROM feedback_journal WHERE id=?", (ident,)).fetchone()
        if not row:
            raise UserError("No recovery journal exists for this run.")
        data = json.loads(row[1])
        if data.get("version") != 1:
            raise UserError("Unsupported recovery journal version.")
        if row[2]:
            data["access_changed"] = True
        return cls(store, ident, row[0], data)

    @staticmethod
    def mark_access_change(root, ident):
        # Separate column so a concurrent worker checkpoint cannot drop this
        # marker. Never persist the dashboard's live access token.
        with Store(root).connect() as db:
            result = db.execute("UPDATE feedback_journal SET access_changed=1 WHERE id=?", (ident,))
            if not result.rowcount:
                raise UserError("Wait for the feedback controller to start before changing access.")

    def save(self, *, initial_record=None, claim=False):
        attempt = self.attempt + int(claim)
        self.data["transitions"].append([time.time(), attempt, self.data["phase"], self.data["in_flight"]])
        values = (attempt, json.dumps(self.data), self.ident)
        with self.store.connect() as db:
            if initial_record is not None:
                # A launcher crash must leave either a prepared task or both
                # a running task and a recoverable pre-dispatch boundary.
                result = db.execute("INSERT OR IGNORE INTO feedback_journal (attempt,data,id) VALUES (?,?,?)", values)
                db.execute("UPDATE runs SET data=? WHERE id=?", (json.dumps(initial_record), self.ident))
            else:
                result = db.execute("UPDATE feedback_journal SET attempt=?, data=? WHERE id=? AND attempt=?",
                                    (*values, self.attempt))
            if result.rowcount != 1:
                raise UserError("Another attempt already owns this operation.")
        self.attempt = attempt

    def ready(self, phase, state, cursor, observed):
        from .agent_runtime import clean
        self.data.update(phase=phase, state=clean(state), cursor=clean(cursor), source=source_stamp(observed),
                         in_flight=False)
        self.save()

    def dispatch(self, phase):
        if self.data["phase"] != phase or self.data["in_flight"]:
            raise UserError("Unexpected feedback action. Inspect the recovery journal.")
        self.data["in_flight"] = True
        self.save()

    def remaining(self):
        return max(0, self.data["expires"] - time.time())


def _receipts(record, data, spec, current, tools):
    """A log line alone cannot replace a durable controller receipt."""
    from .agent_runtime import clean
    from .sandbox import matches
    ids = data["cursor"].get("checks", [])
    required = spec["required_checks"]
    if data["phase"] in {"review", "finish"} and len(ids) != len(required):
        raise UserError("Missing required check receipts.")
    if len(ids) != len(set(ids)) or len(ids) > len(required):
        raise UserError("Invalid required check sequence.")
    for ident, tool in zip(ids, required):
        item = data["state"]["tool_results"].get(ident)
        folder = Path(record["folder"]) / "loop" / "tools" / ident
        path = folder / "result.json"
        if (not item or item.get("actor") != "controller" or item.get("tool") != tool
                or item.get("call_id") != ident or item.get("folder") != str(folder)
                or item.get("status") not in {"passed", "failed"} or type(item.get("exit_code")) is not int
                or item.get("source_changed_during_check") is not False
                or item.get("fingerprint") != current["fingerprint"] or item.get("source_stamp") != data["source"]
                or not matches(item.get("sandbox"), tools[tool].get("sandbox"), current)
                or ("sandbox" in tools[tool] and item.get("tool_sha256") != fingerprint(tools[tool]))
                or is_link(folder.parent) or is_link(folder) or is_link(path) or not path.is_file()
                or clean(json.loads(read_text(path))) != item):
            raise UserError(f"Check {tool} has an incomplete, changed or stale receipt. Inspect {ident}.")


def _validate_cursor(data, spec):
    phase, state, cursor = data["phase"], data["state"], data["cursor"]
    if phase == "prepare":
        if state or cursor:
            raise UserError("Unexpected state before planning.")
        return
    if (state["status"] != "running" or any(type(state[k]) is not int or state[k] < 0
                                             for k in ("iteration", "agent_calls", "tool_calls"))
            or not 0 <= state["reported_cost_usd"] <= spec["max_reported_cost_usd"]
            or state["iteration"] != len(state["history"]) + int(phase in {"check", "review"})
            or not isinstance(cursor["baseline"]["files"], dict)
            or not isinstance(cursor["prerequisites"], str) or not isinstance(cursor["feedback"], str)):
        raise UserError("Inconsistent recovery state or budget.")
    if phase in {"check", "review", "finish"} and not isinstance(cursor["result"]["summary"], str):
        raise UserError("Missing worker result.")
    if phase == "finish":
        last = state["history"][-1]
        decision = last["review"]["decision"]
        expected = "accepted" if last["accepted"] else "rejected" if decision == "reject" else "limit_reached"
        if (cursor["outcome"] != expected or cursor["checks"] != last["required_checks"]
                or last["iteration"] != state["iteration"]
                or last["accepted"] and (decision != "accept" or not last["checks_pass"])):
            raise UserError("The final decision is inconsistent.")


def validate_attempt(root, cfg, record, journal, report):
    from .agent_config import validate_config
    data = journal.data
    phase, cursor, state = data["phase"], data["cursor"], data["state"]
    report.update(phase=phase, attempt=journal.attempt, elapsed_seconds=round(time.time() - data["started"], 2))
    actions = {"prepare": "Prepare the feedback workflow", "worker": "Run the worker",
               "check": "Run required check", "review": "Request independent review",
               "finish": "Restore the review decision and write the handoff"}
    report["action"] = actions[phase]
    if phase == "check":
        report["action"] += " " + record["review_policy"]["required_checks"][len(cursor["checks"])]
    if data["in_flight"]:
        raise UserError("Effect unknown. Inspect files and logs before authorizing any new work. Glass will not repeat this action.")
    if data.get("access_changed") and phase != "finish":
        raise UserError("Live dashboard permissions cannot be restored. Inspect the run and its access grants.")
    folder = Path(record["folder"])
    if (folder != state_dir(root) / "runs" / record["id"] or is_link(folder) or is_link(folder / "loop")
            or record["root"] != str(root) or definition(record, cfg) != data["definition"]):
        raise UserError("The operation definition, settings or scope changed.")
    for name in ("events.jsonl", "stderr.log", "loop/events.jsonl", "loop/messages.jsonl", "loop/mailbox.lock",
                 "loop/tools", "loop/contexts"):
        if is_link(folder / name):
            raise UserError(f"Refusing to recover through a linked artifact: {name}.")
    for path, expected, label in (
            (folder / "PACKET.md", record["manifest"]["packet_sha256"], "Context packet"),
            (Path(record["agents_config_source"]), record["agents_config_sha256"], "Agent definitions"),
            (folder / "agents-config.json", record["frozen_agents_sha256"], "Frozen agent definitions")):
        if is_link(path) or not path.is_file() or digest(read_text(path)) != expected:
            raise UserError(label + " changed or is missing.")
    guides = [{k: v for k, v in g.items() if k != "text"} for g in guidance_sources(root)]
    if guides != record["manifest"]["guidance_estimate"]:
        raise UserError("Project guidance changed.")
    agents = validate_config(json.loads(read_text(folder / "agents-config.json")))
    require_trust(root, agents)
    spec = agents["workflows"][record["agent_workflow"]]
    current = snapshot(root, cfg)
    if source_stamp(current) != data["source"] or current.get("observed_omitted"):
        raise UserError("The checkout changed or could not be fully observed since the last safe boundary.")
    if current["protected"] != record["before"]["protected"] or state.get("integrity_failure"):
        raise UserError("Protected files or scope integrity changed during this run.")
    _receipts(record, data, spec, current, agents["tools"])
    remaining = {"seconds": round(journal.remaining(), 2)}
    for name in ("agent_calls", "tool_calls", "iterations", "reported_cost_usd"):
        limit = spec["max_" + name]
        used = len(state.get("history", [])) if name == "iterations" else state.get(name, 0)
        remaining[name] = None if limit is None else limit - used
    report["remaining"] = remaining
    if phase == "finish":
        _validate_cursor(data, spec)
        return
    required = "tool_calls" if phase == "check" else "agent_calls"
    for name in ("seconds", "reported_cost_usd", "iterations", required):
        if remaining[name] is not None and remaining[name] <= 0:
            raise UserError("No remaining budget for " + name.replace("_", " ") + ".")
    times = [data["started"], *(step[0] for step in data["transitions"]), time.time()]
    if any(a > b for a, b in zip(times, times[1:])):
        raise UserError("The system clock moved backwards. Check the original deadline.")
    _validate_cursor(data, spec)


def _inspect(root, cfg, ident, claim):
    report = {"run_id": ident, "phase": "unavailable", "action": "Inspect the run", "reasons": [],
              "recoverable": False}
    try:
        record = Store(root).get(ident)
        if record.get("workflow_type") != "feedback" or record["backend"] != "claude-sdk":
            raise UserError("Only single-checkout feedback workflows support recovery.")
        if record["status"] not in {"running", "interrupted"}:
            raise UserError(f"Run is {record['status']}. Only interrupted operations can continue.")
        journal = Journal.load(root, ident)
        validate_attempt(root, cfg, record, journal, report)
        if claim:
            journal.save(claim=True)
            return record, journal
        report["recoverable"] = True
    except (KeyError, IndexError, TypeError, AttributeError, ValueError, OSError, UserError) as exc:
        reason = str(exc) if isinstance(exc, (UserError, OSError)) else "Incomplete or invalid recovery data."
        if claim:
            raise UserError(report["action"] + ". " + reason) from exc
        report["reasons"].append(reason)
    return report


def preview(root, cfg, record):
    root = Path(root).resolve()
    operation = state_dir(root) / "operation.lock"
    controller = state_dir(root) / "feedback.lock"
    try:
        with (lock(operation) if operation.exists() else contextlib.nullcontext(),
              lock(controller) if controller.exists() else contextlib.nullcontext()):
            return _inspect(root, cfg, record["id"], False)
    except (UserError, OSError) as exc:
        return {"run_id": record["id"], "phase": "busy", "recoverable": False,
                "action": "Wait for the active operation to finish", "reasons": [str(exc)]}


def continue_run(root, cfg, run_id, quiet=False):
    from .runner import execute_run
    root = Path(root).resolve()
    with lock(state_dir(root) / "operation.lock"):
        with lock(state_dir(root) / "feedback.lock"):
            record, journal = _inspect(root, cfg, run_id, True)
        return execute_run(root, cfg, record, quiet=quiet, recovery=journal)
