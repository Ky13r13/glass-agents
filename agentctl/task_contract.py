"""Common opening for Glass assignments, including existing free-text tasks."""


WORK_RESULT = "Deliver the requested change or finding. Cite observed evidence, checks run, and blockers."
PROSE_STYLE = (
    "Human-facing prose only. Respect user and project style requests. Preserve exact formats, safety and all evidence. "
    "Lead with the answer or action. Skip preambles, tangents and sign-offs. Number steps. Group long lists into "
    "sets of at most five without omissions. Restate progress with concrete results. Explain causes and fixes plainly. "
    "Give specific time estimates only when supported. If unfinished, end with one concrete next action."
)


def contract(inputs, output, *, shared_context=False):
    inputs = inputs.strip()
    if inputs.startswith("INPUT:") and "\nOUTPUT:" in inputs:
        supplied, _, deliverable = inputs.partition("\nOUTPUT:")
        inputs = f"{supplied[6:].strip()}\nRequested deliverable: {deliverable.strip()}"
    assignment = f"INPUT: {inputs}\nOUTPUT: {output.strip()}"
    if output == WORK_RESULT and not shared_context:
        assignment += "\n" + PROSE_STYLE
    return assignment


PLAN_MAX_CHARS = 12_000
PLAN_RESULT = (f"A concise, ordered build plan (at most {PLAN_MAX_CHARS} characters total). "
               "Use one actionable step per line without headings, blank lines, numbering or a status summary. "
               "Name the scoped changes "
               "and how each assignment meets the operator’s acceptance condition. If an unresolved requirement would change the result, return only CLARIFY: followed by a question for the operator.")
