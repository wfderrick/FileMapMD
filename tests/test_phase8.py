from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from changes import Delta, Monitor
from indexer import Indexer, _Cancelled, _public
from library import AppError, Library
from server_ops import file_name, heartbeat, pg_environment


class ChangeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "source"
        self.root.mkdir()
        self.db = Library(self.root.parent / "database")
        self.worker = Indexer(self.db)
        self.sid = self.worker.register(self.root, dict(interval_minutes=60, exclude="private"))["id"]
        self.drawing = self.root / "Lot 92.dwg"
        self.drawing.write_bytes(b"dwg")
        self.worker.run_once()

    def delta(self):
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM sources").fetchone()
        return Delta(self.worker, _public(row), "", row["generation"])

    def test_incremental_updates_and_exclusions(self):
        private = self.root / "PRIVATE"
        private.mkdir()
        paths = [private / "hidden.pdf", self.root / ".hidden.pdf", self.root.parent / "outside.pdf",
                 self.root / "temp.dwl", self.root / "plan.pdf"]
        for p in paths:
            p.write_bytes(b"content")
        self.drawing.write_bytes(b"new drawing")
        original = self.worker.status()["items"][0]
        with patch("indexer._Scan.walk", side_effect=AssertionError):
            self.delta().apply(paths + [self.drawing])
        state = self.worker.status()["items"][0]
        self.assertEqual(state["total"], 2)
        self.assertEqual(state["next_scan_at"], original["next_scan_at"])
        with self.db.connection() as conn:
            self.assertEqual(conn.execute("SELECT size FROM versions WHERE format='CAD'").fetchone()[0], 11)
        self.drawing.unlink()
        self.delta().apply([self.drawing])
        self.assertEqual(self.worker.status()["items"][0]["missing"], 0)
        self.worker.command(self.sid, "scan")
        self.worker.run_once()
        self.assertEqual(self.worker.status()["items"][0]["missing"], 1)
        self.drawing.write_bytes(b"new drawing")
        self.delta().apply([self.drawing])
        self.assertEqual(self.worker.status()["items"][0]["missing"], 0)

    def test_pause_fences_work_and_overflow(self):
        delta = self.delta()
        self.worker.command(self.sid, "pause")
        with self.assertRaises(_Cancelled):
            delta.apply([self.drawing])
        monitor = Monitor(self.worker)
        monitor.next_sync = float("inf")
        monitor.submit(self.sid, None)
        monitor.tick()
        self.assertEqual(self.worker.status()["items"][0]["state"], "paused")
        self.worker.command(self.sid, "resume")
        self.worker.run_once()
        monitor.tick()
        self.assertEqual(self.worker.status()["items"][0]["state"], "queued")

    def test_watcher(self):
        try:
            import watchdog
        except ImportError:
            self.skipTest("Install requirements-server.txt for native file watcher tests.")
        monitor = Monitor(self.worker)
        self.addCleanup(monitor.close)
        self.assertEqual(monitor.tick()[:2], ("running", 1))
        for _ in range(2):
            (self.root / "new.dwg").write_bytes(b"file")
        deadline = time.monotonic() + 9
        while time.monotonic() < deadline:
            monitor.tick()
            if self.worker.status()["items"][0]["total"] == 2:
                return
            time.sleep(.1)
        self.fail("Native file change notification did not reach the catalog.")

    def test_heartbeat(self):
        heartbeat(self.db, "running", 1, 2)
        heartbeat(self.db, "stopped")
        with self.db.connection() as conn:
            row, = conn.execute("SELECT state,watched FROM service_health")
        self.assertEqual(tuple(row), ("stopped", 0))

    def test_backup_rejects_unsafe_names(self):
        for value in ("../plan", "x", "0"*32 + ".pdf"):
            with self.assertRaises(AppError):
                file_name(value)
        with patch.dict("os.environ", SITEFILE_POSTGRES_DSN="dbname=one user=two password=three"):
            try:
                env = pg_environment()
            except ImportError:
                self.skipTest("Install PostgreSQL tools to check env mapping.")
            self.assertEqual(env["PGDATABASE"], "one")
            self.assertNotIn("SITEFILE_POSTGRES_DSN", env)
            self.assertNotIn("FILEMAP_POSTGRES_DSN", env)
