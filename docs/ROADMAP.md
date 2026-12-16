# Glass roadmap for autonomous engineering

**Product goal** — Give Glass a repository, an objective, boundaries and observable acceptance criteria. It should produce a reviewable change with current evidence, or stop with a precise question and a safe way to continue.

The first target is one bounded bug fix in a repository with a reliable test command. A human owns changes to scope, command permissions, publication, merging and deployment. The system should need less supervision on ordinary work without making a failure harder to diagnose.

## What already works

Glass has a local controller, a CLI and dashboard, provider adapters, scoped roles, a read-only planner, command receipts and independent review. A swarm can compare alternative solutions in isolated Git worktrees. See [how a task runs](ARCHITECTURE.md).

Isolated proposals can execute a dependency graph with bounded retries. The next integration challenge is combining independently produced patches and checking their interactions before applying anything.

## Delivery sequence

The milestones below are ordered by dependency. Each exit test is a condition for moving on, not a claim about live provider performance.

### 1. Preserve the brief and make the handoff inspectable — implemented

- Keep the operator task separate from internal provider turns. Implicit checkpoints, prepared execution and the fallback for a missing handoff select the latest operator task.
- Carry the objective and validated brief into a CLI continuation of the same unchanged workflow. Keep restricted one-off assignments narrow and recheck command trust.
- Record the configured reviewer, required tools and exact controller check IDs from the final review. Compare them with the checkout on demand through [`agentctl readiness`](REFERENCE.md#readiness-for-human-review) or **Results → Check readiness**.
- Provide a [bounded example for a Python project](../examples/agents-engineering.json). A readiness result has no authority to publish or merge.

**Exit test.** A scripted provider can plan, work and review while Glass runs a real check. The CLI reports ready. Editing the source makes it report stale without calling a model. Missing checks, rejected reviews, old receipts and changed definitions cannot silently qualify. A newer peer turn cannot replace the original task. See [readiness](../tests/test_readiness.py), [continuation](../tests/test_resume_brief.py) and [task identity](../tests/test_latest_task.py).

**Remaining limitation.** The controller can prove which checks ran. It cannot yet show that each sentence in a free-text acceptance condition has adequate coverage. A continuation starts a new run and receives a new budget.

### 2. Recover interrupted work without repeating side effects — implemented for feedback runs

Use [`agentctl recover RUN_ID`](REFERENCE.md#recover-an-interrupted-feedback-run) or **Results → Preview recovery**. The single-checkout feedback controller uses the original run ID across attempts. Its [journal](ARCHITECTURE.md#recover-a-feedback-run) keeps the latest safe boundary, definition digest, checkout digest, pending action, elapsed time and remaining limits.

| Interruption | Recovery decision |
| --- | --- |
| Before dispatch | Revalidate scope, trust, source and budget, then dispatch the pending step once. |
| After dispatch, before a receipt | Mark the effect unknown. Inspect actual files and ask the operator before repeating a potentially consequential action. |
| After a check, before review | Reuse only a complete receipt for unchanged source and the same command definition. |
| After review | Restore the decision and prepare the handoff without starting another writer. |

Only `--continue` claims a new attempt. Active controllers, uncertain effects and changes to trust or scope block dispatch. Dynamic dashboard grants cannot be restored for further work. Recovery inside a single agent turn, swarm recovery and automatic restarts remain out of scope.

**Exit test.** The [offline process fixture](../tests/test_recovery_process.py) kills a controller four times and compares its writes, checks, calls and outcome with an uninterrupted run. [Eligibility tests](../tests/test_recovery.py) cover changed inputs, exhausted budgets, active controllers and revoked approval.

### 3. Connect every acceptance criterion to evidence — implemented for planned feedback

Use the [CSV walkthrough](REFERENCE.md#link-acceptance-criteria-to-evidence) to assign a required check, a source finding for inspection or an explicit human decision to each stable ID. The operator owns the criteria and command permissions. Planner suggestions are advisory. Changing the checkout or check definitions invalidates readiness.

**Exit test.** The [CSV workflow](../tests/test_criteria_flow.py) separates comma handling from embedded quotes. A favorable review cannot hide a failing command or zero passing tests. The handoff lists unresolved criteria, citations, check IDs and human decisions. [Dashboard tests](../tests/test_dashboard_criteria.py) exercise the evidence links. [History tests](../tests/test_criterion_memory.py) cover isolation and retention.

### 4. Make plans executable and revisions bounded — implemented for isolated proposals

[Executable plans](REFERENCE.md#execute-a-plan) accept an operator graph or derive one from check manifests. The [runner](../agentctl/execution_plan.py) schedules two independent controller checks at a time and one exclusive writer. [Tests](../tests/test_execution_plan.py) cover rejected graphs, independent work, failed candidates, budgets and combined checks. The dashboard displays the saved graph. Extending this to ordinary managed planner output and interrupted-plan continuation remains open.

Represent steps with stable IDs, prerequisites, a responsible role, read and write scopes, expected outputs and criterion IDs. Validate the graph before dispatch. Start with one writer and parallel readers. Preserve completed independent steps when a later assumption fails. Stop repeated revisions that produce the same failure against unchanged files.

Structured workflows already stop after two reviews with the same evidence gaps and check outcomes on unchanged source. [Retry tests](../tests/test_revision_evidence.py) cover changed inputs and compact failure summaries. Isolated plan steps also stop on repeated failed candidate bytes.

**Disposable checks implemented.** An approved controller check can run in a fresh [local Docker sandbox](SANDBOX_AND_MEMORY.md). [Offline tests](../tests/test_sandbox.py) cover approval, staging, receipt validation and recovery. [Linux Docker tests](../tests/test_sandbox_docker.py) exercise real isolation, timeout, cancellation and expiry.

**Isolated proposals implemented for existing files.** The [proposal workflow](SANDBOX_AND_MEMORY.md#isolated-writers) uses one tool-free request per writer attempt and gives a Docker writer a bounded list of literal edits. Glass constructs and checks the patch independently. [Proposal tests](../tests/test_proposals.py) cover unchanged working files until approval, stale inputs, revoked permissions and failed rechecks. Executable steps use the same proposal and approval boundary.

**Exit test.** Reject a cycle or a scope expansion before any provider call. When one fixture fails, unrelated completed steps remain valid, dependent steps wait, and the controller stops at the configured retry limit with a concrete blocker.

### 5. Integrate independent changes safely

Reuse the swarm worktree implementation for complementary tasks. Produce a patch per task against a shared baseline, apply compatible patches in a disposable integration worktree, and rerun the combined check set. Preserve conflicting patches for inspection. Require an explicit operator decision before applying to the original checkout.

**Exit test.** Two disjoint patches combine and pass the integration suite. Overlapping patches, a changed baseline or a failing combined test leave the operator's checkout untouched. A passing candidate check never substitutes for an integration check.

### 6. Deliver a review package and measure outcomes

Generate a local proposed PR description with the objective, changes by criterion, evidence, unresolved risks, operator decisions and rollback instructions. Offer an explicit publish action after showing the destination and diff. Keep merge and release decisions separate.

**Exit test.** A reviewer can reproduce the checks from a clean checkout and trace each claim to an artifact. A cancelled publish causes no external change. Repeating a confirmed publish cannot create a duplicate PR.

## How to measure progress

Keep an offline suite in CI for every transition. Add an opt-in benchmark with a fixed set of small bug fixes, a multi-file refactor, an ambiguous brief, a failing baseline and an interrupted run. Compare each release to a single-agent baseline on the same commits and budgets.

| Measure | How to count it |
| --- | --- |
| Useful completions | Tasks passing independent acceptance tests and human review divided by all attempted tasks. Count blocked and timed-out tasks in the denominator. |
| False readiness | Ready reports contradicted by missing, failed or stale required evidence. Any such fixture failure blocks release. |
| Supervision | Clarifications, manual repairs and interventions per accepted task. Record justified stops separately. |
| Recovery | Repeated consequential actions, lost work and successful recoveries per injected interruption. |
| Efficiency | Median and slowest task duration, retries, provider-reported tokens and reported cost per accepted task. Record missing cost coverage explicitly. |

Defer remote fleets, model routing optimizations and retrieval infrastructure until these measurements show a bottleneck. A faster run that hands back unsupported work is a regression.
