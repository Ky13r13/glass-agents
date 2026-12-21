from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

from . import __version__, requirements
from .adapters import codex_search_mode
from .agent_config import run_succeeded
from .common import Store, UserError, load_config, lock, now, project_root, read_text, require_init, safe_terminal, state_dir
from .context import packet_summary
from .local import Ollama, doctor
from .project import changed_since, initialize, inventory, report, snapshot
from .runner import checkpoint, execute_run, prepare_run, print_run, verification_state, verify
from .workflows import catalog, prepare_template, template_config


def parser():
    p = argparse.ArgumentParser(prog="agentctl", description="Prepare focused Codex sessions and bounded local analysis workers.")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("-C", "--directory", help="Project directory (put before the command).")
    sub = p.add_subparsers(dest="command", required=True)
    from .agent_commands import add_commands
    add_commands(sub)
    gui = sub.add_parser("dashboard", help="Open the local agent dashboard with live CLI activity.")
    gui.add_argument("--port", type=int, default=8765)
    gui.add_argument("--no-browser", action="store_true")
    gui.add_argument("--demo", action="store_true", help="Use an isolated temporary project and synthetic CLI fixtures; no models.")
    init = sub.add_parser("init", help="Create minimal helpers; preserve existing project guidance.")
    init.add_argument("path", nargs="?")
    scan = sub.add_parser("inspect", help="Inspect project files and recommend helpers without model calls.")
    scan.add_argument("--json", action="store_true")
    sub.add_parser("doctor", help="Report hardware, Codex, and Ollama diagnostics.")
    st = sub.add_parser("settings", help="Configure runtime paths, the local model, and hosted web research.")
    st.add_argument("--codex-bin", help="Codex command name on PATH, or an absolute path.")
    st.add_argument("--opencode-bin", help="OpenCode command name on PATH, or an absolute path.")
    st.add_argument("--claude-cli-path", help="Claude Code CLI absolute path for the Claude Agent SDK. Use '' to clear.")
    st.add_argument("--local-model", help="Default experimental Ollama model ID. An empty value restores the project default.")
    st.add_argument("--web-research", choices=("on", "off"), help="Use live web tools for hosted Codex and managed Claude runs (default: on).")
    for name in ["start", "context"]:
        s = sub.add_parser(name, help="Start a task." if name == "start" else "Prepare a context packet without calling a model.")
        s.add_argument("goal")
        add_run_flags(s)
    res = sub.add_parser("resume", help="Start a fresh compact continuation from the saved handoff.")
    res.add_argument("followup", nargs="?", default="Continue the next unfinished action in the handoff; if the task is complete, report that.")
    res.add_argument("--run", dest="run_id")
    add_run_flags(res, resume=True)
    recover = sub.add_parser("recover", allow_abbrev=False, help="Preview an interrupted feedback run or continue at its next safe step.")
    recover.add_argument("id", help="Original feedback run ID.")
    recover.add_argument("--continue", dest="proceed", action="store_true", help="Continue this operation with its remaining budget.")
    recover.add_argument("--json", action="store_true", help="Print the preview or continued run as JSON.")
    run = sub.add_parser("run", help="Execute a previously prepared, unchanged context packet.")
    run.add_argument("id", nargs="?")
    status = sub.add_parser("status", help="List runs, or inspect a specific run and its evidence.")
    status.add_argument("id", nargs="?")
    status.add_argument("--json", action="store_true")
    readiness = sub.add_parser("readiness", help="Check whether a planned feedback run is ready for human review.")
    readiness.add_argument("id", help="Run ID from agentctl status.")
    readiness.add_argument("--json", action="store_true", help="Print the review evidence and blockers as JSON.")
    decision = sub.add_parser("decide", allow_abbrev=False, help="Record a human decision on one acceptance criterion.")
    decision.add_argument("id", help="Reviewed run ID.")
    decision.add_argument("criterion", help="ID of a human criterion.")
    action = decision.add_mutually_exclusive_group(required=True)
    action.add_argument("--approve", action="store_true")
    action.add_argument("--reject", action="store_true")
    decision.add_argument("--note", required=True, help="What did you inspect and conclude?")
    cp = sub.add_parser("checkpoint", help="Save source state and your notes for a future session.")
    cp.add_argument("--run", dest="run_id")
    cp.add_argument("--note", default="")
    cp.add_argument("--next", dest="next_action", default="")
    v = sub.add_parser("verify", help="Run an explicit verification command and record its exit status.")
    v.add_argument("--rattle", action="store_true",
                   help="Check changed .rt files with Rattle's proof checker (default command: bazel build //...).")
    v.add_argument("id")
    v.add_argument("argv", nargs=argparse.REMAINDER)
    wf = sub.add_parser("workflow", help="List, export or run a reusable workflow agent team.")
    ws = wf.add_subparsers(dest="workflow_command", required=True)
    ws.add_parser("list", help="Show built-in workflows without requiring a project.")
    for action in ("export", "run"):
        w = ws.add_parser(action)
        w.add_argument("name")
        w.add_argument("--write-scope", action="append", default=[])
        w.add_argument("--backend", default="codex", choices=["codex", "opencode", "claude-sdk", "local", "codex-local"],
                       help="Runtime for the template's agents; read-only roles use Codex when OpenCode is chosen.")
        w.add_argument("--model")
        if action == "run":
            w.add_argument("--goal", required=True)
            w.add_argument("--include", action="append", default=[])
            w.add_argument("--dry-run", action="store_true", help="Print the agent configuration without launching.")
    models = sub.add_parser("models", help="Inspect the connected experimental Ollama runtime.")
    ms = models.add_subparsers(dest="model_command", required=True)
    ms.add_parser("list")
    ms.add_parser("status")
    return p


def add_run_flags(p, resume=False):
    requirements.add_arguments(p)
    p.add_argument("--backend", choices=["codex", "opencode", "local", "codex-local", "claude-sdk"], default=None if resume else "codex")
    p.add_argument("--agent-workflow", default=None, help="Managed feedback workflow from project agents.json (Claude SDK backend).")
    p.add_argument("--agents-config", help="Project-relative managed agent configuration JSON.")
    p.add_argument("--model", help="Explicit model override; hosted default uses your Codex configuration.")
    p.add_argument("--include", action="append", default=[], help="Include a particular source file (repeatable).")
    p.add_argument("--budget", type=int, help="Approximate packet plus observed instruction budget.")
    p.add_argument("--read-only", action="store_true")
    p.add_argument("--prepare-only", action="store_true", help="Write packets without launching models.")
    p.add_argument("--interactive", action="store_true", help="Open the Codex terminal UI; usage and completion events are unavailable in this mode.")


def interactive(root, cfg, record):
    if record["backend"] != "codex":
        raise UserError("Interactive mode currently supports hosted Codex only.")
    prompt = f"INPUT: {record['folder']}/PACKET.md\nOUTPUT: Complete the task and return the deliverable specified in that packet."
    cmd = [cfg["codex_bin"], "--cd", str(root), "--sandbox", record["permission"], "-c", "features.multi_agent=false",
           "-c", codex_search_mode(cfg, "codex")]
    if record.get("model"):
        cmd += ["--model", record["model"]]
    cmd += [prompt]
    record.update(status="running", started=now())
    Store(root).save(record)
    try:
        from .processes import native_argv
        rc = subprocess.call(native_argv(cmd), cwd=root)
        record.update(status="interactive_closed" if rc == 0 else "failed", exit_code=rc)
    except KeyboardInterrupt:
        record.update(status="cancelled", error="Interactive session interrupted.")
    except OSError as exc:
        record.update(status="failed", error=str(exc))
    finally:
        record["after"] = snapshot(root, cfg)
        record["changes"] = changed_since(record["before"], record["after"])
        if record["changes"].get("protected"):
            record["protected_changes"] = record["changes"]["protected"]
            print(safe_terminal("WARNING: protected files changed during this session (agent/Git configuration or hooks): "
                                + ", ".join(record["protected_changes"][:10]) + ". Review them before running agents again."),
                  file=sys.stderr, flush=True)
        record["finished"] = now()
        record["answer_excerpt"] = "Interactive Codex session ended. agentctl cannot observe its final answer, usage, or tests; record your own notes and run agentctl verify."
        Store(root).save(record)
        checkpoint(root, cfg, record)
    return record


def print_json(value):
    print(json.dumps(value, indent=2, ensure_ascii=False))


def dispatch(args):
    if args.command == "settings":
        # Needs no project, so it still works when a project config is being migrated.
        from .common import DEFAULTS, load_user_config, save_user_settings, user_config_path
        updates = {key: value for key, value in (("codex_bin", args.codex_bin), ("opencode_bin", args.opencode_bin),
                                                 ("claude_cli_path", args.claude_cli_path), ("local_model", args.local_model),
                                                 ("web_research", args.web_research)) if value is not None}
        values = save_user_settings(updates) if updates else load_user_config()
        print_json({"path": str(user_config_path()),
                    "codex_bin": values.get("codex_bin", DEFAULTS["codex_bin"]),
                    "opencode_bin": values.get("opencode_bin", DEFAULTS["opencode_bin"]),
                    "web_research": values.get("web_research", "on"),
                    "local_model": values.get("local_model"), "claude_cli_path": values.get("claude_cli_path")})
        return 0
    if args.command == "dashboard":
        from .dashboard import serve_dashboard
        root = None
        if not args.demo and (args.directory is not None or sys.platform not in {"win32", "darwin"}):
            root = project_root(args.directory or ".")
        return serve_dashboard(root, args.port, not args.no_browser, args.demo)
    if args.command == "workflow":
        if args.workflow_command == "list":
            print_json(catalog())
            return 0
        if args.workflow_command == "export" or args.dry_run:
            print_json(template_config(args.name, args.backend, args.write_scope, args.model))
            print("No models launched. Copy the agents and workflow into .agentctl/agents.json to customize them.", file=sys.stderr)
            return 0
    directory = args.directory if args.directory is not None else "."
    root = project_root(args.path if args.command == "init" and args.path else directory)
    if args.command == "agents" and args.agents_command == "init":
        root = Path(directory).expanduser().resolve()
        if not root.is_dir():
            raise UserError("Agent project directory does not exist.")
    cfg = load_config(root)
    cmd = args.command
    if cmd == "agents":
        from .agent_commands import dispatch_agents
        return dispatch_agents(root, cfg, args)
    if cmd == "init":
        print_json(initialize(root))
        print("Ready. Try: agentctl context \"your task\"")
        return 0
    if cmd == "inspect":
        r = report(inventory(root, cfg))
        if args.json:
            print_json(r)
        else:
            print(f"{r['files_scanned']} text files scanned. Languages: {r['languages']}")
            for h in r["helpers"]:
                print(safe_terminal(f"{h['action']}: {h['file']} — {h['reason']}"))
            print("Command candidates (not executed):")
            for c in r["commands"]:
                print(safe_terminal(f"  {c['command']} [cwd: {c['cwd']}; source: {c['source']} ]"))
            print(f"Omissions: {r['omitted']}")
        return 0
    if cmd == "doctor":
        print_json(doctor(cfg))
        return 0
    if cmd == "workflow":
        with lock(state_dir(root) / "operation.lock"):
            record = prepare_template(root, cfg, args.name, args.goal, args.backend, args.write_scope,
                                      args.model, includes=args.include)
            record = execute_run(root, cfg, record)
        print_run(record)
        print("Inspect the reviewer findings and draft artifacts before accepting or delivering this work.")
        return 0 if run_succeeded(record) else 1
    if cmd == "models":
        action = args.model_command
        if action == "list":
            print_json(Ollama(cfg).request("/api/tags"))
        elif action == "status":
            print_json(Ollama(cfg).request("/api/ps"))
        return 0
    if not (cmd in {"start", "context"} and args.backend == "claude-sdk"):
        require_init(root)
    store = Store(root)
    if cmd == "recover":
        from .recovery import continue_run, preview
        if args.proceed:
            record = continue_run(root, cfg, args.id, quiet=args.json)
            print_json(record) if args.json else print_run(record)
            return 0 if run_succeeded(record) else 1
        report = preview(root, cfg, store.get(args.id))
        if args.json:
            print_json(report)
        else:
            status = "Ready" if report["recoverable"] else "Blocked"
            print(safe_terminal(f"{status} · {report['action']}"))
            for reason in report["reasons"]:
                print(safe_terminal(reason))
            if report["recoverable"]:
                remaining = report["remaining"]
                print(f"Attempt {report['attempt']} · {remaining['seconds']} seconds left")
                print(safe_terminal(f"Continue with agentctl recover {args.id} --continue"))
        return 0 if report["recoverable"] else 1
    if cmd == "decide":
        from .readiness import decide
        with lock(state_dir(root) / "operation.lock"):
            decision = decide(root, cfg, args.id, args.criterion, args.approve, args.note)
        print(safe_terminal(f"{args.criterion} {decision['decision']} · {decision['id']}"))
        if decision.get("warning"):
            print(decision["warning"], file=sys.stderr)
        print(safe_terminal(f"Check the handoff with agentctl readiness {args.id}"))
        return 0
    if cmd == "readiness":
        from .readiness import assess, format_report
        record = store.get(args.id)
        result = assess(record, snapshot(root, cfg))
        if args.json:
            print_json(result)
        else:
            print(safe_terminal(format_report(result)))
        return 0 if result["ready"] else 1
    if cmd == "status":
        if args.id:
            rec = store.get(args.id)
            current = snapshot(root, cfg)
            if args.json:
                print_json(rec)
            else:
                print_run(rec)
                print(verification_state(rec, current))
                print("Changes since run: " + json.dumps(changed_since(rec.get("after", rec["before"]), current)))
        else:
            records = store.list()
            if args.json:
                print_json([{k: r.get(k) for k in ["id", "created", "goal", "status", "backend", "usage"]} for r in records])
            else:
                for r in records:
                    print(safe_terminal(f"{r['id']}  {r['status']:18} {r['backend']:11} {r['goal'][:75]}"))
                if not records:
                    print("No runs yet.")
        return 0
    with lock(state_dir(root) / "operation.lock"):
        if cmd in {"start", "context", "resume"}:
            carry, extra, parent = "", "", None
            if cmd == "resume":
                handoff_path = state_dir(root) / "handoff.json"
                saved = json.loads(read_text(handoff_path)) if handoff_path.exists() else {}
                prior_id = args.run_id or saved.get("run_id")
                previous = store.get(prior_id) if prior_id else store.latest_task()
                parent = previous["id"]
                objective = previous.get("objective", previous["goal"])
                goal = f"Original task: {objective}\nNext instruction: {args.followup}"
                backend = args.backend or previous["backend"]
                if saved.get("run_id") == parent:
                    carry = read_text(state_dir(root) / "HANDOFF.md")
                    before = saved["snapshot"]
                else:
                    carry = f"Run {parent}: {previous['status']}\n{previous.get('answer_excerpt', '')}\nArtifacts: {previous['folder']}"
                    before = previous.get("after", previous["before"])
                extra = "Changes since prior snapshot: " + json.dumps(changed_since(before, snapshot(root, cfg)))
            else:
                goal, backend = args.goal, args.backend
            permission = previous["permission"] if cmd == "resume" else "workspace-write"
            if args.read_only or backend in {"local", "codex-local"}:
                permission = "read-only"
            model = args.model or (previous.get("model") if cmd == "resume" and backend == previous["backend"] else None)
            if backend == "claude-sdk":
                if permission != "workspace-write" or args.interactive:
                    raise UserError("Managed feedback uses exclusive scheduling and project-defined agent scopes; use agents.json to configure readers and writers.")
                from .agent_config import prepare_feedback
                workflow = args.agent_workflow or (previous.get("agent_workflow") if cmd == "resume" else None) or "default"
                agent_config = args.agents_config or (previous.get("agents_config_source") if cmd == "resume" and previous["backend"] == "claude-sdk" else None)
                rec = prepare_feedback(root, cfg, goal, workflow, agent_config, args.include,
                                       carry=carry, extra=extra, parent=parent, model=model, budget=args.budget,
                                       allow_swarm=bool(args.agent_workflow), requirements=requirements.from_cli(args, root),
                                       interactive_requirements=True, resume_from=previous if cmd == "resume" else None)
            else:
                if requirements.from_cli(args, root):
                    raise UserError("Requirements flags apply to workflows with a planning lead.")
                rec = prepare_run(root, cfg, goal, backend, permission, args.include, args.budget, carry, extra, parent, model)
            if cmd == "resume":
                rec["objective"] = objective
                store.save(rec)
            print(packet_summary(rec["manifest"]), flush=True)
            if cmd == "context" or args.prepare_only:
                print_run(rec)
                print(f"To execute: agentctl run {rec['id']}")
                return 0
            rec = interactive(root, cfg, rec) if args.interactive else execute_run(root, cfg, rec)
            print_run(rec)
            return 0 if run_succeeded(rec, interactive_ok=True) else 1
        if cmd == "run":
            rec = execute_run(root, cfg, store.get(args.id) if args.id else store.latest_task())
            print_run(rec)
            return 0 if run_succeeded(rec) else 1
        if cmd == "checkpoint":
            print(checkpoint(root, cfg, store.get(args.run_id) if args.run_id else None, args.note, args.next_action))
            return 0
        if cmd == "verify":
            argv = args.argv
            if argv[:1] == ["--rattle"]:  # `verify ID --rattle` lands in the remainder
                args.rattle, argv = True, argv[1:]
            argv = argv[1:] if argv[:1] == ["--"] else argv
            result = verify(root, cfg, args.id, argv, rattle=args.rattle)
            print_json(result)
            return result["exit_code"] if result["exit_code"] in range(1, 126) else 0 if result["exit_code"] == 0 else 1
    return 0


def main(argv=None):
    try:
        return dispatch(parser().parse_args(argv))
    except (UserError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(safe_terminal(f"agentctl: {exc}"), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
