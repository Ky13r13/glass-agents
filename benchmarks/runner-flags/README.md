# Can local Qwen diagnose a missing test count?

**No successful repair in four attempts on one Glass bug.** One patch reached the tests. It applied cleanly and left all ten valid examples broken. The [evaluator control](reference/candidate.patch) passed the same checks. No patch was applied to the working project.

## Follow the bug

The [issue](issue.txt) describes a real discrepancy in [Glass at f0843b8](../../agentctl/test_counts.py). The command below ran six tests successfully on the host. Passing the command and summary to Glass returned `None`, meaning the count was unknown.

```sh
python3 -W ignore -X dev -m unittest discover -s tests -p test_test_counts.py
```

Read the command left to right. Python consumes `-W ignore` and `-X dev` before it reaches `-m unittest`. Glass's `_runner` only skips a short list of single-token flags. It stops at `-W`, so the summary parser never gets called. Changing how Glass reads the final “OK” line cannot fix that.

The tempting shortcut is to search the whole command for `-m unittest`. But in `python script.py -m unittest`, those words are arguments to a script. Counting that output could give a reviewer false confidence. The control consumes known options and their values, stopping at the first unrecognized argument. It also handles attached values like `-Xdev`.

## What the model actually did

| Attempt | Interface | Outcome |
|---|---|---|
| [1](run-01/results.json) | Glass exact replacements | Ollama stopped early. Glass rejected the response. The raw response and usage were unavailable. |
| [2](run-02/candidate.patch) | Glass with a request for one short edit | Copied code below an unconditional return. That code could never execute. [All 10 failures remained](run-02/candidate.txt). |
| [3](run-03/response.json) | Experimental structured diagnosis and function replacement | Blamed the output stream, repeated itself and hit the output limit. |
| [4](run-04/response.json) | Experimental plain Python | Named the right function but returned the full module. The only difference was a missing docstring. Rejected before execution. |
| [Control](reference/candidate.txt) | Evaluator-written after the four attempts | All eight test methods passed. No model credit. |

The four prompts were tried sequentially, adapting the interface after failures. They test one bug under different conditions. They cannot establish an overall success rate or show which interface is best. Only runs 1 and 2 use Glass's normal model edit interface. All use a benchmark harness with Glass components, outside the dashboard and planner.

## How the score works

The model saw the issue and the complete source file. I selected the file, so repository search was outside scope. It saw no test files, failure logs, prior responses, reference patch or function hints. The [held-out tests](test_flags.py) exercise 10 valid commands and 9 that should be rejected. They run alongside six existing regression methods from the pinned revision. Python groups multiple cases in a method, which explains [10 failures in 8 methods](run-01/baseline.txt). Only the six-test reproduction used the host interpreter. The benchmark runs use Docker, with supplied output strings for the command cases.

Each run starts with the same failing baseline. The model must produce a complete, applicable edit. Glass replays it independently and compares the result with the isolated writer. A fresh container runs the same checks on the candidate. A passing control shows the task is solvable under those constraints. It does not prove coverage of every possible Python invocation.

**Practical lesson.** A patch can apply and preserve every existing test while doing nothing useful. Reproduce the failure first, then check both the requested behavior and nearby cases that must keep working. Review the diff even when tests pass.

## Reproduce

Runs used a GTX 1080 Ti with 11 GB VRAM, Ollama 0.40.17, Qwen2.5-Coder 7B Q4_K_M, temperature 0, 8,192 context tokens and 1,536 output tokens. Ollama reported full GPU offload. Model digest was `dae161e27b0e90dd1856c8bb3209201fd6736d8eb66298e75ed87571486f4364`. Docker 29.10.2 ran rootless. The [harness](benchmark.py) pins the Python image ID and Git revision. It requires both locally, the rootless socket support in this working tree and the model tag pointing at the same digest. Generation can vary.

Run from the repository root with fresh output paths. A failing benchmark returns a nonzero exit code. Inspect each directory before proceeding. The first error was recorded manually from the terminal. Later runs save errors directly.

```sh
PYTHONPATH=. python3 benchmarks/runner-flags/benchmark.py /tmp/flags-default
PYTHONPATH=. python3 benchmarks/runner-flags/benchmark.py /tmp/flags-compact --compact
PYTHONPATH=. python3 benchmarks/runner-flags/benchmark.py /tmp/flags-function --function
PYTHONPATH=. python3 benchmarks/runner-flags/benchmark.py /tmp/flags-plain --plain
PYTHONPATH=. python3 benchmarks/runner-flags/benchmark.py /tmp/flags-control --control
```
