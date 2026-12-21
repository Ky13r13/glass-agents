# Glass guides

**[Start with a five-minute review](QUICKSTART.md)**. See a check fail, follow the revision and inspect the result without signing in.

## Use Glass

| Goal | Guide |
| --- | --- |
| Install the app | [macOS](MACOS_SETUP.md) · [Windows](WINDOWS_SETUP.md) · [Linux or WSL](CLI_GUIDE.md#install) |
| Follow a task in the browser | [Dashboard](DASHBOARD.md) · [Read the review graph](QUICKSTART.md#3-read-the-review) |
| Work in a terminal | [Daily CLI guide](CLI_GUIDE.md) · [Command and flag reference](REFERENCE.md) · [Rattle proof checks](RATTLE.md) |
| Continue after an interruption | [Recovery preview](REFERENCE.md#recover-an-interrupted-feedback-run) · [Start a new run with prior context](REFERENCE.md#continuing-a-task) |
| Understand access and local data | [Safety, storage and uninstall](SAFETY_AND_STORAGE.md) · [Sandbox boundaries](SANDBOX_AND_MEMORY.md) |

## Maintain agents and workflows

| Goal | Guide |
| --- | --- |
| Choose an initial workflow | [Built-in workflows](WORKFLOW_AGENTS.md) · [Project presets](../presets/README.md) |
| Define roles and delegation | [Team setup](TEAMS.md) · [Tool contracts and feedback loops](AGENT_LOOPS.md) |
| Specify how to check a task | [Acceptance criteria](REFERENCE.md#link-acceptance-criteria-to-evidence) · [Review readiness](REFERENCE.md#readiness-for-human-review) |
| Isolate a command or a proposed edit | [Docker checks](REFERENCE.md#run-a-disposable-docker-check) · [Patch approval](REFERENCE.md#propose-an-isolated-edit) |
| Configure local inference | [Ollama](CLI_GUIDE.md#local-model-setup) · [Linux hardware setup](LINUX_SETUP.md) |

## Develop Glass

1. [Trace one bug fix](ARCHITECTURE.md) from its input packet to the files saved on disk.
2. [Read the repository instructions](../AGENTS.md) before changing the code.
3. [Check CI coverage and reproduce the tests](VALIDATION.md).
4. [Review the roadmap](ROADMAP.md) for remaining work and exit criteria.

[Return to the project overview](../README.md)
