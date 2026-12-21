# Work from the terminal

[All guides](README.md) · [Command reference](REFERENCE.md) · [Run a team](TEAMS.md)

Use this guide for individual tasks. For a first run without a provider, [try the scripted demo](QUICKSTART.md).

- [Install on Linux or WSL](#install), [set up macOS](MACOS_SETUP.md) or [set up Windows](WINDOWS_SETUP.md)
- [Prepare context and hand off a task](#your-daily-process)
- [Run a check and inspect the evidence](#scripted-runs-and-evidence)
- [Find generated files](#what-gets-created) and [understand context selection](#context-selection)
- [Use Ollama](#local-model-setup) or [choose a reusable workflow](#reusable-workflow-agents)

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

Glass asks agents to lead with the answer, number steps and make the next action clear. The [response defaults](../AGENTS.md#replies-to-people) follow [i-have-adhd](https://github.com/ayghri/i-have-adhd). Your instructions and required formats take precedence.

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
# Proof-check changed Rattle (.rt) sources; see RATTLE.md:
agentctl verify --rattle RUN_ID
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

Install models and start Ollama separately. See [Linux setup](LINUX_SETUP.md).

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

See [Workflow agents](WORKFLOW_AGENTS.md) for commands and [Automation and revenue](AUTOMATION_AND_REVENUE.md) for paid-service ideas, pilot economics, and optional Linux scheduling. No schedules or client delivery integrations are enabled automatically.
