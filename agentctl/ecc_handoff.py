"""Explicit inspection of a trusted ECC checkout. Only portable metadata leaves the adapter."""
from importlib.resources import files
import json
from pathlib import Path
import re
import subprocess
import tempfile

from .common import UserError, digest


def validate_projection(data):
    def require(condition, label):
        if not condition:
            raise UserError(f"Invalid ECC handoff: {label}")

    def sha(value):
        return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value)

    require(isinstance(data, dict) and data.get("schemaVersion") == "glass.ecc-handoff.v1", "schema version")
    require(data.get("active") is False and data.get("disposition") == "proposed" and
            data.get("activation") == data.get("nativeSupport") == "unobserved", "proposal state")
    require(data.get("status") in {"planned", "unsupported"} and data.get("profileId") in {"lean@1", "full@1"}
            and data.get("selectionMode") == "manual" and isinstance(data.get("target"), str), "profile")
    for key in ("registryDigest", "profileDigest", "compilerDigest", "planDigest", "adapterDigest", "carrierDigest"):
        require(sha(data.get(key)), key)
    bindings = data.get("sourceDigests")
    require(isinstance(bindings, list) and bindings and all(isinstance(s, dict) and
            isinstance(s.get("path"), str) and sha(s.get("digest")) for s in bindings), "registry source digests")
    entries = data.get("entries")
    require(isinstance(entries, list) and all(isinstance(row, dict) for row in entries), "entries")
    ids = [row.get("id") for row in entries]
    require(all(isinstance(i, str) and re.fullmatch(r"skill:[a-z0-9]+(?:-[a-z0-9]+)*", i) for i in ids)
            and len(set(ids)) == len(ids) and ids == data.get("selectedIds"), "selection")
    for row in entries:
        prefix = "skills/" + row["id"][6:] + "/"
        require(row.get("sourcePath") == prefix + "SKILL.md" and sha(row.get("contentDigest")), "source binding")
        require(all(isinstance(row.get(k), str) and row[k].strip() for k in ("name", "ownerModuleId", "description")), "metadata")
        resources = row.get("resources")
        require(isinstance(resources, list), "resources")
        require(digest(json.dumps(resources, ensure_ascii=False, separators=(",", ":"), sort_keys=True)) ==
                row["contentDigest"], "resource inventory digest")
        paths = set()
        for item in resources:
            require(isinstance(item, dict) and sha(item.get("digest")) and type(item.get("bytes")) is int
                    and item["bytes"] >= 0, "resource descriptor")
            p = item.get("path")
            require(isinstance(p, str) and p.startswith(prefix) and "\\" not in p and p not in paths
                    and all(s not in {"", ".", ".."} for s in p.split("/")), "resource path")
            paths.add(p)
        required = row.get("requiredResources")
        require(isinstance(required, list) and all(isinstance(p, str) and p in paths for p in required)
                and row["sourcePath"] in paths, "incomplete resource inventory")


def project_skills(checkout, profile, target, include, node):
    source = Path(checkout).resolve(strict=True)
    script = files("agentctl").joinpath("ecc_projection.cjs").read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory(prefix="glass-ecc-reader-") as cwd:
        try:
            result = subprocess.run([node, "-e", script, "--", str(source), profile, target, *include],
                                    cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise UserError(f"Cannot run the ECC metadata reader: {exc}") from exc
    if result.returncode:
        raise UserError("ECC metadata reader failed: " + result.stderr.decode(errors="replace")[:2500])
    data = json.loads(result.stdout)
    validate_projection(data)
    return data
