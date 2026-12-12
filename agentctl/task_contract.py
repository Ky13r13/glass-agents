"""Common opening for Glass assignments, including existing free-text tasks."""


def contract(inputs, output):
    inputs = inputs.strip()
    if inputs.startswith("INPUT:") and "\nOUTPUT:" in inputs:
        supplied, _, deliverable = inputs.partition("\nOUTPUT:")
        inputs = f"{supplied[6:].strip()}\nRequested deliverable: {deliverable.strip()}"
    return f"INPUT: {inputs}\nOUTPUT: {output.strip()}"


WORK_RESULT = "Deliver the requested change or finding. Cite observed evidence, checks run, and blockers."
PLAN_RESULT = ("A concise, ordered build plan with one actionable step per line (at most 3200 characters) naming the scoped changes "
               "and how each assignment meets the operator’s acceptance condition. If an unresolved requirement would change the result, return only CLARIFY: followed by a question for the operator.")
