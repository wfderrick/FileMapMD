"""Pilot CLI, privacy and lifecycle tests using only isolated local files."""
import contextlib
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pilot import main, PilotJobs
from library import AppError


class PilotTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.source = self.base / "source"
        self.source.mkdir()
        self.output = self.base / "report.json"
        self.enterContext(patch.dict(os.environ, SITEFILE_POSTGRES_DSN="unreachable",
                                     SITEFILE_DATA_DIR=str(self.base / "live")))

    def test_cli_folder_report_without_live_catalog(self):
        (self.source / "Private Site Plan.dwg").write_bytes(b"abc")
        code = main(["--folder", str(self.source), "--limit", "100", "--output", str(self.output)])
        self.assertEqual(code, 0)
        report = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual(report["first"]["bytes"], 3)
        self.assertEqual(report["first"]["categories"]["Site plan"], 1)
        self.assertEqual(report["repeat"]["unchanged"], 1)
        self.assertNotIn("Private", json.dumps(report))
        self.assertFalse((self.base / "live").exists())

    def test_cli_partial_empty_and_filtered_pilots(self):
        for i in range(101):
            (self.source / f"lot{i}.pdf").touch()
        for args, count, complete in (([], 100, False), (["--extensions", "dwg"], 0, True)):
            with self.subTest(args=args), contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["--folder", str(self.source), "--limit", "100", *args]), 2)
                report = json.loads(output.getvalue())
                self.assertEqual(report["first"]["scanned"], count)
                self.assertEqual(report["complete"], complete)
                self.assertIsNone(report["repeat"]["missing"] if count else report["search_ms"])

    def test_cli_refuses_unsafe_outputs_and_blank_inputs(self):
        self.output.write_bytes(b"existing")
        for args in (["--folder", ""], ["--sample", "--extensions", "pdf"],
                     ["--folder", str(self.source), "--output", str(self.output)],
                     ["--folder", str(self.source), "--output", str(self.source / "report.json")]):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                main(args)
        self.assertEqual(self.output.read_bytes(), b"existing")
        self.assertEqual(list(self.source.iterdir()), [])

    def test_only_five_reports_retained_after_failed_run(self):
        jobs = PilotJobs(self.base / "live")
        self.addCleanup(jobs.close)
        with patch("pilot.measure", side_effect=[*({"limit": i} for i in range(6)),
                                                 OSError("Private path")]):
            for _ in range(7):
                jobs.start(None, 100, {})
                jobs._thread.join(timeout=5)
                self.assertFalse(jobs._thread.is_alive())
        state = jobs.status()
        self.assertEqual(state["state"], "failed")
        self.assertNotIn("Private path", json.dumps(state))
        self.assertEqual([r["limit"] for r in state["reports"]], [5, 4, 3, 2, 1])

    @unittest.skipUnless(os.name == "nt", "Windows mapped drive test")
    def test_remote_scratch_rejected_before_creating_files(self):
        from pilot_engine import scratch_dir
        with patch("ctypes.windll.kernel32.GetDriveTypeW", return_value=4), self.assertRaises(AppError):
            scratch_dir()
