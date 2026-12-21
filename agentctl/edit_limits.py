"""Bounds shared by model requests, controller replay and the isolated writer."""
from .common import UserError

MAX_WRITABLE_FILES = 12
MAX_STEP_EDITS = 12


def validate_edit_count(edits, writable):
    # Each file belongs to at most one writer step. Replaying accepted steps
    # together can therefore require one full step budget per writable file.
    limit = MAX_STEP_EDITS * len(writable)
    if not 1 <= len(writable) <= MAX_WRITABLE_FILES:
        raise UserError(f"Select 1–{MAX_WRITABLE_FILES} writable files.")
    if not isinstance(edits, list) or not 1 <= len(edits) <= limit:
        raise UserError(f"Expected 1–{limit} edits for the selected files.")
