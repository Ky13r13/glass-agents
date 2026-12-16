# Glass agents

<img src="docs/glass-mascot.png" alt="Smiling blue Glass mascot" width="72" height="72">

Glass is a local agent dashboard for **Claude Agent SDK, Codex, OpenCode, and Ollama**. Its CLI is `agentctl`. Attach agent definitions to a project, delegate to named peers, and follow their messages on the communication map. The dashboard supports Python 3.11+ on Linux, WSL, and native Windows. Managed agent workflows use optional dependencies.

The [architecture guide](docs/ARCHITECTURE.md) follows a bug fix from the launch request to the files and check results Glass saves. It includes a dry run you can try without signing in to a provider.

## Read a run

Open **Results** for the outcome and next action. The review graph connects recorded feedback rounds, required checks and reviewer comments. Other runs show a breakdown of recorded activity. Expand the evidence, earlier rounds or raw output when you need details.

1. **Interrupted run** — choose **Preview recovery** or run `agentctl recover RUN_ID`. Only use `agentctl recover RUN_ID --continue` when the [recovery preview](docs/REFERENCE.md#recover-an-interrupted-feedback-run) shows the step you want. It keeps the original budget and stops if the last action's effect is unknown.
2. **Finished run** — choose **Check readiness** or run `agentctl readiness RUN_ID` for a planned feedback workflow. Glass compares the final review and required checks with the current project. See the [worked example](docs/REFERENCE.md#readiness-for-human-review).

Both previews work without running project commands or contacting a model. A human decides whether to merge. See the [autonomous engineering roadmap](docs/ROADMAP.md).

Glass asks agents to lead with the answer, number steps and make the next action clear. These [response defaults](AGENTS.md#replies-to-people) follow [i-have-adhd](https://github.com/ayghri/i-have-adhd). Your instructions and required output formats take precedence.

## Open the dashboard

If the browser stays on the sign-in page, allow cookies for 127.0.0.1 and paste the newest complete link including `?token=…` into the address bar.

On Linux or WSL, run this once from the Glass checkout to make `agentctl` use your current source files:

~~~bash
bash install.sh --link --replace
~~~

Then use `agentctl dashboard` from your project folder, or `agentctl dashboard --demo` from anywhere. The demo uses a temporary project with synthetic activity. Press Ctrl+C to stop the dashboard. Restart it after updating Glass to load the new UI.

On Windows, double-click **Install Glass.cmd** during [one-time setup](docs/WINDOWS_SETUP.md), then open **Glass** from the Start menu. Choose a project folder in the browser.

On the communication map, each agent appears as a glass droplet. Select one to follow its messages, see its current task, or address it during a live managed run.

To use your actual project:

~~~bash
agentctl -C /path/to/your/project dashboard
~~~

The dashboard defaults to **http://127.0.0.1:8765**. On Windows, Glass chooses a free port if 8765 is unavailable. Glass prints a **single-use link** (`http://127.0.0.1:8765/?token=…`) in the terminal and opens it in your browser. Opening the link signs that browser in with a session cookie; the plain address shows a sign-in notice instead, because any local user or program can reach a loopback port. For a second browser, use the fresh link Glass prints after each sign-in. In **Connections**, set the path to your existing Codex or OpenCode executable, then use **New agent** to choose a CLI, model, access mode, task, and optional input files. CLI authentication is reused from your terminal environment. **Check CLI** tests executable discovery/version, not provider authentication.

**Connections → Storage** shows the active install, settings, and project log paths, with **Uninstall Glass** for installer-managed copies. [Safety, storage, and uninstall](docs/SAFETY_AND_STORAGE.md)

Hosted Codex and managed Claude can research the public web. In **Connections → Cloud-hosted models**, use **Live web research for Codex and Claude** to switch it on or off. The default is on. For general terminal work, select Codex or OpenCode in **Teams → Agent settings**. Managed Claude runs the project commands assigned to its role. **Review access** lists each role’s shell, commands, and web tools before launch.

Open **Docs** in the dashboard for the offline Windows and Linux guides, agent workflows, and the access-verification checklist.

In **Teams**, describe a project, choose **Draft with** (Codex, Claude Code, or Ollama), and click **Draft team**. Use **Load models** to choose a model by name. The planner uses bundled drafting guidance, matching skills and configured project tools to propose assignments for each delegate. Choose the runtimes the planner is allowed to put on the team separately. Glass shows the drafting stage, elapsed time, and the last provider activity. Choose **Start a new project** to include scaffolding in the approved run. Review the draft, save it, then click **Launch team**. Follow exchanges in the communication map and open **Results** for the output.

Scaffold drafts include a read-only reviewer. The review follows the normal entry point, looks for unnecessary indirection, and checks that changed tests are discovered and protect real behavior. The reviewer can request a concrete simplification even when the configured checks pass.

Use **Draft model** for the planner, or set **Model** on each agent or in **New agent**. Select a model listed by the provider or keep the default. Use **Write access** on a run to adjust a managed agent’s next invocation or to restart a standalone Codex task with a new sandbox.

### Native Windows

During read-only build planning, Glass retries once if Codex completes a turn without a native Plan item. Build plans and revisions can contain up to 12,000 characters. Check `loop/events.jsonl` for the turn status and completed item types.

Follow the [one-page Windows setup guide](docs/WINDOWS_SETUP.md) to try the demo or start a project with Claude or Codex. The communication map works on Windows, while process socket sampling uses Linux's `/proc`.

Each task has live reported activity, configured provider/MCP metadata, sampled TCP connections while its process is active, output artifacts and verification evidence. Send a follow-up after a task finishes or stop it before redirecting the work. Follow-ups are fresh runs with the previous result as context. The dashboard manages the CLI processes it starts; existing interactive terminal sessions stay in their original terminals.

Read-only Codex tasks can overlap, up to the configured worker limit. Writers and all OpenCode jobs run exclusively in the workspace. OpenCode uses its own tool permissions; it does not acquire the Codex OS sandbox. No auto-approval/bypass flags are added. Headless tool approval requests may fail or reach the configured timeout; use the CLI's own interactive terminal for approval conversations.

Optional backtesting, BOM audit, client report, and quote workflows live in [presets/](presets/README.md). Copy a preset into your project to use or customize its team. Each run writes its deliverables under `deliverables/<preset>/<run-id>/`. For built-in writing workflows, use `--write-scope` to set the paths the writer may change.

New managed workflows have no Glass count limit on turns, tool calls, agent calls, or feedback iterations. The default workflow deadline is one hour and the reported-cost threshold is $10. Set explicit limits per workflow in `.agentctl/agents.json`.

## Add agents to any project

From the extracted source folder:

~~~bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e ".[agents]"

agentctl -C /path/to/your/project agents init
agentctl -C /path/to/your/project agents validate
agentctl -C /path/to/your/project agents run "Complete this task and revise it using independent review."
~~~

Configure provider authentication in the environment before running real SDK agents, for example ANTHROPIC_API_KEY. If agents.json defines project tools or MCP servers, approve them once per project with `agentctl agents trust` (or in Teams). A repository can ship agents.json, so Glass won't run its commands until you have reviewed them. Executable paths are set with `agentctl settings`, never in project files. Review .agentctl/agents.json to set roles, per-agent backends/models, scopes, peers, typed project commands and required checks. Existing guidance and agent definitions are preserved. Python, JavaScript, mixed Codex/SDK and backtesting configurations are in examples.

To give your lead Ponytail, add `"skills": ["ponytail"]` to its declaration in `.agentctl/agents.json`, or select **Teams → Agent settings → Skills → ponytail**. You can also ask the drafter to “give the lead Ponytail” and review its selections before saving. Agents call `read_skill` on matching tasks. This works with Claude, GPT through Codex, and local Ollama roles. Use `/ponytail lite`, `/ponytail ultra`, or `/ponytail off` in the task to guide the agent. Full is the default.

The controller runs **worker → command checks → reviewer → revision**, until accepted, rejected or bounded. Failed required checks cannot be overridden by a favorable reviewer response. The default skeleton has no command gates, so its initial acceptance is advisory review.

**Check each requirement separately.** In a planned feedback workflow, select **Link each criterion to evidence** or pass `--criteria criteria-csv.json` in place of `--acceptance`. Choose a required command, a source line to inspect, or an explicit human decision for each ID. **Results → Check readiness** lists unresolved criteria first. Open a check ID to see what ran. [Try the CSV example](docs/REFERENCE.md#link-acceptance-criteria-to-evidence).

Glass uses the last three matching check outcomes to warn the planner about recurring gaps. Every new run still needs fresh evidence.

**Required checks run on the host by default.** [Run one check in disposable Docker](docs/REFERENCE.md#run-a-disposable-docker-check) to give it only the files you select, with networking disabled and no checkout mount. If Docker is unavailable, Glass blocks that check without retrying it on the host. Agents, provider tools and `agentctl verify` keep their existing permissions. See [execution boundaries and project memory](docs/SANDBOX_AND_MEMORY.md).

**[Propose an isolated edit](docs/REFERENCE.md#propose-an-isolated-edit)** with `agentctl agents propose`. Choose an installed Ollama model and the existing files it may change. Glass requests edits once without tools, compares the Docker writer's result with its own replay and runs each required check in a fresh container. Review the patch and evidence before using `agentctl agents apply-proposal` with the exact approval digest. Only a successful recheck lets Glass change your source files.

Glass keeps ordinary findings separate from blocked steps. When several agents report the same blocked step, Glass checks all their citations and asks the planner for one correction. A stale citation or a second failure after correction stops the run.

Glass includes hosted Codex and OpenCode role instructions in the run packet. Experimental `codex-local` uses a separate role file to keep its prompt small. If two consecutive reviews report inaccessible role instructions and scanned source stays unchanged, Glass stops the revision loop with a blocked status.

In automatic mode, writable Codex agents with peers end their turn before Glass starts a delegate. This prevents edits during a read-only peer's inspection. Returning the worker result hands it to Glass for configured checks and independent review.

Leads record whether to keep, delegate, or split the work, along with a reason and a route. An automatic delegate or split dispatches one focused assignment of at most 1,200 characters. A review route leaves the decision with the lead. In **Teams → Workflow → On-demand specialists**, select additional roles the lead can bring in mid-run within the workflow's existing budget.

Talk to one agent directly, within limits you set:

~~~bash
agentctl -C /path/to/your/project agents ask worker "Add CSV quoting" --in src/export
agentctl -C /path/to/your/project agents ask reviewer "Explain the import pipeline" --read-only
~~~

Glass ships Ponytail and 328 ECC skill IDs. Search by name or keywords, preview instructions, and filter assigned skills in **Teams → Agent settings → Skills** or run `agentctl agents skills`. For example, assign `"skills": ["python-patterns", "python-testing"]` to your worker. Glass serves the instructions and bundled references on demand across managed runtimes. External tools referenced by a skill need their own installation and permissions.

325 ECC trees are bundled verbatim. The catalog labels Glass defensive editions of `security-bounty-hunter`, `security-scan`, and `web-perimeter-owasp-2025-audit`. To export a separate metadata proposal to another scaffold, see [Managed skills](docs/REFERENCE.md#managed-skills).

### Run a mixed-provider team

In the mixed example, a Codex coder asks a Claude SDK advisor to inspect the code. Glass delivers the advisor's messages and result to the coder, then runs the configured Python checks and calls an independent reviewer. With the managed runtime installed and both providers authenticated, try the example from this repository.

~~~bash
python3 -m agentctl agents validate --config examples/agents-mixed.json
python3 -m agentctl agents trust --config examples/agents-mixed.json
python3 -m agentctl agents run "Trace how Glass records a failed project check" \
  --config examples/agents-mixed.json --workflow codex-led
~~~

Review the listed test command before approving it. Glass initializes the project during run preparation if needed.

Each agent's `backend`, optional `model`, and `peers` list determine who runs each role and who can contact whom. Codex, OpenCode, Ollama, and Claude SDK agents can initiate peer requests. Claude, Codex and OpenCode agents do this through MCP tools within a single session; Ollama agents use one structured operation per turn. A message waits in the recipient's mailbox. A delegated task starts the recipient and returns its answer to the caller. Follow the exchange in the dashboard or with `agentctl agents events RUN_ID --follow`.

To launch this team from the dashboard, add the example's agent, tool and workflow definitions to your project's `.agentctl/agents.json`, then select **Managed · codex-led** under Workflow.

### Run a swarm

Open **Teams → Swarm**. In a project with no saved swarm, choose **Use example configuration** to preview two Codex candidates, a read-only critic, and any required checks inherited from the default workflow. **Save example** adds them to the project. To start a run, enter a research question or testing goal, click **Launch swarm**, and review access. The example leaves the winning patch for you to apply.

Several agents (Claude SDK, Codex, OpenCode) can solve the same task in parallel. Each works in its own Git worktree; read-only critics (including a local model) judge them, and feedback rounds repeat until one candidate passes the checks, is accepted and holds the lead:

~~~bash
cp -i examples/agents-swarm.json /path/to/your/project/swarm-example.json
agentctl -C /path/to/your/project agents trust --config swarm-example.json
agentctl -C /path/to/your/project agents run "Fix the CSV quoting bug" --config swarm-example.json --workflow converge --replicas 2
agentctl -C /path/to/your/project agents apply RUN_ID   # apply the winner and rerun checks
~~~

~~~bash
# Offline scripted agents; real tools, delegation, messages and check-driven revision.
agentctl agents demo
# Offline swarm: scripted candidates in real worktrees, a scripted critic, feedback rounds, integration.
agentctl agents demo --swarm

# Watch CLI or dashboard-launched managed sessions.
agentctl -C /path/to/your/project dashboard

# Queue feedback for a named agent without starting another model call.
agentctl -C /path/to/your/project agents message RUN_ID --to worker --text "Focus on the failing test."
~~~

See [Portable agent loop guide](docs/AGENT_LOOPS.md) for single-agent tasks, swarm configuration and integration, data flow, tool input/output contracts, mixed-backend delegation, limits and SDK setup.

## Install

Unzip this project and run from the extracted directory:

```bash
bash install.sh --link
export PATH="$HOME/.local/bin:$PATH"
agentctl --help
```

The installer creates `~/.local/bin/agentctl` without pip, sudo, or network access. The linked command follows this checkout and works from other project folders. If you move the checkout, run `bash install.sh --link --replace` from its new location. For a standalone snapshot, omit `--link` and use `--output` with a separate filename. Run `command -v agentctl` to see which command your shell uses.

Codex and Ollama are separate runtimes; neither is bundled. You can use all context-preparation features without either runtime. For coding sessions, use your existing Codex installation and authentication.

### Quick smoke check

From the Glass checkout, verify the command and synthetic dashboard without contacting a model:

```bash
agentctl --help
agentctl dashboard --demo --no-browser
```

The second command should report the local dashboard URL and keep running until you press Ctrl+C. Use `python3 -m unittest discover -s tests -v` for the full repository test suite.

## Your daily process

```bash
cd /path/to/your/project
agentctl init
agentctl inspect

# Preview the selected context without calling a model.
agentctl context "Add CSV export to the results screen"

# Start a normal interactive Codex session with the prepared context.
agentctl start "Add CSV export to the results screen" --interactive

# Record the meaningful next action before switching sessions.
agentctl checkpoint --note "CSV output implemented; empty input still needs checking" \
  --next "Add the empty-input case and run the export tests"

# Start a fresh, compact Codex session from that handoff.
agentctl resume --interactive
```

`resume` starts a new session with current source and a handoff. It does not replay the whole previous conversation. It preserves the prior run's read-only setting and model unless you select another backend. To resume native Codex conversation history instead, use Codex's own resume command. Scripted run records include a thread ID when Codex reports one.

Interactive sessions preserve the usual Codex terminal experience. agentctl cannot collect their live usage, final answer, or verification events; after leaving the UI, add notes with `checkpoint` and record important checks explicitly.

## Scripted runs and evidence

```bash
agentctl start "Fix the CSV quoting bug and run the relevant tests"
agentctl status
agentctl status RUN_ID

# Use the command appropriate to your project, for example:
agentctl verify RUN_ID -- python3 -m unittest discover -s tests
```

Replace `RUN_ID` with the printed ID. Scripted runs use `codex exec --json`, stream observed command summaries, store raw events, and record provider-reported token usage. They disable nested Codex subagents to keep this scheduler's concurrency predictable. They use a workspace-write sandbox for coding and a read-only sandbox for inspection. They do not bypass sandboxing or managed policy. Because scripted runs cannot answer approval prompts, commands requiring approval can fail; use interactive mode when you need to participate.

`completed` means the provider reported a completed turn with a successful process exit. It does **not** mean the task is correct. `verify` records a command, exit status, log, and source fingerprint. Checks become stale when scanned source changes. Passing checks only establish what those checks actually cover.

You can prepare first and execute later:

```bash
agentctl start "Explain the import pipeline" --read-only --prepare-only
agentctl run RUN_ID
```

Prepared runs are refused if the packet, scanned source, or observed instruction files changed. Generate a fresh packet instead. There are no automatic retries of potentially consequential actions.

## What gets created

| Location | Purpose |
|---|---|
| `AGENTS.md` | Short project guidance, created only when neither root AGENTS file already exists. |
| `.agentctl/config.toml` | Editable hardware and runtime defaults. |
| `.agentctl/REPO_MAP.md` | Generated file navigation and inferred command candidates. |
| `.agentctl/HANDOFF.md` | Human-readable continuation state and explicit next action. |
| `.agentctl/handoff.json` | Source snapshot associated with the handoff. |
| `.agentctl/proposals/<id>/` | Candidate patch, proposal details, check receipts and any application record. |
| `.agentctl/state.sqlite3` | Run metadata, usage, status, and verification records. |
| `.agentctl/runs/<id>/PACKET.md` | Task-specific startup context. |
| `.agentctl/runs/<id>/manifest.json` | Included files, reasons, hashes, selected lines, and estimated tokens. |
| `.agentctl/runs/<id>/events.jsonl` | Scripted provider events. |
| `.agentctl/runs/<id>/answer.md` | Scripted agent's final answer. |
| `.agentctl/runs/<id>/stderr.log` | Provider diagnostics. |
| `.agentctl/worktrees/<id>/` | Temporary swarm candidate worktrees (removed after the run unless `keep_worktrees`). |
| `.agentctl/runs/<id>/candidates/`, `winner.patch` | Swarm per-round patches and the winning or best candidate's patch. |

Runtime state is Git-ignored using `.agentctl/.gitignore`. The generated root `AGENTS.md` is a normal project file you can review and commit. Existing root guidance is preserved byte-for-byte. `inspect` recommends reusing architecture documents and creating missing ones only where justified; it does not fabricate a complete architecture from filenames or generate empty decision logs.

## Context selection

The scanner uses Git's tracked and non-ignored file list when available. It excludes common generated directories, lockfiles, binary data, oversized files, symlinks, and common credential paths. It ranks text by task terms, paths, project overviews, and build manifests. It selects bounded, line-numbered excerpts, including applicable nested instructions. It does not call an LLM to scan or plan.

For exact scope, specify the important files:

```bash
agentctl context "Investigate CSV quoting" --include src/export.py --budget 6000
```

The token estimator is UTF-8 bytes divided by three, rounded up. It is a **heuristic**, not a tokenizer or hard context/billing limit. The manifest separately reports observed global/root guidance. Codex's hidden harness, tool definitions, skills, managed policy, and profile-specific overrides cannot be fully measured by this wrapper. Actual usage is recorded when a scripted provider reports it.

Use `.agentctlignore` for additional exclusions: one filename or path glob per line, with `#` comments. Negation rules are not supported. For example:

```text
private/*
fixtures/large_*/*.json
```

Secret-path filtering and text redaction are best-effort. Inspect a packet before transmitting sensitive project content. These filters govern context preparation; they do not prevent Codex from reading other files allowed by its own sandbox. Raw local logs can contain source and command output.

## Local model setup

For a GTX 1050 Ti, the starting profile is `qwen2.5-coder:3b-instruct-q4_K_M`, with 4096 context and one local request at a time. A 1050 Ti commonly has 4 GB VRAM, so this profile is intentionally modest; benchmark it on your machine rather than assuming full GPU placement or good autonomous-coding performance.

In **Connections → Local models (experimental)**, load the installed Ollama models and save your default. To configure it from the terminal:

```bash
agentctl models list
agentctl settings --local-model MODEL_ID
agentctl start "Explain the CSV export logic and likely edge cases" --backend local
```

Install models and start Ollama separately. See [Linux setup](docs/LINUX_SETUP.md).

`--backend local` is a bounded, read-only analyst using Ollama directly. It has no shell or edit tools. It can only analyze supplied excerpts, and its output length is bounded. Hosted Codex remains the default coding agent.

An experimental `--backend codex-local --read-only` route launches Codex with a local provider. It checks whether the model advertises tool support, but that does not prove compatibility or reliability. It requires Ollama on its standard loopback port 11434. The small local context profile can be too restrictive for Codex's full tool harness; use direct local analysis as your initial workflow.

## Reusable workflow agents

```bash
agentctl workflow list
agentctl workflow run bugfix --goal "Fix the CSV quoting bug" --dry-run
# Inspect the configuration, then repeat without --dry-run.
```

Five built-in workflows cover bug fixes, code review, tests, documentation, and release checks. The controller runs the read-only prerequisites in order and passes their findings to the lead. Failed prerequisites stop the workflow.

For scripts that previously used `plan` or `team`, use `workflow run` for a built-in workflow. To customize one, redirect `agentctl workflow export NAME` to a JSON file and pass that path to `agents run --config`. The dashboard's Teams view can also draft and save a project workflow.

Writers on the same checkout run exclusively. Swarm candidates write in separate Git worktrees, with an explicit integration step for the selected result. Glass audits `write_scope` after execution and reports violations for the operator to resolve. Codex's sandbox enforces access during execution.

See [Workflow agents](docs/WORKFLOW_AGENTS.md) for commands and [Automation and revenue](docs/AUTOMATION_AND_REVENUE.md) for paid-service ideas, pilot economics, and optional Linux scheduling. No schedules or client delivery integrations are enabled automatically.

## Further documentation

- [Linux and GTX 1050 Ti setup](docs/LINUX_SETUP.md)
- [Architecture, data flow, and run evidence](docs/ARCHITECTURE.md)
- [Configuration and command reference](docs/REFERENCE.md)
- [Autonomous engineering roadmap and exit tests](docs/ROADMAP.md)
- [Validation record](docs/VALIDATION.md)

Run the automated tests from this source directory:

```bash
python3 -m unittest discover -s tests -v
```

**Plan before building.** Newly initialized managed teams use a read-only planning lead to produce a short build plan. Glass first asks what to deliver, what is in scope, and what observable result counts as done. Workers and reviewers receive that brief with the plan. To enable it on an existing team, choose a **Planning lead** in Teams. Claude SDK and Codex support the planning role. [Configuration and handoff details](docs/REFERENCE.md#planning-before-a-managed-build)

Planned workers cite a Glass command ID for test results and a repository path and line for findings. The reviewer receives the actual result or source excerpt. The final report labels stale and unverified claims. [Evidence details](docs/REFERENCE.md#evidence-for-planned-work)

When evidence contradicts a planned step, a worker can return the step number, failed assumption and one citation. The planning lead can correct that step once, and the worker resumes with its partial work. [Blocked steps and plan corrections](docs/REFERENCE.md#when-a-build-step-is-wrong)
