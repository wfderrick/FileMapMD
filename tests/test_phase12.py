"""Phase 12. Local synthetic property catalogs, county directories and linked files."""
from http.client import HTTPConnection
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import uuid

import app
import cad_tools
import maryland
import parcel_map
import prior_work as work
import property_coordinates
from library import AppError, Library, batches
from tests.test_phase11 import county_data
from tests.test_map import _make_county_rows


def add(db, pid, name, project="CE-12", category="Site plan"):
    body = name.encode("utf8")
    return db.add_document(BytesIO(body), len(body), name, dict(
        property_id=pid, project_number=project, category=category, doc_date="2019-04-18"))


def decision(doc, issued=True):
    return dict(document_id=doc["id"], version_id=doc["version_id"], issue_token=doc["issue_token"], issued=issued)


def exercise(case, db):
    pid = db.create_property(dict(county="Calvert", parcel_id="01-100001"))["id"]
    other = db.create_property(dict(county="Charles", parcel_id="01-100001"))["id"]
    hub = county_data(db)
    case.addCleanup(hub.close)
    property_coordinates.initialize(db)
    service = parcel_map.MapService(db, hub.get("calvert"), hub=hub)
    case.addCleanup(service.close)
    drawing = add(db, pid, "Lot 4 Rev B.dwg")
    pdf = add(db, pid, "Lot 4 Rev B.pdf", "ce-12")
    other_pdf = add(db, other, "Lot 4 Rev A.pdf", category="Permit")
    with db.connection(write=True) as conn:
        case.assertEqual(conn.execute("SELECT count(*) FROM property_coordinates").fetchone()[0], 2)
        conn.execute("""INSERT INTO match_candidates(document_id,property_id,reason,confidence,property_updated,decision)
                     VALUES(?,?,'Survey match','High','','accepted')""", (drawing["id"],pid))
        conn.execute("""INSERT INTO cad_reports(document_id,version_id,checked_at,report,body)
                     VALUES(?,?,'',?,'')""", (drawing["id"],drawing["version_id"],
                     json.dumps({"references":[{"path":"base.dwg"}]})))
    args = dict(county="calvert",account="01-100001",counties="calvert,charles")
    here = work.report(service,args)
    case.assertEqual((here["selected_total"], here["nearby_total"]), (1,1))
    group, = here["items"]
    case.assertEqual(group["property_id"], pid)
    case.assertEqual(group["missing"], ["survey","house","permit"])
    case.assertEqual(group["issued_count"], 0)
    docs = {d["id"]: d for d in group["documents"]}
    case.assertEqual(set(docs), {drawing["id"], pdf["id"]})
    case.assertIn("Survey match", docs[drawing["id"]]["evidence"])
    case.assertIn("unverified", docs[drawing["id"]]["xref"])
    case.assertEqual(docs[drawing["id"]]["suggestions"][0]["kind"], "drawing_pdf")
    nearby, = work.report(service,dict(args,scope="nearby"))["items"]
    case.assertEqual(nearby["property_id"], other)
    case.assertNotIn("permit", nearby["missing"])
    case.assertEqual(work.report(service,dict(args,counties="calvert"))["nearby_total"], 0)
    relation = dict(document_id=drawing["id"], other_id=pdf["id"], kind="drawing_pdf")
    with case.assertRaises(AppError):
        work.link(db, dict(relation, other_id=other_pdf["id"]))
    work.link(db, relation)
    ctx = dict(property_id=pid,project_number="CE-12")
    work.set_expected(db,dict(ctx,expected=["drawing","site"]))
    work.issue(db, decision(docs[pdf["id"]]))
    with case.assertRaises(AppError):
        work.issue(db, decision(docs[pdf["id"]],False))
    checked = work.report(service, ctx)["items"][0]
    case.assertEqual(checked["missing"], [])
    case.assertEqual(checked["issued_count"],1)
    case.assertEqual(checked["deliverable_issues"]["site"], {"count":1,"id":pdf["id"]})
    case.assertEqual(checked["documents"][0]["id"],pdf["id"])
    for doc in checked["documents"]:
        case.assertEqual(len(doc["links"]), 1)
        case.assertEqual(doc["suggestions"], [])
    work.link(db,dict(relation,remove=True))
    db.add_revision(pdf["id"], BytesIO(b"new"), 3, "Lot 4 Rev C.pdf", "C")
    checked = work.report(service, ctx)["items"][0]
    case.assertEqual((checked["issued_count"],checked["stale_count"]),(0,1))
    replacement = next(d for d in work.files(db,ctx)["items"] if d["id"] == pdf["id"])
    case.assertTrue(replacement["stale_issue"])
    case.assertFalse(replacement["links"])
    work.issue(db, decision(replacement, False))
    work.set_expected(db,dict(ctx,expected=None))
    case.assertIn("survey",work.report(service,ctx)["items"][0]["missing"])
    db.update_property(pid, {"parcel_id":"01-100002"})
    with db.connection() as conn:
        case.assertEqual(conn.execute("SELECT account FROM property_coordinates WHERE property_id=?",
                                      (pid,)).fetchone()[0], "01-100002")
    db.update_property(pid, {"county":"Unknown"})
    with db.connection() as conn:
        case.assertFalse(conn.execute("SELECT 1 FROM property_coordinates WHERE property_id=?",(pid,)).fetchone())


class Phase12Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = Library(self.root/"phase #12")

    def test_project_history_checklist_links_and_approval(self):
        exercise(self, self.db)

    def test_linked_revision_change_in_place(self):
        pid = self.db.create_property({"address":"Test Rd"})["id"]
        file = self.root / "plan.dwg"
        file.write_bytes(b"revA")
        self.db.catalog_reference(file, pid)
        args = dict(property_id=pid)
        doc, = work.files(self.db,args)["items"]
        work.issue(self.db,decision(doc))
        file.write_bytes(b"changed")
        with self.assertRaises(AppError):
            work.issue(self.db,decision(work.files(self.db,args)["items"][0]))
        self.db.catalog_reference(file, pid)
        updated, = work.files(self.db,args)["items"]
        self.assertEqual(doc["version_id"],updated["version_id"])
        self.assertFalse(updated["issued"])
        self.assertTrue(updated["stale_issue"])

    def test_issued_sets_and_project_reassignment(self):
        pid = self.db.create_property({"address":"East shore"})["id"]
        service = parcel_map.MapService(self.db,maryland.Directory(self.db))
        self.addCleanup(service.close)
        one = add(self.db,pid,"Plan Rev A.pdf")
        two = add(self.db,pid,"Plan Rev B.pdf")
        ctx = dict(property_id=pid, project_number="CE-12")
        docs = work.files(self.db, ctx)["items"]
        self.assertEqual(docs[0]["suggestions"][0]["kind"],"revision")
        work.link(self.db,dict(document_id=one["id"],other_id=two["id"],kind="revision"))
        for doc in docs:
            work.issue(self.db,decision(doc))
        group = work.report(service,ctx)["items"][0]
        self.assertEqual(group["deliverable_issues"]["site"],dict(count=2,id=None))
        self.db.update_document(one["id"], {"project_number":"DIFFERENT"})
        remaining, = work.files(self.db,ctx)["items"]
        self.assertEqual(remaining["links"],[])
        moved, = work.files(self.db,dict(ctx,project_number="DIFFERENT"))["items"]
        self.assertFalse(moved["issued"])
        self.assertTrue(moved["stale_issue"])

    def test_local_snapshot_refresh_and_removal(self):
        hub = county_data(self.db)
        self.addCleanup(hub.close)
        pid = self.db.create_property(dict(county="Calvert",parcel_id="01-100001"))["id"]
        property_coordinates.initialize(self.db)
        with self.db.connection() as conn:
            self.assertEqual(conn.execute("SELECT property_id FROM property_coordinates").fetchone()[0],pid)
        maryland.sync(hub.get("calvert").path,sample=_make_county_rows()[1:])
        property_coordinates.refresh(self.db,"calvert")
        with self.db.connection() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM property_coordinates").fetchone()[0],0)

    def test_paging_and_no_snapshot(self):
        args = dict(property_id=self.db.create_property(dict(address="Lot 2"))["id"],project_number="")
        service = parcel_map.MapService(self.db,maryland.Directory(self.db))
        self.addCleanup(service.close)
        for i in range(23):
            add(self.db,args["property_id"],f"Drawing {i}.pdf","")
        for i in range(6):
            add(self.db,args["property_id"],f"Plat {i}.pdf",f"CE-1{i}")
        data = work.report(service,dict(args,page=2))
        self.assertFalse(data["spatial"])
        self.assertEqual(data["total"],7)
        self.assertEqual(data["items"][0]["total"],23)
        self.assertEqual(len(work.files(self.db,dict(args,page=2))["items"]),3)
        with self.assertRaises(AppError):
            work.set_expected(self.db,dict(args,expected=["unknown"]))
        with self.assertRaises(AppError):
            work.report(service,dict(args,radius_ft="NaN"))

    def test_http_demo_isolation(self):
        with patch.dict(os.environ,SITEFILE_POSTGRES_DSN=""):
            server = app.Server(self.root/"http",port=0,worker=False)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever,args=(.02,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        def fetch(path, payload=None, status=200):
            c = HTTPConnection("127.0.0.1",server.server_port,timeout=15)
            try:
                if payload is None:
                    c.request("GET",path)
                else:
                    c.request("POST",path,json.dumps(payload),{"X-Sitefile":"1"})
                r = c.getresponse()
                body = r.read()
                self.assertEqual(r.status,status,(path,body[:200]))
                return json.loads(body) if "api/" in path else body
            finally:
                c.close()
        for path in ("/prior_work.js","/prior_work.css"):
            self.assertTrue(fetch(path))
        report = fetch("/demo/api/prior-work?property_id=1&radius_ft=5280")
        self.assertTrue(report["spatial"])
        self.assertGreater(report["nearby_total"],0)
        doc = report["items"][0]["documents"][0]
        self.assertTrue(fetch("/demo/api/prior-work/issue",decision(doc))["saved"])
        fetch("/api/prior-work?property_id=1",status=404)
        fetch("/api/prior-work/issue",decision(doc),status=404)

    def test_property_coordinates_invalidation_and_missing_file(self):
        hub = county_data(self.db)
        self.addCleanup(hub.close)
        pid = self.db.create_property(dict(county="Calvert", parcel_id="01-100001"))["id"]
        property_coordinates.initialize(self.db)
        with self.db.connection() as conn:
            self.assertEqual(conn.execute("SELECT county_slug FROM property_coordinates WHERE property_id=?",
                                          (pid,)).fetchone()[0], "calvert")
            self.assertTrue(conn.execute("SELECT 1 FROM coordinate_snapshots WHERE county_slug='calvert'").fetchone())
        hub.get("calvert").path.unlink()
        self.db.update_property(pid, {"parcel_id": "01-100002"})
        with self.db.connection() as conn:
            self.assertFalse(conn.execute("SELECT 1 FROM property_coordinates WHERE property_id=?",
                                          (pid,)).fetchone())
            self.assertFalse(conn.execute("SELECT 1 FROM coordinate_snapshots WHERE county_slug='calvert'").fetchone())

        hub.get("charles").path.unlink()
        with self.db.connection(write=True) as conn:
            conn.execute("INSERT OR REPLACE INTO coordinate_snapshots(county_slug,refreshed) VALUES('charles','2026-01-01')")
        self.db.update_property(pid, {"county": "Charles", "parcel_id": "01-100001"})
        with self.db.connection() as conn:
            self.assertFalse(conn.execute("SELECT 1 FROM coordinate_snapshots WHERE county_slug='charles'").fetchone())

    def test_initialize_async_respects_stop_event(self):
        stop = threading.Event()
        stop.set()
        with patch.object(property_coordinates, "refresh") as mock_refresh:
            thread = property_coordinates.initialize_async(self.db, stop)
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())
            mock_refresh.assert_not_called()

        with patch.object(property_coordinates, "refresh") as mock_refresh:
            thread = property_coordinates.initialize_async(self.db)
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())
            self.assertEqual(mock_refresh.call_count, len(maryland.COUNTIES))

    def test_shared_helpers(self):
        chunks = list(batches(range(405)))
        self.assertEqual([len(c) for c in chunks], [400, 5])
        self.assertEqual(list(batches([])), [])
        self.assertEqual(list(batches(range(5), size=2)), [[0, 1], [2, 3], [4]])
        self.assertEqual(list(parcel_map.batches(range(5), size=2)), [[0, 1], [2, 3], [4]])

        hub = county_data(self.db)
        self.addCleanup(hub.close)
        pid = self.db.create_property(dict(county="Calvert", parcel_id="01-100001"))["id"]
        xref = self.root / "base.dwg"
        xref.write_bytes(b"xref")
        host = self.root / "sheet.dwg"
        host.write_bytes(b"host")
        self.db.catalog_reference(xref, pid)
        self.db.catalog_reference(host, pid)
        with self.db.connection(write=True) as conn:
            host_row = conn.execute(
                "SELECT id,document_id,storage,location FROM versions WHERE source_key=?",
                (os.path.normcase(str(host.resolve())),),
            ).fetchone()
            conn.execute(
                "INSERT INTO cad_reports(document_id,version_id,checked_at,report,body) VALUES(?,?,'',?,'')",
                (host_row["document_id"], host_row["id"],
                 json.dumps({"references": [{"path": "base.dwg"}, {"path": "missing_other.dwg"}]})),
            )
            refs = [{"path": "base.dwg"}, {"path": "missing_other.dwg"}]
            cad_tools.resolve(conn, dict(host_row), refs)
            self.assertEqual([r["state"] for r in refs], ["cataloged", "unverified"])
            rows = parcel_map.property_rows(conn, {"calvert": ["01-100001"]})
            self.assertEqual([r["id"] for r in rows], [pid])

        detail = cad_tools.detail(self.db, host_row["document_id"])
        self.assertEqual([r["state"] for r in detail["report"]["references"]], ["cataloged", "unverified"])

        service = parcel_map.MapService(self.db, hub.get("calvert"), hub=hub)
        self.addCleanup(service.close)
        from contextlib import ExitStack
        with ExitStack() as stack:
            views = service.read_views(["calvert"], stack)
            self.assertIn("calvert", views)


@unittest.skipUnless(os.environ.get("SITEFILE_TEST_POSTGRES_DSN"),"Disposable PostgreSQL required")
class Phase12PostgresTests(unittest.TestCase):
    def test_project_history_postgres(self):
        from sitefile_postgres import PostgresLibrary
        import psycopg
        dsn = os.environ["SITEFILE_TEST_POSTGRES_DSN"]
        schema = "phase12_" + uuid.uuid4().hex
        with tempfile.TemporaryDirectory() as tmp, psycopg.connect(dsn) as server:
            try:
                db = PostgresLibrary(tmp, dsn, schema=schema)
                exercise(self, db)
            finally:
                server.execute(f'DROP SCHEMA "{schema}" CASCADE')
