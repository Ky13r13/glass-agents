# Safety, storage, and uninstall

Glass runs under your OS account. A project folder limits Glass's own file tools and scanner. Other processes may have access to anything that account or their provider sandbox can read. To keep an agent away from personal files, use a VM or a separate non-admin OS account that cannot read them, and give it a dedicated project folder containing only the files it needs.

Check the resolved project path under **Connections → Storage** before launching. Command-line project discovery can resolve a subfolder to an initialized ancestor or Git root. On macOS and Windows, the browser folder picker opens the selected folder directly.

## Choose where work runs

| Operation | Where code runs | What can change |
| --- | --- | --- |
| Ordinary agent task | Selected runtime, with the permissions below | A writer can edit the checkout during the run. |
| Required check | Host by default, or a disposable Docker container when configured for that check | A host command can change local files. Container writes disappear with the container. |
| `agentctl verify` | Host | The command you supply has your account's permissions. |
| `agents propose` | Host controller, loopback Ollama service and separate Docker containers for edits and checks | Glass saves a patch and evidence under `.agentctl/proposals/`. The source stays unchanged. |
| `agents apply-proposal` | Fresh checks in Docker, then Git on the host | Explicit approval and passing rechecks allow Git to edit the working tree. Files stay unstaged. |

[Docker checks](REFERENCE.md#run-a-disposable-docker-check) receive only their approved files, with no network or checkout mount. If isolation fails, Glass blocks the operation. Selecting Docker for a check leaves the worker's own permissions unchanged.

For [isolated proposals](SANDBOX_AND_MEMORY.md#isolated-writers), the model receives the first check's source files, applicable instructions, goal and criteria. Use a trusted local Ollama service with cloud features disabled for private code. Review the actual diff and what the checks cover before approving.

## What the runtimes can access

| Runtime | Read and execution boundaries |
| --- | --- |
| Direct Ollama (`local`) | A standalone direct run receives a prepared text packet and has no file or command tools. The packet can include selected source excerpts, project guidance, and any handoff text you supply. Your configured Ollama server receives the packet. |
| Claude Agent SDK | Managed Claude can use the provider’s WebSearch and WebFetch when hosted web research is on. Queries and URLs go to the research provider. Shell commands require assigned project tools. Glass's own read tools allow scanned project text and specific project handoff files. Its write tool enforces the agent's configured write scope. Assigned project commands, MCP servers, and delegates add their own access. |
| Codex and Codex + Ollama | Glass passes a sandbox mode to the installed Codex CLI. Codex controls the actual read, write, and network boundary. **Read-only** describes write access. A relative write scope can also be audited after a run, which cannot prevent or undo an out-of-scope read or write. |
| OpenCode | OpenCode's own permissions and settings control its tools. Glass treats it as a writer for scheduling and does not enforce a provider read boundary. |

Glass's scanner skips common credential paths, symlinks, binaries, oversized files, and files matched by `.agentctlignore`. These filters apply to the files Glass selects and its own file tools. They do not set permissions for Codex, OpenCode, external project commands, or MCP servers. Keep secrets out of the workspace even if their names match an exclusion. Source excerpts and model or tool output can contain sensitive text in local logs. Redaction is best-effort.

Project commands and MCP servers require approval for the definitions in that project. Approved host commands run with the worker account's access. Read the scripts and review the inputs they accept. To begin with the smallest access, use a clean folder and a standalone direct Ollama run with a local model, or a managed Claude agent with an empty write scope and no project tools, MCP servers, or peers. Hosted providers receive the context submitted to them, including tool results during a run.

Schedules use the same runtime permissions as manual runs. Before executing, Glass checks that the scheduled task still matches its saved instructions and that the project's agent definitions match the approved revision.

## Where files go

**Proposal records need separate cleanup.** The files under `.agentctl/proposals/ID/` can include original and edited source, a patch, receipts and an application record. Run-history retention leaves them in place. Keep the original records while reviewing or applying a proposal.

| Data | macOS and Linux | Windows |
| --- | --- | --- |
| Installed launcher and code | `~/.local/bin/agentctl` by default. A linked install reads the original checkout. A standalone install puts the code in the launcher file. | `%LOCALAPPDATA%\Glass\venv\`, with `Scripts\agentctl.exe` on the user PATH. The installer adds **Glass.lnk** under the user's Start menu Programs folder. |
| User settings and trust | `${XDG_CONFIG_HOME:-$HOME/.config}/glass/` | `%APPDATA%\glass\` |
| Project state | `<project>/.agentctl/` | `<project>\.agentctl\` |
| Scheduled tasks | No Glass schedule registration on macOS. Linux uses systemd user units in `${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/`. Service diagnostics can also appear in the user journal. | Windows Task Scheduler entries under the root task folder. Windows maintains its own task status and history. |

`GLASS_CONFIG_HOME` overrides the Glass user settings directory on both systems. That directory holds executable settings, command approvals, and `schedules/` with schedule settings and the latest result.

Project setup can create a root `AGENTS.md`. Inside `.agentctl`, Glass keeps settings, definitions, SQLite run history, the dashboard queue, handoffs, locks, and per-run folders. Each `runs/<id>/` can contain `PACKET.md`, `manifest.json`, `launch.json`, `events.jsonl`, `stderr.log`, and `answer.md`. Managed runs can also save tool inputs, results, and messages under `loop/`. On macOS and Linux, new run directories are created with owner-only permissions. On Windows, access depends on the directory ACLs. Keep sensitive workspaces out of shared or automatically synced folders unless that sharing is intended.

Drafts and demo workspaces use the OS temporary directory. Pip and Python can maintain their own install caches. Claude, Codex, OpenCode, and Ollama can keep additional credentials, session history, diagnostics, or model data in their own locations.

## Uninstall

Open **Connections → Storage → Uninstall Glass** in an installer-managed copy and confirm. Glass waits for you to finish active work, removes its registered schedules for the current Glass profile, and closes the dashboard. macOS and Linux remove the installed launcher. Windows removes the Glass virtual environment, Start menu shortcut, and its user PATH entry.

Project files, run history, Glass settings, and provider sign-ins remain available. For macOS and Linux checkouts run directly from source, there is no installed launcher to remove. If you installed the package with pip, use the same Python environment to remove `agentctl-workspace`.
