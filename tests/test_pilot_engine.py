"""Source pilot fixtures. Exercise real SQLite with an isolated scratch directory."""
import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from library import AppError, CATEGORIES, Library
from pilot_engine import TrialCancelled, run_trial


class PilotEngineTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.root = base / "Confidential"
        self.scratch = base / "scratch"
        self.root.mkdir()
        self.scratch.mkdir()
        for change in (
            patch("pilot_engine.scratch_dir", return_value=self.scratch),
            patch.dict(os.environ, SITEFILE_POSTGRES_DSN="never-connect",
                       SITEFILE_DATA_DIR=str(self.root / "live")),
        ):
            change.start()
            self.addCleanup(change.stop)

    def file(self, name, data=b"xyz"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_metadata_only_disposable_and_anonymous(self):
        for name in ("A/Private.DWG", "B/private.dwg", "report.pdf", "picture.jpg",
                     "live/doc.pdf", "drawing.dwl", "~$report.pdf", ".hidden/doc.pdf",
                     "node_modules/doc.pdf", "other.exe"):
            self.file(name)
        events = []
        before = {p: p.stat().st_mtime_ns for p in self.root.rglob("*")}
        with (patch.object(Path, "open", side_effect=AssertionError("opened file")),
              patch("builtins.open", side_effect=AssertionError("opened file"))):
            report = run_trial(self.root, progress=events.append)
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in self.root.rglob("*")})
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertEqual({event["stage"] for event in events}, {"first", "repeat", "search"})
        output = json.dumps([report, events]).lower()
        for secret in ("private", "confidential", "never-connect", "report.pdf"):
            self.assertNotIn(secret, output)
        self.assertTrue(report["complete"])
        self.assertGreater(report["catalog_bytes"], 0)
        self.assertEqual(report["search_runs"], 5)
        self.assertGreaterEqual(report["search_ms"], 0)
        self.assertEqual(report["first"]["created"], 4)
        self.assertEqual(report["repeat"]["unchanged"], 4)
        self.assertEqual(report["repeat"]["missing"], 0)
        for stage in ("first", "repeat"):
            counts = report[stage]
            self.assertEqual(counts["formats"], {"CAD": 2, "PDF": 1, "Other": 1})
            self.assertEqual(counts["categories"], {**dict.fromkeys(CATEGORIES, 0), "Report": 1, "Other": 3})
            self.assertEqual((counts["bytes"], counts["duplicate_names"]), (12, 1))
            self.assertEqual((counts["folders"], counts["skipped"], counts["errors"]), (3, 6, 0))

    def test_changes_and_disappearances_use_full_paths(self):
        one = self.file("A/sheet.dwg")
        two = self.file("B/sheet.dwg")
        self.file("C/sheet.dwg")

        def change(event):
            if event["stage"] == "repeat" and one.exists():
                one.unlink()
                two.write_bytes(b"changed")
                self.file("D/sheet.dwg")

        report = run_trial(self.root, progress=change)
        self.assertTrue(report["complete"])
        self.assertIsNone(report["first"]["missing"])
        for count in ("created", "updated", "unchanged", "missing"):
            self.assertEqual(report["repeat"][count], 1)

    def test_filters_and_empty_search(self):
        self.file("Archive/old.custom")
        self.file("new.custom")
        self.file("scan.pdf")
        self.file("lock.dwl2")
        settings = dict(extensions=".CUSTOM, dwl2", exclude=["archive"])
        report = run_trial(self.root, settings=settings)
        self.assertEqual(report["first"]["scanned"], 1)
        report = run_trial(self.root, settings={"extensions": "dwg"})
        self.assertEqual(report["search_runs"], 0)
        self.assertIsNone(report["search_ms"])

    def test_scan_limits_and_exact_fit(self):
        for n in range(100):
            self.file(f"tree/{n}.dwg")
        self.assertTrue(run_trial(self.root, limit=100)["complete"])
        self.file("tree/extra.dwg")
        report = run_trial(self.root, limit=100)
        self.assertFalse(report["complete"])
        for stage in ("first", "repeat"):
            self.assertEqual(report[stage]["scanned"], 100)
            self.assertEqual(report[stage]["reason"], "file_limit")
            self.assertIsNone(report[stage]["missing"])
        for cap, reason in (("MAX_ENTRIES", "entry_limit"), ("MAX_DEPTH", "depth_limit"),
                            ("MAX_FOLDERS", "folder_limit"), ("MAX_SECONDS", "time_limit")):
            with self.subTest(cap=cap), patch("pilot_engine." + cap, 0):
                report = run_trial(self.root)
                self.assertEqual(report["first"]["reason"], reason)
                self.assertTrue(report["first"]["truncated"])
                self.assertIsNone(report["repeat"]["missing"])

    def test_interrupted_read_cannot_imply_missing(self):
        hidden = self.file("inaccessible/secret.dwg")
        self.file("ok.pdf")
        scandir = os.scandir
        denied = False

        def progress(event):
            nonlocal denied
            denied = event["stage"] == "repeat"

        def read(folder):
            if denied and folder == hidden.parent:
                raise PermissionError(str(hidden))
            return scandir(folder)

        with patch("os.scandir", read):
            report = run_trial(self.root, progress=progress)
        self.assertFalse(report["complete"])
        self.assertEqual(report["repeat"]["errors"], 1)
        self.assertEqual(report["repeat"]["unchanged"], 1)
        self.assertIsNone(report["repeat"]["missing"])
        self.assertNotIn("secret", json.dumps(report))

    def test_links_are_skipped(self):
        actual = self.file("real/file.pdf")
        link = self.root / "shortcut"
        try:
            link.symlink_to(actual.parent, target_is_directory=True)
            (self.root / "copy.pdf").symlink_to(actual)
        except (OSError, NotImplementedError):
            self.skipTest("Symlink creation unavailable")
        report = run_trial(self.root)
        self.assertEqual(report["first"]["scanned"], 1)
        self.assertEqual(report["first"]["skipped"], 2)
        with self.assertRaises(AppError):
            run_trial(link)

    def test_reparse_entries_are_rejected_without_following(self):
        # Exercise both branches even on Windows hosts without symlink privileges.
        folder, file = Mock(), Mock()
        for entry, name, is_dir in ((folder, "junction", True), (file, "link.pdf", False)):
            entry.name, entry.path = name, str(self.root / name)
            entry.is_dir.return_value = is_dir
            entry.stat.return_value = os.stat_result((stat.S_IFLNK,) + (0,) * 9)
        scandir = os.scandir

        def read(path):
            if path == self.root:
                from contextlib import nullcontext
                return nullcontext([folder, file])
            return scandir(path)

        with patch("os.scandir", read):
            report = run_trial(self.root)
        self.assertTrue(report["complete"])
        self.assertEqual(report["first"]["skipped"], 2)
        self.assertEqual(report["first"]["scanned"], 0)
        for entry in (folder, file):
            entry.stat.assert_called_with(follow_symlinks=False)

    def test_cancellation_and_database_failure_always_clean_up(self):
        self.file("sub/file.dwg")
        events = []
        with self.assertRaises(TrialCancelled):
            run_trial(self.root, progress=events.append,
                      cancelled=lambda: bool(events and events[-1]["stage"] == "repeat"))
        self.assertEqual(list(self.scratch.iterdir()), [])
        with (patch.object(Library, "index_file", side_effect=OSError("Secret")),
              self.assertRaises(AppError) as failure):
            run_trial(self.root)
        self.assertNotIn("Secret", str(failure.exception))
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_scrub_registration_and_search_exceptions(self):
        self.file("secret.dwg")
        for method in ("Indexer.register", "Library.search_documents"):
            with (self.subTest(method=method),
                  patch("pilot_engine." + method, side_effect=AppError("Secret")),
                  self.assertRaises(AppError) as failure):
                run_trial(self.root)
            self.assertNotIn("Secret", str(failure.exception))
            self.assertEqual(list(self.scratch.iterdir()), [])

    def test_reject_bad_input_or_unsafe_roots(self):
        for size in (99, 10001, False, "1000", 100.0):
            with self.subTest(size=size), self.assertRaises(AppError):
                run_trial(self.root, limit=size)
        with self.assertRaises(AppError):
            run_trial(self.root, settings={"exclude": "../data"})
        for path in (self.root / "missing", self.file("file.pdf"), self.root.parent):
            with self.subTest(path=path), self.assertRaises(AppError):
                run_trial(path)
        with self.assertRaises(AppError):
            run_trial(self.root, skip_dir=self.root)
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_out_of_range_timestamp_is_counted_and_does_not_stop_scan(self):
        bad = Mock(name="old")
        bad.name = "legacy.pdf"
        bad.path = str(self.root / bad.name)
        bad.is_dir.return_value = False
        bad.stat.return_value = Mock(st_mode=stat.S_IFREG, st_size=25, st_mtime_ns=-(2**64),
                                     st_reparse_tag=0)
        self.file("current.dwg")
        scandir = os.scandir

        def read(path):
            if path == self.root:
                from contextlib import nullcontext
                with scandir(path) as entries:
                    return nullcontext([bad, *entries])
            return scandir(path)

        with patch("os.scandir", read):
            report = run_trial(self.root)
        self.assertFalse(report["complete"])
        self.assertEqual(report["first"]["errors"], 1)
        self.assertEqual(report["first"]["created"], 1)
        self.assertEqual(report["repeat"]["unchanged"], 1)
