"""Read the model recorded for the Codex CLI thread started by this run."""
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re


def thread_model(thread_id, started):
    if not isinstance(thread_id, str) or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", thread_id):
        return None
    home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    day = datetime.fromisoformat(started).astimezone().date()
    # The CLI may date the rollout in UTC or local time near midnight.
    for offset in (0, -1, 1):
        folder = home / "sessions" / (day + timedelta(days=offset)).strftime("%Y/%m/%d")
        for path in folder.glob(f"rollout-*-{thread_id}.jsonl"):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                with path.open("rb") as handle:
                    handle.seek(max(0, path.stat().st_size - 2 * 1024 * 1024))
                    if handle.tell():
                        handle.readline(2 * 1024 * 1024)
                    lines = handle.read(2 * 1024 * 1024).splitlines()
            except OSError:
                continue
            for line in reversed(lines):
                if b'"turn_context"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if isinstance(entry, dict) and entry.get("type") == "turn_context":
                    payload = entry.get("payload")
                    model = payload.get("model") if isinstance(payload, dict) else None
                    if isinstance(model, str) and model.strip() and len(model) <= 200:
                        return model
    return None
