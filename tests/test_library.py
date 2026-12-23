import io
import tempfile
import unittest
from pathlib import Path

from library import AppError, Library


DRAWING = b"AC1032\x00\xff\x80\r\nfixture"


class LibraryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = Library(self.root / "library")
        self.lot = self.db.create_property({
            "address": "417 Juniper Lane", "parcel_id": "PX78504", "owner": "Hawthorne"
        })["id"]

    def upload(self, filename="foundation.dwg", data=DRAWING, **metadata):
        metadata.setdefault("property_id", self.lot)
        return self.db.add_document(io.BytesIO(data), len(data), filename, metadata)

    def matches(self, **filters):
        result = self.db.search_documents(filters)
        self.assertEqual(result["total"], len(result["items"]))
        return {item["id"] for item in result["items"]}

    def read(self, version):
        stream, info = self.db.open_version(version["id"])
        with stream:
            self.assertEqual(info["filename"], version["filename"])
            return stream.read()

    def test_property_identifiers_and_reassignment(self):
        with self.assertRaises(AppError):
            self.db.create_property({"address": "  ", "parcel_id": ""})
        new_lot = self.db.create_property({"parcel_id": "PQ90992"})["id"]
        doc = self.upload()
        self.db.update_property(self.lot, {"owner": "Waverly"})
        self.assertEqual(self.db.get_property(self.lot)["parcel_id"], "PX78504")
        self.assertEqual(self.matches(q="waverly"), {doc["id"]})
        self.assertEqual(self.matches(q="hawthorne"), set())
        self.db.update_document(doc["id"], {"property_id": new_lot})
        self.assertEqual(self.matches(q="PX78504"), set())
        self.assertEqual(self.matches(q="PQ90992"), {doc["id"]})

    def test_search_by_property_and_document_fields(self):
        doc = self.upload(title="Proposed driveway", category="Site plan",
                          project_number="CE9386", tags="zoning, setback",
                          notes="Retaining wall", doc_date="2025-04-18")
        for query in ("juniper", "PX78504", "Hawthorne", "driveway",
                      "CE9386", "setback", "foundation", "retaining"):
            with self.subTest(query=query):
                self.assertEqual(self.matches(q=query), {doc["id"]})
        self.db.update_document(doc["id"], {"tags": "easement"})
        self.assertEqual(self.matches(q="setback"), set())
        self.assertEqual(self.matches(q="easement"), {doc["id"]})
        self.assertEqual(self.db.get_document(doc["id"])["doc_date"], "2025-04-18")

    def test_filters_intersect(self):
        cad = self.upload("survey.DWG", category="Boundary survey")
        pdf = self.upload("survey.pdf", b"%PDF-fixture", category="Boundary survey")
        other = self.db.create_property({"address": "18 West Street"})
        self.upload("west.dxf", b"0\nEOF\n", property_id=other["id"], category="Site plan")
        self.db.update_document(cad["id"], {"starred": True})
        self.assertEqual(self.matches(starred="1"), {cad["id"]})
        self.assertEqual(self.matches(format="PDF"), {pdf["id"]})
        self.assertEqual(self.matches(format="CAD", property_id=str(self.lot)), {cad["id"]})
        self.assertEqual(self.matches(category="Boundary survey"), {cad["id"], pdf["id"]})
        self.assertEqual(self.matches(q="Juniper", category="Site plan"), set())
        self.assertEqual(self.matches(format="PDF", starred="1"), set())

    def test_revision_history_preserves_original_bytes_after_reopening(self):
        doc = self.upload(title="Foundation plan", revision="A")
        revised = DRAWING + b"\x00revised"
        self.db.add_revision(doc["id"], io.BytesIO(revised), len(revised), "new.dwg", "B")
        self.db = Library(self.root / "library")
        current = self.db.get_document(doc["id"])
        self.assertEqual(current["title"], "Foundation plan")
        self.assertEqual(current["filename"], "new.dwg")
        self.assertEqual(current["size"], len(revised))
        versions = current["versions"]
        self.assertEqual([v["revision"] for v in versions], ["B", "A"])
        self.assertEqual([self.read(v) for v in versions], [revised, DRAWING])
        self.assertEqual(self.matches(), {doc["id"]})

    def test_duplicate_and_short_uploads_leave_original_intact(self):
        doc = self.upload()
        self.assertEqual(doc["storage"], "copy")
        with self.assertRaises(AppError):
            self.upload("renamed.dwg")
        with self.assertRaises(AppError):
            self.db.add_document(io.BytesIO(b"short"), 10, "cut.pdf", {})
        with self.assertRaises(AppError):
            self.db.add_revision(doc["id"], io.BytesIO(b"short"), 10, "cut.dwg", "B")
        self.assertEqual(self.matches(), {doc["id"]})
        versions = self.db.get_document(doc["id"])["versions"]
        self.assertEqual(len(versions), 1)
        self.assertEqual(self.read(versions[0]), DRAWING)

    def test_traversal_filenames_are_rejected(self):
        for name in ("../outside.dwg", r"..\outside.dwg"):
            with self.subTest(name=name), self.assertRaises(AppError):
                self.upload(name)
        self.assertEqual(self.matches(), set())

    def test_linked_source_is_read_only_and_can_go_offline(self):
        source = self.root / "site_plan.dwg"
        source.write_bytes(DRAWING)
        self.assertEqual(self.db.catalog_reference(source, self.lot), "created")
        self.assertEqual(self.db.catalog_reference(source, self.lot), "unchanged")
        doc_id, = self.matches(property_id=str(self.lot))
        doc = self.db.update_document(doc_id, {"title": "Approved plan"})
        self.assertEqual(doc["storage"], "link")
        with self.assertRaises(AppError):
            self.db.add_revision(doc_id, io.BytesIO(b"change"), 6, "new.dwg", "B")
        self.assertEqual(source.read_bytes(), DRAWING)
        source.write_bytes(DRAWING + b" changed")
        self.assertEqual(self.db.catalog_reference(source), "updated")
        updated = self.db.get_document(doc_id)
        self.assertEqual(updated["title"], "Approved plan")
        self.assertEqual(updated["property_id"], self.lot)
        version = updated["versions"][0]
        self.assertEqual(self.read(version), source.read_bytes())
        source.unlink()
        with self.assertRaises(AppError):
            self.db.open_version(version["id"])
        self.assertEqual(self.matches(), {doc_id})

    def test_sqlite_tuning_and_unassigned_index(self):
        with self.db.connection() as conn:
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
            self.assertEqual(conn.execute("PRAGMA synchronous").fetchone()[0], 1)
            self.assertEqual(conn.execute("PRAGMA temp_store").fetchone()[0], 2)
            names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
            self.assertIn("documents_unassigned", names)
            self.assertIn("source_files_generation", names)


if __name__ == "__main__":
    unittest.main()
