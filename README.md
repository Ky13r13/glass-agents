# Glass

[![Linux tests](https://github.com/Ky13r13/glass-agents/actions/workflows/linux-tests.yml/badge.svg?branch=main)](https://github.com/Ky13r13/glass-agents/actions/workflows/linux-tests.yml)
[![Windows tests](https://github.com/Ky13r13/glass-agents/actions/workflows/windows-smoke.yml/badge.svg?branch=main)](https://github.com/Ky13r13/glass-agents/actions/workflows/windows-smoke.yml)

**Give coding agents a task and see what changed, which checks ran, and what still needs your decision.**

Glass coordinates Claude Agent SDK, Codex, OpenCode and Ollama from a local dashboard or the `agentctl` CLI. In a feedback workflow, a worker makes a change, Glass runs the checks you configured, and a reviewer can send the work back for another round. You decide what to merge.

[Try a five-minute task](docs/QUICKSTART.md) · [Browse the guides](docs/README.md) · [Understand the architecture](docs/ARCHITECTURE.md)

![Glass Results showing the failed first check, a request for revision and a passing second round](docs/results.png)

*The [scripted demo](docs/QUICKSTART.md) runs a real file check twice. The first draft missed a required word. The second passed. No model account is needed.*

## Open the dashboard

From the downloaded Glass folder, use Python 3.11 or newer. Choose one command.

| Platform | Command |
| --- | --- |
| Windows | `py -m agentctl dashboard --demo` |
| [macOS](docs/MACOS_SETUP.md) | `bash "Open Glass.command" --demo` |
| Linux or WSL | `python3 -m agentctl dashboard --demo` |
| Glass already installed | `agentctl dashboard --demo` |

This opens a temporary workspace with two simulated tasks. Select one under **Runs** and open **Results**. Stop the server with **Ctrl+C**. To reproduce the two-round review above, [run the feedback demo](docs/QUICKSTART.md).

## Use your own repository

On a Mac, open **Open Glass.command** in Finder or run `bash "Open Glass.command"` from the Glass folder. Choose the project in your browser. [Mac setup](docs/MACOS_SETUP.md) includes the optional managed team dependencies.

1. [Install Glass](docs/README.md#use-glass) and connect your chosen runtime.
2. [Define one small task](docs/REFERENCE.md#link-acceptance-criteria-to-evidence) and choose how you will check each requirement.
3. [Review permissions](docs/SAFETY_AND_STORAGE.md) before launch. Ordinary project checks run on the host by default. Hosted models receive the context sent to them.
4. [Inspect the evidence](docs/REFERENCE.md#readiness-for-human-review) against the current checkout before merging.

Run `agentctl agents trust --dry-run` to [preview managed tool permissions](docs/REFERENCE.md#preview-managed-tool-permissions) before approving commands. Host project tools inherit a limited environment. Declare extra variable names in `pass_env` and review the updated approval.

**Want to review a patch before it touches your source?** [Isolated proposals](docs/REFERENCE.md#propose-an-isolated-edit) use a tool-free Ollama request and disposable Docker containers. Applying a change requires separate approval and fresh checks.

**Working through several steps?** [Run an executable plan](docs/REFERENCE.md#execute-a-plan) with `--plan auto` or a JSON file. Open **Plans** to see dependencies, bounded retries and check evidence. On Linux, Glass supports system Docker and [rootless Docker](docs/SANDBOX_AND_MEMORY.md). Each writer step can make up to 12 edits. Glass tests the combined patch before offering it for approval.

## Where to go next

| I want to… | Open |
| --- | --- |
| Find out why a run stopped | [Recovery decision guide](docs/QUICKSTART.md#if-a-real-run-stops) |
| Configure agents, checks or permissions | [Team guide](docs/TEAMS.md) |
| Understand how Glass records evidence | [Follow a bug fix](docs/ARCHITECTURE.md#follow-a-bug-fix) |
| Proof-check agent-written Rattle code | [Rattle checks](docs/RATTLE.md) |
| Contribute or check test coverage | [Validation and CI](docs/VALIDATION.md) |
| See what is planned for autonomous engineering | [Roadmap](docs/ROADMAP.md) |
