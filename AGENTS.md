# Working on agentctl

The core is a Python 3.11+ standard-library Linux CLI; managed agents use optional Claude Agent SDK/jsonschema dependencies. Keep scan/prepare/validation paths free of model calls and project-script execution. Preserve existing project instructions. Never label provider completion or reviewer acceptance as verified correctness. Keep estimates distinct from actual reported usage and unknown cost.

The runner uses argument arrays and subprocess groups. Maintain timeouts, both-pipe draining, source freshness checks, and explicit sandbox settings. Writers must remain exclusive until a real worktree integration mechanism exists.

Relevant files: `agentctl/project.py` for repository evidence; `context.py` for packets; `runner.py` for execution and evidence; `team.py` for scheduling; `local.py` for Ollama; `cli.py` for commands.

For behavioral changes, run `python3 -m unittest discover -s tests -v`. Update the README and command reference when CLI behavior changes. Tests use local fixtures; do not represent them as actual GPU or hosted-provider benchmarks. No credentials or model weights belong in this repository.

## Replies to people

Use these defaults, inspired by [ayghri/i-have-adhd](https://github.com/ayghri/i-have-adhd), unless the user or project requests a different style. Preserve required formats, evidence and safety instructions.

1. Open with the answer or the action the reader can take. Put a relevant command or path first. Skip introductions, tangents and sign-offs.
2. Number multi-step instructions. Give each step one action. Break longer lists into groups of at most five without dropping details.
3. On follow-ups, restate where things stand. Show concrete progress with a result the reader can check.
4. Explain failures in plain language. Give the known cause and the fix, or say what remains unknown. Give a specific time estimate only when you can support it.
5. If work is unfinished, end with one small, concrete next action.
