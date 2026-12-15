"""Request a native Codex plan through the installed app-server."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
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
    # Keep the audit copy private to Glass. The planner receives the request inline.
    write_text(runtime.loop_folder / f"plan-request-{call_id}.md", prompt)
    argv = [*provider_argv(runtime.cfg, "codex"), "app-server", "-c", "features.multi_agent=false",
            "-c", codex_search_mode(runtime.cfg, "codex")]
    model = runtime.agent_spec(actor).get("model")

    def run(stop):
        writes = []

        def check():
            if stop.is_set():
                raise UserError("Codex planning cancelled.")
            runtime.budget()
            for pending in writes:
                if pending.done():
                    pending.result()

        with managed_process(argv, cwd=runtime.root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE) as (proc, terminate), ThreadPoolExecutor(max_workers=1) as writer:
            def write(data):
                proc.stdin.write(data)
                proc.stdin.flush()

            def send(message):
                # An inline request can fill stdin. Keep draining both output
                # pipes and checking cancellation while the ordered writes run.
                writes.append(writer.submit(write, json.dumps(message).encode() + b"\n"))

            plan = thread = turn = None
            request_id = 3
            item_types = set()
            instruction = ("Return the plan as a native Plan item inside <proposed_plan> tags. "
                           "Follow the packet's output contract inside the tags. "
                           "If clarification is required, send CLARIFY: and the question instead.")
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
                            turn_params = {
                                "threadId": thread, "collaborationMode": {"mode": "plan", "settings": {
                                    "model": result["model"], "reasoning_effort": result.get("reasoningEffort")}},
                                "input": [{"type": "text", "text": (
                                    "INPUT: The complete planning request is included below. "
                                    "No separate request file is needed.\n\n"
                                    f"{prompt}\n\nOUTPUT: {instruction}")}]}
                            send({"id": request_id, "method": "turn/start", "params": turn_params})
                        elif msg.get("id") == request_id:
                            turn = msg["result"]["turn"]["id"]
                        elif thread and params.get("threadId") == thread:
                            if turn and method == "item/completed" and params.get("turnId") == turn:
                                item_types.add(params["item"]["type"])
                                if params["item"]["type"] == "plan":
                                    plan = params["item"]["text"]
                                elif (params["item"]["type"] == "agentMessage"
                                      and params["item"]["text"].strip().startswith("CLARIFY:")):
                                    raise ClarificationNeeded("Planner needs clarification. " + params["item"]["text"].strip()[8:].strip())
                            elif method == "thread/tokenUsage/updated":
                                counts = params["tokenUsage"]["total"]
                                # Totals are cumulative within this fresh planning thread.
                                last_usage.update({k: counts[v] for k, v in usage_fields.items()})
                            elif turn and method == "turn/completed" and params["turn"]["id"] == turn:
                                status = params["turn"]["status"]
                                retry = status == "completed" and plan is None and request_id == 3
                                runtime.emit("plan.turn", actor, call_id=call_id, turn_id=turn,
                                             status=status, item_types=sorted(item_types), retry=retry)
                                observed = ", ".join(sorted(item_types)) or "none"
                                if status != "completed":
                                    error = params["turn"].get("error")
                                    detail = error.get("message") if isinstance(error, dict) else error
                                    raise UserError(f"Codex planning turn {status}: {detail or 'no error details'} "
                                                    f"(completed items: {observed}).")
                                if plan is not None:
                                    return {"plan": plan}
                                if not retry:
                                    raise UserError("Codex completed two turns without a native Plan item. "
                                                    f"Last completed items: {observed}.")
                                check()
                                request_id += 1
                                turn = None
                                item_types.clear()
                                turn_params["input"] = [{"type": "text", "text":
                                    "No native Plan item was received. Use the same request. " + instruction}]
                                send({"id": request_id, "method": "turn/start", "params": turn_params})
            finally:
                # Release any blocked write before joining the writer thread.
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
