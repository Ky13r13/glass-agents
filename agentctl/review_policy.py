"""Shared checklist for maintainability reviews of managed work."""

MAINTAINABILITY_REVIEW = (
    "Maintainability review for changed code and tests:\n"
    "- Trace the behavior from its normal entry point through the changed code and direct callers. "
    "A maintainer with only those files should be able to find the key decisions, data flow, and failure handling. "
    "Prefer plain control flow and names that explain the job.\n"
    "- Flag pass-through wrappers, duplicate paths, and speculative abstraction with a concrete cost. "
    "Prefer deletion, inlining, or an existing helper when it preserves interface behavior and safeguards. "
    "Keep meaningful boundaries, validation, and error handling.\n"
    "- Check that new or changed tests are discovered by the project's test command and catch a distinct regression. "
    "Name what each flagged test misses or duplicates. Prefer a focused test through the normal entry point. "
    "Retain tests that protect distinct behavior. Mark test discovery and results as unverified when evidence is missing.\n"
    "- For each requested change, give the file or symbol, the concrete problem, the smallest fix, "
    "and the behavior or command that would verify it. Keep feedback within the changed work."
)
