"""Rebuild Glass's bundled ECC data from the reviewed upstream revision."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

REVISION = "4adeee6732a12d1540f49a4d50a38ce8c97f9a53"
DEST = Path(__file__).resolve().parents[1] / "agentctl" / "skills" / "ecc.zip"
DEFENSIVE = {
    "security-bounty-hunter": ("Triage vulnerability reports and prepare a remediation handoff.",
        "Read the supplied report, affected versions and existing evidence. Identify the component owner "
        "and the security property at risk. Review source for the root cause, propose a fix and add "
        "regression tests for the intended behavior. Track disclosure, patch status and remaining uncertainty."),
    "security-scan": ("Review agent configuration for unnecessary permissions and unsafe trust boundaries.",
        "Inspect supplied tool allowlists, workspace scopes, hook declarations and MCP settings offline. "
        "Check where external input enters a privileged operation. Document the configuration path, "
        "the exposure, a least-privilege correction and a validation check. Redact credentials."),
    "web-perimeter-owasp-2025-audit": ("Review supplied web perimeter configuration and captured response headers.",
        "Compare reverse proxy and CDN configuration with the application's intended origins and cache policy. "
        "Inspect captured headers for cookie attributes, transport security, CSP and cache directives. "
        "Check deployment manifests for accidentally published private files. Report evidence and fixes "
        "and distinguish confirmed configuration defects from questions for the operator."),
}


def build(root, node):
    def git(*args):
        return subprocess.check_output(["git", "-C", root, *args], text=True).strip()

    if git("rev-parse", "HEAD") != REVISION or git("status", "--porcelain", "--untracked-files=all",
                                                    "--", "skills", "scripts/lib", "schemas", "manifests", "LICENSE"):
        raise ValueError("Use a clean copy of the reviewed ECC sources at " + REVISION)
    source = "const {loadContextRegistry}=require('./scripts/lib/context-pack-registry');process.stdout.write(JSON.stringify(loadContextRegistry()))"
    registry = json.loads(subprocess.check_output([node, "-e", source], cwd=root, timeout=120))
    if registry["schemaVersion"] != "ecc.context-registry.v1":
        raise ValueError("Unsupported ECC registry version")
    catalog = {"revision": REVISION, "registryDigest": registry["registryDigest"], "entries": {}}
    with tempfile.TemporaryDirectory(dir=DEST.parent) as tmp:
        archive = Path(tmp) / DEST.name
        with ZipFile(archive, "w") as out:
            def put(path, data):
                entry = ZipInfo(path)
                entry.external_attr = 0o100644 << 16
                out.writestr(entry, data, compress_type=ZIP_DEFLATED)

            put("LICENSE", (root / "LICENSE").read_bytes())
            for row in sorted(registry["entries"], key=lambda item: item["id"]):
                name = row["id"].removeprefix("skill:")
                prefix = "skills/" + name + "/"
                if row["sourcePath"] != prefix + "SKILL.md" or name == "ponytail":
                    raise ValueError(f"Invalid skill entry: {name}")
                description = row["description"]
                paths = []
                if name in DEFENSIVE:
                    description, body = DEFENSIVE[name]
                    description = "Glass defensive edition. " + description
                    put(name + "/SKILL.md", f"# {name} (Glass defensive edition)\n\n{body}\n")
                    paths.append("SKILL.md")
                else:
                    for resource in row["resources"]:
                        path = resource["path"]
                        if not path.startswith(prefix) or ".." in Path(path).parts:
                            raise ValueError(f"Invalid resource: {path}")
                        data = (root / path).read_bytes()
                        if hashlib.sha256(data).hexdigest() != resource["digest"]:
                            raise ValueError(f"Changed source: {path}")
                        filename = path[len(prefix):]
                        put(name + "/" + filename, data)
                        paths.append(filename)
                catalog["entries"][name] = {"description": description, "resources": sorted(paths),
                    "sourceDigest": row["contentDigest"], "edition": "defensive" if name in DEFENSIVE else "upstream"}
            put("catalog.json", json.dumps(catalog, sort_keys=True, ensure_ascii=False))
        os.replace(archive, DEST)
    print(f"Bundled {len(catalog['entries'])} ECC skills at {DEST}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("--node", default="node")
    args = parser.parse_args()
    build(args.checkout.resolve(), args.node)
