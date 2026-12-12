"""Request one native Codex Plan turn through the installed app-server."""
from __future__ import annotations

from contextlib import closing
import json
import subprocess

from .adapters import codex_search_mode, provider_argv
from .common import UserError, write_text
from .plan_repair import ClarificationNeeded
from .processes import managed_process, pipe_chunks, run_process_thread


def messages(proc, check):
    pending = diagnostics = b""
    total = 0
    with closing(pipe_chunks(proc, check)) as chunks:
        for channel, data in chunks:
            total += len(data)
            if total > 16 * 1024 * 1024:
                raise UserError("Codex planning exceeded the output limit.")
            if channel == "stderr":
                diagnostics = (diagnostics + data)[-2000:]
                continue
            lines = (pending + data).split(b"\n")
            pending = lines.pop()
            for line in lines:
                msg = json.loads(line)
                if "error" in msg:
                    raise UserError(f"Codex Plan request failed: {msg['error']}")
                if msg.get("method") == "item/tool/requestUserInput" and "id" in msg:
                    questions = [q["question"] for q in msg["params"]["questions"]]
                    raise ClarificationNeeded("Planner needs clarification. " + " ".join(questions)[:3200])
                if "method" in msg and "id" in msg:
                    raise UserError(f"Codex planning requires operator input: {msg['method']}")
                yield msg
    raise UserError("Codex app-server closed during planning. " + diagnostics.decode(errors="replace"))


async def codex_plan(runtime, actor, prompt, call_id):
    packet = runtime.loop_folder / f"plan-request-{call_id}.md"
    write_text(packet, prompt)
    argv = [*provider_argv(runtime.cfg, "codex"), "app-server", "-c", "features.multi_agent=false",
            "-c", codex_search_mode(runtime.cfg, "codex")]
    model = runtime.agent_spec(actor).get("model")

    def run(stop):
        def check():
            if stop.is_set():
                raise UserError("Codex planning cancelled.")
            runtime.budget()

        with managed_process(argv, cwd=runtime.root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE) as (proc, terminate):
            def send(message):
                proc.stdin.write(json.dumps(message).encode() + b"\n")
                proc.stdin.flush()

            plan = thread = turn = None
            try:
                send({"id": 1, "method": "initialize", "params": {
                    "clientInfo": {"name": "glass", "version": "1"},
                    "capabilities": {"experimentalApi": True}}})
                with closing(messages(proc, check)) as incoming:
                    for msg in incoming:
                        method = msg.get("method")
                        params = msg.get("params", {})
                        if msg.get("id") == 1:
                            send({"method": "initialized"})
                            send({"id": 2, "method": "thread/start", "params": {
                                "cwd": str(runtime.root), "approvalPolicy": "never", "sandbox": "read-only",
                                "ephemeral": True, "model": model}})
                        elif msg.get("id") == 2:
                            result = msg["result"]
                            if result["sandbox"]["type"] != "readOnly":
                                raise UserError("Codex did not grant a read-only planning sandbox.")
                            thread = result["thread"]["id"]
                            runtime.report_model(actor, call_id, result["model"])
                            send({"id": 3, "method": "turn/start", "params": {
                                "threadId": thread, "collaborationMode": {"mode": "plan", "settings": {
                                    "model": result["model"], "reasoning_effort": result.get("reasoningEffort")}},
                                "input": [{"type": "text", "text": f"INPUT: Read {packet}\nOUTPUT: Follow the planning request’s output contract exactly."}]}})
                        elif msg.get("id") == 3:
                            turn = msg["result"]["turn"]["id"]
                        elif thread and params.get("threadId") == thread:
                            if method == "item/completed" and params.get("turnId") == turn:
                                if params["item"]["type"] == "plan":
                                    plan = params["item"]["text"]
                                elif (params["item"]["type"] == "agentMessage"
                                      and params["item"]["text"].strip().startswith("CLARIFY:")):
                                    raise ClarificationNeeded("Planner needs clarification. " + params["item"]["text"].strip()[8:].strip())
                            elif method == "thread/tokenUsage/updated":
                                counts = params["tokenUsage"]["total"]
                                # Totals are cumulative within this fresh planning thread.
                                last_usage.update({k: counts[v] for k, v in usage_fields.items()})
                            elif method == "turn/completed" and params["turn"]["id"] == turn:
                                if params["turn"]["status"] != "completed" or plan is None:
                                    raise UserError("Codex ended without a completed native Plan item.")
                                return {"plan": plan}
            finally:
                terminate(1)

    usage_fields = {"input_tokens": "inputTokens", "cached_input_tokens": "cachedInputTokens",
                    "output_tokens": "outputTokens"}
    last_usage = {}
    try:
        return await run_process_thread(run, runtime.stop)
    finally:
        runtime.state["cost_coverage"] = "partial: Codex planning cost unavailable"
        for key, value in last_usage.items():
            runtime.state["usage"][key] = runtime.state["usage"].get(key, 0) + value
