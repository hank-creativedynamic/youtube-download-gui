"""The app updater must read the candidate's report, even after exit code zero."""
from pathlib import Path
import json
import tempfile
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app_updates


class CandidateSelfTestReportTests(unittest.TestCase):
    def run_report(self, payload, exit_code=0, write_report=True):
        with tempfile.TemporaryDirectory() as temporary:
            staging = Path(temporary)
            updater = app_updates.AppUpdater("1.2.0", "owner/repository", staging)
            updater.platform_name = "Darwin"
            def run(command, **kwargs):
                if write_report:
                    report = Path(command[command.index("--self-test-report") + 1])
                    report.write_text(payload, encoding="utf-8")
                return SimpleNamespace(returncode=exit_code)
            with patch.object(app_updates.subprocess, "run", side_effect=run):
                updater._self_test(staging / "candidate.app", staging)

    def test_explicit_successful_standalone_report_is_accepted(self):
        self.run_report(json.dumps({"ok": True, "standalone": True}))

    def test_zero_exit_without_report_is_rejected(self):
        with self.assertRaises(app_updates.AppUpdateError):
            self.run_report("", write_report=False)

    def test_zero_exit_with_malformed_report_is_rejected(self):
        with self.assertRaises(app_updates.AppUpdateError):
            self.run_report("not JSON")

    def test_zero_exit_with_non_object_report_is_rejected(self):
        with self.assertRaises(app_updates.AppUpdateError):
            self.run_report("[]")

    def test_zero_exit_with_failed_report_is_rejected(self):
        with self.assertRaises(app_updates.AppUpdateError):
            self.run_report(json.dumps({"ok": False, "standalone": True}))

    def test_report_must_confirm_standalone_mode(self):
        for report in ({"ok": True}, {"ok": True, "standalone": False}):
            with self.subTest(report=report), self.assertRaises(app_updates.AppUpdateError):
                self.run_report(json.dumps(report))

    def test_numeric_or_string_truth_values_are_rejected(self):
        for report in ({"ok": 1, "standalone": True}, {"ok": True, "standalone": "true"}):
            with self.subTest(report=report), self.assertRaises(app_updates.AppUpdateError):
                self.run_report(json.dumps(report))

    def test_nonzero_exit_is_rejected_even_with_successful_report(self):
        with self.assertRaises(app_updates.AppUpdateError):
            self.run_report(json.dumps({"ok": True, "standalone": True}), exit_code=1)


if __name__ == "__main__":
    unittest.main()
