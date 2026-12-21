# Commands and configuration

[All guides](README.md) · [First task](QUICKSTART.md) · [Common CLI workflows](CLI_GUIDE.md)

| Task | Jump to |
| --- | --- |
| Check a result | [Readiness](#readiness-for-human-review) · [Criteria and evidence](#link-acceptance-criteria-to-evidence) |
| Restart work | [Interrupted run](#recover-an-interrupted-feedback-run) · [New run with context](#continuing-a-task) |
| Isolate work | [Docker check](#run-a-disposable-docker-check) · [Propose and apply an edit](#propose-an-isolated-edit) |
| Configure a project | [Defaults](#editable-defaults) · [Command trust](#executable-paths-and-command-approval) · [Skills](#managed-skills) |
| Diagnose a failure | [Exit codes](#exit-codes-and-failure-records) · [Plan corrections](#when-a-build-step-is-wrong) |

For a checkout you actively update on macOS, Linux or WSL, use `bash install.sh --link --replace` once. The installed `agentctl` command then uses that checkout. Restart an open dashboard after an update to load the current UI. See [Mac setup](MACOS_SETUP.md) for the Finder launcher and virtual environment.

Global directory option: `agentctl -C /path/to/project COMMAND`. The directory flag goes before the subcommand. The app finds the nearest ancestor with Glass project settings or managed-agent definitions, otherwise the Git root, otherwise the supplied directory.

| Command | Action |
|---|---|
| `agents init` | Attach portable managed agent definitions to the exact selected project directory. |
| `agents list` / `agents validate` | Inspect roles, tools, workflow limits and optional runtime availability without launching agents. |
| `agents trust [--config PATH] [--dry-run]` | [Preview permissions](#preview-managed-tool-permissions) with `--dry-run`. Omit it to review and approve project commands, [Docker checks](#run-a-disposable-docker-check) and MCP servers. |
| `agents propose GOAL --model MODEL --write FILE [--workflow default] [--config PATH] [--criteria FILE] [--plan auto or FILE] [--prepare-only]` | [Propose an isolated edit](#propose-an-isolated-edit) and test the candidate in Docker. Repeat `--write` for each permitted file. [Execute a plan](#execute-a-plan) with `--criteria` and `--plan`. |
| `agents apply-proposal ID --approve SHA256` | Recheck the reviewed proposal and apply it to the working tree without staging or committing. |
| `agents run GOAL [--workflow default] [--config PATH] [--prepare-only]` | Run the selected workflow: worker/check/reviewer feedback, or a swarm. |
| `agents run GOAL --deliverable TEXT --boundary TEXT --criteria FILE` | [Link acceptance criteria to evidence](#link-acceptance-criteria-to-evidence) in a planned feedback workflow. |
| `agents run GOAL --workflow SWARM [--replicas N] [--rounds N]` | Run parallel candidates in isolated Git worktrees; override copies per candidate (1–10) or maximum rounds (1–20). |
| `agents ask NAME TASK [--in FOLDER] [--scope GLOB] [--read-only] [--check TOOL] [--prepare-only]` | Give one named agent one task. `--in`, `--scope` and `--read-only` can only narrow its configured write scope. No reviewer, no revision. |
| `agents apply ID [--candidate SLOT] [--allow-unaccepted] [--no-checks]` | Apply a finished swarm's winner (or chosen candidate) to the working tree and rerun required checks there. |
| `agents demo [--output NEW_DIR] [--swarm]` | Run isolated scripted agents with real tools and check-driven feedback; `--swarm` uses real worktrees. No model calls. |
| `agents message ID --to NAME --text TEXT` | Queue operator feedback for a managed agent. |
| `agents messages ID [--to NAME]` | Read addressed operator and peer messages in a managed run. |
| `agents events ID [--follow]` | Inspect the actual event stream. |
| `dashboard [--port 8765] [--no-browser]` | On macOS and Windows, Glass chooses a free port if 8765 is unavailable. The single-use link opens a brief sign-in page that forwards to the dashboard. Use Teams to draft agents from a prompt, save project-local definitions, and launch a workflow. |
| `dashboard --demo` | Preview isolated synthetic CLI activity without connecting a model. |
| `init [path]` | Create minimal helpers and a fresh repository map; preserve existing guidance/config. |
| `inspect [--json]` | Read-only inventory, helper recommendations and inferred commands. |
| `doctor` | OS, RAM, GPU/driver, executable and Ollama checks. On macOS, reports process architecture, physical RAM and available display adapter names. |
| `context GOAL` | Prepare a packet without a model call. |
| `start GOAL` | Prepare and execute a scripted task. |
| `start GOAL --interactive` | Open Codex's terminal UI with the packet. |
| `run [ID]` | Execute a prepared, unchanged packet. Defaults to the latest operator task, skipping internal peer turns. |
| `status [ID] [--json]` | List runs or inspect one run and its current evidence. |
| `readiness ID [--json]` | Compare each criterion, final review and required check receipt with the current checkout. |
| `decide ID CRITERION_ID --approve --note TEXT` | Record a human decision on an accepted feedback run. Use `--reject` to record a rejection. |
| `recover ID [--json] [--continue]` | Preview the next safe step of an interrupted feedback run. Only `--continue` starts work. |
| `checkpoint --note TEXT --next TEXT` | Save current source state and next action. |
| `resume [FOLLOWUP]` | Build a fresh continuation from the saved handoff. |
| `verify ID -- COMMAND ARG...` | Run a command directly on the host and save its evidence. |
| `verify --rattle ID [-- COMMAND ARG...]` | Check `.rt` files changed since the run started with Rattle (default `bazel build //...`). Other files are listed as not covered. Commands that skip proofs are refused. See [Rattle checks](RATTLE.md). |
| `workflow list` | List built-in workflows. |
| `workflow export NAME [--backend BACKEND] [--model NAME] [--write-scope PATH]` | Print editable agent configuration as JSON. |
| `workflow run NAME --goal GOAL [--include PATH] [--write-scope PATH] [--dry-run]` | Run the template or preview its configuration as JSON. |
| `models list` | List installed models on the configured server. |
| `models status` | Show loaded models and placement metadata. |

`start`, `context`, and `resume` accept `--backend codex|opencode|local|codex-local|claude-sdk`, `--include PATH` (repeatable), `--budget N`, `--model NAME`, `--read-only`, `--prepare-only`, and `--interactive`. OpenCode requires workspace-write scheduling; --read-only is not supported for that backend. Managed feedback uses exclusive scheduling and per-agent scopes from agents.json; use `--agent-workflow` or `--agents-config` to choose alternate definitions. Only hosted Codex supports interactive terminal mode. `resume --run ID` selects a particular earlier run. `checkpoint --run ID` selects the run to describe.

`agents run` and `agents ask` route messages and delegated tasks using each agent's `peers` list across all managed backends. `agents events ID --follow` shows calls and returned results. In `examples/agents-mixed.json`, the `codex-led` workflow starts a Codex coder with a Claude SDK advisor and reviewer.

Feedback reviewers and swarm critics assess maintainability alongside correctness. They check the normal entry point, unnecessary indirection, and test discovery and regression coverage. Reviewers can request revision after passing checks.

`codex-local` is experimental and read-only. The `local` backend is a read-only analyst. Within a managed workflow it can request actions from Glass through structured responses. Select a new `start` task to move from an earlier read-only continuation to an editing task.

## Run a disposable Docker check

**Only the selected controller check runs in Docker.** Agent turns, provider tools and MCP servers retain their own access. Other project commands and `agentctl verify` run on the host. Glass never retries a Docker check on the host.

Start in a fresh Glass checkout with the managed dependencies installed. The example uses three files already in this repository and the starter team's Claude SDK roles. You need a local Linux Docker engine with cgroup v2 and a trusted Python 3 image with no declared volumes.

1. [Inspect the local image](https://docs.docker.com/reference/cli/docker/image/inspect/) you intend to use. This example assumes `python:3.11-slim` is already present. On Linux with rootless Docker and no system socket, replace `unix:///var/run/docker.sock` with `"unix:///run/user/$(id -u)/docker.sock"`. On macOS with a per-user Docker Desktop socket, replace `unix:///var/run/docker.sock` with `"unix://$HOME/.docker/run/docker.sock"` in these examples. On native Windows replace `unix:///var/run/docker.sock` with `npipe:////./pipe/docker_engine`.

   ~~~sh
   docker --host unix:///var/run/docker.sock image inspect --format '{{.ID}}' python:3.11-slim
   ~~~

2. Run `agentctl agents init`. In the new `.agentctl/agents.json`, replace the empty `tools` object with the object below. Replace `IMAGE_ID` with the full `sha256:` ID printed above. Glass never pulls images.

   ~~~json
   {
     "counts": {
       "argv": ["python3", "-m", "unittest", "discover", "-s", "tests", "-p", "test_test_counts.py"],
       "timeout_seconds": 60,
       "sandbox": {
         "backend": "docker",
         "image": "IMAGE_ID",
         "files": ["agentctl/__init__.py", "agentctl/test_counts.py", "tests/test_test_counts.py"]
       }
     }
   }
   ~~~

3. Set `workflows.default.required_checks` to `["counts"]` and `agents.worker.write_scope` to `[]` for this read-only task. Leave `project_tools` empty. Save the following criterion as `.agentctl/counts.json`.

   ~~~json
   [{"id":"AC-counts","text":"The test-count suite reports passing tests.","check":"counts","require_tests":true}]
   ~~~

4. Review the approval prompt. Proceed only if the command, image, files and limits match your intent. Validation, trust and preparation launch neither Docker nor a model.

   ~~~sh
   agentctl agents validate
   agentctl agents trust
   agentctl agents run "Review test-count handling" --deliverable "Report the cases covered" --boundary "Read only. Leave files unchanged." --criteria .agentctl/counts.json --prepare-only
   ~~~

5. Inspect the packet and configure provider authentication before execution. Replace `RUN_ID` with the printed ID. Look for the image ID and manifest hash in `checks[].sandbox` and the reported pass count under `criteria`.

   ~~~sh
   agentctl run RUN_ID
   agentctl readiness RUN_ID --json
   ~~~

Use fixed arguments, the default working directory and no dynamic inputs or context. List 1–256 distinct, non-hidden project files with forward slashes. Glass checks them against the source scan at execution and rejects links, globs and private paths. Inputs total at most 16 MiB. Check edits stay in the disposable workspace. Changing the image, file list, command, timeout or limits requires matching approval. See [sandbox limits and cleanup](SANDBOX_AND_MEMORY.md).

## Propose an isolated edit

**Inspect a tested patch before changing your source files.** This example uses Bash, Git, Glass with managed dependencies and the [local Docker setup above](#run-a-disposable-docker-check). Keep the same shell for all five steps.

Use a trusted Ollama server on loopback with an installed local model. Ollama runs outside Docker. [Disable cloud features on the server](https://docs.ollama.com/faq#how-do-i-disable-ollamas-cloud-features) to keep inference local. The single request includes the goal, worker instructions, applicable project guidance, criteria and all files from the first required check. The model gets no tools.

1. Create a disposable project with a broken `increment` function and a check that expects `increment(5) == 6`.

   ~~~sh
   cd "$(mktemp -d)"
   git init -q
   agentctl agents init
   mkdir src
   printf '%s\n' 'def increment(number):' '    return number - 1' > src/value.py
   cat > check.py <<'PY'
   from src.value import increment
   assert increment(5) == 6
   print('{"tests_passed":1}')
   PY
   ~~~

2. Pin the local image and configure a fixed Docker check. Only `src` is in the worker's write scope.

   ~~~sh
   image=$(docker --host unix:///var/run/docker.sock image inspect --format '{{.ID}}' python:3.11-slim)
   python3 - "$image" <<'PY'
   import json, sys
   from pathlib import Path
   path = Path(".agentctl/agents.json")
   cfg = json.loads(path.read_text(encoding="utf-8"))
   cfg["agents"]["worker"]["write_scope"] = ["src"]
   cfg["tools"]["verify"] = {
       "argv": ["python3", "-B", "check.py"], "format": "json",
       "sandbox": {"backend": "docker", "image": sys.argv[1], "files": ["src/value.py", "check.py"]}
   }
   cfg["workflows"]["default"]["required_checks"] = ["verify"]
   path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
   PY
   printf '%s\n' '[{"id":"AC","text":"Increment adds one","check":"verify","require_tests":true}]' > .agentctl/criteria.json
   ~~~

3. Replace `YOUR_INSTALLED_MODEL` with your local model name. Preview the endpoint, input files, write scope, checks and limits without starting Docker or calling the model.

   ~~~sh
   model='YOUR_INSTALLED_MODEL'
   agentctl agents validate
   agentctl agents propose "Make increment add one" --model "$model" --write src/value.py --criteria .agentctl/criteria.json --prepare-only
   ~~~

4. Review the command, image, files and limits at the trust prompt. If you approve those settings, request the patch. Command trust never authorizes applying a patch.

   ~~~sh
   agentctl agents trust
   agentctl agents propose "Make increment add one" --model "$model" --write src/value.py --criteria .agentctl/criteria.json
   ~~~

5. Review `checks` and `criteria` in the JSON result. Replace `ID` with its `id` and inspect the patch. Stop here to decline. To apply a `proposed` result, replace `APPROVAL_SHA256` with the full 64-character `approval_sha256` from that result. The separate `patch_sha256` covers only the diff.

   ~~~sh
   cat .agentctl/proposals/ID/candidate.patch
   agentctl agents apply-proposal ID --approve APPROVAL_SHA256
   cat src/value.py
   ~~~

**Scope and limits**

- Run from the Git root. Select a feedback or single workflow with at least one required check. Every required check must use Docker. The defaults are `.agentctl/agents.json` and workflow `default`.
- Repeat `--write` for 1–12 existing UTF-8 files within both the worker's scope and the first check's file list. Glass allows up to 12 exact replacements per writer step, 64 KiB per fragment, 256 KiB per writable file and 2 MiB per patch. The prompt must fit the local context budget.
- `--criteria FILE` is optional. Each criterion must name a required check. Here `require_tests` requires a reported passing test. Review the change itself because one passing example covers only one input.

Glass uses the first check's image and files for the disposable writer, independently replays the edits and compares the bytes. Each check runs in a fresh container with its own selected files and matching edits. Containers have no network or checkout mount. There is no fallback to host execution. Ordinary `agents run`, `agents ask` and `agentctl verify` keep their existing behavior.

Glass returns an approval digest only when all checks and criteria pass. Before applying, Glass revalidates command trust, the source snapshot, guidance, configuration, patch and check receipts. It reruns the checks without another model call. If a recheck fails, the source stays unchanged. Changes to the source, guidance or agent configuration require a new proposal. You can apply a proposal once. The edits stay unstaged.

## Execute a plan
**Run one isolated patch through a graph of smaller tasks.** Use the [example project above](#propose-an-isolated-edit) after step 3, before changing `src/value.py`. Keep the same Bash terminal and installed Ollama model. Each criterion must name a required Docker check.

1. Preview an automatic plan. This reads the project and validates the graph without model calls, Docker or project commands.

~~~sh
agentctl agents propose "Make increment add one" --model "$model" --write src/value.py \
  --criteria .agentctl/criteria.json --plan auto --prepare-only
~~~

Automatic planning groups criteria by the files their commands receive. Checks that cannot see any writable file run first as prerequisites. One writer handles the remaining criteria. The controller builds this graph from the approved manifests without asking the model to decide permissions.

2. For more control, save a JSON array in the project. This example adds a separate read-only inspection after the edit. It deliberately runs the same check again to demonstrate a dependency.

~~~sh
cat > .agentctl/steps.json <<'JSON'
[
  {"id":"fix","goal":"Fix increment","read":["src/value.py","check.py"],
   "write":["src/value.py"],"criteria":["AC"],"attempts":2},
  {"id":"inspect","goal":"Check the result","needs":["fix"],"criteria":["AC"]}
]
JSON
agentctl agents propose "Make increment add one" --model "$model" --write src/value.py \
  --criteria .agentctl/criteria.json --plan .agentctl/steps.json --prepare-only
~~~

3. Review scope, file lists, command arguments and images. Run `agentctl agents trust` if these commands still need approval. Execute **one** plan. Substitute `auto` for the file to use the automatic version.

~~~sh
agentctl agents propose "Make increment add one" --model "$model" --write src/value.py \
  --criteria .agentctl/criteria.json --plan .agentctl/steps.json
~~~

4. Open **Plans** in the project dashboard and expand **Evidence**. A waiting step needs its predecessors to pass. A blocked step gives the reason work stopped. The example below uses scripted responses. Its first command exited successfully but reported zero tests, so the worker had to retry.

![Two attempts at the fix, one dependent inspection, and combined checks. The first attempt missed the test requirement.](task-graph.png)

5. Review the combined patch and check records. Only a `proposed` result provides `approval_sha256`. Use the [separate apply command](#propose-an-isolated-edit) if you approve. Application validates the saved step receipts and repeats all required checks without another model call.

### Plan rules

| Field | Meaning |
| --- | --- |
| `id` and `goal` | Unique ID beginning with a letter, up to 40 letters, digits, underscores or hyphens. Supply a short, specific goal of up to 500 characters. |
| `needs` | IDs that must pass first. Defaults to an empty list. Cycles and unknown IDs block dispatch. |
| `criteria` | One or more existing check criterion IDs. The graph must cover all criteria. Each writable file must appear in a linked check's manifest. |
| `write` and `read` | A writer can edit a subset of `--write` within the workflow scope. Each file has at most one writer. Model input defaults to the first check's manifest. Narrow `read` to select source files, including all of that step's writable files. Project guidance and instructions still apply. Docker checks always receive their approved manifests. |
| `attempts` | Total attempts including the first. Writers default to two, with a maximum of three. Omit `write` to run a controller check once without a model. |

Use 1–12 steps in a regular UTF-8 JSON file up to 64 KiB. At least one step must write. Each writer step can propose up to 12 edits. A plan with 12 writer steps can combine up to 144 edits across 12 distinct files, subject to the patch size and workflow budgets. All steps share one deadline. Glass checks the maximum planned model calls, check calls including combined verification, and per-step attempts against configured workflow limits before dispatch.

**How retries work.** A failed criterion sends the writer a bounded summary of its previous edits, command exit codes and test counts. It retries from the step's original inputs. A repeated failed candidate stops before another container starts. Invalid edits, permission changes or infrastructure failures stop the affected work. The controller preserves passed steps within the run and holds their blocked dependents. Only independent read-only checks overlap, at most two at once.

**Where to look.** `.agentctl/proposals/ID/progress.json` records the last saved graph, attempts, elapsed time, model calls and retries. Each attempt has its own folder with check receipts. The dashboard lists up to ten recent plans among the latest fifty proposal folders. This is a record of execution. An interrupted plan has no automatic continuation. Inspect the saved work before starting a new proposal. Ordinary `agents run` and single-request `agents propose` behavior stay unchanged.

## Recover an interrupted feedback run

Run `agentctl recover RUN_ID` first. Find the ID with `agentctl status`. In the dashboard, open the run and select **Results → Preview recovery**. A preview only inspects local state.

| Preview | Next action |
| --- | --- |
| Ready | Check the pending action. Run `agentctl recover RUN_ID --continue` to continue that operation. This can call models, run approved commands and write files. |
| Busy | Wait for the current launcher or controller to finish. |
| Effect unknown | Inspect the checkout, external effects and run logs. Glass cannot tell if the action finished and refuses to repeat it. |
| Changed inputs, permissions, missing evidence or exhausted budget | Inspect the reported blocker. If a fresh task is needed, reconcile existing work first. |

The same ID, original source baseline, workflow, call counts, reported spend and deadline carry across attempts. Time offline counts against the deadline. A saved final decision can still produce the handoff without additional calls. A completed check is reused only with its matching result, command definition and source. Check results can include failures.

Recovery covers journaled, single-checkout feedback workflows. Live dashboard access grants cannot be reconstructed for further agent or tool calls. Older runs, single agents, swarms, cancellations and terminal failures are ineligible. No automatic restart runs in the background. `resume` creates a separate run with a fresh budget.

Use `--json` for automation. A preview returns `run_id`, `recoverable`, `phase`, `action` and `reasons`, with the attempt, elapsed time and remaining budget when available. The preview exits 0 when eligible, 1 when blocked and 2 on a command error. With `--continue`, the output and exit status describe the continued run. An unsafe continuation exits 2 before dispatch.

## Readiness for human review

Use a feedback workflow with a planner, a distinct read-only reviewer and at least one required command. The [engineering example](../examples/agents-engineering.json) assumes a Python project with `src/`, `tests/`, a working `python -m pytest -q tests` command, Glass's managed dependencies and an authenticated Codex CLI with native Plan support. Copy the file into the target project as `engineering.json`. Review its write scope, time limits and test command before approving it. This example leaves any existing team definitions in place.

From the target project, validate the file and review the command approval prompt. Validation does not launch a provider.

~~~sh
agentctl agents validate --config engineering.json
agentctl agents trust --config engineering.json
~~~

Prepare the brief first. Inspect the packet, then replace `RUN_ID` with the ID printed during preparation. The `run` command starts the providers and can edit the checkout.

~~~sh
agentctl agents run "Fix CSV quoting" --config engineering.json --deliverable "Exporter fix and regression test" --boundary "Only src and tests. Preserve the public API." --acceptance "A field containing a comma round-trips unchanged." --prepare-only
agentctl run RUN_ID
agentctl readiness RUN_ID
agentctl readiness RUN_ID --json
~~~

Readiness is a separate decision from the workflow's exit code. It requires a complete brief, a completed and accepted feedback run, and the configured reviewer's acceptance in the final iteration. Every required project tool must have a distinct, passing controller receipt from that review, including any output validation. Earlier iterations, worker claims, swarm checks and manual checks cannot fill a missing receipt.

Glass takes a fresh snapshot on each request. Changed scanned source, observed file differences, protected configuration changes and incomplete observation at the file limit block readiness. For each explicit verification command, a failed or stale latest result also blocks readiness. A manual rerun can clear that manual failure, but changed source requires fresh workflow evidence. Old records without the review mapping, demos and workflows with no required tests cannot qualify. Glass checks recorded evidence, not test quality. Inspect the diff and decide whether the checks address the brief.

| Exit code | Meaning |
| --- | --- |
| `0` | Ready for human review on this snapshot. |
| `1` | Not ready. Inspect the reasons, including missing or stale checks. |
| `2` | Invalid request, unknown run or an error reading the project. |

The version 1 JSON report includes `run_id`, `ready`, `reasons`, `objective`, `requirements`, `criteria`, `status`, `outcome`, `review`, `checks` and `source_fingerprint`. Check entries include the tool name, call ID and status. Each criterion has an `id`, `text`, `kind`, `status` and supporting evidence or a reason. Query again after changes. The report does not approve a merge, deploy code or start any model or project command.

### Link acceptance criteria to evidence

Use `--criteria FILE` to track separate outcomes in a planned feedback workflow. Choose either this option or `--acceptance TEXT`. Free text appears as one `AC-1` row covering all required checks. You decide whether those checks cover the whole request.

#### Try the CSV workflow

1. Copy [agents-csv.json](../examples/agents-csv.json) and [criteria-csv.json](../examples/criteria-csv.json) into the target project root. The example assumes `src/export.py`, Python with pytest, Glass's managed dependencies and an authenticated Codex CLI with native Plan support. The builder can edit only `src/export.py` and `tests/test_export.py`.
2. Review the two pytest commands and approve them only if they fit your project. Prepare the brief without launching a model.

   ~~~sh
   agentctl agents validate --config agents-csv.json
   agentctl agents trust --config agents-csv.json
   agentctl agents run "Fix CSV quoting" --config agents-csv.json --deliverable "Exporter fix and regression tests" --boundary "Preserve the public API." --criteria criteria-csv.json --prepare-only
   ~~~

3. Inspect the packet. Replace `RUN_ID` with the printed ID. Execution starts the providers and can edit files.

   ~~~sh
   agentctl run RUN_ID
   agentctl readiness RUN_ID --json
   ~~~

4. Inspect **Results → Check readiness** or `.agentctl/HANDOFF.md`. The handoff links command IDs to their result files. A passing `AC-comma` cannot cover a failing `AC-quote`. Inspect the escaping logic for `AC-source`.
5. After an accepted run, open a sample in the target spreadsheet. Record what happened for `AC-import`. Use the example approval only if it matches your observation. Otherwise use `--reject` with the reason.

   ~~~sh
   agentctl decide RUN_ID AC-import --approve --note "The sample kept its original columns and quoted values."
   agentctl readiness RUN_ID
   ~~~

#### Write your own criteria

Supply a UTF-8 JSON array of 1–12 objects, up to 64 KiB. Relative paths resolve from the project root. Each object needs a stable `id`, `text` of 1–400 characters and one evidence type. IDs start with an ASCII letter and allow letters, digits, underscores and hyphens up to 40 characters. IDs must be unique ignoring case.

| Evidence type | What Glass requires |
| --- | --- |
| `"check": "quote"` | Name an approved tool in the workflow's `required_checks`. Every required invocation needs its own passing receipt from the final review. |
| `"source": "src/export.py"` | Use an exact project-relative path with forward slashes. The worker must cite the criterion ID, file, one-based line and finding. Glass validates the location and file hash. The `inspect` status leaves relevance to the reviewer and allows readiness. |
| `"human": true` | The workflow can finish while the decision is `pending`. Both `pending` and `rejected` block readiness. Only `decide` can approve this criterion. It cannot override a check or citation. |

Add `"require_tests": true` to a check to require at least one reported pass per invocation. Glass recognizes a single final summary from `pytest` or `python -m pytest` on stdout, or `python -m unittest` on stderr. Skips and expected failures do not count. A tool with `"format": "json"` can instead emit exactly `{"tests_passed": 2}` with a nonnegative integer. Zero passes fail the criterion. Missing or ambiguous counts block acceptance even with exit code 0.

The planner can suggest a mapping such as `[AC-quote -> quote]`. Only the operator's criteria and approved workflow determine what runs. Failed, missing or stale check or source evidence blocks workflow acceptance even if the reviewer accepts.

If two consecutive reviews report the same unmet criteria and check outcomes on unchanged source, Glass stops with a blocker. Inspect the listed IDs and receipts before starting another run. A new plan can receive [recent counts of missing or failing evidence](SANDBOX_AND_MEMORY.md) for matching checks. No previous result satisfies the new run.

Decision notes require 1–800 characters. Glass retains the history and uses the latest valid decision per criterion. Changes to the reviewed checkout or check definitions, revoked command approval and changed or missing receipts block readiness. Recheck after edits and run the workflow again to collect fresh evidence.

### Continuing a task

`agentctl checkpoint` selects the latest operator task. `agentctl resume` uses the saved handoff, or the latest operator task when no handoff exists. Both accept `--run ID` for explicit selection. Internal provider turns remain inspectable by ID.

When resuming the same planned workflow from the same unchanged definition, Glass carries over the brief, including criterion IDs. Override individual fields with `--deliverable` or `--boundary`. Either `--criteria FILE` or `--acceptance TEXT` replaces the previous acceptance conditions in full. A changed definition requires a fresh launch. Selecting another configuration or workflow requires its own brief if planned. Narrowed `agents ask` assignments retain their frozen scopes and checks, and command trust is checked again.

~~~sh
agentctl resume --run RUN_ID "Cover embedded quotes too" --acceptance "Commas and embedded quotes both round-trip." --prepare-only
~~~

This prepares a new run with a new budget. It does not continue an interrupted process in place or reuse an earlier approval as fresh evidence.

## Editable defaults

**dashboard** supports --port, --no-browser and --demo on macOS, Linux, WSL, and native Windows. On macOS and Windows, run `agentctl dashboard` and choose an existing project folder in the browser. Glass initializes that exact folder if needed and keeps it open for the lifetime of the dashboard process. On Linux and WSL, the command uses the current project. To open a project directly on any platform, put the global -C project option before the command. The synthetic demo creates its own temporary workspace. **Teams** can draft with Codex, Claude Code, or Ollama, accepts a planner model override, and allows cancelling an in-progress draft. The run panel offers **Write access** for eligible queued and active runs.

**Teams** launches saved teams by name. **Agent library** saves standalone definitions in the project. Agent JSON export and import carry reusable configuration. Project tool and MCP settings, peer links, and run context stay with their project or run.

**Connections → Storage** lists paths used by the current process. **Uninstall Glass** removes the detected installer-managed copy and its registered schedules after confirmation. [Safety and storage reference](SAFETY_AND_STORAGE.md)

Use systemd user timers or Windows Task Scheduler to schedule explicit Glass CLI commands. Previously registered Glass jobs retain their compatibility runner and uninstall cleanup. Use **Teams → Swarm** or explicitly name the workflow in `agents run --workflow NAME` to launch a swarm. A project without a saved swarm can preview and save an example in the Swarm dialog before launching it.

Use `agentctl settings --web-research on` or `off` to control provider web tools for hosted Codex and managed Claude. The user-level default is `on`. Hosted Codex requests live search, and managed Claude receives WebSearch and WebFetch. The setting applies to task runs and swarm roles. Previously registered Glass scheduler jobs keep hosted web tools disabled under their original approval. OpenCode uses its own tool permissions. Glass disables native web search on the Codex + Ollama route and supplies no native web tools to direct Ollama. External tools you assign separately have their own access.

For general shell commands use a Codex or OpenCode role. To let a managed Claude role run a specific CLI command, define a project tool in `.agentctl/agents.json`, assign it under **Teams → Agent settings → Project tools**, save, and approve the command. For example, in a Python project a tool named `tests` can have the definition `{"argv": ["python3", "-m", "unittest", "discover", "-s", "tests"]}`. The agent can then invoke `project_tests`.

Set an experimental local default with `agentctl settings --local-model MODEL_ID`. An empty string restores the project default.

Managed `agents run`, `agents ask`, and Claude SDK `start`/`context` initialize the project during preparation when valid agent definitions are already present. Use `agents init` to create starter definitions for a new CLI project.

For optional workflows, copy a [preset](../presets/README.md) into the project and use `agentctl agents run GOAL --config presets/NAME.json --workflow NAME`. The supplied presets use `{run_id}` in the writer’s scope and role instructions to give each run its own output directory. For built-in workflow commands, remove the obsolete `--output-dir` flag from existing scripts. Use repeatable `--write-scope` to restrict a writer to project paths.

Built-in `workflow run` initializes the project when it prepares a real run. `workflow list`, `workflow export`, and `workflow run --dry-run` run without project initialization and write no project state. `agentctl init` remains available to set up the project separately.

The scripted start/context/resume commands also accept **--backend opencode**. OpenCode runs use the CLI's own permissions and require workspace-write scheduling; --read-only is rejected for this backend. Interactive terminal mode remains Codex-only. The dashboard supports managed headless tasks and fresh follow-ups.

## Secret filtering

Context packets and agent file tools skip credential paths: `.env*`, SSH/GPG/cloud/Kubernetes/Docker config folders (`.ssh`, `.aws`, `.azure`, `.gcloud`, `.gnupg`, `.kube`, `.docker`, `.terraform.d`, `secrets`, `credentials`), private keys and keystores (`.pem`, `.key`, `.p12`, `.pfx`, `.jks`, `.keystore`, `id_rsa`/`id_dsa`/`id_ecdsa`/`id_ed25519`), Terraform variables and state (`.tfvars`, `.tfstate`), `.git-credentials`, `.netrc`, `.npmrc`, `.pypirc`, `.pgpass`, `.my.cnf`, `.htpasswd`, `kubeconfig`, `secrets.{yml,yaml,json}`, `service-account*` and `*-credentials.json`. Text that reaches providers or logs is also redacted for common token shapes (OpenAI/Anthropic `sk-`, GitHub, GitLab, AWS, Google API, Slack, Stripe, Hugging Face, npm, JWTs, `Authorization:` headers, passwords in URLs and `key = value` secrets). This is best-effort; inspect packets before sending sensitive projects and add `.agentctlignore` rules for anything else.

## Executable paths and command approval

Settings that name a program to run (`codex_bin`, `opencode_bin`, `claude_cli_path`) are kept in the user-level Glass config, not in project files: `~/.config/glass/config.toml` (or `$XDG_CONFIG_HOME/glass`, `%APPDATA%\glass` on Windows, or `$GLASS_CONFIG_HOME`). A cloned or downloaded repository could otherwise make Glass run a script it ships. Values must be a command name found on PATH or an absolute path; relative paths are rejected.

~~~bash
agentctl settings                                   # show the current values and file
agentctl settings --codex-bin /opt/codex/bin/codex
agentctl settings --claude-cli-path ""              # clear
~~~

The dashboard's **Connections** page saves to the same file. A project's `.agentctl/config.toml` may still contain the old default lines (`codex_bin = "codex"`), which are ignored. Any other value stops Glass with instructions to move it. `dashboard-settings.json` in a project is no longer read, and `claude_cli_path` in agents.json is rejected.

### Preview managed tool permissions

Run `agentctl agents trust --dry-run` in a project, optionally with `--config FILE`. It prints JSON containing the configured roles, command review, approval digest and current trust status. It never grants trust, starts a model, contacts a server or runs a project tool. A successful preview can report `trusted: false`. Review the commands and the scripts they invoke before granting access.

| Policy | Meaning for Glass-managed tools |
| --- | --- |
| `READ_ONLY` | Inspect allowed project text, skills, peers, messages or evidence. |
| `SAFE_MUTATION` | Send a local peer message or write within an assigned scope. A write can replace existing content. Keep a backup or use version control. |
| `APPROVAL_REQUIRED` | `call_agent` uses the role's assigned peers without another prompt. Project commands and external MCP servers require separate operator trust for this project folder. |
| `DENIED` | Default for unassigned or unknown tools. Active write scope, schema, path, budget and workflow checks can narrow the preview further. |

Use `agentctl agents trust` (or `--yes` after review in scripts) or **Teams → Approve these commands**. Glass stores approvals in the user config's `trusted-commands.json` and rechecks them when launching a prepared managed run. Changing a command, working directory, MCP server, extra environment names or option-like argument permission requires a matching approval. Editing instructions, scopes or peers leaves command approval unchanged.

The `trusted` flag and digest cover configured commands and MCP servers. Review peer assignments and script contents separately.

Host project tools and required host checks inherit only the variables listed under `host_env` by default. If a build needs `BUILD_MODE`, add `"pass_env": ["BUILD_MODE"]` to the tool definition and approve it again. List up to 32 distinct names matching `[A-Za-z_][A-Za-z0-9_]{0,127}`. Glass passes only variables that are set and rechecks approval before dispatching a tool with extra variables. Docker checks cannot request host variables. Keep the executable fixed, pass dynamic inputs as separate arguments, and keep the complete JSON request within 4 MiB.

Host commands still have the OS account's file and network access. This policy applies to Glass-managed tools. Provider-native commands, MCP server internals and operator-supplied `agentctl verify` commands retain their own execution rules. See [where work runs](SAFETY_AND_STORAGE.md#choose-where-work-runs).

### Project settings

Edit `.agentctl/config.toml` in the project. Unknown keys are rejected to expose typos.

| Key | Default | Meaning |
|---|---|---|
| `context_budget` | 6000 | Estimated supplied prompt + observed guidance for hosted runs. Managed hosted Codex and OpenCode peers add the estimated size of their required inline contract to this allowance. The experimental `codex-local` peer keeps its role in a separate file to fit `local_context_budget`. |
| `local_context_budget` | 2500 | Estimated starting packet allowance for local routes. |
| `max_file_bytes` | 98304 | Maximum source file size to read. |
| `max_files` | 5000 | Maximum eligible text files in an inventory. |
| `max_scan_bytes` | 25000000 | Maximum eligible text bytes read per inventory. |
| `max_workers` | 2 | Maximum simultaneous team readers; writers remain exclusive. |
| `timeout_seconds` | 1800 | Scripted task/request/check deadline. Interactive sessions have no wrapper deadline. |
| `ollama_url` | `http://127.0.0.1:11434` | Loopback HTTP endpoint. |
| `local_model` | `agentctl-helper:latest` | Project default for local analysis. The user-level Local models setting takes precedence. |
| `local_num_ctx` | 8192 | Local context requested from Ollama. |
| `local_num_predict` | 1024 | Direct local response token allowance. |

The local packet allowance + output allowance + 512 must fit the configured local context. This check uses a heuristic estimate and does not guarantee model-token fit. A packet budget is not a total-run token cap: later Codex tool calls and conversation turns add tokens. Actual hosted account limits are managed by the provider.

## Workflow prerequisites

Single and feedback workflows can declare an ordered `prerequisites` array of distinct read-only agents. The controller runs them once before the lead, passes their findings to the lead, and stops if a prerequisite fails. Feedback reviewers also receive the findings.

Omit `max_iterations`, `max_agent_calls`, `max_tool_calls`, or `max_turns_per_agent` (or set the field to `null`) for no Glass count cap. A positive integer restores a finite cap. Existing saved numeric limits still apply. The default workflow has a 3,600-second deadline, a delegation depth of 3, and a $10 reported-cost threshold. Swarm rounds, individual command timeouts, and provider limits apply separately.

`reserve_agents` makes configured specialists available to the lead of a single or feedback workflow. The lead invokes them on demand through `call_agent`. Peer assignments have a 1,200-character limit, and reserve calls use the workflow's regular budget and write-scope checks.

`call_agent` accepts a delegation decision with `choice`, `route`, and `reason`. The controller records it and dispatches one peer for `auto` combined with `delegate` or `split`. A `review` route or `keep` choice returns control to the lead.

Managed agent `write_scope` accepts relative paths, directory prefixes, and fnmatch-style globs. Use an empty list for a read-only role. Glass audits changes after execution, and filesystem enforcement depends on the selected backend.

## Managed skills

`agentctl agents skills` lists the built-in catalog. Use directory IDs such as `python-testing` in a role’s `skills` declaration. Drafting proposes task-relevant skills, including explicit ID mentions. The Teams editor searches the full catalog. DRAFT-SKILL guides the planner in assigning skills and configured project commands to individual delegates. Review those command grants under **Project tools** before saving. Assigned agents use `read_skill` and can retrieve additional pages or packaged text files with `read_skill_page`. These tools read data and grant no command or filesystem permissions.

The ECC bundle comes from revision `4adeee6732a12d1540f49a4d50a38ce8c97f9a53`. It contains the upstream MIT notice, each upstream skill’s original headers and bundled notices, and a catalog with source digests and edition labels. Three Glass defensive editions replace the corresponding upstream instruction bodies. Installed Glass needs neither Node nor an ECC checkout to serve these skills.

`agentctl agents ecc-handoff "/path/to/ECC" --profile lean@1 --target codex --save` creates a metadata handoff in a fresh project run folder. Supply an explicitly trusted checkout with its Node dependencies available. Use `--node` to choose a Node executable and repeat `--include skill:ID` for extra skills. Omit `--save` for JSON on stdout. Glass runs the checkout's canonical registry, profile and carrier libraries for this explicit command. The proposal contains selected IDs, owners, source paths, resource hashes, selection intent and digest bindings. The active Glass skill catalog is managed separately.

`agentctl agents continuity` prints the receiving project's optional snapshot with its revision, or JSON null when unavailable or invalid. The project owner can pipe a complete JSON object with string-array fields `Snapshot`, `Done (recent)`, `Working set`, and `Receipts` into `agentctl agents continuity --write-if missing` to create it. Pass the returned revision for subsequent writes. An existing lock requires owner recovery. Existing documents in other formats require explicit migration by the owner.

Managed agent declarations accept `"skills": ["ponytail"]`. The `agents list` and `agents validate` output includes each role's skills. A skill read counts toward the workflow tool-call limit. Native providers need a subsequent turn to use the result. For Ollama, set `local_context_budget` to fit the full skill, role contract and project guidance. The local fixture exercises Ponytail with a 3,000-token packet budget and a 4,096-token context.

## Exit codes and failure records

Normal success is exit 0. Managed runs return 0 only when the outcome is `accepted` for feedback or swarm or `completed` for a single workflow whose required checks passed. `blocked`, `checks_failed`, `rejected`, `limit_reached`, `failed` and `cancelled` return 1. `agents apply` returns 1 when integration checks fail. Failed scripted runs return 1. Invalid arguments or configuration usually return 2. `verify` returns a conventional nonzero check code when possible. An interrupted top-level command returns 130, though an interrupted active run can return 1 after persisting its cancellation state.

Glass does not automatically restart a failed run. A managed run can include a second Codex planning turn, step corrections and review iterations. Swarm integration (`apply_winner` or `agents apply`) refuses to apply a patch if scanned project files changed since the swarm started. After a crash, a record can remain `running`. Inspect its artifacts and start a fresh continuation. Locks are released by the OS when the holding process exits. Do not delete the SQLite file to clear a lock.

## Official interfaces used

- [AGENTS.md discovery](https://learn.chatgpt.com/docs/agent-configuration/agents-md)
- [Codex non-interactive output and usage](https://learn.chatgpt.com/docs/non-interactive-mode)
- [Codex CLI commands and local provider flags](https://learn.chatgpt.com/docs/developer-commands)
- [Codex configuration](https://learn.chatgpt.com/docs/config-file/config-reference)
- [Ollama chat API](https://docs.ollama.com/api/chat)
- [Ollama model listing](https://docs.ollama.com/api/tags)
- [Ollama loaded model listing](https://docs.ollama.com/api/ps)

Interfaces were checked on 2026-10-01. The package records installed versions through `doctor`; compatibility should be rechecked when updating either runtime.

### Planning before a managed build

In Teams, select a **Planning lead** and a **Build lead**. In a single or feedback workflow in `.agentctl/agents.json`, set `"planner": "advisor"` to use the configured advisor for planning. The build role is `agent` for single workflows and `worker` for feedback workflows. The two phases may use different providers or fresh invocations of the same agent. Newly initialized projects use the advisor to plan the default workflow. Existing saved workflows enable planning when a planner is assigned.

Before planning, Glass asks what to deliver, the scope and constraints, and what observable result counts as done. The dashboard collects the answers before access review. For planned feedback workflows, select **Link each criterion to evidence** or use [`--criteria FILE`](#link-acceptance-criteria-to-evidence) with `agents run`, managed `start`, `context` or `resume`. The interactive CLI asks for missing answers. Scripts can supply a free-text brief with three flags.

~~~bash
agentctl agents run "Fix CSV quoting" \
  --deliverable "An exporter that quotes embedded commas." \
  --boundary "CSV export only. Preserve the public API." \
  --acceptance "A field containing a comma round-trips through the CSV reader unchanged."
~~~

Answers apply to this run and stay available to the planning lead, builder, and reviewer through revisions. If a material decision remains open, the planner can return a clarification question. Update the brief and launch again.

The planner uses Claude SDK Plan mode or a Codex app-server with native Plan collaboration support. Glass requests a read-only planning invocation with no Glass write, delegation, or project-command tools. Planning consumes one agent call from the same run budget. If Codex completes a turn without a native Plan item, Glass requests it once more in the same read-only thread. Each `agentctl.plan.turn` event records status, completed item types and whether a retry is needed. Failed or interrupted turns stop immediately. A failed planning call, an empty plan, or a plan over 12,000 characters stops the build. The same length limit applies after step corrections. The accepted plan text is stored in the run's `loop/plan.md` and supplied to the build lead and reviewer on every iteration. Configured checks still run against the workspace.

Glass assignments begin with `INPUT:` and `OUTPUT:`. A peer brief can specify its own deliverable, for example:

~~~
INPUT: Inspect src/export.py for how it handles a comma in a field.
OUTPUT: Identify the quoting function and its test coverage.
ACCEPTANCE: Cite the function path and the comma-field test, or report the missing case.
~~~

Workflows with a planning lead require INPUT, OUTPUT and ACCEPTANCE before dispatching a peer. Legacy workflows wrap plain-text peer requests in the standard evidence-reporting contract. Each peer receives its own assignment and relevant repository excerpts.

#### Evidence for planned work

Workers return a short account and up to twelve evidence references. For a test result, cite the `call_id` returned by a Glass project command as `{"check_id":"<call_id>"}`. Glass resolves that ID within the run and reports the actual command, exit code, output-contract result and freshness against scanned project files. Required checks run after the worker and are included automatically. Reviewers can inspect the recorded output by ID.

For a repository finding, return `{"finding":"The exporter joins fields with commas","path":"src/export.py","line":2}`. Glass checks the path against scanned files, reads the cited line and pins the file hash. The reviewer receives the excerpt to judge whether it supports the interpretation. Missing evidence, including an external source Glass did not inspect, can be reported as `{"unverified":"Reason or outstanding claim"}`.

For a source criterion, include the matching ID in the claim, for example `{"criterion_id":"AC-source","finding":"The exporter doubles embedded quotes","path":"src/export.py","line":8}`. Use the actual line number from the checkout.

The final answer lists Glass evidence separately from the worker’s unverified account. A missing reference stays unverified. A changed source or stale check is marked stale. Review acceptance and successful checks have their usual meanings.

#### When a build step is wrong

With `tool_transport` set to `auto`, a writable Codex agent with peers uses separate CLI turns. Glass waits for the writer to exit before dispatching a peer, then starts a fresh turn with recent exchanges. Explicit `mcp` keeps the caller session live and can cause a scope failure if it edits files during a read-only peer call. The controller invokes the feedback reviewer after the worker returns and configured checks run. A delegation decision with route `review` does not dispatch the feedback reviewer.

Glass records ordinary findings separately and processes blocked steps in the order reported. If a peer and its lead report different evidence for the same step before repair, the planner receives both reports in one request. Glass deduplicates identical reports and checks every citation before and after replanning. A new blocker on an already corrected step stops the run.

A planned worker or delegated peer can stop at the first conflicting assumption. It returns a short summary of partial work and exactly one blocker in its claims array, for example:

~~~json
{"step":2,"blocked":"Step 2 assumes the CLI calls old_export.py.","evidence":{"finding":"The CLI imports the CSV writer here.","path":"src/cli.py","line":14}}
~~~

The evidence may also be a Glass project-command `check_id`. Glass checks the citation against the current scanned workspace, then calls the planning lead in read-only Plan mode. The lead receives the affected instruction, the worker’s observation, the operator’s requirements and the build scope. Glass replaces only that numbered line in `loop/plan.md` and sends the build lead back to the current workspace. Partial edits are preserved. Required checks and review run after the worker returns its result.

Each step allows one automatic correction per run. A repeated blocker on the same step, missing or stale evidence, or a planning question stops the run as `blocked`. Existing agent-call, time, tool and cost limits apply throughout. The run report shows the corrected steps or the unresolved assumption. The before-and-after text and cited evidence are recorded in `loop/state.json`.
