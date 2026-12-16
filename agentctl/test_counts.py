"""Read reported passes from controller command output without running a test runner."""
import re
from pathlib import PureWindowsPath


def _runner(argv):
    if not argv or not isinstance(argv, (list, tuple)) or not all(isinstance(a, str) for a in argv):
        return None
    # PureWindowsPath accepts both separators, including a Windows receipt read on Linux.
    name = PureWindowsPath(argv[0]).name.lower().removesuffix(".exe")
    if name in {"pytest", "py.test"}:
        return "pytest"
    if not re.fullmatch(r"python(?:3(?:\.[0-9]+)?)?|py", name):
        return None
    # Never search for -m inside the arguments of a script or python -c.
    args = argv[1:]
    if name == "py" and args and re.fullmatch(r"-3(?:\.[0-9]+)?", args[0]):
        args = args[1:]
    while args and args[0] in {"-I", "-B", "-E", "-s", "-S", "-u", "-O", "-OO", "-P"}:
        args = args[1:]
    if len(args) >= 2 and args[0] == "-m" and args[1] in {"pytest", "unittest"}:
        return args[1]
    return None


_NUMBER = r"(?:0|[1-9][0-9]{0,8})"
_TIME = r"[0-9]+(?:\.[0-9]+)?s"
_UNIT = re.compile(rf"^Ran ({_NUMBER}) tests? in {_TIME}$", re.MULTILINE)
_PYTEST = re.compile(rf"^(?:=+ )?(no tests ran|{_NUMBER} [a-z][a-z0-9, ]*) in {_TIME}"
                     r"(?: \([0-9]+:[0-5][0-9]:[0-5][0-9]\))?(?: =+)?$", re.MULTILINE)
_PYTEST_FIELDS = {"passed", "skipped", "xfailed", "xpassed", "deselected", "warning", "warnings", "rerun", "reruns"}


def _unittest_count(total, verdict):
    if verdict == "OK" or (total == 0 and verdict == "NO TESTS RAN"):
        return total
    if not verdict.startswith("OK (") or not verdict.endswith(")"):
        return None
    counts = {}
    for field in verdict[4:-1].split(", "):
        label, _, value = field.partition("=")
        if label not in {"skipped", "expected failures"} or label in counts or not re.fullmatch(_NUMBER, value):
            return None
        counts[label] = int(value)
    return max(0, total - sum(counts.values()))


def _pytest_count(summary):
    if summary == "no tests ran":
        return 0
    counts = {}
    for field in summary.split(", "):
        value, _, label = field.partition(" ")
        if label not in _PYTEST_FIELDS or label in counts or not re.fullmatch(_NUMBER, value):
            return None
        counts[label] = int(value)
    return counts.get("passed", 0)


def passed_tests(argv, result, stderr):
    """Return the reported pass count (possibly zero), or None for inconclusive output.

    Supply complete text streams or a parsed JSON result of exactly {"tests_passed": N}.
    The caller must independently require a successful, current, approved check.
    """
    if isinstance(result, dict):
        count = result.get("tests_passed")
        return count if len(result) == 1 and type(count) is int and count >= 0 else None
    runner = _runner(argv)
    if not runner or not isinstance(result, str) or not isinstance(stderr, str):
        return None
    if any(a in {"--collect-only", "--collectonly", "--co", "--help", "-h", "--version"} for a in argv):
        return None
    stdout, stderr = (re.sub(r"\x1b\[[0-9;]*m", "", s).replace("\r\n", "\n").rstrip() for s in (result, stderr))
    # A nested run can print another summary on either stream. Do not guess which to use.
    if sum(1 for pattern in (_UNIT, _PYTEST) for s in (stdout, stderr) for _ in pattern.finditer(s)) != 1:
        return None
    if runner == "unittest":
        summary = _UNIT.search(stderr)
        if summary:
            return _unittest_count(int(summary[1]), stderr[summary.end():].strip())
    else:
        summary = _PYTEST.search(stdout)
        if summary and summary.end() == len(stdout):
            if summary[0].startswith("=") != summary[0].endswith("="):
                return None
            return _pytest_count(summary[1])
    return None
