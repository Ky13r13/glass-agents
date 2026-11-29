"""Owner-managed, bounded continuity documents for portable handoffs."""
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import tempfile
import unicodedata

from .common import UserError, digest, is_link
from .project import redact

CAPS = {"Snapshot": 25, "Done (recent)": 7, "Working set": 12, "Receipts": 20}
MAX_BYTES = 64 * 1024


def clean_text(text):
    if not isinstance(text, str):
        raise UserError("Continuity entries must be text.")
    text = text.replace("\r\n", "\n")
    if any(c != "\n" and unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in text):
        raise UserError("Unsafe control or Unicode in continuity.")
    text = re.sub(r"(?i)\b(?:cookie|set-cookie|authorization|proxy-authorization)\s*:\s*[^\n]*",
                  "[REDACTED]", text)
    text = re.sub(r"(?i)\bbearer\s+[^\s,;]+|\b[a-z][a-z0-9+.-]*://[^/\s]+@\S+",
                  "[REDACTED]", text)
    text = re.sub(r"""(?i)\b[\w-]*(?:token|secret|password|passwd|credential|api[_-]?key|connection[_-]?string)[\w-]*\s*[:=]\s*("[^"]*"|'[^']*'|[^\s]+)""",
                  "[REDACTED]", text)
    return " ".join(redact(text).splitlines()).strip()


def sections_for(root, sections):
    if not isinstance(sections, dict) or set(sections) != CAPS.keys():
        raise UserError("Continuity requires exactly " + ", ".join(CAPS))
    result = {}
    for heading, limit in CAPS.items():
        rows = sections[heading]
        if not isinstance(rows, list) or len(rows) > limit:
            raise UserError(f"{heading} must contain at most {limit} entries.")
        rows = [clean_text(row) for row in rows]
        if any(not row for row in rows):
            raise UserError("Empty continuity entry.")
        if heading == "Working set":
            for path in rows:
                parts = path.split("/")
                if (PureWindowsPath(path).anchor or "\\" in path or ":" in path or
                        any(p in {"", ".", ".."} or p.endswith((".", " ")) for p in parts)):
                    raise UserError("Working set needs normalized project-relative paths.")
                target = root
                for part in parts:
                    target = target / part
                    if is_link(target) or (target.exists() and not (target.is_file() or target.is_dir())):
                        raise UserError("Working set contains a link or special file.")
        result[heading] = sorted(rows) if heading in {"Working set", "Receipts"} else rows
    return result


def render(sections):
    return ("# Continuity\n" + "".join("\n## " + heading + "\n" + "".join("- " + x + "\n" for x in rows)
                                      for heading, rows in sections.items())).encode("utf-8")


def read_regular(path):
    if is_link(path) or not stat.S_ISREG(path.lstat().st_mode):
        raise UserError("Continuity must be a regular project file.")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise UserError("Invalid continuity file type.")
        data = handle.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise UserError("Continuity exceeds 64 KiB.")
    return data


def load_continuity(root):
    try:
        data = read_regular(root / "CONTINUITY.md")
        sections = {}
        heading = None
        for line in data.decode("utf-8").replace("\r\n", "\n").split("\n"):
            if line in {"", "# Continuity"}:
                continue
            if line.startswith("## ") and line[3:] in CAPS and line[3:] not in sections:
                heading = line[3:]
                sections[heading] = []
            elif heading and line.startswith("- "):
                sections[heading].append(line[2:])
            else:
                return None
        if list(sections) != list(CAPS):
            return None
        return {"revision": digest(data), "sections": sections_for(root, sections)}
    except (OSError, UnicodeError, UserError):
        return None


def save_continuity(root, sections, expected):
    target = root / "CONTINUITY.md"
    data = render(sections_for(root, sections))
    if len(data) > MAX_BYTES:
        raise UserError("Redacted continuity exceeds 64 KiB.")
    lock = root / ".glass-continuity.lock"
    try:
        guard = lock.open("x")
    except FileExistsError as exc:
        raise UserError("Continuity lock exists; check its owner before recovery.") from exc
    try:
        with guard:
            def check_revision():
                if is_link(target):
                    raise UserError("Continuity path is a link.")
                if target.exists():
                    current = load_continuity(root)
                    if current is None or current["revision"] != expected:
                        raise UserError("Continuity is invalid or changed; refusing replacement.")
                elif expected != "missing":
                    raise UserError("Expected continuity revision is missing.")
            check_revision()
            with tempfile.NamedTemporaryFile(dir=root, delete=False) as tmp:
                temp = Path(tmp.name)
                try:
                    tmp.write(data)
                    tmp.flush()
                    os.fsync(tmp.fileno())
                except BaseException:
                    tmp.close()
                    temp.unlink()
                    raise
            try:
                identity = temp.stat()
                check_revision()
                os.replace(temp, target)
                record = load_continuity(root)
                if (not record or record["revision"] != digest(data) or
                        not os.path.samestat(identity, target.lstat())):
                    raise UserError("Post-write continuity validation failed.")
                return record
            finally:
                temp.unlink(missing_ok=True)
    finally:
        lock.unlink()
