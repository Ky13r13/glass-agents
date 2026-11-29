"""Bundled instruction skills available to managed agents."""
from __future__ import annotations

from importlib.resources import files
import json
import re
from zipfile import ZipFile

from .common import UserError


ECC_BUNDLE = files("agentctl").joinpath("skills", "ecc.zip")
with ECC_BUNDLE.open("rb") as stream, ZipFile(stream) as archive:
    ECC = json.loads(archive.read("catalog.json"))["entries"]

CATALOG = {
    "ponytail": "Smallest complete change for coding, fixes, reviews, refactoring and dependency choices. "
                "Use for 'be lazy', 'simplest solution', YAGNI or over-engineering concerns.",
    **{name: row["description"] for name, row in ECC.items()},
}


def read_skill(name):
    validate_names([name])
    if name in ECC:
        page = read_skill_page(name, "SKILL.md", 1)
        resources = [path for path in ECC[name]["resources"] if path != "SKILL.md"]
        if resources:
            page += "\n\nBundled files (read_skill_page): " + json.dumps(resources, ensure_ascii=False)
        return page
    document = files("agentctl").joinpath("skills", name + ".md").read_text(encoding="utf-8")
    _, body = document.split("\n---\n", 1)
    return body.strip()


def read_skill_page(name, path, page):
    if name not in ECC or path not in ECC[name]["resources"]:
        raise UserError("Unknown bundled file for the assigned ECC skill.")
    with ECC_BUNDLE.open("rb") as stream, ZipFile(stream) as archive:
        document = archive.read(name + "/" + path).decode("utf-8-sig")
    size = 3000
    count = max(1, (len(document) + size - 1) // size)
    if type(page) is not int or not 1 <= page <= count:
        raise UserError(f"Choose a page between 1 and {count}.")
    body = document[(page - 1) * size:page * size]
    if page < count:
        body += f"\n\n[More: read_skill_page(name={name!r}, path={path!r}, page={page + 1}); {count} pages total.]"
    return body


def draft_catalog(goal):
    from .project import terms
    words = terms(goal)
    mentioned = set(re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", goal.lower()))
    ranked = []
    for name, description in CATALOG.items():
        score = 4 * len(words.intersection(name.split("-"))) + len(words & terms(description))
        if score:
            ranked.append((-score, name))
    names = ["ponytail", *sorted(mentioned.intersection(CATALOG)), *(name for _, name in sorted(ranked)[:10])]
    catalog = {}
    for name in dict.fromkeys(names):
        resources = [path for path in ECC.get(name, {}).get("resources", []) if path != "SKILL.md"]
        entry = {"description": CATALOG[name][:160]}
        if resources:
            entry["sample_files"] = resources[:2]
        catalog[name] = entry
    return catalog


def validate_names(names):
    unknown = set(names) - CATALOG.keys()
    if unknown:
        raise UserError("Unknown agent skills: " + ", ".join(sorted(unknown)))
    if len(names) != len(set(names)):
        raise UserError("Each assigned skill must appear only once.")
