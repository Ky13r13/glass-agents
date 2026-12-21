# Give Glass persistent memory and disposable workspaces

**Use a disposable Docker check for a fixed regression command.** Glass starts a fresh container for each invocation. It records the result on the host and discards everything written inside. Checks without a `sandbox` policy still execute on the project host. Provider sessions, agent tools, MCP servers and manual `agentctl verify` commands keep their existing permissions. Review those independently.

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

## Disposable checks today

Start with the [worked example](REFERENCE.md#run-a-disposable-docker-check) and one test you can run offline. Choose a trusted, locally installed Linux image with Python 3, the dependencies needed by the test and no declared volumes. Glass requires a local Docker engine with cgroup v2 limits and a Docker CLI outside the checkout. Linux uses `unix:///var/run/docker.sock`. If absent, Glass recognizes a user-owned rootless Docker socket at `/run/user/<uid>/docker.sock`. Windows uses the local `docker_engine` named pipe with Linux containers. Linux CI runs the real backend. Windows CI exercises policy and the client boundary with fixtures.

1. **Review the inputs.** Approve the command, timeout, full image ID and explicit files together. Validation and preparation do not contact Docker. At execution, the feedback controller inspects each image once before calling a provider. Glass uses a private Docker client configuration and a fixed local endpoint. It never pulls an image or retries a sandbox command on the host.
2. **Copy the minimum.** Glass checks up to 256 selected source files against the current scan, with a 16 MiB total input cap. Ignored files, private paths, links and unsupported or changed files block staging. The controller sends the argument list and UTF-8 contents through stdin. No live checkout, credentials directory or Docker socket is mounted. Inspect selected files for embedded secrets. Path filters cannot recognize every secret.
3. **Enforce the policy.** The container runs as UID and GID 65534 with capabilities dropped, new privileges disabled, a read-only root and [loopback networking only](https://docs.docker.com/engine/network/drivers/none/). Glass requests [one CPU and 512 MiB of memory](https://docs.docker.com/engine/containers/resource_constraints/), a 64-process cap, and [temporary filesystems](https://docs.docker.com/engine/storage/tmpfs/) of 64 MiB at `/workspace` and 16 MiB at `/tmp`. The bootstrap checks the effective restrictions before materializing files. Run scripts through an interpreter because the temporary directories are mounted with `noexec`.
4. **Collect evidence.** The host drains both pipes under the usual combined 16 MiB output cap. The check runs from `/workspace` with closed stdin. The receipt records the image ID, manifest digest, count of copied files, execution ID and completion state alongside the exit code and contract result. A passing check still needs current source and the other required evidence. Command output may contain sensitive data.
5. **Dispose.** Each invocation uses a random container name and [automatic removal](https://docs.docker.com/reference/cli/docker/container/run/). Glass also checks for a remaining container using its unique execution label and removes that container by ID. A separate in-container deadline handles an abandoned client. If the daemon becomes unreachable, inspect the reported container and operation before retrying. Missing cleanup confirmation cannot produce a passing check.

For an interrupted operation, use `agentctl recover RUN_ID`. Glass can reuse a completed receipt at a safe boundary when the image policy, file hashes, checkout, tool definition and trust still match. It blocks an in-flight action with an unknown result. It never resumes a partially modified container.

The [Docker suite](../tests/test_sandbox_docker.py) checks host-only markers, disposable writes, network isolation, resource controls, cancellation, timeout and abandoned workspace expiry. The [offline suite](../tests/test_sandbox.py) checks input selection, stale evidence, missing Docker, revoked trust and cleanup errors. The local engine, client, image and host controller remain trusted. Use a separate machine or VM where that trust is unsuitable.

## Isolated writers

Use [`agentctl agents propose`](REFERENCE.md#propose-an-isolated-edit) for a bounded change to existing source files. The proposal path takes the worker's instructions and write scope from a single or feedback workflow. It does not run the workflow's provider, planner, reviewer, peers, MCP servers or agent tools. An [executable plan](REFERENCE.md#execute-a-plan) can narrow source input to a step, retry a failed candidate within limits and check the combined patch. The model receives applicable guidance and a bounded account of the prior failed edit when retrying. Ordinary `agents run` jobs keep their existing behavior.

| Stage | Execution boundary | Evidence |
| --- | --- | --- |
| Preview | Host reads configuration, instructions and scanned source. No model or Docker process. | Model destination, first check's file list, proposed write scope and verification targets. |
| Suggest | The host sends one request per writer attempt to the configured loopback Ollama service. No model tools are available. | Ordered literal edits and provider-reported usage. |
| Write | A fixed interpreter applies those edits in the first check's approved image. Only existing files explicitly named by the operator and covered by the worker scope are writable through this protocol. | Changed text from a disposable container. |
| Validate | Glass separately reconstructs the changes, compares complete file contents, generates the patch and checks it with Git. Each approved check gets a fresh container with the candidate versions of the files in its own manifest. | Patch, input hashes, exit results and requested check criteria. |
| Apply | An explicit approval digest selects a saved proposal. Glass verifies the baseline, patch, command approvals and receipts, then repeats verification in fresh containers. Only a successful recheck allows Git to update the working tree. | Application record and fresh receipts. The index is left alone. |

The first check's manifest determines which source files the model sees. Include relevant code and focused tests. Glass also supplies the goal, worker instructions, applicable project guidance and requested criteria. A local endpoint alone cannot establish where a server runs inference. Use a trusted server, an installed model and [Ollama local-only mode](https://docs.ollama.com/faq#how-do-i-disable-ollamas-cloud-features) for private work.

Proposals live under `.agentctl/proposals/ID/`. The patch and artifacts can contain private source. Protect them like the checkout. They are separate from the run history and its automatic retention policy. The approval digest binds the saved proposal to its patch and original check receipts. It cannot establish who reviewed it or protect a compromised host. Check the actual diff and test coverage before approving.

The [end-to-end suite](../tests/test_proposals.py) uses a scripted model response. The Linux Docker step also runs the writer and verifier against real containers. A successful check covers only what its command exercises. A proposed patch has no workflow reviewer acceptance, publishing permission or merge authority.

## Measure whether it helps

Run a fixed set of tasks with identical baselines, budgets and independent acceptance tests. Compare hints on and off. Track useful completions, false readiness, repeated failures, elapsed time and provider-reported tokens per accepted task. Count blocked tasks and unknown cost explicitly. [Offline tests](../tests/test_revision_evidence.py) measure prompt size and visibility of failures. Measuring model quality or cost requires separate provider runs.
