"""List model choices from configured runtimes without starting a model turn."""
import asyncio
import json
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic

from .common import UserError
from .local import Ollama
from .processes import managed_process, pipe_chunks


async def claude_models(folder, cli_path):
    try:
        from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient
    except ImportError as exc:
        raise UserError("Install the Claude Agent SDK to list Claude models.") from exc
    options = ClaudeAgentOptions(cwd=folder, cli_path=cli_path, tools=[], allowed_tools=[],
                                 setting_sources=[], mcp_servers={}, strict_mcp_config=True)
    async with ClaudeSDKClient(options=options) as client:
        info = await client.get_server_info()
        return [(row["value"], row["displayName"]) for row in info["models"]]


def cli_catalog(argv, folder):
    deadline = monotonic() + 15
    output = bytearray()

    def check():
        if monotonic() >= deadline:
            raise UserError("The runtime timed out while listing models.")

    with managed_process(argv, cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE) as (process, stop):
        try:
            for channel, data in pipe_chunks(process, check):
                if channel == "stdout":
                    output.extend(data)
                    if len(output) > 16 * 1024 * 1024:
                        raise UserError("The model catalog exceeds 16 MiB.")
            if process.wait(timeout=max(0.1, deadline - monotonic())):
                raise UserError("The model-list command failed. Check the executable and sign-in in Connections.")
        finally:
            if process.poll() is None:
                stop(1)
    return output.decode()


def model_choices(backend, cfg, cli_path=None):
    if backend not in ("local", "codex-local", "claude-sdk", "codex", "opencode"):
        raise UserError("Choose a supported model provider.")
    try:
        with TemporaryDirectory(prefix="glass-models-") as folder:
            if backend in ("local", "codex-local"):
                rows = [(row["name"], row["name"]) for row in Ollama(cfg).request("/api/tags")["models"]
                        if not row.get("remote_model") and not row.get("remote_host")
                        and not row["name"].endswith(("-cloud", ":cloud"))]
            elif backend == "claude-sdk":
                rows = asyncio.run(asyncio.wait_for(claude_models(folder, cli_path), timeout=15))
            elif backend == "codex":
                catalog = json.loads(cli_catalog([cfg["codex_bin"], "debug", "models"], folder))
                rows = [(row["slug"], row["display_name"]) for row in catalog["models"] if row["visibility"] == "list"]
            else:
                lines = cli_catalog([cfg["opencode_bin"], "models"], folder).splitlines()
                rows = [(line, line) for line in lines if "/" in line and not any(c.isspace() for c in line)]
        choices = {}
        for value, label in rows:
            if not isinstance(value, str) or not value or len(value) > 200 or not value.isprintable():
                raise UserError("The runtime returned an invalid model ID.")
            choices[value] = label if isinstance(label, str) and label.isprintable() else value
        return {"models": [{"id": value, "label": label} for value, label in choices.items()]}
    except UserError:
        raise
    except Exception as exc:
        raise UserError(f"Could not read the {backend} model catalog. Check the runtime installation and connection.") from exc
