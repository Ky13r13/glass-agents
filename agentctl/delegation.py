"""Scope decisions and dispatch limits shared by managed agents."""

from .common import UserError


PEER_TASK_LIMIT = 1200
DECISION_REASON_LIMIT = 400
DECISION_FIELDS = {
    "choice": {"type": "string", "enum": ["keep", "delegate", "split"]},
    "route": {"type": "string", "enum": ["auto", "review"]},
    "reason": {"type": "string", "description": f"One concrete reason in up to {DECISION_REASON_LIMIT} characters."},
}
PEER_TASK_BRIEF = (
    f"One assignment of up to {PEER_TASK_LIMIT} characters. Start with INPUT: scoped task and OUTPUT: required result. State one outcome, the relevant "
    "files, component, or question, and what evidence or artifact to return. For planned work, finish with ACCEPTANCE: one observable completion condition."
)
DELEGATION_POLICY = (
    "Before delegating, decide whether to handle the work yourself, assign one focused slice, or split it. "
    "Handle quick checks and work that depends on your active changes yourself. "
    "Delegate when a peer can answer one question or deliver one independently reviewable result "
    "within a named boundary. If a request spans several outcomes or boundaries, keep the overall "
    "plan and integration yourself and assign the next independent slice. "
    "Use paths or symbols for context and name the check or result that marks the slice done. "
    "Send your choice, route, and reason in call_agent's decision field. Use route review if scope or ownership "
    "still needs investigation, then resolve it before dispatching. Use null for agent and task when keeping the work "
    "or when there is no proposed assignment. For an automatic delegate or split decision, send one concrete assignment. "
    + PEER_TASK_BRIEF
)


class InvalidPeerTask(UserError):
    """A brief can be corrected before dispatch."""


class PeerTaskTooLarge(InvalidPeerTask):
    """The lead can narrow this request and submit it on a later turn."""


def bound_peer_task(task, *, require_contract=False):
    task = task.strip()
    if len(task) > PEER_TASK_LIMIT:
        raise PeerTaskTooLarge(
            f"Peer assignment has {len(task)} characters. Limit it to {PEER_TASK_LIMIT} characters "
            "and send one focused slice with its scope and expected result."
        )
    if require_contract or task.startswith(("INPUT:", "OUTPUT:")) or "\nOUTPUT:" in task:
        inputs, marker, output = task.partition("\nOUTPUT:")
        if not (inputs.startswith("INPUT:") and inputs[6:].strip() and marker and output.strip()):
            raise InvalidPeerTask("Supply both INPUT: scoped task and OUTPUT: expected result on separate lines.")
    if require_contract:
        deliverable, separator, condition = output.partition("\nACCEPTANCE:")
        if not (deliverable.strip() and separator and condition.strip()):
            raise InvalidPeerTask("Supply OUTPUT: deliverable followed by ACCEPTANCE: observable completion condition.")
    return task


def dispatch_allowed(args):
    """Validate a typed decision and say whether it authorizes an attempted dispatch."""
    decision = args["decision"]
    if not decision["reason"].strip() or len(decision["reason"]) > DECISION_REASON_LIMIT:
        raise UserError(f"Delegation decision reason must contain 1–{DECISION_REASON_LIMIT} characters.")
    dispatch = decision["route"] == "auto" and decision["choice"] in {"delegate", "split"}
    if dispatch and (args["agent"] is None or not (args["task"] or "").strip()):
        raise UserError("An automatic delegate or split decision needs a peer and one focused assignment.")
    return dispatch
