"""The integration suite only uses a disposable schema on an explicit test database."""
import io
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from library import AppError, Library, query_terms
from sitefile_postgres import PostgresLibrary, _params, _schema, _translate, migrate


class DialectTests(unittest.TestCase):
    def test_sql_uses_distinct_prefix_words_and_parameter_binding(self):
        sql, idx, table = _translate("SELECT rowid FROM doc_search WHERE rowid>? AND doc_search MATCH ?")
        self.assertEqual(idx, 1)
        self.assertIn("to_tsvector('simple', body) @@ to_tsquery('simple', %s)", sql)
        args = _params([5, query_terms("García_24-781 | & 100%")], idx, table)
        self.assertEqual(args, [5, "'garcia':* & '24':* & '781':* & '100':*"])

    def test_postgres_schema_retains_foreign_keys_and_large_integers(self):
        ddl = _schema()
        self.assertNotIn("fts5", ddl)
        self.assertNotIn("PRAGMA", ddl)
        self.assertIn("size BIGINT", ddl)
        self.assertIn("REFERENCES documents(id)", ddl)
        self.assertIn("doc_search_gin", ddl)

    def test_missing_source_fails_before_contacting_postgres(self):
        with tempfile.TemporaryDirectory() as path, patch("sitefile_postgres._driver") as driver:
            with self.assertRaises(AppError):
                migrate(path, "unused")
            driver.assert_not_called()


@unittest.skipUnless(os.environ.get("SITEFILE_TEST_POSTGRES_DSN"), "Set SITEFILE_TEST_POSTGRES_DSN for integration")
class PostgresTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.data = self.root / "library"
        self.dsn = os.environ["SITEFILE_TEST_POSTGRES_DSN"]
        self.schema = "sitefile_test_" + uuid.uuid4().hex
        self.db = PostgresLibrary(self.data, self.dsn, schema=self.schema)
        self.addCleanup(self._drop_test_schema)

    def _drop_test_schema(self):
        import psycopg
        with psycopg.connect(self.dsn) as conn:
            conn.execute(f'DROP SCHEMA "{self.schema}" CASCADE')

    def test_phase13_groups_and_reversal(self):
        from io import BytesIO
        import matching
        doc = self.db.add_document(BytesIO(b"a"),1,"plan.dxf",{})
        prop = self.db.create_property({"address":"17 Hill Street"})
        with self.db.connection(write=True) as conn:
            conn.execute("UPDATE versions SET storage='link', mtime_ns=1, location=?, source_key='13' WHERE id=?",
                         (r"\\srv\share\plan.dxf",doc["version_id"]))
        group, = matching.unassigned_groups(self.db,{})["items"]
        match = matching.assign_group(self.db,None,"folder",group["group_key"],
                                      property_id=prop["id"],preview=group["preview"])
        matching.undo_batch(self.db,match["batch"])
        self.assertIsNone(self.db.get_document(doc["id"])["property_id"])

    def load(self):
        return migrate(self.data, self.dsn, schema=self.schema)

    @patch("pdf_index.capabilities", return_value={"pdf": True, "ocr": "Test"})
    def test_pdf_queue_search_migration_and_forget(self, probe):
        from pdf_index import PDFWorker
        from tests.test_pdf_workflow import extracted
        local = Library(self.data)
        first = local.add_document(io.BytesIO(b"fake"), 4, "first.pdf", {})["id"]
        worker = PDFWorker(local)
        worker.command({"action": "queue", "scope": 0})
        with patch("pdf_index.process", return_value=extracted("Paperbark")):
            self.assertTrue(worker.run_once())
        self.assertEqual(self.load()["pdf_pages"], 2)
        worker = PDFWorker(self.db)
        hit, = self.db.search_documents({"q": "Paperbark"})["items"]
        self.assertEqual(hit["pdf_hit"]["number"], 2)
        worker.command({"action": "watch", "scope": 0, "mode": "text"})
        self.db.add_revision(first, io.BytesIO(b"rev"), 3, "rev.pdf", "B")
        self.assertEqual(self.db.search_documents({"q": "Paperbark"})["total"], 0)
        with patch("pdf_index.process", return_value=extracted("Shorebird")):
            self.assertTrue(worker.run_once())
        self.assertEqual(worker.status()["counts"], {"ready": 1})
        self.assertEqual(worker.detail(first)["job"]["mode"], "text")
        self.assertEqual(self.db.search_documents({"q": "shorebird"})["total"], 1)
        worker.command({"action": "forget", "document_id": first})
        self.assertEqual(self.db.search_documents({"q": "shorebird"})["total"], 0)

    def test_cad_inspection_and_filter(self):
        import cad_tools
        from tests.test_cad import extracted
        doc = self.db.add_document(io.BytesIO(b"demo"),4,"Trial.DWG",{})
        args = dict(document_id=doc["id"], version_id=doc["version_id"])
        with patch("cad_tools._run", return_value=extracted()):
            cad_tools.inspect(self.db,args)
        self.assertEqual(self.db.search_documents({"drawings":"1","q":"C402"})["total"],1)
        cad_tools.forget(self.db,args)
        self.assertEqual(self.db.search_documents({"q":"C402"})["total"],0)

    def test_maryland_directory_matches_postgres_catalog(self):
        from maryland import Directory
        directory = Directory(self.db, demo=True)
        pan = "99-000001"
        data = {"account": pan, "refreshed": directory.status()["refreshed"]}
        prop = directory.adopt(data)
        record, = directory.search({"account": pan})["items"]
        self.assertEqual(record["company"][0]["id"], prop["id"])
        with self.assertRaises(AppError):
            directory.adopt(data)

    def test_catalog_search_edits_revisions_and_duplicates(self):
        db = self.db
        lot = db.create_property({"address": "33 García Street", "parcel_id": "MD-4125-31"})
        doc = db.add_document(io.BytesIO(b"cad"), 3, "Site Plan.dwg", {"property_id": lot["id"]})
        db.update_document(doc["id"], {"starred": True, "project_number": "24-1007"})
        self.assertEqual(db.stats()["starred"], 1)
        self.assertEqual(db.search_documents({"q": "garc MD412 2410", "format": "cad"})["total"], 1)
        self.assertEqual(db.search_properties({"q": "33 garcia"})["total"], 1)
        db.update_property(lot["id"], {"address": "42 Test Dr"})
        self.assertEqual(db.search_documents({"q": "garcia"})["total"], 0)
        latest = db.add_revision(doc["id"], io.BytesIO(b"next"), 4, "C-2.dwg", "B")
        self.assertEqual(len(latest["versions"]), 2)
        with self.assertRaisesRegex(AppError, "Identical file"):
            db.add_document(io.BytesIO(b"cad"), 3, "Other.dwg", {"property_id": lot["id"]})
        self.assertEqual(db.search_documents({"q": "site c-2", "sort": "name"})["total"], 1)
        self.assertEqual(len(list(self.db.files.iterdir())), 2)

    def test_copy_links_managed_bytes_and_id_generation(self):
        local = Library(self.data)
        prop = local.create_property({"parcel_id": "AA-151-21"})
        doc = local.add_document(io.BytesIO(b"\x00cad"), 4, "CAD.dwg", {"property_id": prop["id"]})
        local.add_revision(doc["id"], io.BytesIO(b"latest"), 6, "Latest.dwg", "B")
        source = self.root / "Intake.pdf"
        source.write_bytes(b"linked")
        local.catalog_reference(source, prop["id"])
        count = self.load()
        self.assertEqual(count["versions"], 3)
        self.assertEqual(self.db.stats(), local.stats())
        self.assertEqual(self.db.catalog_reference(source), "unchanged")
        self.assertEqual(self.db.search_documents({"q": "intake AA151"})["total"], 1)
        stream, _ = self.db.open_version(doc["version_id"])
        with stream:
            self.assertEqual(stream.read(), b"\x00cad")
        after = self.db.add_document(io.BytesIO(b"four"), 4, "Four.csv", {})
        self.assertEqual((after["id"], after["version_id"]), (3, 4))
        self.assertEqual(self.db.create_property({"parcel_id": "New"})["id"], 2)
        with self.assertRaisesRegex(AppError, "empty database"):
            self.load()
        self.assertEqual(local.stats()["documents"], 2)
        self.assertEqual(source.read_bytes(), b"linked")

    def test_late_validation_failure_rolls_back_entire_snapshot(self):
        local = Library(self.data)
        local.create_property({"parcel_id": "AA-151-21"})
        with local.connection(write=True) as conn:
            conn.execute("DELETE FROM property_search")
        with self.assertRaisesRegex(AppError, "incomplete"):
            self.load()
        self.assertEqual(self.db.stats()["properties"], 0)
        self.assertEqual(local.stats()["properties"], 1)

    def test_executemany_and_conflict(self):
        with self.db.connection(write=True) as conn:
            conn.execute("CREATE TEMP TABLE trial (id BIGINT PRIMARY KEY, name TEXT)")
            result = conn.executemany("INSERT INTO trial VALUES (?,?) ON CONFLICT(id) DO NOTHING",
                                      [(1, "x"), (2, "y"), (1, "z")])
            self.assertEqual(result.rowcount, 2)
            rows = conn.execute("SELECT * FROM trial ORDER BY id").fetchall()
            self.assertEqual([r["name"] for r in rows], ["x", "y"])


    def test_worker_migration_and_staff_view(self):
        from indexer import Indexer
        from matching import queue, decide
        sqlite = Library(self.data)
        sqlite.create_property({"address": "83 Harbor View Rd", "parcel_id": "01-654321"})
        root = self.root / "Drawings"
        root.mkdir()
        (root / "01654321-location.dwg").write_bytes(b"fixture")
        source = Indexer(sqlite)
        sid = source.register(root, {"name": "Test"})["id"]
        source.run_once()
        self.assertEqual(self.load()["source_files"], 1)
        worker = Indexer(self.db)
        worker.command(sid, "scan")
        self.assertTrue(worker.run_once())
        self.assertEqual(worker.status()["items"][0]["unchanged"], 1)
        match, = queue(self.db, {})["items"]
        decide(self.db, match["document_id"], match["property_id"], "accept")
        sql = (Path(__file__).resolve().parents[1] / "staff" / "search-view.sql").read_text()
        with self.db.connection(write=True) as conn:
            conn.raw.execute(sql.replace("sitefile.", self.schema + "."))
            self.assertEqual(conn.execute("SELECT address FROM staff_search").fetchone()[0], "83 Harbor View Rd")
        worker.command(sid, "disable")
        with self.db.connection() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM staff_search").fetchone()[0], 0)


    def test_organization_reports_rules_history_and_review(self):
        from health import relationships, summary
        from indexer import Indexer
        from matching import queue, decide_many
        from organization import property_history
        db = self.db
        lot = db.create_property({"subdivision": "Wren Wood", "lot": "14", "section": "3"})
        folder = self.root / "Design" / "Wren Wood" / "3" / "14"
        for name in ("Draft/CE-123 HLP Rev A.dwg", "Issue/CE-123 HLP Rev B.dwg", "Old/CE-123 HLP Rev A.dwg"):
            file = folder / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"fictional")
        worker = Indexer(db)
        worker.register(self.root / "Design", {"layout": "{subdivision}/{section}/{lot}", "project_prefix": "CE"})
        self.assertTrue(worker.run_once())
        self.assertEqual(summary(db)["pending"], 3)
        self.assertEqual(queue(db, {})["total"], 3)
        decide_many(db, queue(db, {})["items"], "accept")
        self.assertEqual(summary(db)["assigned"], 3)
        self.assertEqual(property_history(db, lot["id"], {})["total"], 3)
        self.assertEqual(db.search_documents({"q": "wren 14 CE123"})["total"], 3)
        self.assertEqual(relationships(db, {"kind": "duplicate"})["items"][0]["count"], 2)
        self.assertEqual(relationships(db, {"kind": "revision"})["items"][0]["count"], 3)
        self.assertEqual(relationships(db, {"kind": "revision", "document_id": "1"})["total"], 1)

