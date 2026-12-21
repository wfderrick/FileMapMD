"""Exercise persistent share scans against temporary project trees and real SQLite."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

import indexer
from indexer import Indexer
from library import AppError, Library
import matching


class IndexerTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.db = Library(base / "library")
        self.root = base / "Survey"
        self.root.mkdir()
        self.worker = Indexer(self.db)
        self.addCleanup(self.worker.stop)

    def file(self, name):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture")
        return path

    def status(self):
        return self.worker.status()["items"][0]

    def rescan(self, sid):
        self.worker.command(sid, "scan")
        self.assertTrue(self.worker.run_once())
        return self.status()

    def test_source_rules_and_independent_filters(self):
        self.file("Current/site plan.DWG")
        self.file("Current/details.pdf")
        self.file("Current/~$lock.dwg")
        self.file("Current/Superseded/old.dwg")
        other = self.root.parent / "Permits"
        other.mkdir()
        (other / "review.PDF").write_bytes(b"approved")
        first = self.worker.register(self.root, {"extensions": ".dwg,DWG", "exclude": "superseded"})
        second = self.worker.register(other, {"extensions": ["pdf"]})
        self.assertTrue(self.worker.run_once())
        self.assertTrue(self.worker.run_once())
        self.assertFalse(self.worker.run_once())
        self.assertEqual(self.db.stats()["documents"], 2)
        for source, name in ((first, "site plan.DWG"), (second, "review.PDF")):
            result = self.db.search_documents({"source_id": source["id"]})
            self.assertEqual([d["filename"] for d in result["items"]], [name])
        self.worker.configure(first["id"], {"extensions": "pdf"})
        self.assertTrue(self.worker.run_once())
        self.assertEqual(self.status()["created"], 1)
        self.assertEqual(self.status()["missing"], 0)
        self.assertEqual(self.db.stats()["documents"], 3)

    def test_overlaps_bad_rules_and_root_changes_rejected(self):
        child = self.root / "Drawings"
        child.mkdir()
        sid = self.worker.register(self.root, {})["id"]
        for folder in (child, self.root, self.root.parent, self.db.data_dir):
            with self.subTest(folder=folder), self.assertRaises(AppError):
                self.worker.register(folder, {})
        for invalid in ({"root": str(child)}, {"extensions": ["*.dwg"]},
                        {"exclude": "../outside"}, {"interval_minutes": -1}, {"throttle_ms": 10001}):
            with self.subTest(settings=invalid), self.assertRaises(AppError):
                self.worker.configure(sid, invalid)
        self.assertEqual(self.status()["root"], str(self.root))

    def test_changes_missing_recovery_and_existing_links(self):
        drawing = self.file("One.dwg")
        self.db.catalog_reference(drawing)
        doc_id = self.db.search_documents({})["items"][0]["id"]
        self.db.update_document(doc_id, {"title": "Manual title"})
        sid = self.worker.register(self.root, {})["id"]
        self.assertTrue(self.worker.run_once())
        self.assertEqual(self.status()["unchanged"], 1)
        self.assertEqual(self.status()["total"], 1)
        drawing.write_bytes(b"different bytes")
        self.assertEqual(self.rescan(sid)["updated"], 1)
        drawing.unlink()
        self.assertEqual(self.rescan(sid)["missing"], 1)
        self.assertEqual(self.rescan(sid)["missing"], 1)
        self.assertEqual(self.db.search_documents({"missing": "1"})["items"][0]["id"], doc_id)
        self.file("One.dwg")
        self.assertEqual(self.rescan(sid)["missing"], 0)
        self.assertEqual(self.db.stats()["documents"], 1)
        self.assertEqual(self.db.get_document(doc_id)["title"], "Manual title")
        self.assertEqual(drawing.read_bytes(), b"fixture")

    def test_partial_or_offline_walk_never_marks_files_missing(self):
        drawing = self.file("Restricted/plat.dwg")
        sid = self.worker.register(self.root, {})["id"]
        self.worker.run_once()
        scandir = os.scandir

        def restricted(path):
            if Path(path) == drawing.parent:
                raise PermissionError("No access")
            return scandir(path)

        with patch("indexer.os.scandir", side_effect=restricted):
            report = self.rescan(sid)
        self.assertEqual(report["state"], "error")
        self.assertGreater(report["errors"], 0)
        self.assertEqual(report["missing"], 0)
        unavailable = self.root.rename(self.root.with_name("Disconnected"))
        report = self.rescan(sid)
        self.assertEqual(report["state"], "offline")
        self.assertGreater(report["next_scan_at"], report["finished_at"])
        self.assertEqual(report["missing"], 0)
        unavailable.rename(self.root)
        self.assertEqual(self.rescan(sid)["unchanged"], 1)

    def test_repeat_schedule_pause_disable_and_enable(self):
        sid = self.worker.register(self.root, {"interval_minutes": 30})["id"]
        self.worker.run_once()
        self.assertGreater(self.status()["next_scan_at"], self.status()["finished_at"])
        self.assertFalse(self.worker.run_once())
        self.file("extra.csv")
        with self.db.connection(write=True) as conn:
            conn.execute("UPDATE sources SET next_scan_at='2000-01-01' WHERE id=?", (sid,))
        self.assertTrue(self.worker.run_once())
        self.assertEqual(self.status()["created"], 1)
        self.worker.command(sid, "disable")
        self.assertFalse(self.worker.run_once())
        with self.assertRaises(AppError):
            self.worker.command(sid, "scan")
        self.worker.command(sid, "enable")
        self.worker.command(sid, "pause")
        self.assertFalse(self.worker.run_once())
        self.worker.command(sid, "resume")
        self.assertTrue(self.worker.run_once())
        self.assertEqual(self.status()["unchanged"], 1)

    def test_second_worker_cannot_steal_live_scan_and_pause_fences_writer(self):
        self.file("Plan.dwg")
        sid = self.worker.register(self.root, {})["id"]
        second = Indexer(Library(self.db.data_dir))
        entered, proceed = Event(), Event()
        original = indexer._Scan.run

        def blocked(scan):
            entered.set()
            if not proceed.wait(10):
                raise RuntimeError("timed out waiting for another worker")
            original(scan)

        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(indexer._Scan, "run", blocked):
            task = pool.submit(self.worker.run_once)
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.status()["state"], "running")
                self.assertFalse(second.run_once())
                second.command(sid, "pause")
            finally:
                proceed.set()
            self.assertTrue(task.result(timeout=5))
        self.assertEqual(self.status()["state"], "paused")
        self.assertEqual(self.db.stats()["documents"], 0)
        second.command(sid, "resume")
        self.assertTrue(second.run_once())
        self.assertEqual(self.status()["created"], 1)

    def test_stale_worker_recovery_replays_committed_batches(self):
        for i in range(5):
            self.file(f"{i}.dxf")
        sid = self.worker.register(self.root, {})["id"]
        original = indexer._Scan.flush

        def stop_after_commit(scan):
            original(scan)
            if self.status()["scanned"]:
                self.worker.command(sid, "pause")

        with patch.object(indexer, "BATCH_SIZE", 2), patch.object(indexer._Scan, "flush", stop_after_commit):
            self.worker.run_once()
        self.assertEqual(self.status()["state"], "paused")
        count = self.db.stats()["documents"]
        self.assertTrue(0 < count < 5)
        # Simulate an interrupted worker with an expired claim.
        with self.db.connection(write=True) as conn:
            conn.execute("""UPDATE sources SET state='running',owner='abandoned',
                         lease_until='2000-01-01' WHERE id=?""", (sid,))
        self.assertTrue(Indexer(self.db).run_once())
        self.assertEqual(self.status()["unchanged"], count)
        self.assertEqual(self.status()["total"], 5)
        self.assertEqual(self.db.stats()["documents"], 5)

    def test_suggestions_on_rescan_wait_for_review_and_survive_replay(self):
        drawing = self.file("Parcel 03-123456/21 Spruce Road/site.dwg")
        sid = self.worker.register(self.root, {})["id"]
        self.worker.run_once()
        self.assertEqual(matching.queue(self.db, {})["total"], 0)
        prop = self.db.create_property({"address": "21 Spruce Rd", "parcel_id": "03-123456"})
        self.rescan(sid)
        self.rescan(sid)
        entry, = matching.queue(self.db, {})["items"]
        self.assertIn("Address", entry["reason"])
        self.assertIn("Parcel", entry["reason"])
        self.assertEqual(entry["property_id"], prop["id"])
        self.assertEqual(self.db.stats()["unassigned"], 1)
        drawing.unlink()
        self.rescan(sid)
        self.assertEqual(matching.queue(self.db, {})["total"], 0)
        drawing.write_bytes(b"restored")
        self.rescan(sid)
        matching.decide(self.db, entry["document_id"], prop["id"], "accept")
        self.rescan(sid)
        self.assertEqual(matching.queue(self.db, {})["total"], 0)
        self.assertEqual(self.db.stats()["unassigned"], 0)
