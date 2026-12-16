# Check Glass against a specific commit

[Linux CI](https://github.com/Ky13r13/glass-agents/actions/workflows/linux-tests.yml) · [Windows CI](https://github.com/Ky13r13/glass-agents/actions/workflows/windows-smoke.yml) · [All guides](README.md)

**Check the commit you plan to use.** The README badges track `main`. For a branch, choose the run with the matching commit or open the pull request's **Checks** tab.

1. On Linux, open the [full suite](../.github/workflows/linux-tests.yml). Read the final unittest summary and the reasons for any skips.
2. In the same job, expand **Run disposable Docker checks**. The first test pass skips live container tests. This step supplies a pinned image and runs them separately.
3. On Windows, check both Python 3.11 and 3.x in the [smoke test matrix](../.github/workflows/windows-smoke.yml). These jobs exercise selected portable workflows.
4. On macOS, check the [Apple silicon and Intel jobs](../.github/workflows/macos-smoke.yml). They exercise the launcher, installer, CLI, offline feedback demo and portable tests. The native dialogs are mocked. To check them manually, [open a project](MACOS_SETUP.md#open-a-project), cancel the first selection, then choose a project with spaces in its path and open the run folder in Finder.

## Find the evidence

| Behavior | Test coverage | What to look for |
| --- | --- | --- |
| Feedback and revision | [Managed agents](../tests/test_agents.py) · [Demo procedure](QUICKSTART.md) | Failed check, revision and a new result |
| Crash recovery | [Controller state](../tests/test_recovery.py) · [Process interruption](../tests/test_recovery_process.py) | Reuse of completed work and refusal to repeat uncertain actions |
| Acceptance criteria | [Criterion flow](../tests/test_criteria_flow.py) · [Test counts](../tests/test_test_counts.py) | Matching check receipts and missing test evidence |
| Disposable checks | [Live Docker](../tests/test_sandbox_docker.py) | Selected inputs, timeout, cancellation and cleanup |
| Patch approval | [Writer](../tests/test_writer_sandbox.py) · [Proposals](../tests/test_proposals.py) · [Git application](../tests/test_proposal_patch.py) | Independent containers, unchanged source until approval and rejection of stale patches |

## Reproduce the Linux suite

From the Glass checkout in a fresh Python 3.11 environment, run the same discovery command as CI.

~~~bash
python3 -m pip install '.[agents]'
python3 -m unittest discover -s tests -v
~~~

To exercise the live container cases as well, use the **Run disposable Docker checks** block in the [Linux workflow](../.github/workflows/linux-tests.yml) on a machine with a local Linux Docker engine. Check the final summaries for skips.

The demo and proposal tests use scripted model responses. The Docker step exercises real containers. These checks provide no measurement of live model quality, GPU performance or provider costs.

## Historical validation records

The dated results below describe earlier versions. Use the workflow links above for current coverage.

<details>
<summary>Earlier releases and their test environments</summary>

Version: 0.1.0. Checked 2026-10-01 in a Linux environment with Python 3.12.14 and Git 2.51.1.

Command:

```bash
python3 -m unittest discover -s tests -v
```

Result: **28 tests passed** in the final run (approximately 5.9 seconds).

## What was exercised

| Area | Evidence |
|---|---|
| Initialization | Repeat initialization preserves existing guidance; root overrides prevent duplicate guidance creation. |
| Scanning | Git ignore rules, common secret paths, generated directories, symlinks and explicit include containment. |
| Context | Selected source references, redaction, budget accounting, nested instructions, refusal to silently truncate required guidance. |
| Freshness | Prepared runs reject changed source and changed global guidance. |
| Process runner | Real subprocesses emit simulated Codex events; both output pipes are drained; deadline termination is exercised. |
| Failure semantics | A reported failed turn is a failure even with process exit zero. |
| Scope | Unexpected writes are detected for read-only and restricted-scope jobs. |
| Verification | Commands actually run; success, nonzero exit and stale evidence are distinguished. |
| Continuation | Fresh source changes are surfaced; repeated resumes preserve the original objective, read-only permission and selected model. |
| Concurrency | Two readers actually overlap, the writer starts after them, and a failed dependency blocks its writer. |
| Storage | An operation lock blocks concurrent operations; symlinked state locations are rejected. |
| Local API | A loopback HTTP fixture receives bounded context settings and no tools; usage and measured-rate calculations are exercised. |
| Packaging | The installer builds the executable zipapp; that executable launches a local worker from a different directory against the HTTP fixture. |

## Limits of these results

Hosted Codex and an actual Ollama model were not available in the test environment. The test provider processes and HTTP server are fixtures; these tests do not establish compatibility with every runtime release, real model quality, account permissions, GPU speed, or actual VRAM fit.

The 1080 Ti profile is a recommended starting configuration based on documented runtime support and model size. Run `agentctl doctor`, `agentctl models list`, and `ollama ps` on the target PC before relying on local performance. Start with a read-only task to check your actual Codex installation.

There is no claim of measured token savings. Compare representative completed tasks, including retries and verification work, before deciding whether local helpers or parallel readers improve your workflow.

## Version 0.2.0 workflow extension

All 36 automated tests passed on 2026-10-07. Eight new tests cover workflow graph validity, read-only roles, unique scoped deliverables, unsafe output paths, local routing, dry-run non-execution, CSV/TSV selection, and scheduler execution with a fixture provider. Existing lifecycle and installed-zipapp tests also pass. Live Codex, GPU performance, customer outcomes, and scheduled host execution were not tested here.

## Version 0.3.0 dashboard extension

Checked on 2026-11-21. The final suite contains **55 automated tests**, covering the original behavior plus:

- Codex/OpenCode subprocess fixtures, completion/failure handling, usage and command recording.
- Queue dependencies, fresh source preparation after a writer, reader overlap, exclusive writers, dependency blocking and operation locks.
- Active and queued cancellation, no launch after pre-cancellation, follow-up context and interrupted-record recovery.
- Exclusive dashboard ownership so a second server cannot rewrite an active controller's records.
- Loopback HTTP access, session tokens, Host/Origin checks, artifact containment and incremental event reads.
- Provider/endpoint metadata excluding authentication fields, live owned-socket observation and cancellation of explicit verification.
- A built, installed zipapp serving its actual HTML/CSS/JavaScript from another working directory.
- The backtest research role template's scope and preservation of evaluation protocol.

Commands:

~~~bash
python3 -m unittest discover -s tests -v
node --check agentctl/web/app.js
~~~

The JavaScript syntax check is a development check; Node is not an application runtime requirement.

The installed Codex executable's help was inspected. Authenticated provider sessions, actual OpenCode installation, GPU/model performance and real QTE backtests were not exercised. CLI fixtures are not provider benchmarks. The cloud browser could not access the local preview, so no successful visual or interactive browser test is claimed.

## Version 0.4.0 managed agents

Checked on 2026-11-21 with Claude Agent SDK 0.2.187 installed in an isolated dependency directory. The suite has **82 tests**. The optional real-SDK smoke test is skipped when the dependency is absent and is exercised when installed.

New coverage includes:

- Portable/idempotent project initialization, typed command configuration and malformed schemas/peers/scopes.
- A complete worker/advisor/check/reviewer cycle, failed check, feedback message, revision and passing check.
- Machine check failure overriding reviewer acceptance; rejection and iteration/call/tool/depth limits.
- Literal argument substitution, JSON stdin envelopes, fixed context, output schema errors, timeouts and cancellation.
- Read-only/path/symlink/ignored-file enforcement, source-integrity gates and mutated frozen configuration.
- Fresh source context for every managed call, including reviewers inspecting the worker's latest changes.
- Operator messages, CLI events, terminal-launched dashboard monitoring, native Codex peer handoffs and installed-zipapp execution.
- SDK custom-tool registration, explicit tool/MCP configuration, internal StructuredOutput handling, error results, usage/cost recording and exclusion of hidden reasoning from events.
- Concurrent first-time SQLite initialization, including a reproduced startup WAL race now serialized.

The actual SDK API was used for options and MCP server/tool construction; an offline client fixture exercised the bridge without calling a model. Scripted demos use real command/file evidence with synthetic agent decisions and are labeled accordingly. Authenticated live SDK/Codex/OpenCode sessions, real project-specific backtests, financial outcomes and visual browser operation were not tested.

## Swarm workflows and single-agent tasks

Checked on 2026-11-22 with Python 3.14.7 and Git 2.55.0. The full suite has **112 tests**: the 93 previous tests (including the uncommitted retrieval tests present in the working tree), plus 19 in `tests/test_swarm.py`.

New coverage includes:

- A baseline built from uncommitted and untracked files, without changing the user's index, HEAD or files. This works in repositories with and without commits. A non-Git project gets an actionable error.
- Candidates writing different contents to the same file at the same time without interfering with each other. Candidate concurrency is bounded by `max_parallel` (measured peak overlap of 1 and 4).
- Candidates with failing checks are excluded from critic review and cannot be accepted, even when critics would accept them.
- Later rounds carry the leader's diff, critic feedback and operator messages. `adopt_leader` resets worktrees. Ties keep the incumbent leader.
- Git-level scope enforcement drops a candidate that wrote a binary file the text scanner does not see.
- The shared cost limit stops the whole swarm.
- Integration refuses a changed checkout and refuses unaccepted candidates without `--allow-unaccepted`. It applies at most once and records only the reruns on the real checkout as verification evidence.
- Single-agent `ask`: permissions can only narrow (including writing peers), there is no reviewer call, checks gate `completed`, out-of-folder writes are refused, and a native Codex agent runs read-only through the managed runner.

All agent decisions in these tests are scripted drivers or the fake Codex fixture. Git operations, worktrees, check subprocesses and patch application are real. No hosted model, authenticated SDK/Codex/OpenCode session or local Ollama model was used. These results say nothing about how well real models converge, what swarms cost, or how fast they run.

</details>
