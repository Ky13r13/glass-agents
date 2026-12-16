# Run a team from the terminal

[All guides](README.md) · [Dashboard](DASHBOARD.md) · [Agent configuration](AGENT_LOOPS.md)

Use this guide when you have a provider account or local runtime ready. For an offline example, [follow the scripted review](QUICKSTART.md).

## Add agents to any project

From the Glass source folder on Linux or WSL, replace `/path/to/your/project` with your project root. On [Windows](WINDOWS_SETUP.md), use the installed `agentctl` and start at `agents init`.

~~~bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e ".[agents]"

agentctl -C /path/to/your/project agents init
agentctl -C /path/to/your/project agents validate
agentctl -C /path/to/your/project agents run "Explain how the project handles CSV exports." --prepare-only
~~~

The last command prepares the task. Review its scope and configured checks before removing `--prepare-only` to launch it.

Configure provider authentication before launching real agents. Run `agentctl -C /path/to/your/project agents trust` to review any project commands and MCP servers. A repository can supply its own definitions. Inspect the commands, inputs and write scopes first. [How permissions work](SAFETY_AND_STORAGE.md)

## Plan the work

Newly initialized managed teams use a read-only planning lead to produce a short build plan. Glass first asks what to deliver, what is in scope, and what observable result counts as done. Workers and reviewers receive that brief with the plan. To enable it on an existing team, choose a **Planning lead** in Teams. Claude SDK and Codex support the planning role. [Configuration and handoff details](REFERENCE.md#planning-before-a-managed-build)

Planned workers cite a Glass command ID for test results and a repository path and line for findings. The reviewer receives the actual result or source excerpt. The final report labels stale and unverified claims. [Evidence details](REFERENCE.md#evidence-for-planned-work)

When evidence contradicts a planned step, a worker can return the step number, failed assumption and one citation. The planning lead can correct that step once, and the worker resumes with its partial work. [Blocked steps and plan corrections](REFERENCE.md#when-a-build-step-is-wrong)

The controller runs **worker → command checks → reviewer → revision**, until accepted, rejected or bounded. Failed required checks cannot be overridden by a favorable reviewer response. The default skeleton has no command gates, so its initial acceptance is advisory review.

**Check each requirement separately.** In a planned feedback workflow, select **Link each criterion to evidence** or pass `--criteria criteria-csv.json` in place of `--acceptance`. Choose a required command, a source line to inspect, or an explicit human decision for each ID. **Results → Check readiness** lists unresolved criteria first. Open a check ID to see what ran. [Try the CSV example](REFERENCE.md#link-acceptance-criteria-to-evidence).

Glass uses the last three matching check outcomes to warn the planner about recurring gaps. Every new run still needs fresh evidence.

## Choose where checks and edits run

**Required checks run on the host by default.** [Run one check in disposable Docker](REFERENCE.md#run-a-disposable-docker-check) to give it only the files you select, with networking disabled and no checkout mount. If Docker is unavailable, Glass blocks that check without retrying it on the host. Agents, provider tools and `agentctl verify` keep their existing permissions. See [execution boundaries and project memory](SANDBOX_AND_MEMORY.md).

**[Propose an isolated edit](REFERENCE.md#propose-an-isolated-edit)** with `agentctl agents propose`. Choose an installed Ollama model and the existing files it may change. Glass requests edits once without tools, compares the Docker writer's result with its own replay and runs each required check in a fresh container. Review the patch and evidence before using `agentctl agents apply-proposal` with the exact approval digest. Only a successful recheck lets Glass change your source files.

## Delegate a task

Glass keeps ordinary findings separate from blocked steps. When several agents report the same blocked step, Glass checks all their citations and asks the planner for one correction. A stale citation or a second failure after correction stops the run.

Glass includes hosted Codex and OpenCode role instructions in the run packet. Experimental `codex-local` uses a separate role file to keep its prompt small. If two consecutive reviews report inaccessible role instructions and scanned source stays unchanged, Glass stops the revision loop with a blocked status.

In automatic mode, writable Codex agents with peers end their turn before Glass starts a delegate. This prevents edits during a read-only peer's inspection. Returning the worker result hands it to Glass for configured checks and independent review.

Leads record whether to keep, delegate, or split the work, along with a reason and a route. An automatic delegate or split dispatches one focused assignment of at most 1,200 characters. A review route leaves the decision with the lead. In **Teams → Workflow → On-demand specialists**, select additional roles the lead can bring in mid-run within the workflow's existing budget.

Talk to one agent directly, within limits you set:

~~~bash
agentctl -C /path/to/your/project agents ask worker "Add CSV quoting" --in src/export
agentctl -C /path/to/your/project agents ask reviewer "Explain the import pipeline" --read-only
~~~

## Assign skills

To give your lead Ponytail, add `"skills": ["ponytail"]` to its declaration in `.agentctl/agents.json`, or select **Teams → Agent settings → Skills → ponytail**. You can also ask the drafter to “give the lead Ponytail” and review its selections before saving. Agents call `read_skill` on matching tasks. This works with Claude, GPT through Codex, and local Ollama roles. Use `/ponytail lite`, `/ponytail ultra`, or `/ponytail off` in the task to guide the agent. Full is the default.

Glass ships Ponytail and 328 ECC skill IDs. Search by name or keywords, preview instructions, and filter assigned skills in **Teams → Agent settings → Skills** or run `agentctl agents skills`. For example, assign `"skills": ["python-patterns", "python-testing"]` to your worker. Glass serves the instructions and bundled references on demand across managed runtimes. External tools referenced by a skill need their own installation and permissions.

325 ECC trees are bundled verbatim. The catalog labels Glass defensive editions of `security-bounty-hunter`, `security-scan`, and `web-perimeter-owasp-2025-audit`. To export a separate metadata proposal to another scaffold, see [Managed skills](REFERENCE.md#managed-skills).

## Run a mixed-provider team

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

## Run a swarm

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

See [Portable agent loop guide](AGENT_LOOPS.md) for single-agent tasks, swarm configuration and integration, data flow, tool input/output contracts, mixed-backend delegation, limits and SDK setup.

## Limits and permissions

Read-only Codex tasks can overlap, up to the configured worker limit. Writers and all OpenCode jobs run exclusively in the workspace. OpenCode uses its own tool permissions; it does not acquire the Codex OS sandbox. No auto-approval/bypass flags are added. Headless tool approval requests may fail or reach the configured timeout; use the CLI's own interactive terminal for approval conversations.

Optional backtesting, BOM audit, client report, and quote workflows live in [presets/](../presets/README.md). Copy a preset into your project to use or customize its team. Each run writes its deliverables under `deliverables/<preset>/<run-id>/`. For built-in writing workflows, use `--write-scope` to set the paths the writer may change.

New managed workflows have no Glass count limit on turns, tool calls, agent calls, or feedback iterations. The default workflow deadline is one hour and the reported-cost threshold is $10. Set explicit limits per workflow in `.agentctl/agents.json`.
