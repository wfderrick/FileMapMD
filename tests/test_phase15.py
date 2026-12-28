"""Phase 15 tests: Ajera hold resolution, map hover/MVT pre-warm, group index drift/rebuild, and routes."""
from http.client import HTTPConnection
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest

import ajera
from app import Server
from library import AppError, Library
import maryland as md
import matching
import parcel_map


def _add_linked(db, path: str, filename: str, *, project="", source_id=None, property_id=None):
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
    return doc["id"], ver_id


def _calvert_row(acct_suffix="100001", addr="100 MAIN ST", lat="38.538000", lon="-76.584000"):
    return dict(zip(md.FIELDS, (
        f"0501{acct_suffix}", "05", "01", acct_suffix, addr, "Prince Frederick", "20678", "",
        "1234", "55", "1", "A", "1", "43560", "S", lat, lon,
        "EXAMPLE ESTATES", "LT 1 BLK A SEC 1", "SYNTHETIC TEST",
    )))


class Phase15Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(prefix="sitefile-phase15-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = Library(self.root)
        self.hub = md.CountyHub(self.db)
        self.dir = self.hub.get("calvert")
        self.addCleanup(self.hub.close)
        md.sync(self.dir.path, sample=[_calvert_row()], county_code="05")
        self.map = parcel_map.MapService(self.db, self.dir, hub=self.hub)
        with self.db.connection(write=True) as conn:
            conn.execute(
                "INSERT INTO sources(name,root,extensions,exclude,state) VALUES('Shares',?,'','', 'idle')",
                (r"\\srv\Projects",),
            )
            self.source_id = conn.execute("SELECT id FROM sources LIMIT 1").fetchone()[0]

    def _seed_hold(self, folder_path, job_no, job_key, old_pid, new_pid):
        with self.db.connection(write=True) as conn:
            conn.execute(
                "INSERT INTO ajera_jobs(job_number,job_key,project_name,property_id,match_basis,imported_at,updated_at) "
                "VALUES(?,?,?,?, 'parcel','2026-01-01','2026-01-01')",
                (job_no, job_key, f"Project {job_no}", new_pid),
            )
            jid = conn.execute("SELECT id FROM ajera_jobs WHERE job_key=?", (job_key,)).fetchone()[0]
            conn.execute(
                "INSERT INTO ajera_holds(folder_path,job_id,previous_property,previous_origin) VALUES(?,?,?,'auto')",
                (folder_path, jid, old_pid),
            )
            conn.execute(
                "INSERT INTO folder_match_candidates(source_id,folder_path,job_id,property_id,reason,confidence,file_count,sample_files,decision) "
                "VALUES(?,?,?,?, 'test','Review',1,'a.dwg','pending')",
                (self.source_id, folder_path, jid, new_pid),
            )
        return jid

    def test_ajera_holds_list_and_resolve_actions(self):
        old_p = self.db.create_property({"address": "1 Old Rd", "county": "Calvert", "state": "MD", "parcel_id": "01-100011"})
        new_p = self.db.create_property({"address": "2 New Rd", "county": "Calvert", "state": "MD", "parcel_id": "01-100012"})

        f_relink = r"\\srv\Projects\26-0301"
        f_release = r"\\srv\Projects\26-0302"
        f_dismiss = r"\\srv\Projects\26-0303"
        f_unmatched = r"\\srv\Projects\26-0304"
        self._seed_hold(f_relink, "26-0301", "260301", old_p["id"], new_p["id"])
        self._seed_hold(f_release, "26-0302", "260302", old_p["id"], new_p["id"])
        self._seed_hold(f_dismiss, "26-0303", "260303", old_p["id"], new_p["id"])
        self._seed_hold(f_unmatched, "26-0304", "260304", old_p["id"], None)

        doc_relink, _ = _add_linked(self.db, f_relink + r"\Plan.dwg", "Plan.dwg", source_id=self.source_id)

        listed = ajera.list_holds(self.db)
        self.assertEqual(listed["total"], 4)
        by_folder = {item["folder_path"]: item for item in listed["items"]}
        self.assertEqual(by_folder[f_relink]["file_count"], 1)
        self.assertEqual(by_folder[f_relink]["previous_address"], "1 Old Rd")
        self.assertEqual(by_folder[f_relink]["current_address"], "2 New Rd")

        # Relink without current property fails with 409.
        with self.assertRaises(AppError) as ctx:
            ajera.resolve_hold(self.db, {"folder_path": f_unmatched, "action": "relink"})
        self.assertEqual(ctx.exception.status, 409)

        # Relink assigns eligible files and creates manual link.
        r1 = ajera.resolve_hold(self.db, {"folder_path": f_relink, "action": "relink"})
        self.assertEqual(r1["action"], "relink")
        self.assertEqual(r1["assigned"], 1)
        self.assertEqual(self.db.get_document(doc_relink)["property_id"], new_p["id"])

        # Release removes hold only.
        r2 = ajera.resolve_hold(self.db, {"folder_path": f_release, "action": "release"})
        self.assertEqual(r2["action"], "release")

        # Dismiss removes hold and marks pending candidate dismissed.
        r3 = ajera.resolve_hold(self.db, {"folder_path": f_dismiss, "action": "dismiss"})
        self.assertEqual(r3["action"], "dismiss")
        with self.db.connection() as conn:
            dec = conn.execute("SELECT decision FROM folder_match_candidates WHERE folder_path=?", (f_dismiss,)).fetchone()[0]
            self.assertEqual(dec, "dismissed")

        remaining = ajera.list_holds(self.db)
        self.assertEqual(remaining["total"], 1)
        self.assertEqual(remaining["items"][0]["folder_path"], f_unmatched)

    def test_group_index_status_detects_drift_and_rebuilds(self):
        d1, _ = _add_linked(self.db, r"\\srv\Projects\26-0401\A.dwg", "A.dwg", project="26-0401", source_id=self.source_id)
        _add_linked(self.db, r"\\srv\Projects\26-0401\B.dwg", "B.dwg", project="26-0401", source_id=self.source_id)

        st0 = matching.group_index_status(self.db)
        self.assertEqual(st0["total_docs"], 2)
        self.assertEqual(st0["indexed_rows"], 2)
        self.assertEqual(st0["drift"], 0)
        self.assertEqual(st0["folder_groups"], 1)
        self.assertEqual(st0["project_groups"], 1)

        # Simulate drift by deleting one doc_groups row.
        with self.db.connection(write=True) as conn:
            conn.execute("DELETE FROM doc_groups WHERE document_id=?", (d1,))
        st1 = matching.group_index_status(self.db)
        self.assertEqual(st1["drift"], 1)

        st2 = matching.rebuild_groups(self.db)
        self.assertEqual(st2["drift"], 0)
        self.assertEqual(st2["indexed_rows"], 2)

    def test_hover_parcel_and_mvt_prewarm_guards(self):
        # Live county DB hover lookup returns public details without company metadata.
        p = self.db.create_property({"address": "100 MAIN ST", "county": "Calvert", "state": "MD", "parcel_id": "01-100001", "owner": "SECRET CLIENT"})
        _add_linked(self.db, r"\\srv\Projects\Secret\X.dwg", "X.dwg", property_id=p["id"], source_id=self.source_id)

        hit = self.map.hover_parcel("calvert", "01-100001")
        self.assertTrue(hit["found"])
        self.assertEqual(hit["address"], "100 MAIN ST")
        self.assertEqual(hit["parcel_id"], "01-100001")
        self.assertNotIn("owner", hit)
        self.assertNotIn("documents", hit)

        self.assertEqual(self.map.hover_parcel("calvert", "99-999999"), {"found": False})
        with self.assertRaises(AppError) as ctx:
            self.map.hover_parcel("atlantis", "01-100001")
        self.assertEqual(ctx.exception.status, 404)

        # Pre-warm guards for missing county & unknown county.
        with self.assertRaises(AppError) as ctx_unk:
            self.map.start_mvt_prewarm("atlantis")
        self.assertEqual(ctx_unk.exception.status, 404)
        with self.assertRaises(AppError) as ctx_missing:
            self.map.start_mvt_prewarm("kent")
        self.assertEqual(ctx_missing.exception.status, 409)

        # Demo mode blocks pre-warm with 403.
        demo_dir = md.Directory(self.db, demo=True)
        demo_map = parcel_map.MapService(self.db, demo_dir)
        with self.assertRaises(AppError) as ctx_demo:
            demo_map.start_mvt_prewarm("calvert")
        self.assertEqual(ctx_demo.exception.status, 403)

    def test_phase15_http_routes(self):
        old_p = self.db.create_property({"address": "1 Old St", "county": "Calvert", "state": "MD", "parcel_id": "01-100021"})
        new_p = self.db.create_property({"address": "2 New St", "county": "Calvert", "state": "MD", "parcel_id": "01-100022"})
        self._seed_hold(r"\\srv\Projects\26-0500", "26-0500", "260500", old_p["id"], new_p["id"])

        httpd = Server(self.root, port=0)
        port = httpd.server_port
        thread = threading.Thread(target=httpd.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(httpd.shutdown)

        def req(method, path, body=None):
            conn = HTTPConnection("127.0.0.1", port, timeout=10)
            try:
                headers = {"X-FileMapMD": "1"}
                data = None
                if body is not None:
                    data = json.dumps(body).encode()
                    headers["Content-Type"] = "application/json"
                conn.request(method, path, body=data, headers=headers)
                resp = conn.getresponse()
                raw = resp.read()
                return resp.status, json.loads(raw)
            finally:
                conn.close()

        st, warm = req("GET", "/api/map/mvt-warm")
        self.assertEqual(st, 200)
        self.assertFalse(warm["running"])

        st, hov = req("GET", "/api/map/hover?county=calvert&account=01-100001")
        self.assertEqual(st, 200)
        self.assertTrue(hov["found"])
        self.assertEqual(hov["address"], "100 MAIN ST")

        st, grp = req("GET", "/api/ops/groups/status")
        self.assertEqual(st, 200)
        self.assertIn("drift", grp)

        st, rb = req("POST", "/api/ops/groups/rebuild", {})
        self.assertEqual(st, 200)
        self.assertEqual(rb["drift"], 0)

        st, holds = req("GET", "/api/ajera/holds")
        self.assertEqual(st, 200)
        self.assertEqual(holds["total"], 1)

        st, resolved = req("POST", "/api/ajera/holds/resolve", {"folder_path": r"\\srv\Projects\26-0500", "action": "release"})
        self.assertEqual(st, 200)
        self.assertEqual(resolved["action"], "release")

        # Demo pre-warm endpoint returns 403.
        st, demo_warm = req("POST", "/demo/api/counties/calvert/mvt-warm", {})
        self.assertEqual(st, 403)
        self.assertIn("error", demo_warm)
