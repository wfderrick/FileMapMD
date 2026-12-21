"""Property review uses temporary links. It never touches real shares."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from library import AppError, Library
from matching import Matcher, decide, queue


class MatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.db = Library(self.home / "data")
        self.first = self.db.create_property({"address": "124 S Harbor Rd", "parcel_id": "03-012345",
                                              "city": "Prince Frederick", "state": "MD"})["id"]

    def add_link(self, filename="Final.dwg", prop=None):
        path = self.home / filename
        path.write_bytes(b"fixture")
        self.db.catalog_reference(path, prop)
        return self.db.search_documents({"q": path.stem})["items"][0]["id"]

    def scan(self, doc_id, path):
        with self.db.connection(write=True) as conn:
            Matcher(conn).suggest(conn, doc_id, path)
        return queue(self.db, {})["items"]

    def test_address_parcel_and_explicit_review_reindex(self):
        doc = self.add_link()
        path = r"Intake\124_South_Harbor_Road\03012345 site.dwg"
        self.assertEqual(len(self.scan(doc, path)), 1)
        item, = self.scan(doc, path)
        self.assertIn("Address", item["reason"])
        self.assertIn("Parcel", item["reason"])
        self.assertEqual(item["confidence"], "High")
        self.assertEqual(item["filename"], "Final.dwg")
        self.assertIsNone(self.db.get_document(doc)["property_id"])
        decide(self.db, doc, self.first, "accept")
        self.assertEqual(self.db.get_document(doc)["property_id"], self.first)
        self.assertEqual(self.db.search_documents({"q": "03012345 final"})["total"], 1)
        self.assertEqual(self.scan(doc, path), [])
        self.assertEqual((self.home / "Final.dwg").read_bytes(), b"fixture")

    def test_shared_address_and_persistent_dismissal(self):
        second = self.db.create_property({"address": "124 South Harbor Road", "city": "Another City"})["id"]
        doc = self.add_link()
        path = "124 S Harbor Rd/Final.dwg"
        items = self.scan(doc, path)
        self.assertEqual({i["property_id"] for i in items}, {self.first, second})
        self.assertTrue(all(i["confidence"] == "Review" for i in items))
        self.assertEqual(queue(self.db, {"page": "2", "limit": "1"})["items"][0]["property_id"], second)
        decide(self.db, doc, self.first, "dismiss")
        self.db = Library(self.home / "data")
        item, = self.scan(doc, path)
        self.assertEqual(item["property_id"], second)
        with self.assertRaises(AppError):
            decide(self.db, doc, self.first, "accept")
        self.assertIsNone(self.db.get_document(doc)["property_id"])

    def test_project_evidence_and_manual_assignment(self):
        old = self.add_link("older.dwg", self.first)
        self.db.update_document(old, {"project_number": "24-0123"})
        candidate = self.add_link()
        item, = self.scan(candidate, "archive/240123-final.dwg")
        self.assertIn("Project 24-0123", item["reason"])
        self.assertEqual(item["confidence"], "Review")
        other = self.db.create_property({"parcel_id": "999990000"})["id"]
        self.db.update_document(candidate, {"property_id": other})
        with self.assertRaises(AppError):
            decide(self.db, candidate, self.first, "accept")
        self.assertEqual(queue(self.db, {})["total"], 0)
        self.assertEqual(self.db.get_document(candidate)["property_id"], other)

    def test_word_boundaries_and_no_splicing_across_folders(self):
        doc = self.add_link()
        for path in ("124/S Harbor Rd/Final.dwg", "030123456.PDF", "9124 S Harbor Rd.dwg",
                     "Job/03/012345/Final.dwg", "124 S Harbor Court.DWG"):
            self.assertEqual(self.scan(doc, path), [], path)

    def test_stale_evidence_and_transaction_rollback(self):
        doc = self.add_link()
        self.scan(doc, "03012345.pdf")
        self.db.update_property(self.first, {"parcel_id": "03-054321"})
        self.assertEqual(queue(self.db, {})["total"], 0)
        with self.assertRaises(AppError):
            decide(self.db, doc, self.first, "accept")
        self.assertEqual(len(self.scan(doc, "03-054321.pdf")), 1)
        with patch.object(self.db, "_index", side_effect=RuntimeError("failure")):
            with self.assertRaises(RuntimeError):
                decide(self.db, doc, self.first, "accept")
        self.assertEqual(queue(self.db, {})["total"], 1)
        self.assertIsNone(self.db.get_document(doc)["property_id"])

    def test_review_hides_a_moved_project_reference(self):
        previous = self.add_link("previous.dxf", self.first)
        self.db.update_document(previous, {"project_number": "26-0224"})
        self.assertEqual(len(self.scan(self.add_link(), "Archive/260224-grade.dwg")), 1)
        self.db.update_document(previous, {"project_number": "26-0333"})
        self.assertEqual(queue(self.db, {})["total"], 0)
