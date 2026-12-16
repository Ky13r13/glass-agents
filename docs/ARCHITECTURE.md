# How Glass runs a task

Glass coordinates coding tools on a local checkout. The operator chooses a goal, decides which roles can change files, and selects any required checks. Glass gives each role a view of the project, manages the processes that do the work, and records what happened. The checkout remains the source of truth. A later run can inspect the actual files even if the previous provider session is gone.

Three questions explain most of the design.

- **What did the agent see?** The packet and manifest record the goal, selected excerpts and observed guidance. A source fingerprint lets the runner detect stale preparation.
- **Who can change the checkout?** The scheduler controls when jobs run. Role scopes, provider permissions and file audits cover different parts of each job.
- **What supports the result?** The runner records process events, the controller records decisions, and checks record evidence tied to the scanned source. These can disagree.

## Follow a bug fix

From a checkout of Glass, inspect the built-in workflow without starting a model or running project commands.

```sh
python -m agentctl workflow run bugfix --goal "Quote CSV fields containing commas" --write-scope src --write-scope tests --dry-run
```

The output gives `diagnose` a read-only assignment, lets `implement` edit under `src` and `tests`, and asks `review` for an independent decision. The built-in workflow defines no required commands. To make a CSV round-trip test a condition of acceptance, export the workflow, add a typed project command to `tools`, list it in `required_checks`, and review the command before granting trust. See the [managed workflow guide](AGENT_LOOPS.md).

```mermaid
flowchart TD
    CLI["CLI or dashboard"] --> Select["Select task, roles and access"]
    Select --> Prepare["Scan checkout and prepare packet"]
    Prepare --> Fresh{"Inputs still current?"}
    Fresh -->|No| Stop["Stop and prepare again"]
    Fresh -->|Yes| Run["Start supervised process"]
    Run --> Direct["Standalone provider"]
    Run --> Managed["Managed controller"]
    Managed --> Prereq["Prerequisites and optional plan"]
    Prereq --> Work["Worker and assigned peers"]
    Work --> Checks["Required checks against current source"]
    Checks -->|Feedback workflow| Review["Independent review"]
    Review -->|Revise within budget| Work
    Review -->|Accept or reject| Result["Record outcome and evidence"]
    Checks -->|Single workflow| Result
    Direct --> Result
    Result --> Next["Inspect, verify or resume"]
```

The diagram follows ordinary runs. [Swarms](#when-writers-can-run-in-parallel) evaluate independent candidate checkouts.

### 1. Choose the task and review access

[cli.py](../agentctl/cli.py) and [agent_commands.py](../agentctl/agent_commands.py) parse terminal requests. [dashboard.py](../agentctl/dashboard.py) serves the packaged [browser interface](../agentctl/web/), signs in a browser with a single-use loopback link and maintains a job queue. The dashboard can display managed runs started from a terminal. Process control stays with the launcher.

| Request | How it reaches the runner |
| --- | --- |
| Standalone task | `prepare_run` records a provider, model, access mode and context. |
| Built-in workflow | [workflows.py](../agentctl/workflows.py) compiles a template into named roles and a validated workflow. |
| Saved team or named agent | [agent_config.py](../agentctl/agent_config.py) loads the selected definitions. `prepare_feedback` freezes the participating roles and workflow for this run. |
| Team draft | [team_draft.py](../agentctl/team_draft.py) requests a proposal. Reviewing, saving and launching are separate actions. |

A **job** is a queue entry. It gets a **run** ID when preparation succeeds. A **call** is one invocation of a managed role, which can take several provider turns. A native peer can create child runs linked by `peer.link` events.

A historical naming detail matters when tracing a run. The outer `backend="claude-sdk"` also identifies the managed controller. Its roles can use Codex, OpenCode, Claude or a local model. For example, a dashboard rerun needs both `template` and `template_backend` to reconstruct a built-in workflow. Looking up a saved team by the outer backend and workflow name could launch the wrong thing.

[access_review.py](../agentctl/access_review.py) describes the roles, tools, endpoints and scopes for launch. [trust.py](../agentctl/trust.py) checks operator approval of project-defined commands and MCP servers. A template or project can supply instructions, while executable paths come from user settings. Preparing or validating a configuration does not invoke a provider.

### 2. Capture the inputs when work can start

The dashboard prepares a queued job at dispatch time so it sees edits made by earlier jobs. A dependent job receives short reported results and artifact locations only after its prerequisites succeed. A follow-up can examine an unsuccessful run.

[project.py](../agentctl/project.py) lists candidates through Git when available, filters unsuitable paths, ranks relevant text and discovers guidance. [context.py](../agentctl/context.py) combines the task, required instructions, explicit includes and selected excerpts. If required material will not fit, preparation fails with the budget needed. Optional excerpts can be skipped. The estimate uses UTF-8 byte length and cannot account for every provider tool or instruction.

[runner.py](../agentctl/runner.py) records the snapshot at preparation. Before executing a saved packet it checks the packet digest, scanned source and observed guidance. For managed runs it also checks the source and frozen definitions. Editing a prepared packet or changing the project can therefore require a fresh run.

### 3. Control execution and delegation

The dashboard holds a project controller lock and takes the operation lock while jobs are active. Standalone readers can overlap up to the worker limit. Writers, OpenCode jobs and managed workflows take exclusive turns in a checkout. Glass serializes local model use with a per-user lock. Other editors and unrelated programs can still change files.

[processes.py](../agentctl/processes.py) manages POSIX process groups and [Windows Job Objects](../agentctl/windows_process.py). The scripted runner drains stdout and stderr together, checks cancellation and deadlines, and limits their combined output to 16 MiB. The Codex planner writes its requests in order on a separate thread so a child that stops reading stdin cannot prevent cancellation.

[Disposable checks](SANDBOX_AND_MEMORY.md) use the same process runner to drive a local Docker client. A tool can opt in by naming a local image ID and an explicit input list. [sandbox.py](../agentctl/sandbox.py) checks each file against the current snapshot and sends the bytes over stdin. The container has no live project mount. Only stdout, stderr and the exit status return. Glass writes the receipt and validates its image and manifest during readiness and recovery. The provider, manual verification and other host commands keep their own execution policies.

[feedback_worker.py](../agentctl/feedback_worker.py) starts the controller in a child process. [AgentRuntime](../agentctl/agent_runtime.py) owns the workflow state, including budgets, role assignments, tool receipts, messages and review history. It runs prerequisites before the lead. A workflow with a planner first validates the operator's requirements and passes prerequisite findings to a read-only planning call.

- [codex_plan.py](../agentctl/codex_plan.py) sends the request inline. A completed Codex turn missing a native plan gets one more turn in the same thread. Failed or interrupted turns stop immediately.
- [plan_repair.py](../agentctl/plan_repair.py) handles a bad assumption. If two roles locate the CSV exporter in a different file, the controller groups their reports by plan step, checks each citation, and asks for one replacement line. It checks the citations again before saving. A second failure of the corrected step blocks the run. Partial edits remain available.
- [native_peer.py](../agentctl/native_peer.py) delivers hosted Codex and OpenCode roles inline. Experimental `codex-local` receives a role file reference to preserve its small packet allowance. Direct Ollama uses a bounded packet and has no direct shell or file tools.
- A role can ask Glass to invoke an assigned peer. With automatic transport a writable Codex caller exits before Glass runs its peer, keeping the caller from editing during the peer's snapshot. Explicit MCP can keep the session live. [tool_broker.py](../agentctl/tool_broker.py) and [mcp_bridge.py](../agentctl/mcp_bridge.py) route native tool calls. [claude_bridge.py](../agentctl/claude_bridge.py) exposes assigned SDK tools.

#### Recover a feedback run

The run ID identifies one operation across attempts. [recovery.py](../agentctl/recovery.py) stores the current boundary and transition history in the `feedback_journal` table of the project SQLite database. The worker writes this separately from the launcher's event stream. A partial pipe read cannot authorize a retry.

1. The launcher holds `operation.lock` and stores a pending preparation step with the original deadline. The child holds `feedback.lock` while it runs. Other project operations check that second lock in case the launcher died first.
2. Before planning, a worker turn, each required check or review, the controller records the action in flight. Nested peer calls and plan repairs are part of that action. Interruption inside it leaves the effect unknown.
3. Once an action returns, the controller commits its state, next action and checkout digest together. The digest covers scanned source, additional observed files, protected configuration, branch and commit. Normal project scan exclusions still apply.
4. An explicit [continuation](REFERENCE.md#recover-an-interrupted-feedback-run) rechecks the definition, command trust, guidance, source, receipts and limits under both locks. A new attempt number prevents a delayed child from starting the old attempt. The runner appends to the original logs and audits changes against the first snapshot.
5. A saved final review needs only the handoff. If the launcher missed the decision or a receipt, the runner can restore it from the journal. Readiness still requires a fresh comparison with the checkout.

### 4. Decide what the result establishes

| Signal | What it establishes |
| --- | --- |
| Scripted run `completed` | The process exited cleanly and reported completion without a reported failure. An interactive Codex session instead records `interactive_closed`. |
| Single workflow `completed` | The lead returned, configured checks passed on the current scanned source, and no integrity failure was recorded. |
| Feedback outcome `accepted` | The independent reviewer accepted the result and the controller's required check and integrity gates passed. With no required checks, acceptance supplies no test result. |
| Current passing check | A specific command and any configured output contract passed on the current scanned source. Unchecked behavior remains open. |

A worker submits its result to Glass. The controller runs required checks and invokes the reviewer. A reviewer can request another iteration, reject the result or accept it. [evidence.py](../agentctl/evidence.py) resolves project command IDs and source citations against the run. Finding the cited line establishes its location. The reviewer still has to judge the claim.

A process can finish cleanly while the workflow reports `rejected`, `checks_failed` or `limit_reached`. The CLI and dashboard dependency handoff use `run_succeeded` to evaluate both levels. Inspect `loop_outcome` alongside `status`.

For a planned feedback run, [readiness.py](../agentctl/readiness.py) answers a further question. Can a human review this checkout with current evidence from the final attempt? Preparation records the expected reviewer and ordered check names. The runner retains the final decision and its exact controller call IDs. The [readiness report](REFERENCE.md#readiness-for-human-review) joins those records to the fresh snapshot on demand. A later manual check can reveal a problem but cannot stand in for a missing required check.

For [structured briefs](REFERENCE.md#link-acceptance-criteria-to-evidence), [criteria.py](../agentctl/criteria.py) evaluates the same rows during review and readiness. The controller can block acceptance for missing, failed or stale evidence even when a reviewer accepts. An exact source citation still needs inspection. Only a local operator can record a human decision. Readiness ties the decision to this run, brief, review, frozen configuration and checkout. Receipt hashes help detect changed files. A user with write access to the local database and artifacts can change both.

On a revision, [revision_evidence.py](../agentctl/revision_evidence.py) prioritizes failures and keeps the check summary within 4,000 characters. The full receipts stay in the run folder. Across runs, [criterion_memory.py](../agentctl/criterion_memory.py) uses a project-local index of check outcomes to guide planning. [Sandbox and memory design](SANDBOX_AND_MEMORY.md) describes the separation between durable decisions, disposable workspaces and planning hints.

Workflow deadlines and reported-cost thresholds apply across calls. Optional count limits cap turns, tools, calls and iterations. Missing usage reports leave cost unknown. See [limits and exit status](REFERENCE.md).

## What a snapshot covers

Glass uses two comparisons because freshness and write auditing answer different questions.

1. **Freshness** uses a fingerprint of scanned text paths and hashes. A check that observed changing source, or whose fingerprint differs from the current one, is stale. Ignored data, external services, dependencies and environment variables can still change the result.
2. **Write auditing** also compares observed signatures for other candidate files, subject to scan and hashing limits. A file moving across the text scan limit retains its identity when both views have a content hash. Glass checks protected configuration and Git hooks separately. It reports out-of-scope changes and leaves the files in place so the operator can inspect concurrent edits.

Glass file tools check paths before writing. External CLI processes use their own permissions. Scope audits detect observed changes after execution and cannot prevent every write. The Git command wrapper disables several configured helpers, including repository hooks and filesystem monitors. Repository-configured clean and smudge filters can still run. See [safety and storage](SAFETY_AND_STORAGE.md).

## Isolated patch proposals

**Follow one proposed edit.** The two paths must produce identical file contents before Glass makes a patch. A failed check leaves the candidate available for inspection without an approval digest.

~~~mermaid
flowchart TD
    A[Selected files and project guidance] --> B[Tool-free Ollama request]
    B --> C[Literal edits]
    C --> D[Docker writer edits a disposable copy]
    C --> E[Host replays edits in memory]
    D --> F{Same bytes?}
    E --> F
    F -->|No| Stop[Stop without changing source]
    F -->|Yes| G[Build patch and run fresh Docker checks]
    G -->|Fail| Stop
    G -->|Pass| H[Human reviews patch and evidence]
    H -->|Approve digest| I{Inputs current and rechecks pass?}
    I -->|No| Stop
    I -->|Yes| J[Apply to working tree without staging]
~~~

[`agents propose`](REFERENCE.md#propose-an-isolated-edit) holds the project operation lock while [proposals.py](../agentctl/proposals.py) snapshots the Git checkout and approved inputs. [proposal_model.py](../agentctl/proposal_model.py) requests exact replacements from a loopback model. The [Docker writer](../agentctl/sandbox.py) and [host validator](../agentctl/proposal_patch.py) apply the replacements independently. Glass constructs the diff only if their results match. Git validation uses temporary metadata with project filters disabled.

Each required check runs in another container against the candidate contents selected by that check's manifest. Proposal receipts stay separate from checkout readiness. Applying requires a second exclusive command, explicit approval, unchanged inputs and fresh checks. See [what each stage can access](SANDBOX_AND_MEMORY.md#isolated-writers).

### Executing a dependency graph

[execution_plan.py](../agentctl/execution_plan.py) compiles [explicit steps or an automatic plan](REFERENCE.md#execute-a-plan) before the first container or model call. It validates scopes, dependencies and call budgets. Two ready, read-only controller checks can run together with distinct receipt directories. Writers run alone. A writer sees the selected source with previously accepted step changes overlaid. The Docker writer and host validator replay the accumulated edits from the original snapshot. A failed attempt never joins that accumulated change.

Successful steps retain their history. A blocked step leaves its descendants waiting. Once every step passes, the ordinary proposal path verifies all required checks again. The dashboard displays saved progress and receipt IDs. Only the digest of the full proposal authorizes a separate application attempt.

## When writers can run in parallel

[SwarmRuntime](../agentctl/swarm.py) gives each candidate a separate [Git worktree](../agentctl/worktree.py) based on the starting working tree. Each candidate has its own files, tools and check results. The swarm shares time and reported-cost limits across candidates and asks critics to rank the eligible results. It keeps the original project locked during the run.

By default the winner stays separate for review. `agentctl agents apply` or an explicitly enabled `apply_winner` checks the original scanned fingerprint, checks patch applicability, applies to the working tree and reruns configured checks there. A check in a candidate worktree cannot verify the operator's checkout. If integration checks fail, inspect the applied changes before continuing.

## Trace a run on disk

Start with `agentctl status` and use the run ID to locate `.agentctl/runs/<id>/`. The following paths are relative to the project.

| Question | Where to look |
| --- | --- |
| Was the job dispatched? | `.agentctl/dashboard-jobs.json` links dashboard jobs to run IDs. Check `agentctl recover RUN_ID` before retrying an interrupted feedback job. |
| Which inputs and roles were selected? | `runs/<id>/PACKET.md`, `manifest.json` and, for managed runs, `agents-config.json` under `.agentctl/`. |
| What did the process emit? | The run's `events.jsonl`, `stderr.log` and `answer.md`. The dashboard shows a bounded view of the logs. |
| Why did the controller stop? | The run's `loop/state.json`, `loop/events.jsonl`, optional `loop/plan.md` and `loop/messages.jsonl`. |
| Which checks are still current? | [Store](../agentctl/common.py) keeps run records in `.agentctl/state.sqlite3`. `agentctl status <id>` compares check evidence with a fresh snapshot. |
| What carries into the next session? | `checkpoint` writes `.agentctl/HANDOFF.md` and `.agentctl/handoff.json`. `resume` builds a new packet from the objective, a bounded handoff and observed changes. A matching managed workflow also retains its brief. `run_kind` distinguishes operator tasks from internal peer turns. |

For executable examples, start with [template tests](../tests/test_workflows_catalog.py), [plan repair](../tests/test_plan_repair.py), [evidence](../tests/test_evidence.py), [dashboard scheduling](../tests/test_dashboard.py) and [swarm integration](../tests/test_swarm.py).
