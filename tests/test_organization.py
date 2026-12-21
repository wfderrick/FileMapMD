"""Integrated rules, migrations, search and property history on isolated catalogs."""
import io
import sqlite3
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import health
import indexer
import library
import matching
import organization
from pilot_engine import run_trial
from recognition import recognize


class OrganizationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.catalog = self.home / "library"
        self.folder = self.home / "Archive"
        self.folder.mkdir()

    def test_legacy_migration_can_enrich_offline(self):
        self.catalog.mkdir()
        conn = sqlite3.connect(self.catalog / "library.sqlite3")
        try:
            conn.executescript(library.SCHEMA + indexer.SCHEMA + matching.SCHEMA + """
                PRAGMA user_version=2;
                INSERT INTO properties VALUES(1,'4 Hill Rd','','MD','','ABC','','','','2026-01-01');
                INSERT INTO documents VALUES(1,1,'Edited','Other','','','','',1,'2026-01-01','2026-01-01');
                INSERT INTO versions VALUES(1,1,'21-0482 HLP Rev B.dwg','CAD','X','link',
                    'unavailable.dwg','legacy',0,128,NULL,'2026-01-01');
                INSERT INTO doc_search(rowid,body) VALUES(1,'Edited');
                INSERT INTO property_search(rowid,body) VALUES(1,'4 Hill Rd');
                INSERT INTO sources(name,root,extensions,exclude,state)
                    VALUES('Legacy','offline','[]','[]','paused');
            """)
            conn.commit()
        finally:
            conn.close()
        db = library.Library(self.catalog)
        self.assertEqual(indexer.Indexer(db).status()["items"][0]["layout"], "")
        self.assertEqual(health.summary(db)["unprocessed"], 1)
        with patch.object(Path, "open", side_effect=AssertionError("unexpected source access")):
            self.assertEqual(organization.enrich(db), 1)
            self.assertEqual(organization.enrich(db), 0)
        db = library.Library(self.catalog)
        self.assertEqual(health.summary(db)["unprocessed"], 0)
        row, = db.search_documents({"q": "hill 210482", "starred": "1"})["items"]
        self.assertEqual((row["category"], row["project_number"], row["revision"]),
                         ("House location", "21-0482", "X"))
        self.assertEqual((row["title"], row["property_id"]), ("Edited", 1))
        self.assertEqual(db.get_property(1)["subdivision"], "")

    def test_rescan_changes_only_automatic_fields_and_rechecks_suggestions(self):
        db = library.Library(self.catalog)
        lot = db.create_property({"subdivision": "Pine Ridge", "lot": "14", "section": "3", "block": "B"})
        self.assertEqual(db.search_properties({"q": "Pine Lot 14 block B"})["total"], 1)
        path = self.folder / "Pine Ridge" / "3" / "14" / "CE-412 HLOC Rev C.dwg"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"metadata fixture")
        worker = indexer.Indexer(db)
        rules = {"layout": "{subdivision}/{section}/{lot}", "project_prefix": "ce", "aliases": "hloc=House location"}
        source = worker.register(self.folder, rules)
        sid = source["id"]
        self.assertTrue(worker.run_once())
        row, = db.search_documents({"q": "Pine Lot 14 CE412", "category": "House location"})["items"]
        self.assertEqual(row["revision"], "C")
        suggestion, = matching.queue(db, {})["items"]
        self.assertEqual(suggestion["property_id"], lot["id"])
        worker.configure(sid, {"aliases": "HLOC=Boundary survey"})
        self.assertTrue(worker.run_once())
        self.assertEqual(db.get_document(row["id"])["category"], "Boundary survey")
        self.assertEqual(worker.status()["items"][0]["unchanged"], 1)
        db.update_document(row["id"], {"title": "My drawing", "project_number": "ZX-104", "revision": "",
                                       "category": "As-built"})
        worker.configure(sid, {"layout": "", "project_prefix": "", "aliases": ""})
        self.assertTrue(worker.run_once())
        doc = db.get_document(row["id"])
        self.assertEqual((doc["project_number"], doc["category"], doc["revision"], doc["title"]),
                         ("ZX-104", "As-built", "", "My drawing"))
        self.assertEqual(doc["detected"]["category"], "Other")
        self.assertEqual(db.search_documents({"q": "ZX104"})["total"], 1)
        self.assertEqual(matching.queue(db, {})["total"], 0)
        self.assertEqual(path.read_bytes(), b"metadata fixture")

    def test_short_lot_format_requires_explicit_layout_and_pilot_uses_same_rules(self):
        name = "Chesapeake Ranch Estates/14-Section-3.dwg"
        rules = {"layout": "{subdivision}"}
        self.assertEqual(recognize(name)["lot"], "")
        facts = recognize(name, rules)
        self.assertEqual((facts["subdivision"], facts["lot"], facts["section"]),
                         ("Chesapeake Ranch Estates", "14", "3"))
        (self.folder / "XYZ.dwg").touch()
        report = run_trial(self.folder, settings={"aliases": "XYZ=House location"})
        self.assertEqual(report["first"]["categories"]["House location"], 1)

    def test_current_property_history_includes_old_versions(self):
        db = library.Library(self.catalog)
        lot = db.create_property({"address": "8 Ridge Court"})["id"]
        doc = db.add_document(io.BytesIO(b"first"), 5, "26-0198 HLP Rev A.pdf", {"property_id": lot})
        updated = db.add_revision(doc["id"], io.BytesIO(b"next"), 4, "26-0198 HLP Rev B.pdf", "")
        self.assertEqual(updated["revision"], "B")
        result = organization.property_history(db, lot, {"limit": 1})
        self.assertEqual(result["stats"], {"projects": 1, "cad": 0, "documents": 1, "linked": 0})
        self.assertEqual(result["items"][0]["version_id"], updated["version_id"])
        self.assertEqual(result["total"], 2)
        old = organization.property_history(db, lot, {"limit": 1, "page": 2})["items"][0]
        self.assertEqual(old["version_id"], doc["version_id"])

    def test_review_checks_evidence_after_rescan(self):
        db = library.Library(self.catalog)
        db.create_property({"address": "4 Summit Drive", "subdivision": "Oak Park", "lot": "14"})
        path = self.folder / "Oak Park" / "14" / "4 Summit Dr.dwg"
        path.parent.mkdir(parents=True)
        path.touch()
        worker = indexer.Indexer(db)
        sid = worker.register(self.folder, {})["id"]
        worker.run_once()
        old = matching.queue(db, {})["items"]
        self.assertEqual(old[0]["confidence"], "Review")
        worker.configure(sid, {"layout": "{subdivision}/{lot}"})
        worker.run_once()
        with self.assertRaises(library.AppError):
            matching.decide_many(db, old, "accept")
        self.assertEqual(matching.queue(db, {})["items"][0]["confidence"], "High")
        self.assertEqual(db.stats()["unassigned"], 1)

