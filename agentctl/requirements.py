"""Operator-authored requirements for one planned build."""
import sys

from .common import UserError


QUESTIONS = {
    "deliverable": "What should the worker deliver?",
    "boundary": "Which files, behavior, or users are in scope? What must stay unchanged?",
    "acceptance": "What observable result would tell you the task is done?",
}
LIMIT = 800


def add_arguments(parser):
    for key, question in QUESTIONS.items():
        parser.add_argument("--" + key, help="Planned workflows: " + question)


def from_cli(args):
    return {key: getattr(args, key) for key in QUESTIONS if getattr(args, key) is not None}


def validate_requirements(answers, *, interactive=False):
    if answers is None:
        answers = {}
    if not isinstance(answers, dict) or set(answers) - QUESTIONS.keys():
        raise UserError("Supply requirements as deliverable, boundary and acceptance.")
    result = {}
    for key, question in QUESTIONS.items():
        value = answers.get(key)
        if value is None and interactive and sys.stdin.isatty():
            try:
                value = input(question + " ")
            except EOFError as exc:
                raise UserError("Requirements entry ended before the brief was complete.") from exc
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= LIMIT:
            raise UserError(f"{question} Supply --{key} with 1–{LIMIT} characters.")
        result[key] = value.strip()
    return result


def format_requirements(answers):
    return "\n".join(f"{key.capitalize()}: {answers[key]}" for key in QUESTIONS)
