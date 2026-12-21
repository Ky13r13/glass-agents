from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

from .common import package_env, Store, UserError, digest, local_lock, new_id, now, read_text, safe_terminal, state_dir, write_json, write_text
from .context import build_packet, packet_summary
from .local import Ollama
from .processes import managed_process, pipe_chunks
from .project import changed_since, guidance_sources, in_scope, redact, snapshot
from .adapters import codex_search_mode, opencode_command, provider_argv


def stream_process(argv, cwd, input_path, folder, timeout, consume, stop=None, env=None, on_start=None,
                   termination_grace=3, *, input_data=None, append=False):
    """Drain both pipes without blocking deadlines on readline or large output."""
    stop = stop or threading.Event()
    if stop.is_set():
        raise UserError("Run cancelled.")
    deadline = time.monotonic() + timeout
    total = 0
    def check():
        if stop.is_set():
            raise UserError("Run cancelled.")
        if time.monotonic() > deadline:
            raise UserError(f"Run exceeded the {timeout}s time limit.")

    try:
        source = open(input_path, "rb") if input_data is None else contextlib.nullcontext(subprocess.PIPE)
        mode = "a+b" if append else "wb"
        with (source as prompt, open(folder / "events.jsonl", mode) as output,
              open(folder / "stderr.log", mode) as errors,
              managed_process(argv, cwd=cwd, stdin=prompt, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=env) as (proc, terminate)):
            pending = b""
            if append and output.tell():
                # A killed launcher may have left a partial last JSON line.
                output.seek(-1, os.SEEK_END)
                if output.read(1) != b"\n":
                    output.write(b"\n")
            sender, send_errors = None, []
            try:
                if input_data is not None:
                    def send_input():
                        try:
                            with proc.stdin as handle:
                                handle.write(input_data)
                        except OSError as exc:
                            send_errors.append(exc)
                    sender = threading.Thread(target=send_input, name="agentctl-stdin", daemon=True)
                    sender.start()
                if on_start:
                    on_start(proc.pid)
                with contextlib.closing(pipe_chunks(proc, check)) as chunks:
                    for channel, data in chunks:
                        total += len(data)
                        if total > 16 * 1024 * 1024:
                            raise UserError("Run exceeded the 16 MiB combined output limit.")
                        if channel == "stderr":
                            errors.write(data)
                            errors.flush()
                        else:
                            output.write(data)
                            output.flush()
                            pending += data
                            lines = pending.split(b"\n")
                            pending = lines.pop()
                            for line in lines:
                                consume(line + b"\n")
                if pending.strip():
                    consume(pending)
                while (rc := proc.poll()) is None:
                    check()
                    stop.wait(0.2)
                if sender:
                    sender.join(timeout=3)
                    if send_errors and rc == 0:
                        raise send_errors[0]
                return rc
            except BaseException:
                terminate(termination_grace)
                raise
            finally:
                if sender and sender.is_alive():
                    sender.join(timeout=3)
    except OSError as exc:
        raise UserError(f"Could not run {argv[0]}: {exc}") from exc


def toml_value(value):
    # JSON strings, numbers and string arrays are valid TOML values.
    return json.dumps(value, ensure_ascii=False)


def codex_mcp_args(bridge, timeout):
    """Per-run Codex config adding the Glass MCP bridge; the user's config.toml is not modified."""
    prefix = "mcp_servers.glass."
    return ["-c", prefix + "command=" + toml_value(bridge[0]), "-c", prefix + "args=" + toml_value(bridge[1:]),
            "-c", prefix + "startup_timeout_sec=30", "-c", prefix + f"tool_timeout_sec={int(timeout)}",
            "-c", prefix + 'default_tools_approval_mode="approve"']


def opencode_mcp_env(bridge, timeout):
    """Per-run OpenCode config (merged over the user's) adding the Glass MCP bridge."""
    supplied = os.environ.get("OPENCODE_CONFIG_CONTENT")
    try:
        content = json.loads(supplied) if supplied else {}
    except ValueError:
        content = {}
    content = content if isinstance(content, dict) else {}
    servers = content.get("mcp") if isinstance(content.get("mcp"), dict) else {}
    content["mcp"] = dict(servers, glass={"type": "local", "command": bridge, "enabled": True, "timeout": 30000})
    return dict(os.environ, OPENCODE_CONFIG_CONTENT=json.dumps(content))


def codex_command(cfg, root, output_path, permission, model=None, backend="codex", output_schema=None, mcp_bridge=None,
                  tool_timeout=None):
    cmd = [*provider_argv(cfg, "codex"), "--ask-for-approval", "never", "exec", "--json", "--color", "never",
           "--sandbox", permission, "-c", "features.multi_agent=false", "-c", codex_search_mode(cfg, backend), "--cd", str(root),
           "--output-last-message", str(output_path)]
    if mcp_bridge:
        cmd += codex_mcp_args(mcp_bridge, tool_timeout or cfg["timeout_seconds"])
    if not (root / ".git").exists():
        cmd.append("--skip-git-repo-check")
    if backend == "codex-local":
        cmd += ["--oss", "--local-provider", "ollama", "--model", model or cfg["local_model"]]
    elif model:
        cmd += ["--model", model]
    if output_schema:
        cmd += ["--output-schema", str(output_schema)]
    return cmd + ["-"]


def prepare_run(root, cfg, goal, backend="codex", permission="workspace-write", includes=(), budget=None,
                carry="", extra="", parent=None, model=None, write_scope=None, managed_contract=None, mcp_bridge=None,
                tool_timeout=None):
    # Use one spelling for frozen configuration and guidance paths, including
    # when a Windows caller supplies a short directory alias.
    root = Path(root).resolve()
    if backend == "opencode" and permission != "workspace-write":
        raise UserError("OpenCode runs use CLI-managed permissions and require workspace-write exclusive scheduling.")
    if backend == "claude-sdk" and permission != "workspace-write":
        raise UserError("Managed feedback workflows run exclusively; individual agent scopes are defined in agents.json.")
    if backend == "local" and permission != "read-only":
        raise UserError("The local backend is a read-only analyst. Use codex for edits.")
    if backend == "codex-local" and permission != "read-only":
        raise UserError("v0.1 codex-local is an experimental read-only compatibility route. Use hosted codex for edits.")
    run_id = new_id()
    folder = state_dir(root) / "runs" / run_id
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    manifest = build_packet(root, cfg, goal, folder, backend, includes, carry, extra, budget, permission, managed_contract)
    record = {"id": run_id, "created": now(), "goal": goal, "objective": goal, "backend": backend, "permission": permission,
              "run_kind": "peer" if managed_contract is not None else "task",
              "model": model, "status": "prepared", "parent": parent, "folder": str(folder),
              "root": str(root), "includes": list(includes), "budget": budget,
              "write_scope": write_scope or ["**"], "manifest": manifest,
              "before": snapshot(root, cfg), "commands_observed": [], "checks": [], "usage": {}, "thread_id": None}
    if mcp_bridge:
        if backend not in {"codex", "codex-local", "opencode"}:
            raise UserError("Only Codex and OpenCode runs can attach the Glass MCP bridge.")
        record.update(mcp_bridge=list(mcp_bridge), tool_timeout=tool_timeout)
    Store(root).save(record)
    return record


def _managed_check(event, command):
    return {
        **{key: event[key] for key in ("tests_passed", "source_stamp", "tool_sha256", "receipt_sha256", "sandbox")
           if key in event},
        "argv": command.get("argv", [event.get("tool", "project-tool")]),
        "started": command.get("started"), "finished": event.get("time"),
        "exit_code": event.get("exit_code") if event.get("exit_code") is not None else 124,
        "contract_passed": event.get("status") == "passed", "error": event.get("error"),
        "fingerprint": event.get("fingerprint"),
        "source_changed_during_check": event.get("source_changed_during_check", True),
        "log": str(Path(event["folder"]) / "events.jsonl"),
        "origin": "managed_workflow", "call_id": event.get("call_id"), "tool": event.get("tool"),
    }


def _managed_review(event, actor):
    review = {"reviewer": actor, "iteration": event.get("iteration"),
              "decision": event.get("review", {}).get("decision"), "accepted": event.get("accepted"),
              "checks_pass": event.get("checks_pass"), "check_ids": event.get("required_checks", [])}
    if event.get("criteria"):
        review.update(brief_sha256=event["brief_sha256"],
                      check_statuses={row["id"]: row["status"] for row in event["criteria"] if row["kind"] == "check"},
                      proposals={row["id"]: row["proposal"] for row in event["criteria"] if row.get("proposal")})
    return review


_ACTIVITY_FIELDS = ("backend", "model", "reported_model", "parent", "started", "finished", "error", "task", "write_scope")


def _restore_feedback(record, journal):
    # The worker can commit a boundary before the launcher drains its event pipe.
    state = journal.data["state"]
    for ident, activity in state.get("agent_activity", {}).items():
        saved = record.setdefault("agent_activity", {}).setdefault(ident, {})
        saved.update({k: activity[k] for k in (*_ACTIVITY_FIELDS, "name", "status") if k in activity})
    seen = {c.get("call_id") for c in record["checks"]}
    for item in state.get("tool_results", {}).values():
        if item["actor"] == "controller" and item["call_id"] not in seen:
            record["checks"].append(_managed_check(item, item))
    if state.get("history"):
        record["final_review"] = _managed_review(state["history"][-1], record["review_policy"]["reviewer"])
    # turn.completed carries cumulative usage, even for a recovered handoff.
    record["usage"] = {}
    for key in ("pid", "finished", "error", "provider_error", "exit_code", "after", "changes"):
        record.pop(key, None)


def execute_run(root, cfg, record, stop=None, handoff=True, quiet=False, observer=None, *, operator_access=None,
                recovery=None):
    root = Path(root).resolve()
    folder = Path(record["folder"])
    expected_root = state_dir(root).resolve()
    if not folder.resolve().is_relative_to(expected_root):
        raise UserError("Run artifacts must be inside this project's .agentctl directory.")
    packet = folder / "PACKET.md"
    context = read_text(packet)
    if digest(context) != record["manifest"]["packet_sha256"]:
        raise UserError("The prepared packet changed. Prepare a fresh run instead of running modified state.")
    if not recovery and record["status"] != "prepared":
        raise UserError("This run already started. Use resume to create a new continuation.")
    # Rebuild packets rather than launching evidence from an outdated snapshot.
    observed = snapshot(root, cfg)
    if not recovery and observed["fingerprint"] != record["before"]["fingerprint"]:
        raise UserError("Repository files changed since preparation. Use start/resume to prepare fresh context.")
    backend = record["backend"]
    current_guides = [{k: v for k, v in g.items() if k != "text"}
                      for g in guidance_sources(root, project_only=backend == "local")]
    if current_guides != record["manifest"]["guidance_estimate"]:
        raise UserError("Observed Codex guidance changed since preparation. Prepare a fresh context packet.")
    if record.get("output_schema_file"):
        schema = Path(record["output_schema_file"])
        if (schema.is_symlink() or not schema.resolve().is_relative_to(folder.resolve())
                or not schema.is_file() or digest(read_text(schema)) != record.get("output_schema_sha256")):
            raise UserError("Managed peer output schema changed. Prepare a fresh run.")
    binary = cfg["opencode_bin"] if backend == "opencode" else cfg["codex_bin"]
    if backend not in {"local", "claude-sdk"} and not shutil.which(binary):
        raise UserError(f"CLI executable was not found: {binary}. Install/authenticate it or update Connections.")
    if backend == "claude-sdk":
        frozen = folder / "agents-config.json"
        source = Path(record.get("agents_config_source", ""))
        if (not record.get("agent_workflow") or not frozen.is_file() or frozen.is_symlink()
                or digest(frozen_text := read_text(frozen)) != record.get("frozen_agents_sha256")):
            raise UserError("Missing or modified managed agent configuration. Prepare a fresh agents run.")
        agents = json.loads(frozen_text)
        if not source.is_file() or digest(read_text(source)) != record.get("agents_config_sha256"):
            raise UserError("Project agent definitions changed since preparation. Prepare a fresh agents run.")
        # Approval can change between preparing a run and launching its frozen command set.
        if not record.get("loop_demo") or any("sandbox" in tool for tool in agents["tools"].values()):
            from .trust import require_trust
            require_trust(root, agents)
    if backend == "codex-local":
        if cfg["ollama_url"].rstrip("/") not in {"http://127.0.0.1:11434", "http://localhost:11434"}:
            raise UserError("The experimental codex-local route currently requires Ollama on port 11434. The plain local backend supports custom loopback ports.")
        data = Ollama(cfg).request("/api/show", {"model": record["model"] or cfg["local_model"]})
        if "tools" not in data.get("capabilities", []):
            raise UserError("This model does not advertise tool support. Use --backend local for bounded analysis.")
    store = Store(root)
    journal = None
    if recovery:
        journal = recovery
        _restore_feedback(record, journal)
    else:
        record["started"] = now()
    record["status"] = "running"
    if backend == "claude-sdk" and record.get("workflow_type") == "feedback":
        from .recovery import Journal
        workflow = agents["workflows"][record["agent_workflow"]]
        journal = journal or Journal.start(root, cfg, record, workflow["timeout_seconds"], observed)
        record["attempt"] = journal.attempt
    if recovery or not journal:
        store.save(record)
    seen_completed, seen_failed, last_message, parse_errors = False, False, "", 0
    elapsed_start = time.monotonic()
    workflow_commands = {}

    def notify(event=None):
        store.save(record)
        if observer:
            observer(record, event)

    def started(pid):
        record["pid"] = pid
        notify({"type": "process.started", "pid": pid})

    def consume(raw):
        nonlocal seen_completed, seen_failed, last_message, parse_errors
        try:
            event = json.loads(raw)
            if not isinstance(event, dict):
                raise ValueError("not an event")
        except (ValueError, UnicodeError):
            parse_errors += 1
            return
        kind = event.get("type", "")
        if backend == "claude-sdk" and kind.startswith("agentctl."):
            actor = event.get("actor", "controller")
            if kind == "agentctl.project_tool.started" and actor == "controller":
                workflow_commands[event.get("call_id")] = {"argv": event.get("argv", []), "started": event.get("time")}
            elif kind == "agentctl.project_tool.completed" and actor == "controller":
                command = workflow_commands.get(event.get("call_id"), {})
                record.setdefault("checks", []).append(_managed_check(event, command))
            elif kind == "agentctl.review.decision":
                record["final_review"] = _managed_review(event, actor)
            elif kind in {"agentctl.agent.started", "agentctl.agent.completed", "agentctl.agent.failed"}:
                ident = event.get("call_id")
                if isinstance(ident, str):
                    activity = record.setdefault("agent_activity", {}).setdefault(ident, {"name": actor})
                    activity.update({k: event[k] for k in _ACTIVITY_FIELDS if k in event})
                    activity["status"] = {"agentctl.agent.started": "running", "agentctl.agent.completed": "completed",
                                          "agentctl.agent.failed": "failed"}[kind]
                    activity["started" if kind == "agentctl.agent.started" else "finished"] = event.get("time")
            elif kind == "agentctl.agent.session":
                record.setdefault("agent_sessions", {})[actor] = event.get("session_id")
            elif kind == "agentctl.agent.model":
                activity = record.get("agent_activity", {}).get(event.get("call_id"))
                if activity and activity["name"] == actor:
                    activity["reported_model"] = event["model"]
            elif kind == "agentctl.loop.finished":
                record.update(loop_outcome=event.get("outcome"), loop_iteration=event.get("iteration"),
                              reported_cost_usd=event.get("reported_cost_usd"))
                if event.get("outcome") == "blocked":
                    record["error"] = event.get("error")
                if "evidence" in event:
                    record["evidence"] = event["evidence"]
                if event.get("winner"):
                    record["swarm_winner"] = event["winner"]
            if not quiet and kind in {"agentctl.agent.started", "agentctl.review.decision", "agentctl.revision.requested", "agentctl.loop.finished",
                                      "agentctl.swarm.round", "agentctl.candidate.dropped"}:
                detail = event.get("summary") or event.get("reason") or event.get("outcome", event.get("review", ""))
                print(safe_terminal(f"[{actor}] {kind.removeprefix('agentctl.')} " + str(detail)[:200]), flush=True)
            notify(event)
            return
        model = None
        if backend in {"codex", "codex-local"} and kind in {"thread.started", "turn.started", "turn.completed"}:
            model = event.get("model")
            if not model and not record.get("reported_model"):
                from .codex_session import thread_model
                model = thread_model(event.get("thread_id") or record.get("thread_id"), record["started"])
        elif backend == "local" and kind == "local.response":
            model = event.get("response", {}).get("model")
        if isinstance(model, str) and model.strip() and len(model) <= 200:
            record["reported_model"] = model
        if backend == "opencode":
            record["thread_id"] = event.get("sessionID", record.get("thread_id"))
            part = event.get("part", {})
            part = part if isinstance(part, dict) else {}
            if kind == "step_start":
                seen_completed = False
                if record.get("output_schema_file"):
                    # Earlier tool steps can contain progress prose before the structured reply.
                    last_message = ""
            elif kind == "text":
                text = part.get("text", "")
                if isinstance(text, str):
                    last_message += text
            elif kind == "step_finish":
                seen_completed = part.get("reason") in ("stop", "end_turn", "completed")
                usage = part.get("tokens", {})
                usage = usage if isinstance(usage, dict) else {}
                for key in ("input", "output", "reasoning"):
                    value = usage.get(key)
                    if isinstance(value, (int, float)):
                        name = key + "_tokens"
                        record["usage"][name] = record["usage"].get(name, 0) + value
                cache = usage.get("cache", {})
                cache = cache if isinstance(cache, dict) else {}
                for key in ("read", "write"):
                    value = cache.get(key)
                    if isinstance(value, (int, float)):
                        name = "cache_" + key + "_tokens"
                        record["usage"][name] = record["usage"].get(name, 0) + value
                if isinstance(part.get("cost"), (int, float)):
                    record["reported_cost_usd"] = record.get("reported_cost_usd", 0) + part["cost"]
            elif kind == "tool_use":
                state = part.get("state", {})
                state = state if isinstance(state, dict) else {}
                tool_input = state.get("input", {})
                tool_input = tool_input if isinstance(tool_input, dict) else {}
                if part.get("tool") in {"bash", "shell"} and state.get("status") in {"completed", "error"}:
                    record["commands_observed"].append({"command": tool_input.get("command"),
                                                         "status": state.get("status"), "exit_code": None})
            elif kind in {"error", "session.error"}:
                seen_failed = True
                record["provider_error"] = event.get("error", event)
            notify(event)
            return
        if kind == "thread.started":
            record["thread_id"] = event.get("thread_id")
        elif kind == "turn.completed":
            seen_completed = True
            for key, value in event.get("usage", {}).items():
                if isinstance(value, (int, float)):
                    record["usage"][key] = record["usage"].get(key, 0) + value
        elif kind in {"turn.failed", "error"}:
            seen_failed = True
            record["provider_error"] = event.get("error", event.get("message", event))
        elif kind == "item.completed":
            item = event.get("item", {})
            if item.get("type") == "agent_message":
                last_message = item.get("text", "")
            elif item.get("type") == "command_execution":
                record["commands_observed"].append({"command": item.get("command"), "exit_code": item.get("exit_code"), "status": item.get("status")})
                if not quiet:
                    print(safe_terminal(f"[{record['id']}] command exit={item.get('exit_code')}: {str(item.get('command', ''))[:140]}"), flush=True)
        elif kind == "local.response":
            response = event.get("response", {})
            last_message = response.get("message", {}).get("content", "")
            record["usage"] = Ollama(cfg).usage(response)
            seen_completed = response.get("done") is True
            if response.get("done_reason") == "length":
                record["output_truncated"] = True
                seen_failed = True
        notify(event)

    try:
        input_data = None
        if backend == "claude-sdk":
            request_path = folder / "feedback-request.json"
            timeout = agents["workflows"][record["agent_workflow"]]["timeout_seconds"]
            request = {"root": str(root), "folder": str(folder), "config": cfg, "agents": agents,
                       "workflow": record["agent_workflow"], "goal": record["goal"],
                       "requirements": record.get("requirements"),
                       "context": context, "demo": record.get("loop_demo", False)}
            if journal:
                request.update(operation=record["id"], attempt=journal.attempt)
                if journal.data["phase"] == "prepare" and (record.get("requirements") or {}).get("criteria"):
                    from .criterion_memory import planning_hint
                    request["criterion_history"] = planning_hint(store, record)
                timeout = journal.remaining()
            write_json(request_path, request)
            if operator_access or journal:
                input_data = json.dumps(dict(request, operator_access=operator_access)).encode("utf-8")
            cmd = [sys.executable, "-m", "agentctl.feedback_worker"]
            env = package_env()
            input_path = request_path
        elif backend == "local":
            request_path = folder / "local-request.json"
            request = {"config": cfg, "prompt": read_text(packet), "model": record["model"]}
            if record.get("output_schema_file"):
                request["schema"] = json.loads(read_text(schema))
            write_json(request_path, request)
            cmd = [sys.executable, "-m", "agentctl.local_worker"]
            env = package_env()
            input_path = request_path
        elif backend == "opencode":
            cmd = opencode_command(cfg, root, packet, record["permission"], record["model"])
            env = opencode_mcp_env(record["mcp_bridge"], record.get("tool_timeout")) if record.get("mcp_bridge") else None
            input_path = os.devnull
        else:
            cmd = codex_command(cfg, root, folder / "answer.md", record["permission"], record["model"], backend,
                                record.get("output_schema_file"), record.get("mcp_bridge"), record.get("tool_timeout"))
            env = None
            input_path = packet
        write_json(folder / "launch.json", {"argv": cmd, "cwd": str(root), "backend": backend})
        record["argv"] = cmd
        notify()
        with local_lock() if backend in {"local", "codex-local"} else contextlib.nullcontext():
            rc = stream_process(cmd, root, input_path, folder, timeout + 10 if backend == "claude-sdk" else cfg["timeout_seconds"],
                                consume, stop, env, started, 8 if backend == "claude-sdk" else 3, input_data=input_data,
                                append=bool(recovery))
        record["exit_code"] = rc
        record["status"] = "completed" if rc == 0 and seen_completed and not seen_failed else "failed"
        if journal and not seen_completed and not seen_failed and not (stop and stop.is_set()):
            record.update(status="interrupted", error=f"Feedback controller stopped. Inspect with agentctl recover {record['id']}.")
        if record["status"] == "completed" and backend == "claude-sdk" and record.get("loop_outcome") == "blocked":
            record["status"] = "blocked"
        if record["status"] == "failed" and not record.get("provider_error"):
            record["error"] = "Provider did not report a clean completed turn. Inspect events.jsonl and stderr.log."
        if not (folder / "answer.md").exists():
            write_text(folder / "answer.md", last_message)
        record["answer_excerpt"] = redact(read_text(folder / "answer.md")[:6000])
    except KeyboardInterrupt:
        record.update(status="cancelled", error="Interrupted by user.")
    except (UserError, OSError) as exc:
        record.update(status="cancelled" if stop and stop.is_set() else "failed", error=str(exc))
    finally:
        record["finished"] = now()
        record["elapsed_seconds"] = round(time.time() - journal.data["started"] if journal else time.monotonic() - elapsed_start, 3)
        record["unparsed_event_lines"] = parse_errors
        record["after"] = snapshot(root, cfg)
        record["changes"] = changed_since(record["before"], record["after"])
        changed = record["changes"]["added"] + record["changes"]["changed"] + record["changes"]["removed"]
        out_of_scope = [p for p in changed if not in_scope(p, record["write_scope"])]
        if out_of_scope:
            record.update(status="scope_violation", out_of_scope=out_of_scope)
        if record["permission"] == "read-only" and changed:
            record.update(status="scope_violation", error="Observed source changes during a read-only run; inspect concurrent user activity or provider behavior.")
        protected = record["changes"].get("protected", [])
        if protected:
            # Agent configuration, Git configuration and hooks decide what later runs execute.
            # No write scope covers them; the changes are kept for review, not rolled back.
            record.update(status="scope_violation", protected_changes=protected,
                          error="Protected files changed during this run: " + ", ".join(protected[:10]) +
                                ". These control what Glass or Git executes. Review them before running agents again.")
        store.save(record)
        if observer:
            observer(record, {"type": "process.finished", "status": record["status"]})
        if handoff:
            checkpoint(root, cfg, record)
    return record


def verification_state(record, current):
    checks = record.get("checks", [])
    if not checks:
        return "No explicit verification recorded. Model completion is not proof of task correctness."
    recent = {}
    for check in checks:
        recent[json.dumps(check["argv"])] = check
    if any(c.get("fingerprint") != current["fingerprint"] or c.get("source_changed_during_check") for c in recent.values()):
        return "Recorded checks are stale or source changed during verification. Rerun relevant checks."
    if any(c["exit_code"] != 0 or not c.get("contract_passed", True) for c in recent.values()):
        return "One or more recorded checks failed on the current scanned source."
    note = ""
    rattle = [c for c in recent.values() if c.get("verifier") == "rattle"]
    if rattle:
        last = rattle[-1]
        note = (f" Rattle accepted the proofs for {len(last['rattle_checked'])} .rt file(s) against their own contracts;"
                f" {len(last['not_covered_by_rattle'])} changed file(s) are not covered by Rattle.")
        if last.get("proof_scope_changed"):
            note += " Build files that set proof scope changed: " + ", ".join(last["proof_scope_changed"][:5]) + "; review them."
    return "Recorded checks passed on the current scanned source; acceptance criteria still determine task completion." + note


def checkpoint(root, cfg, record=None, note="", next_action=""):
    record = record or Store(root).latest_task()
    current = snapshot(root, cfg)
    baseline = record.get("after", record["before"])
    changes = changed_since(baseline, current)
    lines = ["# Session handoff", "", f"Updated: {now()}", f"Run: {record['id']}", f"Goal: {redact(record['goal'])}",
             f"Run status: {record['status']} (execution status, not a correctness verdict)",
             f"Branch: {current['git'].get('branch')}", f"Commit: {current['git'].get('commit')}",
             f"Verification: {verification_state(record, current)}", "", "## Current working tree", current["git"]["status"] or "Clean according to Git.",
             "", "## Changes after this run's last snapshot", json.dumps(changes, ensure_ascii=False),
             "", "## Result reported by the agent (not independently verified)", record.get("answer_excerpt", "No answer recorded.")[:3500],
             "", "## Explicit verification evidence"]
    lines += [f"- {'[rattle] ' if c.get('verifier') == 'rattle' else ''}{c['argv']}: exit {c['exit_code']}; log: {c['log']}" for c in record.get("checks", [])[-6:]] or ["- None recorded with agentctl verify."]
    rows = []
    if record.get("requirements") and record.get("workflow_type") == "feedback":
        from .criteria import report_lines
        from .readiness import assess
        rows = assess(record, current)["criteria"]
        lines += ["", "## Acceptance criteria", *report_lines(rows, record["id"])]
    lines += ["", "## User notes", note or "No additional notes.", "", "## Next action",
              next_action or "Inspect the result and outstanding issues. If work remains, continue the smallest unfinished step and run relevant verification. If complete, report that; do not repeat completed actions.",
              "", f"Full artifacts: {record['folder']}", ""]
    folder = state_dir(root)
    write_text(folder / "HANDOFF.md", redact("\n".join(lines)))
    write_json(folder / "handoff.json", {"run_id": record["id"], "snapshot": current, "criteria": rows,
                                         "note": note, "next_action": next_action, "updated": now()})
    return folder / "HANDOFF.md"


RATTLE_DEFAULT_ARGV = ["bazel", "build", "//..."]
# Build files decide which modules Rattle proves and which axioms it assumes.
RATTLE_SCOPE_NAMES = {"BUILD", "BUILD.bazel", "MODULE.bazel", "WORKSPACE", "WORKSPACE.bazel", ".bazelrc"}


def rattle_scope(record, current):
    """Split files changed since the run started into Rattle-checked and not covered."""
    changes = changed_since(record["before"], current)
    touched = sorted(set(changes["added"]) | set(changes["changed"]))
    return {"rattle_checked": [p for p in touched if p.endswith(".rt")],
            "not_covered_by_rattle": [p for p in touched if not p.endswith(".rt")],
            "proof_scope_changed": [p for p in touched if Path(p).name in RATTLE_SCOPE_NAMES or p.endswith(".bzl")]}


def verify(root, cfg, run_id, argv, stop=None, rattle=False):
    record = Store(root).get(run_id)
    if record["status"] == "running":
        raise UserError("Wait for the run to finish before verifying.")
    before = snapshot(root, cfg)
    scope = {}
    if rattle:
        scope = {"verifier": "rattle", **rattle_scope(record, before)}
        if not scope["rattle_checked"]:
            raise UserError("No Rattle (.rt) sources changed since this run started, so Rattle has nothing to check. "
                            "Verify other languages with: agentctl verify ID -- COMMAND")
        argv = argv or RATTLE_DEFAULT_ARGV
        # These build modes skip or import proofs, so a pass would claim nothing.
        if any("--unproved" in a or "checked=take" in a or a == "--output_groups=code" for a in argv):
            raise UserError("That Rattle command skips proof checking. Remove --unproved, checked=take or --output_groups=code.")
    if not argv:
        raise UserError("Supply a verification command after --.")
    folder = Path(record["folder"])
    path = folder / f"check-{new_id()}.log"
    started = now()
    with open(path, "wb") as log:
        try:
            with managed_process(argv, cwd=root, stdout=log, stderr=subprocess.STDOUT) as (proc, terminate):
                try:
                    deadline = time.monotonic() + cfg["timeout_seconds"]
                    while proc.poll() is None:
                        if stop and stop.is_set():
                            terminate(3)
                            rc = 130
                            break
                        if time.monotonic() >= deadline:
                            raise subprocess.TimeoutExpired(argv, cfg["timeout_seconds"])
                        try:
                            proc.wait(timeout=0.2)
                        except subprocess.TimeoutExpired:
                            continue
                    else:
                        rc = proc.returncode
                except subprocess.TimeoutExpired:
                    terminate(3)
                    rc = 124
                except KeyboardInterrupt:
                    terminate(3)
                    rc = 130
        except OSError as exc:
            log.write(str(exc).encode())
            rc = 127
    after = snapshot(root, cfg)
    evidence = {"started": started, "finished": now(), "argv": argv, "exit_code": rc, "log": str(path),
                "fingerprint": after["fingerprint"], "source_changed_during_check": before["fingerprint"] != after["fingerprint"],
                "scope": "Only files included by the scanner are fingerprinted; exclusions are documented in the snapshot.", **scope}
    record.setdefault("checks", []).append(evidence)
    Store(root).save(record)
    checkpoint(root, cfg, record)
    return evidence


def print_run(record):
    print(packet_summary(record["manifest"]))
    print(f"Run {record['id']}: {record['status']} ({record['backend']})")
    print(f"Artifacts: {record['folder']}")
    if record.get("workflow_type") == "feedback" and record.get("requirements") and record["status"] == "completed":
        print(f"Check readiness for human review: agentctl readiness {record['id']}")
    if record.get("error"):
        print(safe_terminal(record["error"]))
    if isinstance(record.get("provider_error"), str) and record["provider_error"].startswith("Planner needs clarification."):
        print(safe_terminal(record["provider_error"]))
    if record.get("usage"):
        print("Provider-reported usage: " + json.dumps(record["usage"]))
    if record.get("answer_excerpt"):
        print("\n" + safe_terminal(record["answer_excerpt"][:3000]))
