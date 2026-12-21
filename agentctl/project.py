from __future__ import annotations

import ast
from collections import Counter
import fnmatch
import json
import math
import os
from pathlib import Path
import posixpath
import re
import stat
import threading
import time
import tomllib

from .common import CONFIG_TEXT, UserError, digest, is_link, load_config, read_text, run_command, state_dir, tokens, write_json, write_text


SKIP_DIRS = {".git", ".agentctl", ".venv", "venv", "node_modules", "vendor", "dist", "build", "target", "__pycache__", ".pytest_cache", ".mypy_cache", ".next", ".cache"}
SKIP_FILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "uv.lock", "poetry.lock", "Cargo.lock", "composer.lock"}
SOURCE_EXT = {".py", ".cpp", ".cc", ".c", ".h", ".hpp", ".rs", ".rt", ".js", ".jsx", ".ts", ".tsx", ".go", ".java", ".sh", ".md", ".toml", ".yaml", ".yml", ".json", ".ini", ".cfg", ".txt", ".html", ".css", ".sql", ".csv", ".tsv"}
LANGUAGES = {".py": "Python", ".cpp": "C++", ".hpp": "C++", ".cc": "C++", ".c": "C", ".h": "C/C++", ".rs": "Rust", ".rt": "Rattle", ".js": "JavaScript", ".jsx": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript", ".go": "Go", ".java": "Java"}
STOPWORDS = {"the", "and", "for", "with", "this", "that", "from", "into", "add", "implement", "create", "fix", "please", "project", "code", "need", "using", "what", "how", "all"}


SECRET_DIRS = {".ssh", ".aws", ".azure", ".gnupg", "secrets", "credentials", ".kube", ".docker", ".gcloud", ".terraform.d"}
SECRET_NAMES = {"auth.json", "credentials.json", ".netrc", ".npmrc", ".pypirc", ".git-credentials", ".pgpass", ".my.cnf",
                ".htpasswd", "kubeconfig", "secrets.yml", "secrets.yaml", "secrets.json", "terraform.tfstate",
                "terraform.tfstate.backup", "client_secret.json", "application_default_credentials.json"}
SECRET_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".keystore", ".jks", ".tfvars", ".tfstate", ".ovpn", ".kdbx",
                   ".gpg", ".age"}


def secret_path(rel):
    p = Path(rel)
    parts = {x.lower() for x in p.parts}
    name = p.name.lower()
    return (name.startswith((".env", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "service-account", "service_account"))
            or name.endswith((".tfvars.json", "-credentials.json", "_credentials.json"))
            or p.suffix.lower() in SECRET_SUFFIXES
            or bool(parts & SECRET_DIRS)
            or name in SECRET_NAMES)


TOKEN_PATTERN = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{22,}"
    r"|(?:AKIA|ASIA)[A-Z0-9]{16}|AIza[0-9A-Za-z_-]{35}|xox[abposr]-[A-Za-z0-9-]{10,}"
    r"|(?:sk|rk)_live_[A-Za-z0-9]{16,}|glpat-[A-Za-z0-9_-]{20,}|hf_[A-Za-z0-9]{30,}|npm_[A-Za-z0-9]{36}"
    r"|eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})")


def redact(text):
    """Best-effort removal of common credential shapes. Not a guarantee; secret_path excludes whole files."""
    text = re.sub(r"-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*?-----END [^-]*PRIVATE KEY-----", "[REDACTED PRIVATE KEY]", text)
    text = TOKEN_PATTERN.sub("[REDACTED TOKEN]", text)
    text = re.sub(r"(?i)\b(authorization\s*[:=]\s*[\"']?(?:bearer|basic|token)\s+)[A-Za-z0-9._~+/=-]{8,}", r"\1[REDACTED]", text)
    text = re.sub(r"(?i)\b([a-z][a-z0-9+.-]*://[^\s:/@]+:)[^\s@/]+@", r"\1[REDACTED]@", text)
    return re.sub(r'''(?im)((?:api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret|private[_-]?key|password|passwd|secret)\s*[=:]\s*)["']?[^\s"',;]+''', r"\1[REDACTED]", text)


def _allowed_scanned(root, rel, patterns, links):
    """String-based equivalent of allowed() for scanner paths (POSIX, '/'-separated, from Git or os.walk).

    pathlib object construction dominated snapshot time on large repositories. Agent-supplied
    paths and Windows still use the general implementation below.
    """
    parts = rel.split("/")
    if not rel or rel.startswith("/") or ".." in parts or "" in parts or "." in parts:
        return False
    if any(part in SKIP_DIRS for part in parts) or parts[-1] in SKIP_FILES or secret_path(rel):
        return False
    path = str(root)
    last = len(parts) - 1
    for index, part in enumerate(parts):
        path = path + "/" + part
        if index < last:
            linked = links.get(path)
            if linked is None:
                linked = links[path] = os.path.islink(path)
        else:
            linked = os.path.islink(path)
        if linked:
            return False
    return not any(fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(parts[-1], pat) for pat in patterns)


def in_scope(path, scopes):
    """The single write-scope rule: a glob match, or a path under a scope folder."""
    return any(fnmatch.fnmatch(path, s) or path.startswith(s.rstrip("/") + "/") for s in scopes)


def allowed(root, rel, patterns, links=None):
    """links: optional dict reused across one scan to remember symlink checks for parent folders."""
    if links is not None and os.name != "nt":
        return _allowed_scanned(root, rel, patterns, links)
    p = Path(rel)
    if p.anchor or ".." in p.parts or not p.parts:
        return False
    if os.name == "nt":
        if hasattr(os.path, "isreserved"):
            if os.path.isreserved(p):
                return False
        elif any(Path(part).is_reserved() or ":" in part or part.endswith((".", " ")) for part in p.parts):
            # Python 3.11 and 3.12 only check the final component with Path.is_reserved().
            return False
    if any(part in SKIP_DIRS for part in p.parts) or p.name in SKIP_FILES or secret_path(rel):
        return False
    full = root / p
    # Reject symlinks at every level, including links whose target is inside the repo.
    for i in range(1, len(p.parts) + 1):
        prefix = p.parts[:i]
        if links is not None and i < len(p.parts):
            if prefix not in links:
                links[prefix] = is_link(root.joinpath(*prefix))
            linked = links[prefix]
        else:
            linked = is_link(root.joinpath(*prefix))
        if linked:
            return False
    return not any(fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(p.name, pat) for pat in patterns)


def git_state(root, *, include_status=True):
    result = run_command(["git", "rev-parse", "HEAD"], root)
    if not result or result.returncode:
        return {"commit": None, "branch": None, "status": "No Git commit found."}
    branch = run_command(["git", "branch", "--show-current"], root)
    # Status can invoke Git clean filters. Isolated proposals need only HEAD and branch.
    status = run_command(["git", "status", "--short", "--untracked-files=normal"], root) if include_status else None
    return {"commit": result.stdout.decode().strip(),
            "branch": branch.stdout.decode().strip() if branch else None,
            "status": status.stdout.decode(errors="replace").strip() if status else "unknown"}


def candidate_paths(root, cfg):
    """Return (sorted project paths, tracked paths). Git's view is used when available."""
    git = run_command(["git", "ls-files", "-c", "-o", "--exclude-standard", "-t", "-z"], root)
    if git and git.returncode == 0:
        candidates, tracked = set(), set()
        for entry in git.stdout.decode(errors="replace").split("\0"):
            if len(entry) < 3:
                continue
            tag, rel = entry[0], entry[2:]
            candidates.add(rel)
            if tag != "?":
                tracked.add(rel)
        return sorted(candidates), tracked
    candidates = []
    for folder, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not is_link(Path(folder) / d))
        candidates.extend((Path(folder) / n).relative_to(root).as_posix() for n in sorted(names))
        if len(candidates) > cfg["max_files"] * 3:
            break
    return candidates, set()


class ContentCache:
    """Per-process cache of file classifications and hashes, keyed by stat identity.

    Snapshots run several times per agent turn. Re-reading and hashing every file each
    time dominated their cost, so a result is reused while size, mtime, ctime, inode and
    device all match. Following Git's "racily clean" rule, a file modified within
    RACY_NS of being examined is never cached: a second write in the same timestamp tick
    with the same size could otherwise go unnoticed.
    """
    RACY_NS = 2_000_000_000
    LIMIT = 200_000

    def __init__(self):
        self.entries = {}
        self.guard = threading.Lock()
        self.hits = self.misses = 0

    @staticmethod
    def identity(info):
        return (info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino, info.st_dev)

    def get(self, key, info):
        with self.guard:
            entry = self.entries.get(key)
            if entry and entry[0] == self.identity(info):
                self.hits += 1
                return entry[1]
            self.misses += 1
            return None

    def put(self, key, info, value):
        if max(info.st_mtime_ns, info.st_ctime_ns) > time.time_ns() - self.RACY_NS:
            return
        with self.guard:
            if len(self.entries) >= self.LIMIT:
                self.entries.clear()
            self.entries[key] = (self.identity(info), value)

    def clear(self):
        with self.guard:
            self.entries.clear()
            self.hits = self.misses = 0


CACHE = ContentCache()
TEXT_NAMES = {"Makefile", "Dockerfile", "justfile", ".gitignore"}


def ignore_patterns(root):
    ignore = root / ".agentctlignore"
    return [x.strip() for x in read_text(ignore).splitlines() if x.strip() and not x.startswith("#")] if ignore.is_file() else []


def scan_files(root, cfg, candidates, keep_text=True):
    """Select eligible text files under the configured limits. keep_text=False may reuse cached hashes."""
    patterns = ignore_patterns(root)
    files, omitted, total, links = [], Counter(), 0, {}
    for index, rel in enumerate(candidates):
        if len(files) >= cfg["max_files"]:
            omitted["file limit"] += len(candidates) - index
            break
        if not allowed(root, rel, patterns, links):
            omitted["excluded"] += 1
            continue
        p = root / rel
        try:
            info = p.stat()
            if not stat.S_ISREG(info.st_mode):
                continue
            size = info.st_size
            if size > cfg["max_file_bytes"]:
                omitted["oversize"] += 1
                continue
            if total + size > cfg["max_scan_bytes"]:
                omitted["scan byte limit"] += 1
                continue
            if p.suffix.lower() not in SOURCE_EXT and p.name not in TEXT_NAMES:
                omitted["binary or unsupported"] += 1
                continue
            key = ("text", str(p))
            kind = None if keep_text else CACHE.get(key, info)
            content = None
            if kind is None:
                raw = p.read_bytes()
                if b"\0" in raw:
                    kind = ("skip", "binary or unsupported")
                else:
                    try:
                        content = raw.decode("utf-8")
                        kind = ("text", digest(raw), len(raw))
                    except UnicodeError:
                        kind = ("skip", "unreadable")
                CACHE.put(key, info, kind)
        except OSError:
            omitted["unreadable"] += 1
            continue
        if kind[0] == "skip":
            omitted[kind[1]] += 1
            continue
        total += kind[2]
        entry = {"path": rel, "bytes": kind[2], "sha256": kind[1]}
        if keep_text:
            entry["text"] = content
        files.append(entry)
    return files, omitted, total


def inventory(root, cfg=None, candidates=None):
    cfg = cfg or load_config(root)
    if candidates is None:
        candidates = candidate_paths(root, cfg)[0]
    files, omitted, total = scan_files(root, cfg, candidates, keep_text=True)
    return {"files": files, "omitted": dict(omitted), "scanned_bytes": total, "git": git_state(root)}


def scanned_paths(root, cfg):
    """Paths an agent may read: the same selection as inventory(), without loading text."""
    return [f["path"] for f in scan_files(root, cfg, candidate_paths(root, cfg)[0], keep_text=False)[0]]


def command_candidates(scan):
    files = {f["path"]: f["text"] for f in scan["files"]}
    found = []
    for name, content in files.items():
        if Path(name).name == "package.json":
            try:
                package = json.loads(content)
            except (ValueError, RecursionError):
                continue
            if not isinstance(package, dict) or not isinstance(package.get("scripts"), dict):
                continue
            for script, command in package["scripts"].items():
                if script in {"test", "lint", "build", "typecheck"} and isinstance(command, str) and command.strip():
                    found.append({"cwd": str(Path(name).parent), "command": f"npm run {script}", "source": name})
        if Path(name).name in {"Makefile", "justfile"}:
            for target in re.findall(r"(?m)^([A-Za-z][A-Za-z0-9_-]*)\s*:", content):
                if target in {"test", "check", "lint", "build"}:
                    found.append({"cwd": str(Path(name).parent), "command": f"{'make' if Path(name).name == 'Makefile' else 'just'} {target}", "source": name})
        if Path(name).name == "Cargo.toml":
            found.append({"cwd": str(Path(name).parent), "command": "cargo test", "source": name})
    if any("pytest" in x["text"] for x in scan["files"] if Path(x["path"]).name in {"pyproject.toml", "pytest.ini", "requirements-dev.txt"}):
        found.append({"cwd": ".", "command": "python3 -m pytest", "source": "Python test configuration"})
    elif any("unittest" in f["text"] for f in scan["files"] if Path(f["path"]).name.startswith("test")):
        found.append({"cwd": ".", "command": "python3 -m unittest discover -s tests", "source": "unittest imports (verify discovery directory)"})
    return found


def report(scan):
    paths = [x["path"] for x in scan["files"]]
    languages = Counter(LANGUAGES[Path(p).suffix] for p in paths if Path(p).suffix in LANGUAGES)
    docs = [p for p in paths if p.lower().endswith(".md")]
    architecture = [p for p in docs if any(k in p.lower() for k in ("architecture", "design", "dataflow", "data-flow"))]
    root_guidance = next((p for p in ["AGENTS.override.md", "AGENTS.md"] if p in paths), None)
    recommendations = [{"file": root_guidance or "AGENTS.md", "action": "reuse" if root_guidance else "create",
                        "reason": "A short entry point for project rules and command references."}]
    recommendations.append({"file": ".agentctl/HANDOFF.md", "action": "maintain", "reason": "Carry observed state and explicit next actions between sessions."})
    if architecture:
        recommendations.append({"file": architecture[0], "action": "reuse", "reason": "Existing architecture/design document found."})
    elif len(languages) > 1 or len(paths) > 70:
        recommendations.append({"file": "docs/ARCHITECTURE.md", "action": "recommend", "reason": "Multiple languages or a larger repository; explain component boundaries after inspecting source."})
    recommendations.append({"file": "docs/DECISIONS.md", "action": "only when needed", "reason": "Record consequential decisions as they occur; no empty file is generated."})
    return {"files_scanned": len(paths), "languages": dict(languages), "documentation": docs,
            "commands": command_candidates(scan), "helpers": recommendations, "omitted": scan["omitted"], "git": scan["git"]}


def map_text(scan):
    r = report(scan)
    lines = ["# Repository map", "", "Generated from filenames and manifests; not a verified architectural interpretation.", "",
             f"Commit: {r['git']['commit'] or 'none'}", f"Files scanned: {r['files_scanned']}", f"Languages: {r['languages']}", "", "## Command candidates (not executed)"]
    lines += [f"- `{c['command']}` in `{c['cwd']}` — source: `{c['source']}`" for c in r["commands"]] or ["- No commands inferred. Read the project's README."]
    lines += ["", "## Documentation"] + [f"- `{p}`" for p in r["documentation"][:40]]
    lines += ["", "## Source locations"] + [f"- `{f['path']}`" for f in scan["files"][:100]]
    lines += ["", f"Omissions: {r['omitted']}", ""]
    return "\n".join(lines)


def ensure_initialized(root):
    if not (state_dir(root) / "config.toml").is_file():
        initialize(root)


def initialize(root):
    cfg = load_config(root)
    scan = inventory(root, cfg)
    folder = state_dir(root)
    folder.mkdir(mode=0o700, exist_ok=True)
    for name, content in {"config.toml": CONFIG_TEXT, ".gitignore": "*\n",
                          "HANDOFF.md": "# Handoff\n\nNo task has been run. Use `agentctl start` to begin.\n"}.items():
        if not (folder / name).exists():
            write_text(folder / name, content)
    created_guidance = False
    if not (root / "AGENTS.md").exists() and not (root / "AGENTS.override.md").exists():
        commands = "\n".join(f"- `{x['command']}` in `{x['cwd']}` (inferred from `{x['source']}`; verify before use)." for x in command_candidates(scan))
        content = ("# Project guidance\n\n"
                   "Read the README and relevant source before changing behavior.\n"
                   "Keep changes within the current task and preserve unrelated user work.\n"
                   "Use `.agentctl/REPO_MAP.md` as a navigation aid when it exists.\n"
                   "When resuming a task, read `.agentctl/HANDOFF.md` and confirm its claims against current files.\n"
                   "Read more detailed documents only when relevant. Report what was actually verified.\n"
                   "Follow applicable nested AGENTS.md instructions when editing their directories.\n\n"
                   "## Command candidates\n\n" + (commands or "No commands inferred; consult project documentation.") + "\n")
        write_text(root / "AGENTS.md", content)
        created_guidance = True
    write_text(folder / "REPO_MAP.md", map_text(inventory(root, cfg)))
    return {"root": str(root), "created_agents_md": created_guidance, "recommendations": report(scan)["helpers"]}


def terms(goal):
    return set(re.findall(r"[a-zA-Z][a-zA-Z0-9_]{2,}", goal.lower())) - STOPWORDS


# Lexical definition/import extraction. Regex/ast only: no project code runs and
# no model is called. It is a ranking aid, not a type-resolved symbol index.
_JS = r"[A-Za-z_$][\w$]*"
_C_KEYWORDS = {"if", "for", "while", "switch", "return", "sizeof", "catch", "else", "do", "case", "new", "delete", "function"}
DEFINITION_PATTERNS = {
    (".js", ".jsx", ".ts", ".tsx"): [
        rf"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function\s*\*?|class|interface|type|enum)\s+({_JS})",
        rf"^\s*(?:export\s+)?(?:const|let|var)\s+({_JS})\s*=\s*(?:async\s*)?(?:function\b|\([^)]*\)\s*=>|{_JS}\s*=>)",
        rf"^\s+(?:async\s+)?(?:static\s+)?({_JS})\s*\([^)]*\)\s*\{{"],
    (".go",): [r"^func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)", r"^type\s+([A-Za-z_]\w*)"],
    (".rs",): [r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?(?:fn|struct|enum|trait|type|mod)\s+([A-Za-z_]\w*)"],
    (".java",): [r"^\s*(?:(?:public|private|protected|static|final|abstract)\s+)*(?:class|interface|enum|record)\s+([A-Za-z_]\w*)",
                 r"^\s+(?:(?:public|private|protected|static|final|abstract|synchronized)\s+)+[\w<>\[\],.?\s]+\s([A-Za-z_]\w*)\s*\("],
    (".c", ".cc", ".cpp", ".h", ".hpp"): [r"^\s*(?:class|struct|enum(?:\s+class)?|namespace)\s+([A-Za-z_]\w*)",
                                         r"^[A-Za-z_][\w\s*&:<>,]*?[\s*&:]([A-Za-z_]\w*)\s*\([^;]*\)\s*(?:const\s*)?(?:noexcept\s*)?\{?\s*$"],
    (".sh",): [r"^\s*(?:function\s+)?([A-Za-z_][\w-]*)\s*\(\)\s*\{"],
}
_SYMBOL_CACHE = {}


def _python_definitions(text):
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return None
    found = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.append((node.name, node.lineno, node.end_lineno or node.lineno))
            if isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        span = (item.lineno, item.end_lineno or item.lineno)
                        found += [(item.name, *span), (node.name + "." + item.name, *span)]
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            for target in (node.targets if isinstance(node, ast.Assign) else [node.target]):
                if isinstance(target, ast.Name) and target.id.isupper():
                    found.append((target.id, node.lineno, node.end_lineno or node.lineno))
    return found


def definitions(f):
    """Return [(name, start, end)] 1-based inclusive spans, cached by path and hash.

    Python spans come from the AST. Other languages (and unparsable Python) use
    line patterns; a span then ends before the next definition, at most 40 lines.
    """
    key = (f["path"], f["sha256"])
    if key not in _SYMBOL_CACHE:
        suffix, text = Path(f["path"]).suffix.lower(), f["text"]
        found = _python_definitions(text) if suffix == ".py" else None
        if found is None:
            patterns = ([r"^\s*(?:async\s+)?(?:def|class)\s+([A-Za-z_]\w*)"] if suffix == ".py" else
                        next((v for k, v in DEFINITION_PATTERNS.items() if suffix in k), []))
            starts = sorted({(text.count("\n", 0, m.start()) + 1, m.group(1))
                             for pattern in patterns for m in re.finditer("(?m)" + pattern, text)
                             if m.group(1) not in _C_KEYWORDS})
            total = text.count("\n") + 1
            found = [(name, line, min(total, line + 39, *(s - 1 for s, _ in starts if s > line)))
                     for line, name in starts]
        if len(_SYMBOL_CACHE) > 20000:
            _SYMBOL_CACHE.clear()
        _SYMBOL_CACHE[key] = found[:2000]
    return _SYMBOL_CACHE[key]


def imports(f, known):
    """Resolve local import edges to scanned paths. External packages are ignored."""
    rel, text = f["path"], f["text"]
    suffix, folder = Path(rel).suffix.lower(), posixpath.dirname(rel)

    def first(*candidates):
        return next((c for c in (posixpath.normpath(x) for x in candidates) if c in known and c != rel), None)

    found = set()
    if suffix == ".py":
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError):
            return found
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                base = folder
                for _ in range(max(0, node.level - 1)):
                    base = posixpath.dirname(base)
                module = (node.module or "").replace(".", "/")
                roots = [base] if node.level else ["", "src"]
                for r in roots:
                    stem = posixpath.join(r, module) if module else r
                    hit = first(stem + ".py", posixpath.join(stem, "__init__.py")) if module else None
                    if hit:
                        found.add(hit)
                    for alias in node.names:
                        sub = first(posixpath.join(stem, alias.name + ".py"))
                        if sub:
                            found.add(sub)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    stem = alias.name.replace(".", "/")
                    hit = first(stem + ".py", stem + "/__init__.py", "src/" + stem + ".py", "src/" + stem + "/__init__.py")
                    if hit:
                        found.add(hit)
    elif suffix in {".js", ".jsx", ".ts", ".tsx"}:
        for spec in re.findall(r"""(?:from\s+|require\(\s*|import\(\s*|import\s+)['"](\.{1,2}/[^'"]+)['"]""", text):
            stem = posixpath.join(folder, spec)
            hit = first(stem, *(stem + e for e in (".ts", ".tsx", ".js", ".jsx")),
                        *(stem + "/index" + e for e in (".ts", ".tsx", ".js", ".jsx")))
            if hit:
                found.add(hit)
    elif suffix in {".c", ".cc", ".cpp", ".h", ".hpp"}:
        for spec in re.findall(r'(?m)^\s*#\s*include\s+"([^"]+)"', text):
            hit = first(posixpath.join(folder, spec), spec, "include/" + spec, "src/" + spec)
            if not hit:
                matches = [k for k in known if k.endswith("/" + spec)]
                hit = matches[0] if len(matches) == 1 else None
            if hit:
                found.add(hit)
    return found


def goal_identifiers(goal):
    """Lower-case goal identifiers mapped to whether they look like code names."""
    result = {}
    for raw in re.findall(r"`?[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*`?", goal):
        quoted, token = raw.startswith("`"), raw.strip("`")
        codey = quoted or "_" in token or "." in token or bool(re.search(r"[a-z][A-Z]", token))
        for name in {token, *token.split(".")}:
            low = name.lower()
            if len(low) >= 3 and low not in STOPWORDS:
                result[low] = result.get(low, False) or codey
    return result


def goal_symbol_spans(f, goal):
    """(start, end) spans of definitions in this file whose names appear in the goal."""
    wanted = goal_identifiers(goal)
    return sorted({(start, end) for name, start, end in definitions(f) if name.lower() in wanted})


def rank_files(scan, goal, includes=()):
    words = terms(goal)
    wanted = goal_identifiers(goal)
    exact = set(re.findall(r"[A-Za-z_]\w*", goal))
    by_path = {f["path"]: f for f in scan["files"]}
    defined = {}
    for f in scan["files"]:
        for name, *_ in definitions(f):
            if name.lower() in wanted:
                defined.setdefault(name.lower(), set()).add(f["path"])
    scored = {}
    for f in scan["files"]:
        p = f["path"]
        name = p.lower()
        reasons, score = [], 0
        matched = sorted(w for w in words if w in name)
        if matched:
            score += 12 * len(matched)
            reasons.append("path matches: " + ", ".join(matched[:5]))
        matches = sum(min(3, f["text"].lower().count(w)) for w in words)
        if matches:
            score += matches
            reasons.append("content matches task terms")
        # A definition of a named symbol is stronger evidence than a mention of it.
        hits = sorted({n for n, *_ in definitions(f) if n.lower() in defined and p in defined[n.lower()]})
        bonus, strong, weak = 0, [], []
        for symbol in hits:
            owners = len(defined[symbol.lower()])
            # Plain English words ("check", "run") often collide with method names; an
            # exact-case capitalized match ("Ollama" -> class Ollama) is a code name.
            if wanted[symbol.lower()] or (symbol[:1].isupper() and symbol in exact):
                bonus += 40 if owners <= 3 else 15
                strong.append(symbol)
            elif owners == 1:
                bonus += 4
                weak.append(symbol)
        if bonus:
            score += min(80, bonus)
            if strong:
                reasons.append("defines: " + ", ".join(strong[:5]))
            if weak:
                reasons.append("defines common word: " + ", ".join(weak[:5]))
        if Path(p).name.lower().startswith("readme"):
            score += 8
            reasons.append("project overview")
        if Path(p).name in {"pyproject.toml", "package.json", "CMakeLists.txt", "Cargo.toml", "Makefile"}:
            score += 5
            reasons.append("build/package manifest")
        scored[p] = [score, reasons]
    # One import hop from the strongest code matches. Widely imported modules get a
    # smaller boost because an edge to them says little about this particular task.
    known = set(by_path)
    graph = {p: imports(by_path[p], known) for p in known if Path(p).suffix.lower() in
             {".py", ".js", ".jsx", ".ts", ".tsx", ".c", ".cc", ".cpp", ".h", ".hpp"}}
    indegree = Counter(dep for deps in graph.values() for dep in deps)
    seeds = sorted((p for p in graph if scored[p][0] >= 12), key=lambda p: (-scored[p][0], p))[:3]
    boosts = {}
    for seed in seeds:
        base = min(15, max(3, scored[seed][0] // 4))
        neighbours = [(dep, dep, "imported by " + seed) for dep in graph[seed]]
        neighbours += [(src, seed, "imports " + seed) for src, deps in graph.items() if seed in deps]
        for target, imported, reason in neighbours:
            if target in seeds:
                continue
            value = max(1, int(base / (1 + math.log2(1 + indegree[imported]))))
            if value > boosts.get(target, (0, ""))[0]:
                boosts[target] = (value, reason)
    for target, (value, reason) in boosts.items():
        scored[target][0] += value
        scored[target][1].append(reason)
    ranked = []
    for p, (score, reasons) in scored.items():
        if p in includes:
            score += 10000
            reasons.insert(0, "explicitly included")
        if score:
            ranked.append((score, p, reasons, by_path[p]))
    return sorted(ranked, key=lambda x: (-x[0], x[1]))


def guidance_sources(root, *, project_only=False):
    # Estimates standard discovery from user config and the launch directory.
    # Profiles, managed policy, skills, and harness text are not introspectable here.
    codex_home = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
    merged = {}
    config_paths = [root / ".codex" / "config.toml"] if project_only else [
        codex_home / "config.toml", root / ".codex" / "config.toml"]
    for cfg_path in config_paths:
        try:
            if project_only and not cfg_path.resolve().is_relative_to(root):
                continue
            merged.update(tomllib.loads(read_text(cfg_path)))
        except (OSError, tomllib.TOMLDecodeError):
            pass
    fallbacks = merged.get("project_doc_fallback_filenames", [])
    if not isinstance(fallbacks, list):
        fallbacks = []
    names = ["AGENTS.override.md", "AGENTS.md"] + [p for p in fallbacks if isinstance(p, str) and Path(p).name == p]
    if project_only:
        roots = [root]
    else:
        p = run_command(["git", "rev-parse", "--show-toplevel"], root)
        git_root = Path(p.stdout.decode().strip()).resolve() if p and p.returncode == 0 else root
        roots = [codex_home, root]
        if root.is_relative_to(git_root):
            parts = root.relative_to(git_root).parts
            roots = [codex_home, *(git_root.joinpath(*parts[:i]) for i in range(len(parts) + 1))]
    result = []
    for index, folder in enumerate(roots):
        for name in names[:2] if index == 0 and not project_only else names:
            path = folder / name
            try:
                if is_link(path) or path.stat().st_size > 1048576:
                    continue
                content = read_text(path)
            except OSError:
                continue
            if content.strip():
                result.append({"path": str(path), "sha256": digest(content), "estimated_tokens": tokens(content), "text": content})
                break
    return result


# Files that change what Glass or Git will execute. Any change to one during an agent
# run is an integrity failure, whatever the agent's write scope says.
PROTECTED_STATE = ("agents.json", "config.toml", "dashboard-settings.json", ".gitignore")
OBSERVED_LIMIT = 50000
OBSERVED_HASH_FILE = 1024 * 1024
OBSERVED_HASH_TOTAL = 64 * 1024 * 1024


def file_signature(path, hash_content=True):
    if is_link(path):
        try:
            return "link:" + os.readlink(path)
        except OSError:
            return "link:?"
    info = path.stat()
    if hash_content and info.st_size <= OBSERVED_HASH_FILE:
        key = ("sig", str(path))
        cached = CACHE.get(key, info)
        if cached is None:
            cached = "sha256:" + digest(path.read_bytes())
            CACHE.put(key, info, cached)
        return cached
    return f"stat:{info.st_size}:{info.st_mtime_ns}"


def git_common_dir(root):
    result = run_command(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], root)
    if not result or result.returncode:
        return None
    path = Path(result.stdout.decode(errors="replace").strip())
    return path if path.is_dir() else None


def protected_files(root):
    """Signatures for Glass configuration, Git configuration and Git hooks."""
    found = {}

    def add(label, path):
        try:
            if is_link(path) or path.is_file():
                found[label] = file_signature(path)
        except OSError:
            found[label] = "unreadable"

    for name in PROTECTED_STATE:
        add(".agentctl/" + name, root / ".agentctl" / name)
    add(".agentctlignore", root / ".agentctlignore")
    common = git_common_dir(root)
    if common:
        add(".git/config", common / "config")
        add(".git/info/exclude", common / "info" / "exclude")
        hooks = common / "hooks"
        if hooks.is_dir() and not is_link(hooks):
            for index, hook in enumerate(sorted(hooks.rglob("*"))):
                if index >= 500:
                    found[".git/hooks/[more than 500 entries]"] = "truncated"
                    break
                if is_link(hook) or hook.is_file():
                    add(".git/hooks/" + hook.relative_to(hooks).as_posix(), hook)
        elif is_link(hooks):
            add(".git/hooks", hooks)
    return found


def observed_files(root, candidates, tracked, text_hashes):
    """Signatures for project files the text scanner skips: any type, any size.

    Text files already hashed by the scanner are not repeated. Glass's own state
    directory is covered by protected_files, and untracked dependency or build
    folders (node_modules, .venv, build, ...) are left out to avoid noise.
    """
    found, hashed, omitted = {}, 0, 0
    for rel in candidates:
        if rel in text_hashes:
            continue
        parts = Path(rel).parts
        if not parts or parts[0] == ".agentctl" or ".." in parts:
            continue
        if rel not in tracked and any(part in SKIP_DIRS for part in parts):
            continue
        if len(found) >= OBSERVED_LIMIT:
            omitted += 1
            continue
        path = root / rel
        try:
            if not is_link(path) and not path.is_file():
                continue
            size = 0 if is_link(path) else path.stat().st_size
            hash_content = not secret_path(rel) and size <= OBSERVED_HASH_FILE and hashed + size <= OBSERVED_HASH_TOTAL
            found[rel] = file_signature(path, hash_content)
            if hash_content:
                hashed += size
        except OSError:
            found[rel] = "unreadable"
    return found, omitted


def snapshot(root, cfg, *, include_status=True):
    candidates, tracked = candidate_paths(root, cfg)
    files, omitted, _ = scan_files(root, cfg, candidates, keep_text=False)
    hashes = {x["path"]: x["sha256"] for x in files}
    observed, observed_omitted = observed_files(root, candidates, tracked, hashes)
    result = {"git": git_state(root, include_status=include_status), "files": hashes, "fingerprint": digest(json.dumps(hashes, sort_keys=True)),
              "omitted": dict(omitted), "observed": observed, "protected": protected_files(root)}
    if observed_omitted:
        result["observed_omitted"] = observed_omitted
    return result


def changed_since(before, after):
    """Compare snapshots. Covers scanned text, other project files and protected files.

    Records written before observed/protected tracking existed fall back to text-only comparison.
    """
    old, new = before.get("files", {}), after.get("files", {})
    if "observed" in before and "observed" in after:
        # Scan limits can move an unchanged file between plain text hashes and
        # tagged observations. Compare both using the same digest representation.
        def signatures(record):
            values = {path: value.removeprefix("sha256:") for path, value in record["observed"].items()}
            values.update(record.get("files", {}))
            return values

        old, new = signatures(before), signatures(after)
    result = {"added": sorted(set(new) - set(old)), "removed": sorted(set(old) - set(new)),
              "changed": sorted(p for p in set(old) & set(new) if old[p] != new[p]),
              "commit_changed": before.get("git", {}).get("commit") != after.get("git", {}).get("commit"),
              "protected": []}
    if "protected" in before and "protected" in after:
        a, b = before["protected"], after["protected"]
        result["protected"] = sorted(p for p in set(a) | set(b) if a.get(p) != b.get(p))
    return result
