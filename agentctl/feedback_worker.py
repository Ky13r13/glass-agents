"""Isolated SDK/controller process consumed by the existing bounded CLI runner."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import signal
import sys
import threading

from .agent_config import validate_config
from .agent_runtime import AgentRuntime
from .common import Store, UserError, lock, state_dir


async def run(request, stop, journal=None):
    def emit(event):
        print(json.dumps(event, ensure_ascii=False), flush=True)
    driver = None
    if request.get("demo") == "swarm":
        from .feedback_demo import swarm_demo_driver
        driver = swarm_demo_driver
    elif request.get("demo"):
        from .feedback_demo import demo_driver
        driver = demo_driver
    agents = validate_config(request["agents"])
    kind = agents["workflows"][request["workflow"]]["type"]
    factory = AgentRuntime
    if kind == "swarm":
        from .swarm import SwarmRuntime
        factory = SwarmRuntime
    runtime = factory(Path(request["root"]), request["config"], Path(request["folder"]), agents,
                      request["workflow"], request["goal"], request["context"], stop, emit, driver,
                      **({"journal": journal} if journal else {}))
    if kind != "swarm":
        runtime.requirements = request.get("requirements")
        runtime.criterion_history = request.get("criterion_history", "")
        runtime.operator_access = request.get("operator_access")
    state = await (runtime.run_single() if kind == "single" else runtime.run())
    if state["status"] in {"failed", "cancelled"}:
        emit({"type": "turn.failed", "error": state.get("error") or state["status"]})
        return 1
    emit({"type": "turn.completed", "usage": state["usage"]})
    return 0


def main():
    stop = threading.Event()
    def halt(signum, frame):
        stop.set()
    signal.signal(signal.SIGTERM, halt)
    signal.signal(signal.SIGINT, halt)
    try:
        request = json.load(sys.stdin)
        if "operation" in request:
            from .recovery import Journal, validate_attempt
            root, ident = Path(request["root"]), request["operation"]
            with lock(state_dir(root) / "feedback.lock"):
                journal = Journal.load(root, ident)
                if journal.attempt != request["attempt"] or journal.data["in_flight"]:
                    raise UserError("Stale or already dispatched feedback attempt.")
                if journal.attempt > 1:
                    validate_attempt(root, request["config"], Store(root).get(ident), journal, {})
                # Fail before dispatch if our launcher died before we got the lock.
                print(json.dumps({"type": "agentctl.controller.ready", "attempt": journal.attempt}), flush=True)
                return asyncio.run(run(request, stop, journal))
        return asyncio.run(run(request, stop))
    except Exception as exc:
        print(json.dumps({"type": "turn.failed", "error": str(exc)}), flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
