# Give Glass persistent memory and disposable workspaces

**Keep the evidence across runs. Give each task a clean place to work.** Glass can already remember which checks caused trouble. Required checks still execute on the project host with the launching account's permissions. Use only trusted commands and trusted projects. A Git worktree keeps changes separate. It cannot confine a process.

## What persists today

| State | Where it lives | When Glass uses it |
| --- | --- | --- |
| Operation and remaining budget | Project SQLite journal | Recover the same operation at a known boundary. An uncertain write stops recovery. |
| Criteria and receipts | Run record and local artifacts | Evaluate the current checkout against one final review. A fresh run needs fresh evidence and human decisions. |
| History of check outcomes | Project SQLite table `criterion_history` | Warn the planner about recent gaps for matching criteria. Deleting the run through Glass also deletes its index entries. |

For the [CSV example](REFERENCE.md#link-acceptance-criteria-to-evidence), a failed quote test followed by a successful run yields the planning hint `AC-quote (1/2)`. It means one of the last two matching reviews lacked passing evidence. The next worker still has to run both checks through the controller.

[Glass indexes](../agentctl/criterion_memory.py) the run ID, finish time, outcome and a hash of the project path, workflow, frozen agent configuration and complete check criterion. Changing the criterion or command definition starts a new history. Per-run scopes that change the frozen configuration also start a new history. Completed and blocked feedback operations contribute only when the final iteration has a recorded review. Demo, interrupted and scope-violating operations contribute nothing.

- Look up at most three outcomes per check criterion, using an index. Show at most five problem IDs and counts to the planner. Successful history alone adds no prompt text.
- Keep source, command output, transcripts, notes and human decisions out of the index. The original run artifacts remain subject to the project's retention policy. A hosted planner can receive the hint along with the current brief.
- Send failed evidence first on a revision. Keep the summary within 4,000 characters and the combined feedback within 8,000. Fetch individual receipts when more detail is needed.

This is a deterministic lookup with no extra model request. It cannot change the plan's permissions, select new commands, satisfy readiness or keep a process alive between tasks.

## What to borrow from the OpenAI Agents SDK

| SDK design | Application to Glass |
| --- | --- |
| A [manifest and sandbox session](https://openai.github.io/openai-agents-python/sandbox/guide/) describe the initial workspace and live execution environment separately. The outer runtime owns approvals and handoffs. | Keep Glass in control of policy and the journal. Give a sandbox only the inputs for one authorized step. Persist an opaque workspace reference with its operation ID. |
| [Conversation sessions](https://openai.github.io/openai-agents-python/sessions/) store dialogue separately from live files. | Recover the operation from recorded state. Start a fresh conversation when a compact handoff suffices. Never infer file state from a transcript. |
| [Agent memory](https://openai.github.io/openai-agents-python/sandbox/memory/) extracts compact notes and consolidates lessons across conversations that share storage. | Use the check index first. If richer memory becomes useful, partition it by project and trust boundary. Keep source references, creation time and expiry on each lesson. Recheck the references before retrieval. |

## First sandbox milestone, proposed

Start with a single approved regression check. Keep the standard-library controller independent of the SDK. Use an optional adapter for a configured [sandbox backend](https://openai.github.io/openai-agents-python/sandbox/clients/). On Windows, test an isolated container or a hosted sandbox with an explicitly approved destination. Uploading code requires its own decision.

1. **Prepare** an immutable baseline and a manifest of approved inputs. Exclude credentials, the host environment, Git metadata, private Glass state and files outside the manifest. Display the target and policy before launch.
2. **Provision** a disposable non-admin workspace with no live checkout mount, outbound access denied by default, and explicit CPU, memory, disk and time limits. If that policy cannot be enforced, stop before dispatch. Never fall back to the host automatically.
3. **Run** the approved argument array with bounded output, both streams drained and cancellation propagated. Keep the provider credentials, approval store, journal and trusted receipt writer outside the workspace.
4. **Recover** by matching operation, workspace identity, policy, base and remaining budget. On uncertain effects, stop for inspection. Expire abandoned workspaces and clean up on cancellation.
5. **Return** a check receipt and any proposed patch. Verify paths, scope, base and artifacts outside the workspace. Keep integration exclusive. Recheck the combined change in a fresh environment before asking the operator to apply it.

**Release gate.** Demonstrate that a harmless fixture cannot read a host-only marker, write outside the workspace or reach an unapproved endpoint. Exercise cancellation, an expired session, a changed base and unavailable isolation. Prove that a rejected patch leaves the checkout untouched. Keep the sandbox option unavailable until the selected backend passes these tests.

## Measure whether it helps

Run a fixed set of tasks with identical baselines, budgets and independent acceptance tests. Compare hints on and off. Track useful completions, false readiness, repeated failures, elapsed time and provider-reported tokens per accepted task. Count blocked tasks and unknown cost explicitly. [Offline tests](../tests/test_revision_evidence.py) measure prompt size and visibility of failures. Measuring model quality or cost requires separate provider runs.
