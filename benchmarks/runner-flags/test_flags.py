"""Held-out command cases. The six existing regression tests run alongside these."""
import unittest
from agentctl.test_counts import passed_tests


class Flags(unittest.TestCase):
    def test_recognized(self):
        cases = [
            ["python3", "-W", "ignore", "-X", "dev"],
            ["python3", "-X", "dev"],
            ["python", "-W", "error::DeprecationWarning"],
            ["python3.11", "-Wignore"],
            ["python", "-Xdev"],
            ["python", "-B", "-X", "utf8", "-W", "default", "-I"],
            ["python3", "-Wignore", "-W", "default", "-Xdev"],
            [r"C:\Python\python.exe", "-X", "utf8=1"],
            ["py", "-3.11", "-Wdefault"],
        ]
        for command in cases:
            with self.subTest(command=command):
                self.assertEqual(passed_tests(command + ["-m", "unittest"], "",
                                               "Ran 6 tests in 0.003s\n\nOK\n"), 6)
        self.assertEqual(passed_tests(["python", "-X", "dev", "-m", "pytest"], "2 passed in 0.05s", ""), 2)

    def test_rejected(self):
        for prefix in [["-W"], ["-X"], ["-Xdev", "script.py"], ["-W", "ignore", "-c", "pass"],
                       ["-X", "dev", "--"], ["--bogus"], ["script.py", "-Wignore"],
                       ["-Wignore", "-m", "other"], ["-Xdev", "-c", "print(1)"]]:
            with self.subTest(prefix=prefix):
                self.assertIsNone(passed_tests(["python3", *prefix, "-m", "pytest"], "2 passed in 0.05s", ""))
