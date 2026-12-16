"""Regression gates need a positive count on a recognized check receipt."""
import io
import sys
import unittest

from agentctl.test_counts import passed_tests


UNITTEST = [sys.executable, "-m", "unittest", "discover", "-s", "tests"]
PYTEST = ["python3", "-m", "pytest", "-q"]


class TestCounts(unittest.TestCase):
    def test_actual_unittest_output_subtracts_skips_and_expected_failures(self):
        class Cases(unittest.TestCase):
            def test_pass(self):
                pass

            @unittest.skip("not exercised")
            def test_skip(self):
                pass

            @unittest.expectedFailure
            def test_expected_failure(self):
                self.fail()

        output = io.StringIO()
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(Cases)
        unittest.TextTestRunner(stream=output, verbosity=2).run(suite)
        self.assertEqual(passed_tests(UNITTEST, "", output.getvalue()), 1)

    def test_unittest_empty_and_skipped_only(self):
        for n, verdict in [(0, "OK"), (0, "NO TESTS RAN"), (2, "OK (skipped=2)"),
                           (1, "OK (expected failures=1)")]:
            with self.subTest(verdict=verdict):
                summary = f"Ran {n} test{'s' if n != 1 else ''} in 0.003s\r\n\r\n{verdict}\r\n"
                self.assertEqual(passed_tests(UNITTEST, "", summary), 0)

    def test_pytest_normal_quiet_and_executable_names(self):
        for argv in [PYTEST, ["/bin/pytest"], [r"C:\venv\Scripts\pytest.exe"], ["py", "-3.12", "-m", "pytest"],
                     ["/usr/bin/python3.11", "-I", "-m", "pytest"], [r"C:\venv\Scripts\python.exe", "-m", "pytest"]]:
            with self.subTest(argv=argv):
                self.assertEqual(passed_tests(argv, "..s [100%]\n2 passed, 1 skipped in 0.18s\n", ""), 2)
                self.assertEqual(passed_tests(argv, "=== 1 passed, 2 warnings in 75.01s (0:01:15) ===", ""), 1)
                self.assertEqual(passed_tests(argv, "\x1b[32m3 passed\x1b[0m in 0.20s\n", ""), 3)
                self.assertEqual(passed_tests(argv, "no tests ran in 0.01s", ""), 0)
                self.assertEqual(passed_tests(argv, "1 skipped, 1 xfailed in 0.15s", ""), 0)

    def test_reject_unknown_runners_collect_only_and_command_payloads(self):
        for argv in [[], ["echo"], ["pytest-copy"], ["python", "-c", "pass", "-m", "pytest"],
                     ["python", "script.py", "-m", "pytest"], ["pytest", "--co"], PYTEST + ["--collect-only"]]:
            with self.subTest(argv=argv):
                self.assertIsNone(passed_tests(argv, "1 passed in 0.01s\n", ""))

    def test_reject_partial_duplicate_mixed_and_failed_summaries(self):
        unit = "Ran 1 test in 0.010s\n\nOK\n"
        pytest = "1 passed in 0.01s\n"
        for argv, out, err in [
            (UNITTEST, "", unit * 2), (UNITTEST, unit, ""), (UNITTEST, "", "Ran 4 tests in 0.002s"),
            (UNITTEST, "", unit.replace("OK", "FAILED (failures=1)")),
            (UNITTEST, "", unit.replace("OK", "OK (skipped=-1)")),
            (PYTEST, pytest * 2, ""), (PYTEST, pytest, unit), (PYTEST, "", pytest),
            (PYTEST, pytest + "trailing text", ""), (PYTEST, "1 passed, 1 passed in 0.01s", ""),
            (PYTEST, "=== 1 passed in 0.01s", ""), (PYTEST, "1 passed in 0.01s (:)", ""),
            (PYTEST, "0 passed", ""), (PYTEST, "1 failed, 2 passed in 0.20s", ""),
        ]:
            with self.subTest(argv=argv, out=out, err=err):
                self.assertIsNone(passed_tests(argv, out, err))

    def test_json_contract_requires_an_unambiguous_nonnegative_integer(self):
        for count in (0, 1, 3):
            self.assertEqual(passed_tests(["custom"], {"tests_passed": count}, ""), count)
        for result in [{}, {"passed": 1}, 1, None, {"tests_passed": 1, "failed": 1},
                       *({"tests_passed": value} for value in (True, False, -1, "3", 0.5, None))]:
            with self.subTest(result=result):
                self.assertIsNone(passed_tests(["custom"], result, ""))
