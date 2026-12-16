"""Local dashboard over agentctl's existing context, runner, history and workflows."""
from __future__ import annotations

import copy
import errno
import hmac
import importlib.util
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
import json
from pathlib import Path
import secrets
import shutil
import socket
from socketserver import TCPServer
import sys
import tempfile
import threading
from urllib.parse import parse_qs, urlsplit
import webbrowser

from . import __version__
from .access_review import review as describe_access, fingerprint
from .adapters import connection_info, event_summary, process_connections, provider_argv
from .agent_config import run_succeeded
from .common import (Store, UserError, executable_setting, load_config, lock, new_id, now, read_text, run_command,
                     safe_terminal, save_user_settings, state_dir, user_config_dir, user_config_path, user_setting, write_json)
from .skills import read_skill
from .dashboard_teams import agent_file, preview_swarm_example, read_team_config, save_swarm_example, save_team, team_state
from .draft_session import DraftSession
from .project import ensure_initialized, initialize, inventory, redact, report, snapshot
from .model_catalog import model_choices
from .processes import native_argv, split_command
from .runner import execute_run, prepare_run, verify
from .run_access import validate_agent_access, write_scopes
from . import execution_plan, retention
from .uninstall import finish_uninstall, installation, remove_schedules
from .team_draft import draft_team
from .workflows import catalog, prepare_template, template_config

ACTIVE = {"preparing", "running", "stopping"}
TERMINAL = {"completed", "failed", "cancelled", "blocked", "scope_violation", "interrupted"}


def bounded_text(value, field, limit=12000, empty=False):
    if not isinstance(value, str) or len(value) > limit or (not empty and not value.strip()):
        raise UserError(f"{field} must be {'a string' if empty else 'nonempty text'} of at most {limit} characters.")
    if "\x00" in value:
        raise UserError(f"{field} cannot contain a NUL character.")
    return value.strip()


class Dashboard:
    def __init__(self, root, cfg=None, demo=False):
        self.root = Path(root).resolve()
        ensure_initialized(self.root)
        self.cfg = cfg or load_config(self.root)
        self.demo = demo
        self.install_path = None if demo else installation()
        self.guard = threading.RLock()
        self.draft_guard = threading.Lock()
        self.drafts = DraftSession(self.draft_team)
        self.closed = threading.Event()
        self.wake = threading.Event()
        self.active = {}
        self.access_port = None
        self.verifying = False
        self.verify_stop = threading.Event()
        self.verify_thread = None
        self.settings_path = state_dir(self.root) / "dashboard-settings.json"
        self.jobs_path = state_dir(self.root) / "dashboard-jobs.json"
        self.settings = {key: self.cfg[key] for key in ("codex_bin", "opencode_bin", "local_model", "web_research")}
        self.jobs = []
        self.lease = None
        if self.settings_path.exists() and not demo:
            # Executable paths are no longer read from the project: a repository could ship this file.
            try:
                saved = json.loads(read_text(self.settings_path))
            except ValueError:
                saved = {}
            ignored = {k: v for k, v in saved.items() if k in self.settings and v != self.settings[k]} if isinstance(saved, dict) else {}
            if ignored:
                print(safe_terminal(f"Ignored executable paths in {self.settings_path}: {', '.join(ignored)}. "
                                    f"Glass now keeps them in {user_config_path()}; set them again under Connections "
                                    "if you trust them."), file=sys.stderr, flush=True)
        self.instance_lease = lock(state_dir(self.root) / "dashboard.lock")
        self.instance_lease.__enter__()
        try:
            self.restore_jobs()
            self.persist()
            self.scheduler = threading.Thread(target=self.schedule, name="agentctl-scheduler", daemon=True)
            self.scheduler.start()
        except Exception:
            self.instance_lease.__exit__(*sys.exc_info())
            raise

    def restore_jobs(self):
        if self.jobs_path.exists():
            self.jobs = json.loads(read_text(self.jobs_path))
            if not isinstance(self.jobs, list) or not all(isinstance(j, dict) for j in self.jobs):
                raise UserError("Invalid dashboard task storage.")
            for job in self.jobs:
                if job["status"] in ACTIVE | {"queued"}:
                    job.update(status="interrupted", finished=now(),
                               error="Dashboard stopped before this job finished. Inspect logs, then explicitly retry.")
                    if job.get("run_id"):
                        try:
                            rec = Store(self.root).get(job["run_id"])
                            if rec.get("workflow_type") == "feedback":
                                # CLI recovery may own this same run. Only interrupt the dashboard job.
                                job["error"] = "Dashboard stopped. Preview recovery in Results before retrying."
                            elif rec["status"] == "running":
                                rec.update(status="interrupted", finished=now(), error=job["error"])
                                Store(self.root).save(rec)
                        except UserError:
                            pass

    def persist(self):
        write_json(self.jobs_path, self.jobs)

    def config(self):
        return dict(self.cfg, **self.settings)

    def models(self, backend):
        if self.demo:
            raise UserError("The demo has no connected models.")
        cli_path = self.config().get("claude_cli_path") if backend == "claude-sdk" else None
        return model_choices(backend, self.config(), cli_path)

    def enqueue(self, spec, *, team_revision=None, wait_for_stop=None, swarm=False):
        if not isinstance(spec, dict):
            raise UserError("Expected a task object.")
        goal = bounded_text(spec.get("goal"), "Task")
        backend = spec.get("backend", "codex")
        permission = spec.get("permission", "read-only")
        if backend not in {"codex", "opencode", "local", "codex-local", "claude-sdk"}:
            raise UserError("Unknown backend.")
        if permission not in {"read-only", "workspace-write"}:
            raise UserError("Unknown permission.")
        if backend == "opencode" and permission != "workspace-write":
            raise UserError("OpenCode is CLI-managed and runs exclusively. Choose CLI-managed in the task form.")
        agent_workflow = spec.get("agent_workflow") or "default"
        template = spec.get("template")
        requirements = None
        if backend == "claude-sdk":
            if permission != "workspace-write":
                raise UserError("Managed feedback workflows use exclusive scheduling; configure individual agent scopes in agents.json.")
            if template:
                definitions = template_config(template, spec.get("template_backend", "codex"))
                agent_workflow = template
            else:
                from .agent_config import load_agents
                definitions, _ = load_agents(self.root)
                if agent_workflow not in definitions["workflows"]:
                    raise UserError("Unknown managed feedback workflow.")
            if (definitions["workflows"][agent_workflow]["type"] == "swarm") != swarm:
                raise UserError("Select Swarm and choose a saved swarm workflow to launch competing candidates.")
            if definitions["workflows"][agent_workflow].get("planner"):
                from .requirements import validate_requirements
                requirements = validate_requirements(spec.get("requirements"), workflow=definitions["workflows"][agent_workflow])
            if not template and not self.demo:
                from .trust import require_trust
                require_trust(self.root, definitions)
        if backend in {"local", "codex-local"} and permission != "read-only":
            raise UserError("Local backends are read-only.")
        model = bounded_text(spec.get("model") or "", "Model", 200, empty=True) or None
        name = bounded_text(spec.get("name") or goal[:60], "Name", 100)
        includes = spec.get("includes", [])
        if not isinstance(includes, list) or len(includes) > 30 or not all(isinstance(x, str) for x in includes):
            raise UserError("Includes must be an array of at most 30 relative file paths.")
        for path in includes:
            if not path or Path(path).is_absolute() or ".." in Path(path).parts:
                raise UserError("Includes must stay inside the project.")
        depends = spec.get("depends_on", [])
        if not isinstance(depends, list) or len(depends) > 30:
            raise UserError("Dependencies must be an array of job IDs.")
        scope = spec.get("write_scope")
        if scope is not None and (not isinstance(scope, list) or not all(isinstance(p, str) and p and not Path(p).is_absolute() and ".." not in Path(p).parts for p in scope)):
            raise UserError("Write scopes must be relative paths or globs inside the project.")
        with self.guard:
            if self.closed.is_set():
                raise UserError("Dashboard is shutting down.")
            known = {j["id"] for j in self.jobs}
            if any(not isinstance(x, str) or x not in known for x in depends):
                raise UserError("A dependency does not exist.")
            if sum(j["status"] in ACTIVE | {"queued"} for j in self.jobs) >= 30:
                raise UserError("The queue is full (30 outstanding tasks).")
            job = {"id": new_id(), "created": now(), "name": name, "goal": goal, "backend": backend,
                   "permission": permission, "model": model, "includes": includes,
                   "depends_on": depends, "parent": spec.get("parent"), "run_id": None, "write_scope": scope,
                   "agent_workflow": agent_workflow if backend == "claude-sdk" else None,
                   "template": template, "template_backend": spec.get("template_backend", "codex") if template else None,
                   "status": "queued", "connection": connection_info(self.root, backend, model, self.config())}
            if requirements:
                job["requirements"] = requirements
            if swarm:
                job["swarm"] = True
            if team_revision is not None:
                job["team_revision"] = team_revision
            if backend == "claude-sdk":
                from .adapters import lead_identity
                job["lead"] = lead_identity(self.root, self.config(), definitions, agent_workflow, model)
            if wait_for_stop is not None:
                job["wait_for_stop"] = wait_for_stop
            self.jobs.append(job)
            self.persist()
            self.wake.set()
            return copy.deepcopy(job)

    def launch_workflow(self, spec):
        name = spec.get("workflow")
        if name not in {x["name"] for x in catalog()}:
            raise UserError("Unknown workflow.")
        # A built-in template runs as one managed job; its roles coordinate through the controller.
        return self.enqueue({"name": name, "goal": spec.get("goal"), "backend": "claude-sdk", "permission": "workspace-write",
                             "template": name, "template_backend": spec.get("backend", "codex"),
                             "model": spec.get("model"), "includes": spec.get("includes", [])})

    def find(self, ident):
        for job in self.jobs:
            if job["id"] == ident:
                return job
        raise UserError("No matching dashboard task.")

    def cancel(self, ident):
        with self.guard:
            job = self.find(ident)
            if job["status"] == "queued":
                job.update(status="cancelled", finished=now())
            elif ident in self.active:
                job["status"] = "stopping"
                self.active[ident]["stop"].set()
            else:
                raise UserError("This task is no longer running or queued.")
            self.persist()
            self.wake.set()
            return {"ok": True}

    def followup(self, ident, spec):
        with self.guard:
            return self.enqueue(self.followup_spec(ident, spec))

    def followup_spec(self, ident, spec):
        old = self.find(ident)
        if old["status"] not in TERMINAL:
            raise UserError("Wait for the current task to finish, or cancel it before sending a follow-up.")
        return {"name": spec.get("name") or old["name"],
                                 "goal": bounded_text(spec.get("goal"), "Follow-up"), "requirements": spec.get("requirements"),
                                 "backend": spec.get("backend", old["backend"]),
                                 "permission": old["permission"], "model": spec.get("model", old["model"]),
                                 "includes": old["includes"], "write_scope": old.get("write_scope"), "parent": ident,
                                 "agent_workflow": old.get("agent_workflow"), "template": old.get("template"),
                                 "template_backend": old.get("template_backend")}

    def access_review(self, route, body):
        spec = body
        if route == "/api/workflow":
            spec = {"template": body.get("workflow"), "template_backend": body.get("backend", "codex"),
                    "model": body.get("model"), "includes": body.get("includes", [])}
        elif route in {"/api/team/launch", "/api/swarm"}:
            spec = {"backend": "claude-sdk", "agent_workflow": body.get("workflow")}
        elif route == "/api/followup":
            spec = self.followup_spec(body.get("id"), body)
        elif route != "/api/jobs":
            raise UserError("This action has no launch access review.")
        return describe_access(self.root, self.config(), spec)

    def schedule(self):
        while not self.closed.is_set():
            self.wake.wait(0.2)
            self.wake.clear()
            with self.guard:
                if self.verifying:
                    continue
                statuses = {j["id"]: j["status"] for j in self.jobs}
                for job in self.jobs:
                    if job["status"] != "queued":
                        continue
                    if job.get("wait_for_stop") in self.active:
                        continue
                    deps = [statuses[x] for x in job["depends_on"]]
                    if any(s in TERMINAL - {"completed"} for s in deps):
                        job.update(status="blocked", finished=now(), error="A dependency did not complete.")
                        self.persist()
                        continue
                    if any(s != "completed" for s in deps):
                        continue
                    active_jobs = [self.find(i) for i in self.active]
                    writer = job["permission"] == "workspace-write"
                    if len(active_jobs) >= self.cfg["max_workers"] or (writer and active_jobs):
                        continue
                    if any(j["permission"] == "workspace-write" for j in active_jobs):
                        continue
                    local = job["backend"] in {"local", "codex-local"}
                    if local and any(j["backend"] in {"local", "codex-local"} for j in active_jobs):
                        continue
                    if self.lease is None:
                        lease = lock(state_dir(self.root) / "operation.lock")
                        try:
                            lease.__enter__()
                        except UserError:
                            job["waiting_reason"] = "Another agentctl operation owns this workspace."
                            continue
                        self.lease = lease
                    job.pop("waiting_reason", None)
                    job.update(status="preparing", started=now())
                    control = {"stop": threading.Event()}
                    worker = threading.Thread(target=self.work, args=(job, control["stop"]), daemon=True)
                    control["thread"] = worker
                    self.active[job["id"]] = control
                    self.persist()
                    worker.start()
                if not self.active and self.lease:
                    self.lease.__exit__(None, None, None)
                    self.lease = None
    def work(self, job, stop):
        rec = None
        operator_access = None
        try:
            cfg = self.config()
            if job.get("reviewed_access") and job["reviewed_access"] != fingerprint(describe_access(self.root, cfg, job)):
                raise UserError("Run access changed while the task was queued. Review access and launch again.")
            if not self.demo:
                with self.guard:
                    self.forget_runs(retention.prune(self.root, keep=self.referenced_runs()))
            carry, dependencies, parent_run = "", [], None
            with self.guard:
                if job.get("parent"):
                    old = self.find(job["parent"])
                    if old.get("run_id"):
                        prior = Store(self.root).get(old["run_id"])
                        parent_run = prior["id"]
                        carry = f"Previous task: {old['goal']}\nReported result:\n{prior.get('answer_excerpt', '')}"
                for ident in job["depends_on"]:
                    dep = self.find(ident)
                    # A managed process can exit cleanly with a rejected review
                    # or failed checks. Apply the CLI's success rule before handoff.
                    prior = Store(self.root).get(dep["run_id"]) if dep.get("run_id") else None
                    if not prior or not run_succeeded(prior):
                        outcome = (prior.get("loop_outcome") or prior["status"]) if prior else "missing run"
                        job.update(status="blocked", finished=now(),
                                   error=f"Dependency {dep['name']} did not succeed ({outcome}).")
                        return
                    dependencies.append(f"{dep['name']}: {prior.get('answer_excerpt', '')[:1800]}\nArtifacts: {prior['folder']}")
            if stop.is_set():
                raise UserError("Run cancelled before context preparation.")
            if job.get("template"):
                rec = prepare_template(self.root, cfg, job["template"], job["goal"], job["template_backend"], model=job["model"],
                                       includes=job["includes"], carry=carry, extra="\n\n".join(dependencies), parent=parent_run)
            elif job["backend"] == "claude-sdk":
                from .agent_config import prepare_feedback
                if "team_revision" in job and job["team_revision"] != read_team_config(self.root)[1]:
                    raise UserError("Agent definitions changed after this team was queued. Launch it again from Teams.")
                rec = prepare_feedback(self.root, cfg, job["goal"], job.get("agent_workflow") or "default",
                                       includes=job["includes"], carry=carry, extra="\n\n".join(dependencies),
                                       parent=parent_run, model=job["model"], requirements=job.get("requirements"),
                                       expected_agent_digest=job.get("reviewed_agent_revision"), allow_swarm=job.get("swarm", False))
            else:
                rec = prepare_run(self.root, cfg, job["goal"], job["backend"], job["permission"],
                                  includes=job["includes"], model=job["model"], carry=carry,
                                  extra="\n\n".join(dependencies), parent=parent_run, write_scope=job.get("write_scope"))
            with self.guard:
                job.update(run_id=rec["id"], status="stopping" if stop.is_set() else "running")
                job["connection"] = connection_info(self.root, job["backend"], job["model"], cfg)
                if self.access_port and rec.get("workflow_type") in {"single", "feedback"}:
                    operator_access = {"id": job["id"], "port": self.access_port, "token": secrets.token_urlsafe(32)}
                    self.active[job["id"]]["access"] = {
                        "token": operator_access["token"], "scopes": {},
                        "config": json.loads(read_text(Path(rec["folder"]) / "agents-config.json")),
                        "workflow": rec["agent_workflow"],
                    }
                self.persist()
            execute_run(self.root, cfg, rec, stop=stop, quiet=True, observer=self.observed, operator_access=operator_access)
            with self.guard:
                job.update(status=rec["status"], finished=now())
                if rec.get("error"):
                    job["error"] = rec["error"]
                elif rec.get("provider_error"):
                    job["error"] = redact(json.dumps(rec["provider_error"]))
        except Exception as exc:
            with self.guard:
                job.update(status="cancelled" if stop.is_set() else "failed", finished=now(), error=str(exc))
                if rec:
                    rec.update(status=job["status"], finished=now(), error=str(exc))
                    Store(self.root).save(rec)
        finally:
            with self.guard:
                self.active.pop(job["id"], None)
                self.persist()
                self.wake.set()

    def observed(self, record, event):
        # The runner stores events and metadata; callbacks never mutate source or run tools.
        self.wake.set()

    def update_settings(self, supplied):
        if self.demo:
            raise UserError("Demo connections are synthetic fixtures. Start without --demo to configure real CLIs.")
        with self.guard:
            if self.active:
                raise UserError("Wait for active tasks to finish before changing connections.")
            changes = {key: executable_setting(key, bounded_text(supplied[key], key, 1000))
                       for key in ("codex_bin", "opencode_bin") if key in supplied}
            if "web_research" in supplied:
                changes["web_research"] = user_setting("web_research", supplied["web_research"])
            if "local_model" in supplied:
                changes["local_model"] = bounded_text(supplied["local_model"], "Local model", 200, empty=True)
            # Saved per user, outside the project, so a repository cannot choose what Glass runs.
            save_user_settings(changes)
            if changes.get("local_model") == "":
                changes["local_model"] = load_config(self.root)["local_model"]
            self.settings = dict(self.settings, **changes)
        return self.settings

    def probe(self, backend):
        if backend not in {"codex", "opencode"}:
            raise UserError("Choose Codex or OpenCode.")
        binary = self.config()[backend + "_bin"]
        try:
            argv = native_argv(provider_argv(self.config(), backend))
            resolved = shutil.which(argv[0])
            if not resolved:
                raise OSError("Executable not found. Set its absolute path.")
        except OSError as exc:
            return {"available": False, "binary": binary, "message": str(exc)}
        result = run_command([*argv, "--version"], self.root, timeout=8)
        return {"available": bool(result and result.returncode == 0), "binary": resolved,
                "message": redact((result.stdout + result.stderr).decode(errors="replace")[:2000]) if result else "Version check timed out.",
                "note": "Version check only; provider authentication was not tested."}

    def state(self):
        with self.guard:
            jobs = copy.deepcopy(self.jobs)
            settings = dict(self.settings)
            verifying = self.verifying
        store = Store(self.root)
        records = {r["id"]: r for r in store.list(200, summary=True)}
        if any(job.get("run_id") and job["status"] in TERMINAL and job["run_id"] not in records for job in jobs):
            existing = store.ids()
            jobs = [job for job in jobs if not job.get("run_id") or job["status"] not in TERMINAL or job["run_id"] in existing]
        linked = {j.get("run_id") for j in jobs}
        for rec in reversed(list(records.values())):
            if rec["id"] not in linked and rec.get("agent_workflow") and rec["status"] != "prepared":
                jobs.append({"id": rec["id"], "run_id": rec["id"], "name": "Managed · " + rec["goal"][:55],
                             "goal": rec["goal"], "created": rec["created"], "started": rec.get("started"),
                             "finished": rec.get("finished"), "status": rec["status"], "backend": "claude-sdk",
                             "permission": rec["permission"], "model": rec.get("model"), "includes": rec.get("includes", []),
                             "agent_workflow": rec["agent_workflow"], "external": True,
                             "connection": connection_info(self.root, "claude-sdk", cfg=self.config()),
                             "error": rec.get("error")})
        visible_runs = set()
        for job in jobs:
            rec = records.get(job.get("run_id"), {})
            if rec:
                visible_runs.add(rec["id"])
                if (job["status"] == "interrupted" and rec.get("workflow_type") == "feedback"
                        and rec["status"] in TERMINAL):
                    job.update(status=rec["status"], finished=rec.get("finished"), error=rec.get("error"))
                job["run"] = {k: rec.get(k) for k in ("id", "status", "pid", "usage", "reported_cost_usd", "elapsed_seconds",
                                                     "answer_excerpt", "commands_observed", "changes", "checks", "evidence", "manifest",
                                                     "error", "provider_error", "argv", "thread_id", "folder",
                                                     "agent_activity", "agent_sessions", "loop_outcome", "loop_iteration", "workflow_type",
                                                     "lead", "reported_model", "final_review", "attempt")}
                job["run"]["agent_names"] = rec.get("agent_names", [])
                job["sockets"] = process_connections(rec.get("pid")) if job["status"] in ACTIVE else []
        history = [{k: r.get(k) for k in ("id", "goal", "created", "backend", "status", "usage", "folder")}
                   for r in records.values() if r["id"] not in visible_runs]
        managed = {"configured": False, "workflows": [], "sdk_installed": importlib.util.find_spec("claude_agent_sdk") is not None}
        try:
            from .agent_config import load_agents
            definitions, _ = load_agents(self.root)
            workflows = definitions["workflows"]
            managed.update(configured=True,
                           workflows=[name for name, spec in workflows.items() if spec["type"] != "swarm"])
        except (UserError, ValueError, OSError) as exc:
            managed["message"] = str(exc)
        return {"version": __version__, "root": str(self.root), "project": self.root.name, "demo": self.demo, "managed": managed,
                "storage": {"project": str(state_dir(self.root)), "profile": str(user_config_dir()),
                            "install": str(self.install_path) if self.install_path else None},
                "jobs": list(reversed(jobs)), "history": history, "settings": settings, "verifying": verifying,
                "backends": [{"id": b, "binary": settings[b + "_bin"], "resolved": shutil.which(settings[b + "_bin"]),
                              "connection": connection_info(self.root, b, cfg=self.config())} for b in ("codex", "opencode")],
                "workflows": catalog(), "max_workers": self.cfg["max_workers"],
                "socket_observation": ("Linux process-tree TCP sample; proxies may hide the upstream destination."
                                       if sys.platform.startswith("linux") else "Process socket sampling is available on Linux.")}

    def referenced_runs(self):
        return retention.referenced_runs(self.jobs)

    def forget_runs(self, deleted):
        if deleted:
            removed = set(deleted)
            self.jobs = [job for job in self.jobs if job.get("run_id") not in removed]
            self.persist()

    def manage_retention(self, body):
        if self.demo:
            raise UserError("Open a project dashboard to manage retention.")
        action = body.get("action")
        if action == "policy":
            return {"days": retention.save_policy(self.root, body.get("days"))}
        if action == "open":
            return retention.open_folder(self.root)
        if action != "delete" or body.get("confirm") is not True:
            raise UserError("Confirm the selected run deletion.")
        if not isinstance(body.get("ids"), list):
            raise UserError("Select finished runs to delete.")
        with self.guard, lock(state_dir(self.root) / "operation.lock"):
            deleted = retention.prune(self.root, ids=body["ids"], keep=self.referenced_runs())
            self.forget_runs(deleted)
        return {"deleted": deleted}

    def setup(self, agents=False):
        """Initialize the selected workspace from the dashboard setup flow."""
        with self.guard, lock(state_dir(self.root) / "operation.lock"):
            result = initialize(self.root)
            if agents:
                from .agent_config import initialize_agents
                result["agents"] = initialize_agents(self.root)
            self.cfg = load_config(self.root)
            return result

    def save_team(self, body, *, swarm_example=False):
        if self.demo:
            raise UserError("Open a project dashboard to save a team.")
        with self.guard:
            if self.active or self.verifying or any(j["status"] == "queued" for j in self.jobs):
                raise UserError("Wait for the task queue to become idle before saving agent definitions.")
            with lock(state_dir(self.root) / "operation.lock"):
                if swarm_example:
                    return save_swarm_example(self.root, body)
                return save_team(self.root, body)

    def trust_team(self, body):
        if self.demo:
            raise UserError("Open a project dashboard to approve project commands.")
        from .trust import grant_trust
        expected = body.get("sha256")
        if not isinstance(expected, str) or not expected:
            raise UserError("Review the listed commands, then approve them.")
        with self.guard:
            config, _ = read_team_config(self.root)
            grant_trust(self.root, config, expected)
        return team_state(self.root)

    def launch_team(self, body, *, swarm=False):
        if self.demo:
            raise UserError("Open a project dashboard to launch a team.")
        with self.guard:
            config, revision = read_team_config(self.root)
            workflow = body.get("workflow")
            if revision is None or body.get("revision") != revision:
                raise UserError("Save or reload the team before launching.")
            if workflow not in config["workflows"]:
                raise UserError("Choose a saved workflow.")
            return self.enqueue({"name": workflow, "goal": body.get("goal"), "backend": "claude-sdk",
                                 "permission": "workspace-write", "agent_workflow": workflow, "requirements": body.get("requirements")},
                                team_revision=revision, swarm=swarm)

    def draft_team(self, body, *, stop=None, progress=None):
        goal = bounded_text(body.get("goal"), "Task")
        model = bounded_text(body.get("model") or "", "Draft model", 200, empty=True) or None
        if self.demo:
            raise UserError("Open a project dashboard to use the AI planner.")
        if not self.draft_guard.acquire(blocking=False):
            raise UserError("Glass is already drafting a team for this workspace.")
        try:
            config, revision = read_team_config(self.root)
            result = draft_team(goal, body.get("mode"), body.get("backends"), config, self.config(),
                                stop if stop is not None else self.closed, provider=body.get("provider", "codex"),
                                model=model, progress=progress)
            return dict(result, revision=revision)
        finally:
            self.draft_guard.release()

    def agent_message(self, ident, recipient, message):
        from .agent_runtime import send_mail
        record = self.run_record(ident)
        if record["backend"] != "claude-sdk":
            raise UserError("Messages require a managed agent workflow.")
        result = send_mail(record["folder"], record["agent_names"], "operator", recipient, message)
        return {"queued": result, "delivery": "Next message-tool read or agent invocation; no interruption."}

    def run_access(self, ident, update=None):
        with self.guard:
            job = self.find(ident)
            status = job["status"]
            if status not in {"queued", "preparing", "running"}:
                raise UserError("This task is no longer queued or running.")
            access = self.active.get(ident, {}).get("access")
            if access and status == "running":
                config, workflow = access["config"], access["workflow"]
                if update is not None:
                    actor = bounded_text(update.get("agent"), "Agent", 40)
                    scopes = write_scopes(update.get("scope"))
                    validate_agent_access(config, workflow, actor, scopes)
                    if config["workflows"][workflow]["type"] == "feedback":
                        from .recovery import Journal
                        Journal.mark_access_change(self.root, job["run_id"])
                    access["scopes"][actor] = scopes
                    return {"message": "Write access updated for the agent’s next invocation."}
                spec = config["workflows"][workflow]
                read_only = {spec.get("reviewer"), *spec.get("prerequisites", [])}
                return {"kind": "managed", "agents": [
                    {"name": name, "scope": access["scopes"].get(name, agent["write_scope"])}
                    for name, agent in config["agents"].items()
                    if agent["backend"] in {"codex", "claude-sdk"} and name not in read_only]}
            if job["backend"] != "codex":
                raise UserError("Write access changes are available for Codex runs and active managed feedback or single-agent runs.")
            if update is None:
                return {"kind": "queued" if status == "queued" else "restart",
                        "scope": (job.get("write_scope") or ["**"]) if job["permission"] == "workspace-write" else []}
            scopes = write_scopes(update.get("scope"))
            permission = "workspace-write" if scopes else "read-only"
            if status == "queued":
                if job.get("reviewed_access") and job["reviewed_access"] != fingerprint(describe_access(self.root, self.config(), job)):
                    raise UserError("Run access changed. Review it and launch a fresh task.")
                job.update(permission=permission, write_scope=scopes)
                if job.get("reviewed_access"):
                    job["reviewed_access"] = fingerprint(describe_access(self.root, self.config(), job))
                self.persist()
                self.wake.set()
                return {"message": "Write access updated for the queued task."}
            if update.get("restart") is not True:
                raise UserError("This task started. Confirm stopping and rerunning it to change access.")
            if any(other["status"] == "queued" and ident in other["depends_on"] for other in self.jobs):
                raise UserError("This run has queued dependents. Adjust their workflow before restarting it.")
            result = self.enqueue(dict(job, permission=permission, write_scope=scopes, parent=ident),
                                  wait_for_stop=ident)
            self.cancel(ident)
            return {"message": "Stopping the current run and queuing it with updated access.", "job_id": result["id"]}

    def worker_scope(self, ident, actor, token):
        with self.guard:
            access = self.active.get(ident, {}).get("access")
            if not access or not secrets.compare_digest(token.encode(), access["token"].encode()):
                raise UserError("Invalid run access token.")
            return access["scopes"].get(actor)

    def run_record(self, ident):
        # IDs come from our SQLite store; artifact paths are additionally confined below.
        try:
            with self.guard:
                ident = self.find(ident).get("run_id") or ""
        except UserError:
            pass
        if not ident:
            raise UserError("The task has not started yet.")
        return Store(self.root).get(ident)

    def readiness(self, ident):
        from .readiness import assess

        record = self.run_record(ident)
        if record.get("workflow_type") != "feedback" or record["status"] not in TERMINAL:
            raise UserError("Choose a finished feedback workflow to check review readiness.")
        return assess(record, snapshot(self.root, self.cfg))

    def recovery(self, ident):
        from .recovery import preview

        record = self.run_record(ident)
        if (record.get("backend") != "claude-sdk" or record.get("workflow_type") != "feedback"
                or record["status"] not in {"interrupted", "running"}):
            raise UserError("Choose an interrupted or running managed feedback workflow to preview recovery.")
        return preview(self.root, self.config(), record)

    def events(self, ident, offset=0):
        rec = self.run_record(ident)
        folder = Path(rec["folder"])
        path = folder / "events.jsonl"
        if not folder.resolve().is_relative_to(state_dir(self.root).resolve()) or path.is_symlink():
            raise UserError("Invalid event path.")
        diagnostics = folder / "stderr.log"
        stderr = ""
        if diagnostics.is_file() and not diagnostics.is_symlink():
            with diagnostics.open("rb") as handle:
                handle.seek(max(0, diagnostics.stat().st_size - 12000))
                stderr = redact(handle.read(12000).decode(errors="replace"))
        if not path.exists():
            return {"events": [], "offset": 0, "diagnostic": stderr}
        length = path.stat().st_size
        if offset < 0 or offset > length:
            raise UserError("Invalid event offset.")
        events = []
        with path.open("rb") as handle:
            handle.seek(offset)
            for _ in range(150):
                start = handle.tell()
                line = handle.readline(1024 * 1024 + 1)
                if not line:
                    break
                if len(line) > 1024 * 1024:
                    # readline's size limit can split an already complete event.
                    # Advance only once we have the whole record, even across polls.
                    while line and not line.endswith(b"\n"):
                        line = handle.readline(1024 * 1024)
                    if not line and rec["status"] == "running":
                        handle.seek(start)
                        break
                    events.append({"kind": "status", "label": "Large event", "text": "Inspect the raw log locally."})
                    continue
                if not line.endswith(b"\n") and rec["status"] == "running":
                    handle.seek(start)
                    break
                try:
                    event = json.loads(line)
                    if not isinstance(event, dict):
                        raise ValueError()
                    value = event_summary(event)
                    # Keep the graph tied to controller observations, never to answer prose.
                    if "flow" in value and type(event.get("iteration")) is int:
                        value["flow"]["iteration"] = event["iteration"]
                    if event.get("type") == "agentctl.review.decision":
                        checks = event.get("required_checks")
                        if isinstance(checks, list):
                            value["flow"]["check_count"] = len(checks)
                        review = event.get("review")
                        if isinstance(review, dict) and isinstance(review.get("feedback"), str):
                            value["review_feedback"] = review["feedback"][:6000]
                    value["raw_type"] = event.get("type")
                    value["timestamp"] = event.get("timestamp") or event.get("time")
                    events.append(json.loads(redact(json.dumps(value))))
                except ValueError:
                    events.append({"kind": "diagnostic", "label": "CLI output", "text": redact(line.decode(errors="replace")[:4000])})
            offset = handle.tell()
        return {"events": events, "offset": offset, "diagnostic": stderr}

    def artifact(self, ident, name):
        if name not in {"PACKET.md", "answer.md", "stderr.log", "manifest.json", "launch.json", "events.jsonl",
                        "loop/state.json", "loop/messages.jsonl"}:
            raise UserError("Unknown artifact.")
        rec = self.run_record(ident)
        path = Path(rec["folder"]) / name
        if path.is_symlink() or not path.resolve().is_relative_to(state_dir(self.root).resolve()):
            raise UserError("Invalid artifact path.")
        if not path.exists():
            return "This artifact has not been written yet."
        with path.open("rb") as handle:
            raw = handle.read(512 * 1024 + 1)
        text = raw[:512 * 1024].decode(errors="replace")
        if len(raw) > 512 * 1024:
            text += "\n[Preview limited to 512 KiB; inspect the full artifact locally.]"
        return redact(text)

    def check(self, ident, command):
        command = bounded_text(command, "Verification command", 3000)
        argv = split_command(command)
        if not argv:
            raise UserError("Supply a verification command.")
        rec = self.run_record(ident)
        if rec["status"] in {"prepared", "running"}:
            raise UserError("Wait for the agent to finish.")
        with self.guard:
            if self.active or self.verifying or any(j["status"] == "queued" for j in self.jobs):
                raise UserError("Wait until the task queue is idle before verifying.")
            lease = self.lease
            if lease:
                self.lease = None
            else:
                lease = lock(state_dir(self.root) / "operation.lock")
                lease.__enter__()
            self.verifying = True
            self.verify_stop.clear()

        def run():
            try:
                verify(self.root, self.config(), rec["id"], argv, stop=self.verify_stop)
            finally:
                with self.guard:
                    self.verifying = False
                    lease.__exit__(None, None, None)
                    self.wake.set()
        self.verify_thread = threading.Thread(target=run, daemon=True)
        self.verify_thread.start()
        return {"ok": True}

    def close(self):
        with self.guard:
            self.closed.set()
            self.verify_stop.set()
            self.drafts.stop.set()
            controls = list(self.active.values())
            for control in controls:
                control["stop"].set()
            for job in self.jobs:
                if job["status"] == "queued":
                    job.update(status="cancelled", finished=now())
            self.persist()
        for control in controls:
            control["thread"].join(timeout=12)
        if self.verify_thread:
            self.verify_thread.join(timeout=12)
        self.wake.set()
        self.scheduler.join(timeout=3)
        self.drafts.close()
        with self.guard:
            if self.lease and not self.active:
                self.lease.__exit__(None, None, None)
                self.lease = None
            if self.instance_lease and not self.active and not self.verifying:
                self.instance_lease.__exit__(None, None, None)
                self.instance_lease = None


LOGIN_PAGE = b"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Glass</title>
<meta name="color-scheme" content="dark"><link rel="stylesheet" href="/style.css"></head><body class="login-page">
<h1>Open Glass from your terminal</h1><p>%s</p></body></html>"""


class DashboardServer(ThreadingHTTPServer):
    """Loopback HTTP server. Access needs a session cookie obtained from a single-use link.

    Any local user or process can connect to a loopback port, so the page itself must not
    hand out credentials. The terminal that started the dashboard receives a launch link;
    opening it exchanges the link for an HttpOnly, SameSite=Strict session cookie and
    rotates the link. API calls additionally require the per-server header token, which
    is only written into pages served to a browser holding a valid session.
    """
    daemon_threads = True

    if sys.platform == "win32":
        # Windows SO_REUSEADDR allows two live servers to share launch traffic.
        allow_reuse_address = False
        allow_reuse_port = False

    def server_bind(self):
        if sys.platform == "win32":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        if sys.platform == "darwin" and self.server_address[0] == "127.0.0.1":
            # HTTPServer normally resolves the host name after binding. A Mac
            # without working DNS can stall here even for a loopback address.
            TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address
        else:
            super().server_bind()

    def __init__(self, address, dashboard=None, announce=None):
        self.dashboard = dashboard
        self.project_guard = threading.Lock()
        self.folder_dialog = threading.Lock()
        self.closing = False
        self.uninstall_path = None
        self.review_key = secrets.token_bytes(32)
        self.token = secrets.token_urlsafe(32)
        self.sessions = set()
        self.session_guard = threading.Lock()
        self.launch_token = secrets.token_urlsafe(32)
        self.announce = announce
        super().__init__(address, Handler)
        if dashboard is not None:
            dashboard.access_port = self.server_port
        self.cookie_name = f"glass_session_{self.server_port}"

    def open_project(self, folder):
        with self.project_guard:
            if self.closing or self.dashboard is not None:
                raise UserError("This dashboard already opened a project or is shutting down. Reload Glass.")
            path = bounded_text(folder, "Project folder", 32767)
            if path.startswith('"') and path.endswith('"'):
                path = path[1:-1]
            folder = Path(path).expanduser()
            if not folder.is_absolute() or not folder.is_dir():
                raise UserError("Choose an existing project folder or enter its full path.")
            try:
                dashboard = Dashboard(folder.resolve())
            except OSError as exc:
                raise UserError(f"Could not open the project folder: {exc}") from exc
            dashboard.access_port = self.server_port
            self.dashboard = dashboard
        return {"ok": True}

    def browse_project(self):
        if sys.platform == "darwin":
            from .dashboard_macos import choose_folder
        else:
            from .dashboard_windows import choose_folder
        if not self.folder_dialog.acquire(blocking=False):
            raise UserError("A folder picker is already open.")
        try:
            if self.closing or self.dashboard is not None:
                raise UserError("The project setup page is no longer active. Reload Glass.")
            return {"folder": choose_folder()}
        finally:
            self.folder_dialog.release()

    def launch_review(self, route, body):
        plan = self.dashboard.access_review(route, body)
        payload = [route, {k: v for k, v in body.items() if k != "review"}, plan]
        encoded = json.dumps(payload, sort_keys=True).encode()
        return dict(plan, token=hmac.digest(self.review_key, encoded, "sha256").hex())

    def request_uninstall(self, confirmation):
        dashboard = self.dashboard
        if confirmation != "Uninstall Glass" or dashboard is None or dashboard.install_path is None:
            raise UserError("Confirm uninstall from an installer-managed copy of Glass.")
        with self.project_guard, dashboard.guard:
            if self.closing or installation() != dashboard.install_path:
                raise UserError("Glass is closing or its installation changed. Restart Glass to retry.")
            draft = dashboard.drafts.status()
            if (dashboard.active or dashboard.verifying or any(job["status"] == "queued" for job in dashboard.jobs)
                    or (draft and draft["status"] in {"running", "cancelling"})):
                raise UserError("Wait for dashboard runs, checks, and drafts to finish before uninstalling.")
            remove_schedules()
            self.closing = True
            self.uninstall_path = dashboard.install_path
        return {"ok": True}

    def launch_url(self):
        return f"http://127.0.0.1:{self.server_port}/?token={self.launch_token}"

    def redeem(self, supplied):
        """Exchange a launch token for a new session ID, or return None."""
        with self.session_guard:
            if not supplied or not secrets.compare_digest(supplied.encode(), self.launch_token.encode()):
                return None
            session = secrets.token_urlsafe(32)
            self.sessions.add(session)
            self.launch_token = secrets.token_urlsafe(32)
            url = self.launch_url()
        if self.announce:
            self.announce(f"Browser signed in. To open Glass in another browser, use this single-use link: {url}")
        return session

    def valid_session(self, cookie_header):
        from http.cookies import CookieError, SimpleCookie
        try:
            jar = SimpleCookie(cookie_header or "")
        except CookieError:
            return False
        morsel = jar.get(self.cookie_name)
        if not morsel:
            return False
        with self.session_guard:
            return any(secrets.compare_digest(morsel.value.encode(), s.encode()) for s in self.sessions)


class Handler(BaseHTTPRequestHandler):
    server_version = "agentctl"

    def log_message(self, *args):
        pass

    def send(self, body, status=200, content_type="application/json; charset=utf-8", headers=None):
        if not isinstance(body, bytes):
            body = (json.dumps(body) if content_type.startswith("application/json") else body).encode()
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def handle_request(self, post=False):
        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        if host not in hosts or (origin and origin not in {"http://" + h for h in hosts}):
            self.send({"error": "Local origin required."}, 403)
            return
        url = urlsplit(self.path)
        if not post and url.path == "/internal/run-access":
            dashboard = self.server.dashboard
            if dashboard is None:
                self.send({"error": "Choose a project folder first."}, 409)
                return
            query = parse_qs(url.query)
            try:
                result = dashboard.worker_scope(query.get("id", [""])[0], query.get("agent", [""])[0],
                                                self.headers.get("X-Glass-Worker", ""))
            except UserError as exc:
                self.send({"error": str(exc)}, 403)
            else:
                self.send(result)
            return
        names = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
                 "/teams.js": ("teams.js", "text/javascript"),
                 "/management.js": ("management.js", "text/javascript"),
                 "/choose-project.js": ("choose-project.js", "text/javascript"),
                 "/portraits.js": ("portraits.js", "text/javascript"), "/style.css": ("style.css", "text/css"),
                 "/flux.webp": ("flux.webp", "image/webp"), "/droplets.webp": ("droplets.webp", "image/webp")}
        signed_in = self.server.valid_session(self.headers.get("Cookie"))
        if not post and url.path == "/":
            launch = parse_qs(url.query).get("token", [""])[0]
            if launch:
                session = self.server.redeem(launch)
                if not session:
                    self.send(LOGIN_PAGE % b"This link was already used or is not valid. Use the newest link printed in the "
                              b"terminal where you started <code>agentctl dashboard</code>.", 403, "text/html; charset=utf-8")
                    return
                headers = {"Set-Cookie": f"{self.server.cookie_name}={session}; HttpOnly; SameSite=Strict; Path=/"}
                # Start a same-site navigation. A redirect from an external link
                # can omit the new Strict cookie for the entire redirect chain.
                if "text/html" in self.headers.get("Accept", ""):
                    self.send(b'<!doctype html><meta http-equiv="refresh" content="0;url=/">'
                              b'<title>Opening Glass</title><a href="/">Continue to Glass</a>',
                              content_type="text/html; charset=utf-8", headers=headers)
                else:
                    self.send(b"", 303, "text/plain; charset=utf-8", headers={**headers, "Location": "/"})
                return
            if not signed_in:
                self.send(LOGIN_PAGE % b"For your security, Glass only opens from the single-use link printed in the terminal "
                          b"where you started <code>agentctl dashboard</code>. Open that link in this browser.",
                          401, "text/html; charset=utf-8")
                return
        if not post and url.path in names:
            name, mime = names[url.path]
            if name == "index.html" and self.server.dashboard is None:
                name = "choose-project.html"
            content = files("agentctl").joinpath("web", name).read_bytes()
            if name == "index.html":
                docs = files("agentctl").joinpath("web", "docs.html").read_bytes()
                content = content.replace(b"<!-- GLASS_DOCS -->", docs)
            if url.path == "/":
                content = content.replace(b"__AGENTCTL_TOKEN__", self.server.token.encode())
            self.send(content, content_type=mime if mime.startswith("image/") else mime + "; charset=utf-8")
            return
        if not signed_in or not secrets.compare_digest(self.headers.get("X-Agentctl-Token", ""), self.server.token):
            self.send({"error": "Dashboard session expired. Open the newest link printed in the terminal."}, 403)
            return
        dashboard = self.server.dashboard
        query = parse_qs(url.query)
        ident = query.get("id", [""])[0]
        try:
            if post:
                length = int(self.headers.get("Content-Length", "0"))
                limit = 1024 * 1024 if url.path == "/api/team" else 65536
                if length < 1 or length > limit:
                    raise UserError(f"Request body must be between 1 and {limit} bytes.")
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise UserError("Expected a JSON object.")
                if url.path == "/api/project/open":
                    self.send(self.server.open_project(body.get("folder")))
                    return
                if url.path == "/api/project/browse":
                    self.send(self.server.browse_project())
                    return
            if dashboard is None:
                self.send({"error": "Choose a project folder first."}, 409)
                return
            if self.server.closing:
                self.send({"error": "Glass is shutting down."}, 409)
                return
            if post and url.path == "/api/uninstall":
                result = self.server.request_uninstall(body.get("confirm"))
                try:
                    self.send(result)
                finally:
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            if post:
                if url.path == "/api/access-review":
                    spec = body.get("spec")
                    if not isinstance(spec, dict):
                        raise UserError("Supply the action details for review.")
                    with dashboard.guard:
                        self.send(self.server.launch_review(body.get("route"), spec))
                    return
                routes = {
                    "/api/jobs": lambda: dashboard.enqueue(body),
                    "/api/workflow": lambda: dashboard.launch_workflow(body),
                    "/api/cancel": lambda: dashboard.cancel(body.get("id")),
                    "/api/followup": lambda: dashboard.followup(body.get("id"), body),
                    "/api/settings": lambda: dashboard.update_settings(body),
                    "/api/setup": lambda: dashboard.setup(bool(body.get("agents"))),
                    "/api/team": lambda: dashboard.save_team(body),
                    "/api/team/agent-file": lambda: agent_file(body),
                    "/api/retention": lambda: dashboard.manage_retention(body),
                    "/api/team/draft": lambda: dashboard.drafts.start(body),
                    "/api/team/draft/cancel": lambda: dashboard.drafts.cancel(body.get("id")),
                    "/api/swarm/example": lambda: dashboard.save_team(body, swarm_example=True),
                    "/api/swarm": lambda: dashboard.launch_team(body, swarm=True),
                    "/api/team/launch": lambda: dashboard.launch_team(body),
                    "/api/team/trust": lambda: dashboard.trust_team(body),
                    "/api/models": lambda: dashboard.models(body.get("backend")),
                    "/api/probe": lambda: dashboard.probe(body.get("backend")),
                    "/api/verify": lambda: dashboard.check(body.get("id"), body.get("command")),
                    "/api/agent-message": lambda: dashboard.agent_message(body.get("id"), body.get("to"), body.get("message")),
                    "/api/run-access": lambda: dashboard.run_access(body.get("id"), body),
                }
            else:
                routes = {
                    "/api/state": dashboard.state,
                    "/api/plans": lambda: execution_plan.recent(dashboard.root),
                    "/api/swarm/example": lambda: preview_swarm_example(dashboard.root),
                    "/api/skill": lambda: {"text": read_skill(query.get("name", [""])[0])},
                    "/api/team": lambda: team_state(dashboard.root),
                    "/api/team/draft": dashboard.drafts.status,
                    "/api/retention": lambda: retention.summary(dashboard.root),
                    "/api/run-access": lambda: dashboard.run_access(ident),
                    "/api/readiness": lambda: dashboard.readiness(ident),
                    "/api/recovery": lambda: dashboard.recovery(ident),
                    "/api/events": lambda: dashboard.events(ident, int(query.get("offset", ["0"])[0])),
                    "/api/artifact": lambda: {"text": dashboard.artifact(ident, query.get("name", [""])[0])},
                    "/api/inspect": lambda: report(inventory(dashboard.root, dashboard.config())),
                }
            if url.path not in routes:
                self.send({"error": "Not found."}, 404)
                return
            if post and url.path in {"/api/jobs", "/api/workflow", "/api/team/launch", "/api/swarm", "/api/followup"}:
                with dashboard.guard:
                    plan = self.server.launch_review(url.path, body)
                    expected = plan.pop("token")
                    supplied = body.get("review")
                    if not isinstance(supplied, str) or not secrets.compare_digest(supplied.encode(), expected.encode()):
                        raise UserError("Review the current access before continuing.")
                    result = routes[url.path]()
                    job = dashboard.find(result["id"])
                    actual = fingerprint(describe_access(dashboard.root, dashboard.config(), job))
                    if actual != fingerprint(plan):
                        dashboard.cancel(job["id"])
                        raise UserError("Run access changed during launch. Review the new access before retrying.")
                    job["reviewed_access"] = actual
                    job["reviewed_agent_revision"] = plan["revision"]
                    dashboard.persist()
            else:
                result = routes[url.path]()
            self.send(result)
        except (UserError, ValueError, TypeError, KeyError) as exc:
            self.send({"error": str(exc)}, 400)
        except Exception:
            self.send({"error": "Dashboard operation failed. Inspect the local project and runtime logs."}, 500)

    def do_GET(self):
        self.handle_request()

    def do_POST(self):
        self.handle_request(True)


def serve_dashboard(root, port=8765, open_browser=True, demo=False):
    if type(port) is not int or not 0 <= port <= 65535:
        raise UserError("Port must be between 0 and 65535.")
    temporary = None
    dashboard = None
    if demo:
        temporary = tempfile.TemporaryDirectory(prefix="agentctl-demo-")
        root = Path(temporary.name) / "qte-research-demo"
        root.mkdir()
        (root / "README.md").write_text("# Synthetic demo workspace\nNo trading engine or market data is attached.\n")
        initialize(root)
        from .demo import make_runtime
        runtime = make_runtime(root)
        cfg = dict(load_config(root), codex_bin=sys.executable, opencode_bin=sys.executable, _demo_script=str(runtime))
        dashboard = Dashboard(root, cfg, demo=True)
    elif root is not None:
        dashboard = Dashboard(root)
    server = None
    try:
        def listen(number):
            return DashboardServer(("127.0.0.1", number), dashboard, announce=lambda text: print(text, flush=True))

        try:
            server = listen(port)
        except OSError as exc:
            if port != 8765 or sys.platform not in {"win32", "darwin"} or exc.errno not in (errno.EADDRINUSE, errno.EACCES):
                raise
            server = listen(0)
            print(f"Port 8765 is unavailable. Using port {server.server_port} for this dashboard.", flush=True)
        url = server.launch_url()
        project_message = f"Project: {root}" if root is not None else "Choose a project folder in your browser."
        print(f"agentctl {__version__} dashboard\n"
              f"Open (single-use link): {url}\n{project_message}\n"
              "Press Ctrl+C to stop the dashboard and its managed jobs.", flush=True)
        if demo:
            dashboard.enqueue({"name": "Strategy researcher", "goal": "DEMO: inspect the strategy interface and propose an experiment contract.", "permission": "read-only", "model": "synthetic-fixture"})
            dashboard.enqueue({"name": "Validation reviewer", "goal": "DEMO: inspect the evaluation protocol and report leakage risks.", "permission": "read-only", "model": "synthetic-fixture"})
        if open_browser:
            try:
                opened = webbrowser.open(url)
            except (OSError, webbrowser.Error):
                opened = False
            if not opened:
                print("Browser launch failed. Copy the entire single-use link above into your browser.", flush=True)
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        if server:
            server.server_close()
            with server.project_guard:
                server.closing = True
                dashboard = server.dashboard
        if dashboard is not None:
            dashboard.close()
        if temporary:
            temporary.cleanup()
    if server and server.uninstall_path is not None:
        finish_uninstall(server.uninstall_path)
    return 0
