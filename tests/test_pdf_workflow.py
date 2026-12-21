"""Exercise the real SQLite catalogue, scanner, job queue and full-text index."""

from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from indexer import Indexer
from library import AppError, Library
from pdf_index import PDFWorker


def extracted(term):
    return {
        "pages": [
            {"number": 1, "method": "text", "text": "Tidewater elevation study"},
            {"number": 2, "method": "ocr", "text": f"North pier. {term} landing inspection."},
        ],
        "total_pages": 2, "truncated": False, "warnings": [],
    }


class PDFWorkflowTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.root = base / "Survey"
        self.root.mkdir()
        self.db = Library(base / "library")
        self.scanner = Indexer(self.db)
        self.addCleanup(self.scanner.stop)
        self.worker = PDFWorker(self.db)
        probe = patch("pdf_index.capabilities", return_value={"pdf": True, "ocr": "Test"})
        self.probe = probe.start()
        self.addCleanup(probe.stop)
        process = patch("pdf_index.process", autospec=True, return_value=extracted("Kingfisher"))
        self.process = process.start()
        self.addCleanup(process.stop)

    def upload(self, name="sheet.pdf", **metadata):
        data = b"%PDF-" + name.encode()
        return self.db.add_document(BytesIO(data), len(data), name, metadata)["id"]

    def linked(self):
        self.path = self.root / "report.PDF"
        self.path.write_bytes(b"%PDF-first")
        (self.root / "draft.dwg").write_bytes(b"drawing")
        self.sid = self.scanner.register(self.root, {})["id"]
        self.assertTrue(self.scanner.run_once())
        doc, = self.db.search_documents({"source_id": self.sid, "format": "PDF"})["items"]
        return doc["id"]

    def rescan(self):
        self.scanner.command(self.sid, "scan")
        self.assertTrue(self.scanner.run_once())

    def queue(self, **target):
        return self.worker.command({"action": "queue", "mode": "auto", **target})["queued"]

    def watch(self, scope, mode="auto"):
        self.worker.command({"action": "watch", "scope": scope, "mode": mode})

    def search(self, query, **filters):
        result = self.db.search_documents({"q": query, **filters})
        self.assertEqual(result["total"], len(result["items"]))
        return result["items"]

    def run_job(self, doc_id):
        self.assertTrue(self.worker.run_once())
        detail = self.worker.detail(doc_id)
        self.assertEqual(detail["job"]["state"], "ready")
        self.assertEqual(len(detail["pages"]), 2)

    def test_search_combines_metadata_and_page_text_and_survives_edits(self):
        doc_id = self.upload(title="Juniper parcel")
        self.upload("other.pdf", title="Juniper parcel")
        self.assertFalse(self.search("Kingfisher"))
        self.assertEqual(self.queue(document_id=doc_id), 1)
        self.run_job(doc_id)
        for term, page, method in (("Tidewater", 1, "text"), ("Kingfisher", 2, "ocr")):
            with self.subTest(term=term):
                item, = self.search(term)
                self.assertEqual(item["id"], doc_id)
                hit = item["pdf_hit"]
                self.assertEqual((hit["number"], hit["method"]), (page, method))
                self.assertIn(term.lower(), hit["snippet"].lower())
        self.assertFalse(self.search("Kingfisher", format="CAD"))
        item, = self.search("Juniper Kingfisher")
        self.assertEqual(item["id"], doc_id)
        self.db.update_document(doc_id, {"title": "Sycamore", "starred": True})
        self.assertFalse(self.search("Juniper Kingfisher"))
        edited, = self.search("Sycamore Kingfisher", starred="1")
        self.assertEqual(edited["id"], doc_id)
        self.assertFalse(self.worker.run_once())

    def test_only_current_revision_is_searchable(self):
        doc_id = self.upload()
        self.assertEqual(self.queue(document_id=doc_id), 1)
        self.run_job(doc_id)
        self.assertTrue(self.search("Kingfisher"))
        self.watch(0)
        data = b"%PDF-revised"
        self.db.add_revision(doc_id, BytesIO(data), len(data), "revised.pdf", "B")
        self.assertFalse(self.search("Kingfisher"))
        self.assertEqual(self.worker.detail(doc_id)["pages"], [])
        self.process.return_value = extracted("Osprey")
        self.run_job(doc_id)
        self.assertFalse(self.search("Kingfisher"))
        current, = self.search("Osprey")
        self.assertEqual(current["filename"], "revised.pdf")
        self.assertEqual(len(self.db.get_document(doc_id)["versions"]), 2)

    def test_upload_watch_only_queues_future_pdfs_until_switched_off(self):
        first = self.upload()
        self.watch(0)
        self.db.update_document(first, {"title": "Edited"})
        self.upload("survey.dwg")
        self.assertFalse(self.worker.run_once())
        self.assertIsNone(self.worker.detail(first)["job"])
        second = self.upload("next.PDF")
        self.run_job(second)
        self.watch(0, "off")
        self.upload("third.pdf")
        self.assertFalse(self.worker.run_once())
        self.process.assert_called_once()

    def test_linked_batch_is_opt_in_and_invalidated_on_change_without_watch(self):
        self.upload()
        doc_id = self.linked()
        self.assertFalse(self.worker.run_once())
        self.process.assert_not_called()
        self.assertEqual(self.queue(scope=self.sid, limit=25), 1)
        self.run_job(doc_id)
        self.assertEqual(self.path.read_bytes(), b"%PDF-first")
        self.assertTrue(self.search("Kingfisher", source_id=self.sid))
        self.path.write_bytes(b"%PDF-another version")
        self.rescan()
        self.assertFalse(self.search("Kingfisher"))
        self.assertEqual(self.worker.detail(doc_id)["pages"], [])
        self.assertFalse(self.worker.run_once())

    def test_source_watch_ignores_unchanged_files_and_recovers_returning_files(self):
        doc_id = self.linked()
        self.watch(self.sid)
        self.rescan()
        self.assertFalse(self.worker.run_once())
        self.path.write_bytes(b"%PDF-second revision")
        self.rescan()
        self.run_job(doc_id)
        self.rescan()
        self.assertFalse(self.worker.run_once())
        self.assertTrue(self.search("Kingfisher"))
        # Restore exactly the same size and timestamp to isolate missing-file recovery.
        original, stamp = self.path.read_bytes(), self.path.stat().st_mtime_ns
        self.path.unlink()
        self.rescan()
        self.assertFalse(self.search("Kingfisher"))
        self.assertEqual(self.worker.detail(doc_id)["pages"], [])
        self.assertFalse(self.worker.run_once())
        self.path.write_bytes(original)
        os.utime(self.path, ns=(stamp, stamp))
        self.rescan()
        self.run_job(doc_id)
        self.assertTrue(self.search("Kingfisher"))
        self.assertEqual(self.process.call_count, 2)

    def test_disabled_source_blocks_new_requests_and_previously_queued_reads(self):
        doc_id = self.linked()
        self.assertEqual(self.queue(document_id=doc_id), 1)
        self.scanner.command(self.sid, "disable")
        with self.assertRaises(AppError):
            self.queue(document_id=doc_id)
        with self.assertRaises(AppError):
            self.queue(scope=self.sid, limit=25)
        with self.assertRaises(AppError):
            self.watch(self.sid)
        self.worker.run_once()
        self.process.assert_not_called()

    def test_invalid_requests_do_not_queue_work(self):
        cad = self.upload("plan.dwg")
        self.upload()
        for options in ({"document_id": cad}, {"scope": -1}, {"scope": 0, "mode": "invalid"}):
            with self.subTest(options=options), self.assertRaises(AppError):
                self.queue(**options)
        self.assertFalse(self.worker.run_once())

    def test_limits_modes_and_current_version_guard(self):
        first = self.upload()
        self.upload("b.pdf")
        self.upload("c.pdf")
        self.assertEqual(self.queue(scope=0, limit=2), 2)
        self.assertEqual(self.queue(scope=0, limit=2), 1)
        self.assertEqual(self.queue(scope=0, limit=10), 0)
        self.assertEqual(self.queue(document_id=first), 0)
        for limit in (0, 501, "-2", False, 1.8):
            with self.assertRaises(AppError):
                self.queue(scope=0, limit=limit)
        with self.assertRaises(AppError):
            self.queue(document_id=first, version_id=999)
        self.assertEqual(self.worker.status()["counts"], {"queued": 3})

    def test_pause_schedule_and_resume_with_delay(self):
        from pdf_index import within_hours
        self.assertTrue(within_hours(20, 6, 23))
        self.assertTrue(within_hours(20, 6, 0))
        self.assertFalse(within_hours(20, 6, 6))
        self.assertFalse(within_hours(20, 6, 14))
        self.assertTrue(within_hours(9, 9, 1))
        self.assertTrue(within_hours(9, 10, 9))
        self.assertFalse(within_hours(9, 10, 10))
        self.watch(0)
        self.worker.command({"action": "pause"})
        self.upload()
        self.upload("other.pdf")
        self.assertFalse(PDFWorker(self.db).run_once())
        settings = dict(action="settings", start_hour=0, end_hour=0, delay_seconds=60)
        with self.assertRaises(AppError):
            self.worker.command({**settings, "end_hour": 24})
        self.worker.command(settings)
        self.assertFalse(self.worker.run_once())
        self.worker.command({"action": "resume"})
        self.assertTrue(self.worker.run_once())
        self.assertFalse(PDFWorker(self.db).run_once())
        self.worker.command({**settings, "delay_seconds": 0})
        self.assertTrue(self.worker.run_once())

    def test_abandoned_job_and_stale_worker_cannot_publish(self):
        first = self.upload()
        self.queue(document_id=first)
        stale = self.worker._claim()
        self.assertFalse(PDFWorker(self.db).run_once())
        with self.db.connection(write=True) as conn:
            conn.execute("UPDATE pdf_jobs SET lease_until=''")
        self.run_job(first)
        self.worker._finish(stale, extracted("Obsolete"))
        self.assertFalse(self.search("Obsolete"))
        self.queue(document_id=first)
        other = self.worker._claim()
        self.worker.command({"action": "forget", "document_id": first})
        self.worker._finish(other, extracted("Obsolete"))
        self.assertFalse(self.search("Kingfisher"))
        self.assertFalse(self.search("Obsolete"))
        self.assertIsNone(self.worker.detail(first)["job"])

    def test_failed_retry_keeps_text_and_compact_identifiers(self):
        doc = self.upload()
        self.process.return_value = extracted("03-123456 26-0188")
        self.queue(document_id=doc)
        self.run_job(doc)
        hit, = self.search("03123456 260188")
        self.assertEqual(hit["pdf_hit"]["number"], 2)
        self.process.side_effect = AppError("Password-protected.")
        self.queue(document_id=doc)
        self.assertTrue(self.worker.run_once())
        self.assertEqual(self.worker.detail(doc)["job"]["state"], "failed")
        self.assertTrue(self.search("03123456"))

    def test_replaced_link_before_and_during_read(self):
        doc = self.linked()
        self.queue(document_id=doc)
        self.path.write_bytes(b"changed")
        self.assertTrue(self.worker.run_once())
        self.process.assert_not_called()
        self.assertEqual(self.worker.detail(doc)["job"]["state"], "failed")
        self.rescan()
        self.queue(document_id=doc)

        def replace(*_):
            self.path.write_bytes(b"second change")
            return extracted("Temporary")

        self.process.side_effect = replace
        self.assertTrue(self.worker.run_once())
        self.assertEqual(self.worker.detail(doc)["job"]["state"], "failed")
        self.assertFalse(self.search("Temporary"))

    def test_partial_results_and_empty_pages(self):
        doc = self.upload()
        self.queue(document_id=doc)
        self.process.return_value = {**extracted("Wharf"), "truncated": True}
        self.assertTrue(self.worker.run_once())
        self.assertEqual(self.worker.detail(doc)["job"]["state"], "partial")
        self.assertTrue(self.search("Wharf"))
        self.queue(document_id=doc)
        self.process.return_value = {"pages": [{"number": 1, "method": "blank", "text": ""}],
                                     "total_pages": 1, "truncated": False, "warnings": []}
        self.assertTrue(self.worker.run_once())
        self.assertEqual(self.worker.detail(doc)["job"]["state"], "empty")
        self.assertFalse(self.search("Wharf"))


    def test_missing_tools_leave_jobs_queued_and_filters_find_backlog(self):
        first = self.upload()
        self.upload("survey.dwg")
        second = self.upload("next.pdf")
        self.queue(document_id=first)
        self.probe.return_value = {"pdf": False, "ocr": ""}
        self.assertFalse(self.worker.run_once())
        self.process.assert_not_called()
        self.assertTrue(self.worker.status(recent_only=True)["pending"])
        for state, expected in (("queued", first), ("unprocessed", second)):
            item, = self.search("", pdf_state=state)
            self.assertEqual(item["id"], expected)
        self.assertFalse(self.search("", pdf_state="partial"))
        with self.assertRaises(AppError):
            self.search("", pdf_state="bad")

