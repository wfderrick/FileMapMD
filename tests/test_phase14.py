"""Phase 14 regression tests: data integrity (14A), scalability (14B), workflows (14C), ops (14D)."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import json
import sqlite3
import zlib

import ajera
import cad_tools
import health
from library import AppError, Library
import maryland as md
import matching


def _add_linked(db, path: str, filename: str, *, project="", category="Other", doc_date="", property_id=None, source_id=None):
    doc = db.add_document(
        BytesIO(f"{filename}:{project}".encode()), len(f"{filename}:{project}".encode()),
        filename, {"category": category, "project_number": project, "doc_date": doc_date},
    )
    with db.connection(write=True) as conn:
        ver_id = conn.execute("SELECT max(id) FROM versions WHERE document_id=?", (doc["id"],)).fetchone()[0]
        conn.execute(
            "UPDATE versions SET storage='link', location=?, source_key=?, mtime_ns=1 WHERE id=?",
            (path, path.lower(), ver_id),
        )
        if source_id is not None:
            conn.execute(
                "INSERT INTO source_files(version_id,source_id,missing,seen) VALUES(?,?,0,1)",
                (ver_id, source_id),
            )
        if property_id is not None:
            conn.execute("UPDATE documents SET property_id=? WHERE id=?", (property_id, doc["id"]))
        db._index(conn, doc["id"])
    return doc["id"], ver_id


def _poly_feature(oid, acct, base_lon=-76.55, base_lat=38.55):
    return {
        "type": "Feature",
        "properties": {"OBJECTID": oid, "ACCTID": acct, "JURSCODE": "CALV"},
        "geometry": {
            "type": "Polygon",
            "coordinates": [[
                [base_lon, base_lat],
                [base_lon + 0.001, base_lat],
                [base_lon + 0.001, base_lat + 0.001],
                [base_lon, base_lat + 0.001],
                [base_lon, base_lat],
            ]],
        },
    }


class Phase14Tests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(prefix="sitefile-phase14-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = Library(self.root)
        self.hub = md.CountyHub(self.db)
        with self.db.connection(write=True) as conn:
            conn.execute(
                "INSERT INTO sources(name,root,extensions,exclude,state) VALUES('Shares',?,'','', 'idle')",
                (r"\\srv\Projects",),
            )
            self.source_id = conn.execute("SELECT id FROM sources LIMIT 1").fetchone()[0]

    def test_nested_child_project_blocks_parent_inheritance(self):
        p1 = self.db.create_property({"address": "100 Parent Rd", "county": "Calvert", "state": "MD", "parcel_id": "01-100001"})
        with self.db.connection(write=True) as conn:
            conn.execute(
                "INSERT INTO ajera_jobs(job_number,job_key,property_id,match_basis,imported_at,updated_at) "
                "VALUES('26-0100','260100',?,'parcel','2026-01-01','2026-01-01')", (p1["id"],),
            )
            jid = conn.execute("SELECT id FROM ajera_jobs WHERE job_key='260100'").fetchone()[0]
            conn.execute(
                "INSERT INTO ajera_folder_links(folder_path,job_id,property_id,source_id,origin,linked_at) "
                "VALUES(?,?,?,?,'auto','2026-01-01')", (r"\\srv\Projects\26-0100", jid, p1["id"], self.source_id),
            )
        # Child folder 26-0999 (unrecognized new project) holds two drawings.
        d1, _ = _add_linked(self.db, r"\\srv\Projects\26-0100\26-0999\Sheet1.dwg", "Sheet1.dwg", source_id=self.source_id)
        d2, _ = _add_linked(self.db, r"\\srv\Projects\26-0100\26-0999\Sheet2.dwg", "Sheet2.dwg", project="26-0999", source_id=self.source_id)
        # Normal subfolder (CAD) inside parent should still inherit.
        d3, _ = _add_linked(self.db, r"\\srv\Projects\26-0100\CAD\Base.dwg", "Base.dwg", source_id=self.source_id)
        d4, _ = _add_linked(self.db, r"\\srv\Projects\26-0100\2024\Survey.dwg", "Survey.dwg", source_id=self.source_id)

        with self.db.connection(write=True) as conn:
            self.assertFalse(ajera.inherit_document(conn, self.db, d1, r"\\srv\Projects\26-0100\26-0999\Sheet1.dwg"))
            self.assertFalse(ajera.inherit_document(conn, self.db, d2, r"\\srv\Projects\26-0100\26-0999\Sheet2.dwg"))
            self.assertTrue(ajera.inherit_document(conn, self.db, d3, r"\\srv\Projects\26-0100\CAD\Base.dwg"))
            self.assertTrue(ajera.inherit_document(conn, self.db, d4, r"\\srv\Projects\26-0100\2024\Survey.dwg"))

        ajera.match_folders(self.db)
        self.assertIsNone(self.db.get_document(d1)["property_id"])
        self.assertIsNone(self.db.get_document(d2)["property_id"])
        self.assertEqual(self.db.get_document(d3)["property_id"], p1["id"])
        self.assertEqual(self.db.get_document(d4)["property_id"], p1["id"])

    def test_suspended_ajera_hold_blocks_all_automatic_matching(self):
        p1 = self.db.create_property({"address": "200 Hold Rd", "county": "Calvert", "state": "MD", "parcel_id": "01-200001"})
        held_dir = r"\\srv\Projects\26-0200"
        with self.db.connection(write=True) as conn:
            conn.execute(
                "INSERT INTO ajera_jobs(job_number,job_key,property_id,match_basis,imported_at,updated_at) "
                "VALUES('26-0200','260200',?,'parcel','2026-01-01','2026-01-01')", (p1["id"],),
            )
            jid = conn.execute("SELECT id FROM ajera_jobs WHERE job_key='260200'").fetchone()[0]
            conn.execute(
                "INSERT INTO ajera_holds(folder_path,job_id,previous_property,previous_origin) VALUES(?,?,?, 'auto')",
                (held_dir, jid, p1["id"]),
            )
        # Existing assigned doc with same project number so auto_assign_project would normally trigger.
        _add_linked(self.db, r"\\srv\Projects\Other\Seed.dwg", "Seed.dwg", project="26-0200", property_id=p1["id"], source_id=self.source_id)
        doc_hold, _ = _add_linked(self.db, held_dir + r"\05-01-200001_Plan.pdf", "05-01-200001_Plan.pdf", project="26-0200", source_id=self.source_id)

        # Populate Calvert county directory with account 01-200001.
        cal_row = {k: "" for k in md.FIELDS}
        cal_row[md.ACCOUNT] = "0501200001"
        cal_row[md.KEYS[0]], cal_row[md.KEYS[1]], cal_row[md.KEYS[2]] = "05", "01", "200001"
        cal_row["mdp_street_address_mdp_field_address"] = "200 Hold Rd"
        cal_row["mdp_latitude_mdp_field_digycord_converted_to_wgs84"] = "38.55"
        cal_row["mdp_longitude_mdp_field_digxcord_converted_to_wgs84"] = "-76.55"
        md.sync(self.hub.get("calvert").path, sample=[cal_row], county_code="05")

        matching.save_settings(self.db, {"auto_assign_exact": True, "auto_assign_project": True})
        with self.db.connection(write=True) as conn:
            self.assertFalse(ajera.inherit_document(conn, self.db, doc_hold, held_dir + r"\05-01-200001_Plan.pdf"))
            self.assertEqual(ajera._assign_folder_files(conn, self.db, held_dir, p1["id"], "26-0200"), 0)
            self.assertTrue(matching._protected(conn, doc_hold))

        matching.suggest_from_counties(self.db, self.hub, limit=50)
        self.assertIsNone(self.db.get_document(doc_hold)["property_id"])

    def test_sync_polygons_retains_valid_cache_on_bad_coverage(self):
        path = self.root / "calvert-test.sqlite3"
        good_features = [_poly_feature(i + 1, f"0501{100000 + i}", -76.55 + i * 0.001) for i in range(25)]

        def good_read(url, **_kw):
            if "returnCountOnly=true" in url:
                return {"count": len(good_features)}
            return {"features": good_features}

        with patch.object(md, "_read_url", side_effect=good_read):
            res = md.sync_polygons(path, "calvert")
        self.assertEqual(res["total"], 25)

        # Bad refresh: returns 25 features, but 15 have invalid/empty geometry (60% skipped > 45%).
        bad_features = good_features[:10] + [{"properties": {"OBJECTID": 100 + i, "ACCTID": "ROW"}, "geometry": None} for i in range(15)]

        def bad_read(url, **_kw):
            if "returnCountOnly=true" in url:
                return {"count": len(bad_features)}
            return {"features": bad_features}

        with patch.object(md, "_read_url", side_effect=bad_read):
            with self.assertRaises(AppError):
                md.sync_polygons(path, "calvert")

        # Previous 25 cached valid polygons must remain intact.
        conn = sqlite3.connect(path)
        self.assertEqual(conn.execute("SELECT total FROM polygon_info").fetchone()[0], 25)
        self.assertEqual(conn.execute("SELECT count(*) FROM polygons").fetchone()[0], 25)
        conn.close()

    def test_background_jobs_record_retry_and_cancel(self):
        j1 = matching.record_job_start(self.db, "county_scan", source_id=self.source_id, message="Initial")
        matching.record_job_failure(self.db, j1, "Simulated timeout")
        listed = matching.list_jobs(self.db)
        self.assertEqual(listed["failed"], 1)
        self.assertEqual(listed["items"][0]["error"], "Simulated timeout")

        j2 = matching.record_job_start(self.db, "ajera_match", message="Running")
        self.assertEqual(matching.cancel_job(self.db, j2)["state"], "cancelled")

        retried = matching.retry_job(self.db, self.hub, j1)
        self.assertEqual(retried["kind"], "county_scan")
        self.assertEqual(matching.list_jobs(self.db)["failed"], 0)

    def test_indexed_doc_groups_pagination_and_assign(self):
        p = self.db.create_property({"address": "300 Group Rd", "county": "Calvert", "state": "MD"})
        for g in range(5):
            for i in range(3):
                _add_linked(self.db, rf"\\srv\Projects\G{g}\File{i}.dwg", f"File{i}.dwg", project=f"PRJ-{g}", source_id=self.source_id)
        page1 = matching.unassigned_groups(self.db, {"mode": "folder", "limit": 2, "page": 1})
        page2 = matching.unassigned_groups(self.db, {"mode": "folder", "limit": 2, "page": 2})
        self.assertEqual(page1["total"], 5)
        self.assertEqual(len(page1["items"]), 2)
        self.assertEqual(len(page2["items"]), 2)
        self.assertNotEqual(page1["items"][0]["group_key"], page2["items"][0]["group_key"])

        first = page1["items"][0]
        res = matching.assign_group(self.db, self.hub, "folder", first["group_key"], property_id=p["id"], preview=first["preview"])
        self.assertEqual(res["count"], 3)
        after = matching.unassigned_groups(self.db, {"mode": "folder", "limit": 10, "page": 1})
        self.assertEqual(after["total"], 4)

    def test_workflows_advanced_search_timeline_duplicates_history_and_ops(self):
        p1 = self.db.create_property({"address": "400 Main St", "city": "Prince Frederick", "county": "Calvert", "state": "MD", "parcel_id": "01-400001", "subdivision": "Oak Ridge", "lot": "7"})
        p2 = self.db.create_property({"address": "400 Main St", "city": "Prince Frederick", "county": "Calvert", "state": "MD", "parcel_id": "01-400001", "notes": "Duplicate note"})
        d1, v1 = _add_linked(self.db, r"\\srv\Projects\P1\Site.dwg", "Site.dwg", project="26-0400", category="Site plan", doc_date="2025-05-01", property_id=p1["id"], source_id=self.source_id)
        d2, _ = _add_linked(self.db, r"\\srv\Projects\P1\Old.pdf", "Old.pdf", project="26-0400", category="Permit", doc_date="2022-01-01", property_id=p2["id"], source_id=self.source_id)
        with self.db.connection(write=True) as conn:
            conn.execute(
                "INSERT INTO cad_reports(document_id,version_id,checked_at,report,body) VALUES(?,?,'2026-01-01',?,'title')",
                (d1, v1, json.dumps({"references": [{"path": r"\\srv\Projects\P1\Missing.dwg", "name": "Missing.dwg"}]})),
            )
            for i in range(18):
                matching.record_link(conn, d1, None, p1["id"], "26-0400", f"Batch {i}", f"2026-01-{i+1:02d}T00:00:00+00:00", batch=f"b{i:02d}")

        # Advanced search
        found = self.db.search_documents({"subdivision": "Oak Ridge", "lot": "7", "project": "26-0400", "date_from": "2024-01-01", "has_text": "cad"})
        self.assertEqual([x["id"] for x in found["items"]], [d1])

        # CAD dependency tracking
        deps = cad_tools.dependencies(self.db, {"warnings_only": "1"})
        self.assertEqual(deps["warnings"], 1)
        self.assertEqual(deps["items"][0]["document_id"], d1)

        # Duplicate property detection & merge
        dupes = health.duplicate_properties(self.db)
        self.assertEqual(dupes["total"], 1)
        merged = health.merge_properties(self.db, p1["id"], p2["id"])
        self.assertEqual(merged["moved_documents"], 1)
        self.assertEqual(health.duplicate_properties(self.db)["total"], 0)
        self.assertEqual(self.db.get_document(d2)["property_id"], p1["id"])

        # Property timeline
        tl = health.property_timeline(self.db, p1["id"])
        self.assertGreaterEqual(tl["total"], 3)

        # Assignment history pagination (>15 batches)
        hist1 = matching.assignment_history(self.db, {"page": 1, "limit": 10})
        hist2 = matching.assignment_history(self.db, {"page": 2, "limit": 10})
        self.assertEqual(hist1["total"], 18)
        self.assertEqual(len(hist1["items"]), 10)
        self.assertEqual(len(hist2["items"]), 8)

        # Operations dashboard
        ops = health.operations_dashboard(self.db)
        self.assertEqual(ops["coverage"]["total"], 2)
        self.assertEqual(ops["reviews"]["cad_warnings"], 1)
