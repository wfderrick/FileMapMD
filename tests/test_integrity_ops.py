"""Regression tests for merge integrity, jobs, preview tokens, Ajera, map holes, and duplicates."""
from http.client import HTTPConnection
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import threading
import unittest

import ajera
import health
import matching
import mvt_encoder
import parcel_map
from app import Server
from library import AppError, Library


def _add_linked(db, path, filename, *, project="", property_id=None, source_id=None):
    payload = f"{filename}:{project}".encode()
    doc = db.add_document(BytesIO(payload), len(payload), filename, {"category": "Other", "project_number": project})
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
        matching.sync_doc_group(conn, doc["id"])
    return doc["id"], ver_id


def _zigzag(value):
    return (value >> 1) ^ -(value & 1)


def _decode_rings(geom):
    rings = []
    i = 0
    x = y = 0
    ring = []
    data = geom

    def read_varint():
        nonlocal i
        shift = result = 0
        while True:
            byte = data[i]
            i += 1
            result |= (byte & 0x7F) << shift
            if byte < 0x80:
                return result
            shift += 7

    while i < len(data):
        command = read_varint()
        op, count = command & 7, command >> 3
        if op == 1:
            if ring:
                rings.append(ring)
            ring = []
            for _ in range(count):
                x += _zigzag(read_varint())
                y += _zigzag(read_varint())
                ring.append((x, y))
        elif op == 2:
            for _ in range(count):
                x += _zigzag(read_varint())
                y += _zigzag(read_varint())
                ring.append((x, y))
        elif op == 7:
            if ring:
                rings.append(ring)
                ring = []
        else:
            break
    if ring:
        rings.append(ring)
    return rings


def _area2(pts):
    area = 0
    px_prev, py_prev = pts[-1]
    for px, py in pts:
        area += px_prev * py - px * py_prev
        px_prev, py_prev = px, py
    return area


class IntegrityOpsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(prefix="sitefile-integrity-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = Library(self.root)
        with self.db.connection(write=True) as conn:
            conn.execute(
                "INSERT INTO sources(name,root,extensions,exclude,state) VALUES('Shares',?,'','', 'idle')",
                (r"\\srv\Projects",),
            )
            self.source_id = conn.execute("SELECT id FROM sources LIMIT 1").fetchone()[0]

    def test_merge_properties_repoints_prior_work_and_holds(self):
        keep = self.db.create_property({"address": "10 Keep St", "county": "Calvert", "state": "MD", "parcel_id": "01-100001"})
        drop = self.db.create_property({"address": "10 Keep Street", "county": "Calvert County", "state": "MD", "parcel_id": "01-100001"})
        d1, v1 = _add_linked(self.db, r"\\srv\Projects\Keep\A.dwg", "A.dwg", project="26-0100",
                             property_id=drop["id"], source_id=self.source_id)
        d2, v2 = _add_linked(self.db, r"\\srv\Projects\Keep\A.pdf", "A.pdf", project="26-0100",
                             property_id=drop["id"], source_id=self.source_id)
        with self.db.connection(write=True) as conn:
            conn.execute(
                """INSERT INTO document_issues(document_id,version_id,property_id,project_key,revision,category,
                   doc_date,size,mtime_ns,confirmed_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (d1, v1, drop["id"], "26-0100", "", "Other", "", 1, 1, "2026-01-01"),
            )
            conn.execute(
                "INSERT INTO project_deliverables(property_id,project_key,expected) VALUES(?,?,?)",
                (drop["id"], "26-0100", '["drawing"]'),
            )
            left, right = sorted((d1, d2))
            conn.execute(
                """INSERT INTO document_links(left_id,right_id,property_id,project_key,kind,confirmed_at)
                   VALUES(?,?,?,?,?,?)""",
                (left, right, drop["id"], "26-0100", "drawing_pdf", "2026-01-01"),
            )
            conn.execute(
                "INSERT INTO ajera_jobs(job_number,job_key,property_id,match_basis,imported_at,updated_at) "
                "VALUES('26-0100','260100',?,'parcel','2026-01-01','2026-01-01')",
                (drop["id"],),
            )
            jid = conn.execute("SELECT id FROM ajera_jobs WHERE job_key='260100'").fetchone()[0]
            conn.execute(
                "INSERT INTO ajera_holds(folder_path,job_id,previous_property,previous_origin) VALUES(?,?,?,'auto')",
                (r"\\srv\Projects\26-0100", jid, drop["id"]),
            )
        merged = health.merge_properties(self.db, keep["id"], drop["id"])
        self.assertEqual(merged["moved_documents"], 2)
        with self.db.connection() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM properties WHERE id=?", (drop["id"],)).fetchone())
            self.assertEqual(conn.execute("SELECT property_id FROM document_issues WHERE document_id=?", (d1,)).fetchone()[0], keep["id"])
            self.assertEqual(conn.execute("SELECT property_id FROM document_links WHERE left_id=?", (left,)).fetchone()[0], keep["id"])
            self.assertEqual(conn.execute("SELECT property_id FROM project_deliverables WHERE project_key='26-0100'").fetchone()[0], keep["id"])
            self.assertEqual(conn.execute("SELECT previous_property FROM ajera_holds").fetchone()[0], keep["id"])
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_existing_holds_table_gains_property_fk(self):
        with self.db.connection(write=True) as conn:
            conn.execute("DROP TABLE ajera_holds")
            conn.execute("""CREATE TABLE ajera_holds (
                folder_path TEXT PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES ajera_jobs(id),
                previous_property INTEGER NOT NULL, previous_origin TEXT NOT NULL)""")
        upgraded = Library(self.root)
        with upgraded.connection() as conn:
            fks = conn.execute("PRAGMA foreign_key_list(ajera_holds)").fetchall()
        self.assertTrue(any(row["table"] == "properties" and row["from"] == "previous_property" for row in fks))

    def test_cancelled_jobs_are_preserved_and_history_is_pruned(self):
        job_id = matching.record_job_start(self.db, "county_scan", message="Running")
        matching.cancel_job(self.db, job_id)
        matching.record_job_finish(self.db, job_id, message="should not stick")
        matching.record_job_failure(self.db, job_id, "should not stick")
        with self.db.connection() as conn:
            row = conn.execute("SELECT state, message, error FROM background_jobs WHERE id=?", (job_id,)).fetchone()
        self.assertEqual(row["state"], "cancelled")
        self.assertNotEqual(row["message"], "should not stick")

        stale = matching.record_job_start(self.db, "ajera_match", message="Crashed")
        with self.db.connection(write=True) as conn:
            conn.execute("UPDATE background_jobs SET updated_at='2000-01-01T00:00:00+00:00' WHERE id=?", (stale,))
        listed = matching.list_jobs(self.db)
        stale_row = next(item for item in listed["items"] if item["id"] == stale)
        self.assertEqual(stale_row["state"], "failed")
        self.assertEqual(stale_row["error"], "Interrupted")

        with self.db.connection(write=True) as conn:
            for i in range(matching.JOB_HISTORY_KEEP + 8):
                conn.execute(
                    """INSERT INTO background_jobs(kind,state,progress,total,message,error,attempts,started_at,finished_at,updated_at)
                       VALUES('county_scan','done',1,1,'old','',1,'2020-01-01','2020-01-01','2020-01-01')"""
                )
        matching.maintain_jobs(self.db)
        with self.db.connection() as conn:
            terminal = conn.execute(
                "SELECT count(*) FROM background_jobs WHERE state IN ('done','failed','cancelled','dismissed')"
            ).fetchone()[0]
        self.assertLessEqual(terminal, matching.JOB_HISTORY_KEEP)

    def test_omitted_preview_token_is_accepted_and_stale_token_conflicts(self):
        prop = self.db.create_property({"address": "20 Preview St", "county": "Calvert", "state": "MD"})
        _add_linked(self.db, r"\\srv\Projects\Preview\site.dxf", "site.dxf", source_id=self.source_id)
        group, = matching.unassigned_groups(self.db, {"mode": "folder"})["items"]
        httpd = Server(self.root, port=0, worker=False)
        thread = threading.Thread(target=httpd.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(httpd.shutdown)

        def post(body):
            conn = HTTPConnection("127.0.0.1", httpd.server_port, timeout=10)
            try:
                payload = json.dumps(body).encode()
                conn.request("POST", "/api/matches/groups/assign", body=payload,
                             headers={"X-FileMapMD": "1", "Content-Type": "application/json"})
                resp = conn.getresponse()
                return resp.status, json.loads(resp.read())
            finally:
                conn.close()

        status, stale = post({
            "mode": "folder", "group_key": group["group_key"], "property_id": prop["id"],
            "preview": "0" * 64,
        })
        self.assertEqual(status, 409)
        self.assertIn("error", stale)
        status, assigned = post({
            "mode": "folder", "group_key": group["group_key"], "property_id": prop["id"],
        })
        self.assertEqual(status, 200)
        self.assertEqual(assigned["count"], 1)

    def test_duplicate_groups_normalize_county_and_merge_overlaps(self):
        a = self.db.create_property({"address": "100 Main St", "city": "Prince Frederick", "county": "Calvert",
                                     "state": "MD", "parcel_id": "01-200001"})
        b = self.db.create_property({"address": "999 Other Rd", "city": "Prince Frederick", "county": "Calvert County",
                                     "state": "MD", "parcel_id": "01-200001"})
        c = self.db.create_property({"address": "100 Main St", "city": "Prince Frederick", "county": "Calvert",
                                     "state": "MD", "parcel_id": "01-200099"})
        dupes = health.duplicate_properties(self.db)
        self.assertEqual(dupes["total"], 1)
        ids = {item["id"] for item in dupes["items"][0]["properties"]}
        self.assertEqual(ids, {a["id"], b["id"], c["id"]})

    def test_child_project_tokens_ignore_years_and_keep_job_numbers(self):
        self.assertEqual(ajera._child_project_keys("2020"), set())
        self.assertEqual(ajera._child_project_keys("1998"), set())
        self.assertEqual(ajera._child_project_keys("2024-12-31"), set())
        self.assertEqual(ajera._child_project_keys("21-0482"), {"210482"})
        self.assertEqual(ajera._child_project_keys("2025-0142"), {"20250142"})
        self.assertEqual(ajera._child_project_keys("CE-102"), {"ce102"})
        self.assertEqual(ajera._child_project_keys("Job 00172"), {"00172"})
        parent = self.db.create_property({"address": "1 Parent Rd", "county": "Calvert", "state": "MD"})
        with self.db.connection(write=True) as conn:
            conn.execute(
                "INSERT INTO ajera_jobs(job_number,job_key,property_id,match_basis,imported_at,updated_at) "
                "VALUES('26-0100','260100',?,'parcel','2026-01-01','2026-01-01')",
                (parent["id"],),
            )
            jid = conn.execute("SELECT id FROM ajera_jobs WHERE job_key='260100'").fetchone()[0]
            conn.execute(
                "INSERT INTO ajera_folder_links(folder_path,job_id,property_id,source_id,origin,linked_at) "
                "VALUES(?,?,?,?,'auto','2026-01-01')",
                (r"\\srv\Projects\26-0100", jid, parent["id"], self.source_id),
            )
        year_doc, _ = _add_linked(self.db, r"\\srv\Projects\26-0100\2020\Survey.dwg", "Survey.dwg", source_id=self.source_id)
        child_doc, _ = _add_linked(self.db, r"\\srv\Projects\26-0100\21-0482\Sheet.dwg", "Sheet.dwg", source_id=self.source_id)
        with self.db.connection(write=True) as conn:
            self.assertTrue(ajera.inherit_document(conn, self.db, year_doc, r"\\srv\Projects\26-0100\2020\Survey.dwg"))
            self.assertFalse(ajera.inherit_document(conn, self.db, child_doc, r"\\srv\Projects\26-0100\21-0482\Sheet.dwg"))

    def test_ambiguous_resolve_keeps_prior_folder_links(self):
        first = self.db.create_property({"address": "10 Example Road", "county": "Calvert", "state": "MD", "parcel_id": "01-123456"})
        headers = ["Project Number", "Project Address", "County", "Tax Account", "Project State"]
        ajera.import_rows(self.db, headers, [["26-0182", "10 Example Road", "Calvert", "01-123456", "MD"]],
                          ajera.detect_mapping(headers))
        with self.db.connection(write=True) as conn:
            job = conn.execute("SELECT * FROM ajera_jobs WHERE job_key='260182'").fetchone()
            conn.execute(
                "INSERT INTO ajera_folder_links(folder_path,job_id,property_id,source_id,origin,linked_at) "
                "VALUES(?,?,?,?,'auto','2026-01-01')",
                (r"\\srv\Projects\26-0182", job["id"], first["id"], self.source_id),
            )
        self.db.create_property({"address": "10 Example Road", "county": "Calvert", "state": "MD", "parcel_id": "01-123456"})
        with self.db.connection(write=True) as conn:
            conn.execute("UPDATE ajera_jobs SET project_name='Changed', updated_at='2026-02-01' WHERE job_key='260182'")
            ajera.resolve_jobs(self.db, conn, ["260182"])
            job = conn.execute("SELECT property_id, match_basis FROM ajera_jobs WHERE job_key='260182'").fetchone()
            links = conn.execute("SELECT count(*) FROM ajera_folder_links WHERE job_id=(SELECT id FROM ajera_jobs WHERE job_key='260182')").fetchone()[0]
            holds = conn.execute("SELECT count(*) FROM ajera_holds").fetchone()[0]
        self.assertEqual(job["match_basis"], "ambiguous")
        self.assertIsNone(job["property_id"])
        self.assertEqual(links, 1)
        self.assertEqual(holds, 1)

    def test_assign_folder_files_rolls_back_on_link_failure(self):
        prop = self.db.create_property({"address": "30 Folder St", "county": "Calvert", "state": "MD"})
        d1, v1 = _add_linked(self.db, r"\\srv\Projects\26-0300\A.dwg", "A.dwg", source_id=self.source_id)
        d2, v2 = _add_linked(self.db, r"\\srv\Projects\26-0300\B.dwg", "B.dwg", source_id=self.source_id)
        calls = {"n": 0}
        real_link = matching._link

        def flaky(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                raise AppError("simulated assignment failure")
            return real_link(*args, **kwargs)

        with self.db.connection(write=True) as conn:
            with patch.object(ajera, "_link", side_effect=flaky):
                with self.assertRaises(AppError):
                    ajera._assign_folder_files(
                        conn, self.db, r"\\srv\Projects\26-0300", prop["id"], "26-0300",
                        [(d1, v1), (d2, v2)],
                    )
            self.assertIsNone(conn.execute("SELECT property_id FROM documents WHERE id=?", (d1,)).fetchone()[0])
            self.assertIsNone(conn.execute("SELECT property_id FROM documents WHERE id=?", (d2,)).fetchone()[0])

    def test_mvt_hole_centroid_and_ring_winding(self):
        exterior = [[-76.601, 38.559], [-76.599, 38.559], [-76.599, 38.561], [-76.601, 38.561], [-76.601, 38.559]]
        hole = [[-76.6006, 38.5594], [-76.5994, 38.5594], [-76.5994, 38.5606], [-76.6006, 38.5606], [-76.6006, 38.5594]]
        z = 15
        x, y = parcel_map._latlon_to_tile(38.560, -76.600, z)
        geom, centroid = mvt_encoder._encode_polygon_and_centroid(
            [exterior, hole], z, x, y, 4096, 64, 1, holes=(1,),
        )
        self.assertTrue(geom)
        self.assertIsNotNone(centroid)
        n = 1 << z
        proj = mvt_encoder._project_ring(exterior, n, x, y, 4096)
        hole_proj = mvt_encoder._project_ring(hole, n, x, y, 4096)
        self.assertTrue(mvt_encoder._point_in_ring(centroid[0] + 0.5, centroid[1] + 0.5, proj))
        self.assertFalse(mvt_encoder._point_in_ring(centroid[0] + 0.5, centroid[1] + 0.5, hole_proj))
        rings = _decode_rings(geom)
        self.assertGreaterEqual(len(rings), 2)
        self.assertGreater(_area2(rings[0]), 0)
        self.assertLess(_area2(rings[1]), 0)
        tile = mvt_encoder.encode_parcels_tile(
            [{"id": "01-100001", "county": "calvert", "g": [exterior, hole], "h": [1]}], z, x, y,
        )
        self.assertIn(b"centroids", tile)
