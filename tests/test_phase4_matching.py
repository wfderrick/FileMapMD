"""Exercise plat and project evidence and review batches using disposable links."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from indexer import Indexer
from library import AppError, Library
from matching import Matcher, decide, decide_many, queue


class Phase4MatchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        self.db = Library(self.home / "data")
        self.first = self.db.create_property({
            "address": "11 West Harbor Road", "parcel_id": "123456",
            "subdivision": "King's Landing Subdivision", "lot": "014-A",
            "block": "Blk. B", "section": "02",
        })["id"]
        self.facts = {"subdivision": "KINGS_LANDING", "lot": "14a", "block": "b", "section": "2"}
        self.doc = self.link("Final.dwg")

    def link(self, name, prop=None):
        path = self.home / name
        path.write_bytes(b"fixture")
        self.db.catalog_reference(path, prop)
        return self.db.search_documents({"q": path.stem})["items"][0]["id"]

    def scan(self, doc, facts, path="Final.dwg"):
        with self.db.connection(write=True) as conn:
            Matcher(conn).suggest(conn, doc, path, facts)
        return queue(self.db, {})["items"]

    def test_qualified_lot_and_confirmed_project_agree(self):
        old = self.link("Older.dwg", self.first)
        self.db.update_document(old, {"project_number": "CE-0123"})
        self.db.update_document(self.doc, {"project_number": "ce0123"})
        facts = {**self.facts, "project_number": "ce0123"}
        item, = self.scan(self.doc, facts)
        self.assertEqual(item["confidence"], "High")
        self.assertEqual(item["property_id"], self.first)
        self.assertEqual(item["project_number"], "ce0123")
        self.assertEqual((item["subdivision"], item["lot"], item["block"], item["section"]),
                         ("King's Landing Subdivision", "014-A", "Blk. B", "02"))
        for label in ("Subdivision", "Lot 14a", "Block b", "Section 2", "Project CE-0123"):
            self.assertIn(label, item["reason"])
        self.assertIsNone(self.db.get_document(self.doc)["property_id"])
        self.db.update_document(old, {"project_number": "17"})
        self.assertEqual(queue(self.db, {})["total"], 0)
        self.assertEqual(self.scan(self.doc, {"project_number": "ce0123"}), [])
        self.assertEqual(self.scan(self.doc, {}, "17.dwg"), [])
        item, = self.scan(self.doc, {"project_number": "17"})
        self.assertEqual(item["confidence"], "Review")

    def test_incomplete_or_incompatible_plats_never_match_alone(self):
        for facts in ({"lot": "14A"}, {"subdivision": "Kings Landing"},
                      {**self.facts, "section": "3"}, {**self.facts, "block": "C"},
                      {**self.facts, "lot": "14"}, {**self.facts, "subdivision": "Kings"}):
            self.assertEqual(self.scan(self.doc, facts), [], facts)
        # Even a lot number identical to a known parcel cannot identify the property.
        self.assertEqual(self.scan(self.doc, {"lot": "123456"}, "Lot #123456.dwg"), [])
        item, = self.scan(self.doc, {**self.facts, "section": "3"}, "123456.dwg")
        self.assertEqual(item["confidence"], "Review")
        self.assertIn("Conflicting", item["reason"])

    def test_ambiguous_lots_and_conflicting_addresses_are_flagged(self):
        second = self.db.create_property({"address": "24 Park St", "subdivision": "Kings Landing",
                                          "lot": "14A", "block": "C", "section": "2"})["id"]
        facts = {"subdivision": "Kings Landing", "lot": "14A"}
        for data, path in ((facts, "Final.dwg"), (self.facts, "24 Park Street/Final.dwg")):
            items = self.scan(self.doc, data, path)
            self.assertEqual({item["property_id"] for item in items}, {self.first, second})
            self.assertTrue(all(i["confidence"] == "Review" and "Multiple" in i["reason"] for i in items))
        # Losing the address clue must remove the other property's old suggestion.
        item, = self.scan(self.doc, self.facts)
        self.assertEqual(item["property_id"], self.first)
        self.assertEqual(self.scan(self.doc, {}), [])
        self.scan(self.doc, self.facts)
        decide(self.db, self.doc, self.first, "dismiss")
        self.scan(self.doc, {})
        self.assertEqual(self.scan(self.doc, self.facts), [])

    def test_batch_rejects_invalid_or_conflicting_selections(self):
        self.db.create_property({"address": "11 W Harbor Rd"})
        items = self.scan(self.doc, {}, "11 W Harbor Rd.dwg")
        self.assertEqual(len(items), 2)
        for invalid in (None, {}, [], [None], [{}], items, [items[0], items[0]],
                        [{"document_id": i, "property_id": self.first} for i in range(1, 102)]):
            with self.assertRaises(AppError) as error:
                decide_many(self.db, invalid, "accept")
            self.assertEqual(error.exception.status, 400)
        with self.assertRaises(AppError):
            decide_many(self.db, items, "delete")
        result = decide_many(self.db, items, "dismiss")
        self.assertEqual((result["count"], result["decision"]), (2, "dismissed"))
        self.assertEqual(self.scan(self.doc, {}, "11 W Harbor Rd.dwg"), [])
        self.assertIsNone(self.db.get_document(self.doc)["property_id"])

    def test_stale_batch_and_late_failure_roll_back_assignments_and_search(self):
        other = self.link("Other.dwg")
        self.scan(self.doc, self.facts)
        items = self.scan(other, self.facts)
        self.assertEqual(len(items), 2)
        self.scan(other, {})
        for action in ("accept", "dismiss"):
            with self.assertRaises(AppError) as error:
                decide_many(self.db, items, action)
            self.assertEqual(error.exception.status, 409)
            self.assertEqual(queue(self.db, {})["total"], 1)
        self.scan(other, self.facts)
        index = self.db._index

        def fail_last(conn, doc):
            index(conn, doc)
            if doc == other:
                raise RuntimeError("index failed")

        with patch.object(self.db, "_index", side_effect=fail_last):
            with self.assertRaises(RuntimeError):
                decide_many(self.db, items, "accept")
        self.assertEqual(queue(self.db, {})["total"], 2)
        self.assertEqual(self.db.search_documents({"q": "Harbor"})["total"], 0)
        result = decide_many(self.db, items, "accept")
        self.assertEqual((result["count"], result["decision"]), (2, "accepted"))
        self.assertEqual(queue(self.db, {})["total"], 0)
        self.assertEqual(self.db.search_documents({"q": "Harbor"})["total"], 2)
        for doc in (self.doc, other):
            self.assertEqual(self.db.get_document(doc)["property_id"], self.first)

    def test_full_page_of_scanned_links_rechecks_source_state(self):
        root = self.home / "Drawings"
        folder = root / "Kings Landing" / "14A"
        folder.mkdir(parents=True)
        for number in range(100):
            (folder / f"Plan-{number}.dwg").write_bytes(b"fixture")
        worker = Indexer(self.db)
        source = worker.register(root, {"layout": "{subdivision}/{lot}"})
        self.assertTrue(worker.run_once())
        items = queue(self.db, {"limit": "100"})["items"]
        self.assertEqual(len(items), 100)
        worker.command(source["id"], "disable")
        with self.assertRaises(AppError) as error:
            decide_many(self.db, items, "accept")
        self.assertEqual(error.exception.status, 409)
        worker.command(source["id"], "enable")
        self.assertEqual(decide_many(self.db, items, "accept")["count"], 100)
        self.assertEqual(self.db.get_property(self.first)["document_count"], 100)
        self.assertEqual(queue(self.db, {})["total"], 0)
