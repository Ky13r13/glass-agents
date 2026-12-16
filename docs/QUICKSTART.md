# Five minutes to review a change

**Watch Glass catch a missing word and ask for a revision.** The worker, advisor and reviewer are scripted. Glass runs a real Python check against a new demo folder. No API key, Docker engine or model download is needed.

## 1. Choose your setup

Start in the downloaded Glass folder with Python 3.11 or newer. Use **one** of the blocks below. Each creates a new `glass-review-demo` project under your home directory, then opens its dashboard. Keep the terminal open.

If you have already run the demo, use just the last command to reopen it. To repeat the task, choose a new folder name in both commands.

**Glass already installed with managed dependencies**

~~~sh
agentctl agents demo --output "$HOME/glass-review-demo"
agentctl -C "$HOME/glass-review-demo" dashboard
~~~

**Windows PowerShell from source**

~~~powershell
py -m venv .venv-demo
.\.venv-demo\Scripts\python.exe -m pip install "jsonschema>=4.20,<5"
.\.venv-demo\Scripts\python.exe -m agentctl agents demo --output "$HOME/glass-review-demo"
.\.venv-demo\Scripts\python.exe -m agentctl -C "$HOME/glass-review-demo" dashboard
~~~

**macOS, Linux or WSL from source**

~~~bash
python3 -m venv .venv-demo
.venv-demo/bin/python -m pip install 'jsonschema>=4.20,<5'
.venv-demo/bin/python -m agentctl agents demo --output "$HOME/glass-review-demo"
.venv-demo/bin/python -m agentctl -C "$HOME/glass-review-demo" dashboard
~~~

The source setup downloads `jsonschema` and its dependencies once. The demo itself runs offline.

## 2. Check the terminal

Look for `Outcome: accepted` and `Iterations: 2`. If the command says the directory already exists, Glass preserved the previous run.

If the browser asks you to sign in, open the latest complete single-use link from the terminal. Keep that link private.

## 3. Read the review

1. Under **Agents → Runs**, select the task beginning **Managed · Revise note.txt**.
2. Open **Activity** and select **worker** on the map. Look for the message asking the advisor to inspect the note.

![Communication map showing the controller, worker, advisor, reviewer, project files and check command](activity.png)

The map shows the configured Claude SDK and Anthropic API labels even in this scripted run. The demo makes no model calls.

Open **Results**. Read **Review history** from left to right.

![Round 1 requests a revision after a failed check. Round 2 shows a passing check and reviewer acceptance.](results.png)

| Round | What happened | Evidence |
| --- | --- | --- |
| 1 | The first draft lacked the word `verified`. The reviewer requested a change. | `check.py` exited 1. |
| 2 | The worker revised the note. The reviewer accepted it. | The same command exited 0. |

**Why does it say “1 of 2 recorded checks passed”?** The total includes the failed first attempt. The last round passed. Open `glass-review-demo/note.txt` to see `verified`. The [check](../agentctl/feedback_demo.py) only looks for that word. It cannot tell whether a statement in the note is true.

Press **Ctrl+C** in the terminal to stop the dashboard. The demo files stay in the folder you chose. Use the dashboard command again to revisit them.

## If a real run stops

For an interrupted, journaled feedback run, open **Results → Preview recovery** or use `agentctl recover RUN_ID` in the project. Find the ID with `agentctl status`. Previewing only reads saved state.

~~~mermaid
flowchart TD
    A[Preview recovery] --> B{What did Glass find?}
    B -->|Ready| C[Review the pending action and budget]
    C --> D[Continue only if you approve]
    B -->|Busy| E[Wait for the active controller]
    B -->|Effect unknown| F[Inspect files and external effects before retrying]
    B -->|Inputs changed or budget spent| G[Reconcile existing work before a new run]
~~~

[Recovery limits and commands](REFERENCE.md#recover-an-interrupted-feedback-run) · [Readiness for human review](REFERENCE.md#readiness-for-human-review)

## Try a real task

[Link each CSV requirement to evidence](REFERENCE.md#link-acceptance-criteria-to-evidence) for a managed workflow, or [review an isolated patch](REFERENCE.md#propose-an-isolated-edit) before it changes your checkout. Review the [permissions](SAFETY_AND_STORAGE.md) first.
