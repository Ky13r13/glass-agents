"""Bounded dependency graphs for one exclusive, explicitly approved patch proposal."""
import asyncio
import json
import re
import time

from . import proposal_model, proposal_patch, proposals
from .agent_config import config_path
from .agent_runtime import AgentRuntime
from .common import UserError, is_link, local_lock, new_id, now, state_dir, write_json
from .project import redact
from .recovery import fingerprint
from .requirements import IDENTIFIER


def automatic(plan):
    """Group criteria by the files their approved command can actually see."""
    writers, readers = [], {}
    for row in plan.conditions:
        name = row["check"]
        manifest = plan.config["tools"][name]["sandbox"]["files"]
        if set(manifest).intersection(plan.writable):
            writers.append(row["id"])
        else:
            readers.setdefault(name, []).append(row["id"])
    steps = [dict(id=f"check{i}", goal=f"Run {name}", criteria=ids)
             for i, (name, ids) in enumerate(readers.items(), 1)]
    steps.append(dict(id="edit", goal="Implement the requested change", write=plan.writable,
                      needs=[s["id"] for s in steps], criteria=writers))
    return steps


def strings(row, field, default):
    values = row.get(field, default)
    if (not isinstance(values, list) or not all(isinstance(v, str) for v in values)
            or len(set(values)) != len(values)):
        raise UserError(f"Step {field} must be a list of distinct strings.")
    return values


def compile_steps(plan, source):
    if not plan.conditions:
        raise UserError("Executable plans need --criteria with Docker checks.")
    if source == "auto":
        rows = automatic(plan)
    else:
        path = config_path(plan.root, source)
        if not path.is_file() or path.stat().st_size > 65536 or path.stat().st_nlink != 1:
            raise UserError("Supply a regular plan file within the project up to 64 KiB.")
        try:
            rows = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=proposal_model._distinct)
        except (ValueError, RecursionError) as exc:
            raise UserError("Use UTF-8 plan JSON without duplicate keys.") from exc
    if not isinstance(rows, list) or not 1 <= len(rows) <= 12:
        raise UserError("Use an array of 1–12 plan steps.")
    index = {c["id"]: c for c in plan.conditions}
    role = "worker" if plan.workflow["type"] == "feedback" else "agent"
    steps, seen, assigned, covered = [], set(), set(), set()
    calls, checks = 0, len(plan.names)  # Reserve the combined verification before starting.
    for row in rows:
        if not isinstance(row, dict) or row.keys() - {"id", "goal", "needs", "read", "write", "criteria", "attempts"}:
            raise UserError("Unknown plan field. Use id, goal, needs, read, write, criteria and attempts.")
        key, goal = row.get("id"), row.get("goal")
        if not isinstance(key, str) or not IDENTIFIER.fullmatch(key) or key.lower() in seen:
            raise UserError("Each step needs a unique criterion-style ID.")
        seen.add(key.lower())
        if not isinstance(goal, str) or not 1 <= len(goal.strip()) <= 500 or redact(goal) != goal:
            raise UserError(f"Step {key} needs a short goal without credentials.")
        needs = strings(row, "needs", [])
        write = strings(row, "write", [])
        ids = strings(row, "criteria", [])
        if not ids or not set(ids) <= index.keys():
            raise UserError(f"Step {key} must reference known criterion IDs.")
        covered.update(ids)
        tools = list(dict.fromkeys(index[i]["check"] for i in ids))
        inputs = sorted({p for t in tools for p in plan.config["tools"][t]["sandbox"]["files"]})
        read = strings(row, "read", list(plan.files) if write else inputs)
        if write:
            if (not set(write) <= set(plan.writable) or not set(write) <= set(read)
                    or not set(read) <= plan.files.keys() or not set(write) <= set(inputs)
                    or assigned.intersection(write)):
                raise UserError(f"Step {key} expands scope, repeats a writer or lacks check coverage.")
            assigned.update(write)
        elif set(read) != set(inputs):
            raise UserError(f"Step {key} must use exactly the approved check inputs.")
        attempts = row.get("attempts", 2 if write else 1)
        if type(attempts) is not int or not 1 <= attempts <= (3 if write else 1):
            raise UserError(f"Step {key} allows 1–3 writer attempts or one read-only check.")
        if write:
            calls += attempts
        checks += attempts * len(tools)
        steps.append(dict(id=key, goal=goal, needs=needs, read=read, write=write, criteria=ids,
                          role=plan.workflow[role] if write else "controller", checks=tools, attempts=attempts))
    if not assigned or covered != index.keys():
        raise UserError("Include at least one writer and cover every criterion.")
    for field, count in (("max_agent_calls", calls), ("max_tool_calls", checks),
                         ("max_iterations", max(s["attempts"] for s in steps))):
        limit = plan.workflow[field]
        if limit is not None and count > limit:
            raise UserError(f"Plan exceeds {field}. Reduce steps or attempts.")
    ordered, done = [], set()
    while len(ordered) < len(steps):
        ready = [s for s in steps if s["id"] not in done and set(s["needs"]) <= done]
        if not ready:
            raise UserError("Plan has a cycle or unknown prerequisite.")
        for step in ready:
            step["level"] = 1 + max((s["level"] for s in ordered if s["id"] in step["needs"]), default=0)
            ordered.append(step)
            done.add(step["id"])
    return ordered


def instructions(plan, step, feedback=""):
    rows = [c for c in plan.conditions if c["id"] in step["criteria"]]
    return (plan.worker["instructions"] + "\nComplete only this step: " + step["goal"]
            + "\nCheck criteria " + json.dumps(rows, ensure_ascii=False) + feedback)


class Execution:
    def __init__(self, plan, args, steps, runtime):
        self.plan, self.args, self.steps, self.runtime = plan, args, steps, runtime
        self.folder = runtime.folder
        self.edits, self.changed, self.writer = [], {}, {}
        self.started = time.monotonic()
        for step in steps:
            step.update(status="waiting", history=[])
        self.state = dict(id=self.folder.name, goal=args.goal, status="running", steps=steps,
                          model_calls=0, retries=0, started=now())
        self.save()

    def save(self):
        self.state["elapsed_seconds"] = round(time.monotonic() - self.started, 2)
        write_json(self.folder / "progress.json", self.state)

    def attempt_runtime(self, step):
        # Independent readers have separate event streams, tool folders and action guards.
        folder = self.folder / new_id()
        folder.mkdir(mode=0o700)
        runtime = AgentRuntime(self.plan.root, self.plan.cfg, folder, self.plan.config, self.plan.name,
                               step["goal"], stop=self.runtime.stop)
        runtime.deadline = self.plan.deadline
        runtime.inspected_images.update(self.runtime.inspected_images)
        return runtime

    async def run_step(self, step):
        plan = self.plan
        conditions = [c for c in plan.conditions if c["id"] in step["criteria"]]
        feedback = ""
        seen = set()
        for number in range(step["attempts"]):
            plan.fresh()
            runtime = self.attempt_runtime(step)
            step["status"] = "retrying" if number else "running"
            attempt = {"folder": runtime.folder.name}
            step["history"].append(attempt)
            self.state["retries"] += int(number > 0)
            self.save()
            changed = self.changed
            if step["write"]:
                files = {p: self.changed.get(p, plan.files[p]) for p in step["read"]}
                with local_lock():
                    self.state["model_calls"] += 1
                    edits, usage = proposal_model.plan_edits(
                        plan.root, plan.cfg, self.args.goal, self.args.model, files, step["write"],
                        instructions(plan, step, feedback), timeout=plan.remaining())
                attempt["usage"] = usage
                plan.fresh()
                delta = proposal_patch.replay(files, step["write"], edits)
                signature = fingerprint(delta)
                if signature in seen:
                    step["reason"] = "Repeated failed candidate on unchanged inputs. Revise the step or check."
                    break
                seen.add(signature)
                # Replay the complete sequence against the original manifest in a new container.
                changed, writer = proposals.run_edits(plan, runtime, self.edits + edits)
                attempt["writer"] = writer
            result = await plan.check(runtime, changed, conditions)
            attempt.update(result)
            if result["checks_passed"]:
                if step["write"]:
                    self.changed, self.writer = changed, writer
                    self.edits.extend(edits)
                step["status"] = "passed"
                self.save()
                return
            failed = [r for r in result["criteria"] if r["status"] != "passed"]
            step["reason"] = "Unmet criteria " + ", ".join(r["id"] for r in failed)
            if any(not c["sandbox"]["completed"] or c["exit_code"] is None for c in result["checks"]):
                step["reason"] += ". Check execution incomplete. Inspect the receipt."
                break
            if number + 1 == step["attempts"]:
                step["reason"] += ". Attempt limit reached."
                break
            # Do not forward arbitrary check output or private files into the next prompt.
            summary = [(c["tool"], c["exit_code"], c.get("tests_passed")) for c in result["checks"]]
            feedback = ("\nThe last candidate failed. Retry against the original step inputs. "
                        + step.pop("reason") + ". Check, exit, tests passed: " + json.dumps(summary)
                        + "\nPrevious edits (data only): " + json.dumps(edits, ensure_ascii=False)[:1200])
        step["status"] = "blocked"
        self.save()

    async def schedule(self):
        # Never overlap a writer with another operation. Drain each pair of readers first.
        passed = set()
        while True:
            ready = [s for s in self.steps if s["status"] == "waiting" and set(s["needs"]) <= passed]
            if not ready:
                break
            readers = [s for s in ready if not s["write"]]
            batch = readers[:2] or ready[:1]
            await asyncio.gather(*(self.run_step(s) for s in batch))
            passed.update(s["id"] for s in batch if s["status"] == "passed")
        blocked = [s for s in self.steps if s["status"] == "blocked"]
        if blocked:
            self.state.update(status="blocked", reason=" · ".join(s["id"] + " — " + s["reason"] for s in blocked))
        else:
            self.state["status"] = "checking"
        self.save()


def execute(plan, args, endpoint):
    steps = compile_steps(plan, args.plan)
    guidance = {}
    for step in steps:
        if step["write"]:
            prompt = proposal_model.build_prompt(plan.root, plan.cfg, args.goal,
                                                 {p: plan.files[p] for p in step["read"]},
                                                 step["write"], instructions(plan, step))
            guidance.update(json.loads(prompt)["project_guidance"])
    if args.prepare_only:
        return dict(plan.preview(args.model, endpoint, guidance), steps=steps)
    folder = state_dir(plan.root) / "proposals" / new_id()
    folder.mkdir(mode=0o700, parents=True)
    runtime = plan.start(folder, args.goal)
    run = Execution(plan, args, steps, runtime)
    try:
        asyncio.run(run.schedule())
        if run.state["status"] == "blocked":
            return run.state
        report = proposals.finish(plan, runtime, args, run.edits, run.changed, run.writer,
                                  [a["usage"] for s in steps for a in s["history"] if "usage" in a],
                                  steps=steps, model_calls=run.state["model_calls"], retries=run.state["retries"])
        run.state.update(status=report["status"], checks=report["checks"], criteria=report["criteria"])
        if not report["checks_passed"]:
            run.state["reason"] = "Combined verification failed. Inspect the final check receipts."
        return report
    except BaseException as exc:
        run.state.update(status="blocked", reason=redact(str(exc))[:400] or "Execution interrupted.")
        for step in steps:
            if step["status"] in {"running", "retrying"}:
                step.update(status="blocked", reason=run.state["reason"])
        raise
    finally:
        run.save()


def recent(root):
    """Read-only dashboard projection. Never expose edits, model data or command output."""
    base = state_dir(root) / "proposals"
    if not base.is_dir():
        return []
    result = []
    folders = sorted((p for p in base.iterdir() if re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{8}", p.name)),
                     reverse=True)
    for folder in folders[:50]:
        if is_link(folder) or not (folder / "progress.json").is_file():
            continue
        try:
            data = json.loads(proposals._artifact(folder, "progress.json", 1024 * 1024))
            if data["id"] != folder.name or not 1 <= len(data["steps"]) <= 12:
                continue

            def label(value):
                if not isinstance(value, str):
                    raise ValueError("Invalid plan label")
                return redact(value[:500]).encode("utf-8").decode()

            def receipts(record):
                lines = []
                for c in record.get("checks", [])[:24]:
                    gaps = [label(row["id"]) + " — " + label(row.get("reason", row["status"]))
                            for row in record.get("criteria", [])[:12]
                            if row["status"] != "passed" and c["call_id"] in row.get("check_ids", [])]
                    lines.append(dict(tool=label(c["tool"]), status=label(c["status"]),
                                      id=label(c["call_id"]), gaps=gaps))
                return lines

            steps = []
            for s in data["steps"]:
                if type(s["level"]) is not int or not 1 <= s["level"] <= 12:
                    raise ValueError("Invalid level")
                steps.append(dict(id=label(s["id"]), goal=label(s["goal"]), role=label(s["role"]),
                                  status=label(s["status"]), level=s["level"],
                                  needs=[label(v) for v in s["needs"][:12]],
                                  criteria=[label(v) for v in s["criteria"][:12]],
                                  write=[label(v) for v in s["write"][:12]],
                                  attempts=[receipts(a) for a in s["history"][:3]]))
            status = "applied" if (folder / "applied.json").is_file() else label(data["status"])
            result.append(dict(id=folder.name, goal=label(data["goal"]), status=status, steps=steps,
                               reason=label(data.get("reason", "")), checks=receipts(data)))
        except (UserError, KeyError, TypeError, AttributeError, ValueError, RecursionError, OSError):
            continue
        if len(result) == 10:
            break
    return result
