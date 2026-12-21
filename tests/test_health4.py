"""Coverage and relationship reports are derived from current catalog metadata."""
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from health import relationships, summary
from indexer import Indexer
from library import AppError, Library


class HealthTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.db = Library(self.home / "catalog")
        self.prop = self.db.create_property({"address": "48 Ridge Lane"})["id"]

    def link(self, name, payload=b"abc", prop=None):
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        with self.db.connection(write=True) as conn:
            return self.db.index_file(conn, path, path.stat(), prop)[2]

    def copy(self, name, payload, **meta):
        return self.db.add_document(io.BytesIO(payload), len(payload), name, meta)["id"]

    def test_only_current_stored_copies_with_matching_digest(self):
        first = self.copy("Alpha.pdf", b"abc", property_id=self.prop)
        second = self.copy("Beta.pdf", b"abc")
        self.copy("Alpha.pdf", b"xyz")
        group, = relationships(self.db, {"document_id": second})["items"]
        self.assertTrue(group["verified"])
        self.assertIn("SHA-256", group["evidence"])
        self.assertEqual({d["id"] for d in group["documents"]}, {first, second})
        self.assertEqual({d["source_path"] for d in group["documents"]}, {""})
        self.db.add_revision(first, io.BytesIO(b"new"), 3, "New.pdf", "C")
        self.assertEqual(relationships(self.db, {})["total"], 0)
        self.assertEqual(summary(self.db)["total"], 3)

    def test_links_compare_name_and_size_only_and_paginate_groups(self):
        first = self.link("one/Plan.DWG")
        second = self.link("two/plan.dwg", b"xyz")
        self.link("three/plan.dwg", b"more")
        self.link("four/other.dwg")
        self.link("five/other.dwg")
        self.copy("Other.dwg", b"abc")
        with patch("pathlib.Path.open", side_effect=AssertionError("source read")):
            data = relationships(self.db, {"limit": "1"})
            group, = data["items"]
            self.assertEqual(data["total"], 2)
            self.assertFalse(group["verified"])
            self.assertEqual({d["id"] for d in group["documents"]}, {first, second})
            self.assertEqual(len({d["source_path"] for d in group["documents"]}), 2)
            group, = relationships(self.db, {"limit": 1, "page": 2})["items"]
            self.assertEqual(group["label"], "other.dwg")
            empty = relationships(self.db, {"limit": 1, "page": 3})
            self.assertEqual((empty["total"], empty["items"]), (2, []))
        self.assertEqual((self.home / "two/plan.dwg").read_bytes(), b"xyz")

    def test_revisions_need_distinct_labels_same_extension_and_context(self):
        base = self.link("one/Survey.dwg")
        rev = self.link("one/Survey Rev A.dwg")
        self.link("two/Survey Rev B.dwg")
        self.link("one/Survey Rev C.dxf")
        self.link("one/Survey Rev D.dwg", prop=self.prop)
        orphan = self.copy("Survey Rev E.dwg", b"one")
        self.copy("Survey Rev F.dwg", b"two")
        params = {"kind": "revision"}
        group, = relationships(self.db, params)["items"]
        self.assertFalse(group["verified"])
        self.assertEqual({d["id"] for d in group["documents"]}, {base, rev})
        self.assertEqual(relationships(self.db, dict(params, document_id=orphan))["total"], 0)
        self.db.update_document(rev, {"revision": ""})
        self.assertEqual(relationships(self.db, params)["total"], 0)
        self.db.update_document(orphan, {"property_id": self.prop})
        self.assertEqual(relationships(self.db, dict(params, document_id=orphan))["total"], 1)
        self.db.update_document(orphan, {"project_number": "A-11"})
        self.assertEqual(relationships(self.db, params)["total"], 0)

    def test_summary_deduplicates_pending_and_excludes_missing_disabled(self):
        worker = Indexer(self.db)
        self.db.create_property({"address": "48 Ridge Lane", "city": "Elsewhere"})
        self.link("one/48 Ridge Lane/Mystery.pdf")
        self.link("two/48 Ridge Lane/Mystery.pdf")
        first = worker.register(self.home / "one", {"name": "Intake"})["id"]
        second = worker.register(self.home / "two", {"name": "Archive"})["id"]
        self.assertTrue(worker.run_once())
        self.assertTrue(worker.run_once())
        self.copy("Site plan.dwg", b"cad", property_id=self.prop)
        data = summary(self.db)
        self.assertEqual((data["total"], data["assigned"], data["unassigned"]), (3, 1, 2))
        self.assertEqual((data["classified"], data["other"], data["pending"]), (1, 2, 2))
        self.assertEqual(relationships(self.db, {})["total"], 1)
        worker.command(second, "disable")
        self.assertEqual(relationships(self.db, {})["total"], 0)
        self.assertEqual(summary(self.db)["pending"], 1)
        (self.home / "one/48 Ridge Lane/Mystery.pdf").unlink()
        worker.command(first, "scan")
        self.assertTrue(worker.run_once())
        self.assertEqual(summary(self.db)["total"], 1)
        worker.command(second, "enable")
        data = summary(self.db)
        self.assertEqual((data["total"], data["missing"], data["pending"]), (2, 1, 1))
        self.assertEqual([s["missing"] for s in data["sources"] if s["source_id"] == first], [1])
        self.assertEqual(relationships(self.db, {})["total"], 0)

    def test_large_groups_and_validation(self):
        for i in range(35):
            last = self.link(f"{i}/Drawing.dwg")
        group, = relationships(self.db, {"document_id": last})["items"]
        self.assertTrue(group["truncated"])
        self.assertEqual(group["count"], 35)
        self.assertLess(len(group["documents"]), 35)
        self.assertEqual(group["documents"][0]["id"], last)
        for params in ({"kind": "wrong"}, {"limit": "0"}, {"page": "10000001"}, {"document_id": "-1"}):
            with self.assertRaises(AppError):
                relationships(self.db, params)
