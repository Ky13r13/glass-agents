"""Operator-authored requirements for one planned build."""
import json
from pathlib import Path
import re
import sys

from .common import UserError


QUESTIONS = {
    "deliverable": "What should the worker deliver?",
    "boundary": "Which files, behavior, or users are in scope? What must stay unchanged?",
    "acceptance": "What observable result would tell you the task is done?",
}
LIMIT = 800
IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,39}")


def add_arguments(parser):
    acceptance = parser.add_mutually_exclusive_group()
    for key, question in QUESTIONS.items():
        target = acceptance if key == "acceptance" else parser
        target.add_argument("--" + key, help="Planned workflows: " + question)
    acceptance.add_argument("--criteria", metavar="FILE", help="JSON array of criteria for a planned feedback workflow.")


def from_cli(args, root):
    brief = {key: getattr(args, key) for key in QUESTIONS if getattr(args, key) is not None}
    if args.criteria is not None:
        brief["criteria"] = read_criteria(root, args.criteria)
    return brief


def read_criteria(root, filename):
    path = Path(root) / filename
    if not path.is_file() or path.stat().st_size > 64 * 1024:
        raise UserError("Supply a criteria JSON file of at most 64 KiB.")
    return json.loads(path.read_text(encoding="utf-8-sig"))


def validate_criteria(items, workflow=None):
    if workflow is not None and (workflow.get("type") != "feedback" or not workflow.get("planner")):
        raise UserError("Structured criteria require a planned feedback workflow.")
    if not isinstance(items, list) or not 1 <= len(items) <= 12:
        raise UserError("Supply a JSON array of 1–12 acceptance criteria.")
    result, seen = [], set()
    for row in items:
        if not isinstance(row, dict):
            raise UserError("Each criterion needs an id, text and one evidence type.")
        ident, text = row.get("id"), row.get("text")
        if not isinstance(ident, str) or not IDENTIFIER.fullmatch(ident) or ident.lower() in seen:
            raise UserError("Use unique criterion IDs of 1–40 letters, digits, underscores or hyphens, starting with a letter.")
        seen.add(ident.lower())
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 400:
            raise UserError(f"Criterion {ident} needs 1–400 characters of text.")
        keys = set(row) - {"id", "text"}
        if keys in ({"check"}, {"check", "require_tests"}):
            name = row["check"]
            if (not isinstance(name, str) or not IDENTIFIER.fullmatch(name)
                    or workflow is not None and name not in workflow["required_checks"]):
                raise UserError(f"Criterion {ident} must name a required check in this workflow.")
            if not isinstance(row.get("require_tests", False), bool):
                raise UserError(f"Criterion {ident} needs a boolean require_tests.")
        elif keys == {"source"}:
            path = row["source"]
            if (not isinstance(path, str) or not 1 <= len(path) <= 400 or not path.strip()
                    or re.search(r"[\\:*?\[\]\x00-\x1f]", path)
                    or any(p.lower() in {"", ".", "..", ".git", ".agentctl"} for p in path.split("/"))):
                raise UserError(f"Criterion {ident} needs an exact project-relative source file with forward slashes.")
        elif keys != {"human"} or row["human"] is not True:
            raise UserError(f"Criterion {ident} needs exactly one of check, source or human=true.")
        result.append(dict(row, text=text.strip()))
    return result


def validate_requirements(answers, *, interactive=False, workflow=None):
    if answers is None:
        answers = {}
    if not isinstance(answers, dict) or set(answers) - QUESTIONS.keys() - {"criteria"}:
        raise UserError("Supply requirements as deliverable, boundary and acceptance.")
    if "criteria" in answers and "acceptance" in answers:
        raise UserError("Choose either free-text acceptance or structured criteria.")
    result = {}
    for key, question in QUESTIONS.items():
        if key == "acceptance" and "criteria" in answers:
            result["criteria"] = validate_criteria(answers["criteria"], workflow)
            continue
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
    lines = [f"{key.capitalize()}: {answers[key]}" for key in QUESTIONS if key in answers]
    for row in answers.get("criteria", []):
        if "check" in row:
            method = "required check " + row["check"] + (" with passing tests" if row.get("require_tests") else "")
        elif "source" in row:
            method = "cite " + row["source"]
        else:
            method = "human decision"
        lines.append(f"[{row['id']}] {row['text']} ({method})")
    return "\n".join(lines)
