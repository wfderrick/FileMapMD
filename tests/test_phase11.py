"""Regression checks against temporary county, document and project catalogs."""
import csv
import json
from io import BytesIO, StringIO
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

import maryland
import parcel_map
from indexer import Indexer
from library import Library, AppError
import matching
from tests.test_map import _make_county_rows
import workflows


def county_data(db):
    hub = maryland.CountyHub(db)
    rows = _make_county_rows()
    maryland.sync(hub.get("calvert").path, sample=rows)
    row = rows[0].copy()
    row.update({maryland.KEYS[0]: "09", maryland.ACCOUNT: "0901100001",
                maryland.FIELDS[4]: "20 CHARLES TEST"})
    maryland.sync(hub.get("charles").path, sample=[row], county_code="09")
    return hub


class Phase11Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.db = Library(self.base / "Test #11")
        self.hub = county_data(self.db)
        self.addCleanup(self.hub.close)
        self.svc = parcel_map.MapService(self.db, self.hub.get("calvert"), hub=self.hub)
        self.addCleanup(self.svc.close)

    def test_county_identity_in_search_neighbors_and_selection(self):
        q = {"account": "01-100001", "counties": "calvert,charles"}
        with self.assertRaises(AppError) as err:
            self.svc.parcel(q)
        self.assertEqual(err.exception.status, 409)
        for order in ("calvert,charles", "charles,calvert"):
            args = dict(q, counties=order, county="charles")
            detail = self.svc.parcel(args)
            self.assertEqual(detail["parcel"]["address"], "20 CHARLES TEST")
            self.assertEqual(detail["neighbors"][0]["county_slug"], "calvert")
            self.assertEqual(self.svc.neighbors(args)["items"][0]["parcel_id"], q["account"])
        result = self.svc.viewport({"counties": "charles", "q": "charles"})
        self.assertEqual(result["public"][0]["county_slug"], "charles")

    def test_long_county_accounts_retain_the_original_key(self):
        for slug, district, number in [("anne-arundel","02","123456789"),("prince-georges","17","1234567")]:
            meta = maryland.COUNTIES[slug]
            key = meta["code"] + district + number
            account = district + "-" + number
            raw = _make_county_rows()[0]
            raw.update(dict(zip(maryland.FIELDS[:4], (key,meta["code"],district,number))))
            maryland.sync(self.hub.get(slug).path, sample=[raw],county_code=meta["code"])
            self.db.create_property({"county":meta["short"],"parcel_id":account})
            detail = self.svc.parcel({"county":slug,"counties":slug,"account":account})
            self.assertEqual(detail["parcel"]["account_key"],key)
            self.assertEqual(len(detail["properties"]),1)
            polygon = {"type":"Polygon","coordinates":[[[-76,38],[-76,39],[-75,39],[-76,38]]]}
            compact = parcel_map._compact_polygon_features(json.dumps({"features":[{
                "properties":{"JURSCODE":meta["jurscode"],"ACCTID":key},"geometry":polygon}]}))
            self.assertEqual(compact[0]["id"],account)
            self.svc.parcel_fetcher = Mock(return_value=compact)
            self.assertEqual(self.svc.parcel_shape(account,slug)["county"],slug)
            self.assertIn(key,self.svc.parcel_fetcher.call_args.args[0]["where"])

    def test_empty_view_skips_company_metrics_and_point_lookups(self):
        self.db.create_property({"county": "Calvert", "parcel_id": "01-100001"})
        with patch.object(self.db, "connection", side_effect=AssertionError):
            empty = self.svc.viewport({"minLat":"39","maxLat":"39.5","include_public":"0"})
            self.assertEqual(empty["items"], [])
        snapshot = parcel_map._SqlSnapshot
        with patch.object(snapshot, "get", side_effect=AssertionError), patch.object(
                snapshot, "_connect", autospec=True, side_effect=snapshot._connect) as opened:
            self.assertEqual(len(self.svc.viewport({})["items"]), 1)
            self.assertEqual(opened.call_count, 1)

    def test_offline_is_persistent_and_cache_misses_never_fetch(self):
        for offline in (False, True):
            self.svc.set_offline(offline)
            tile, shape = Mock(), Mock()
            svc = parcel_map.MapService(self.db, self.hub.get("calvert"),
                                        tile_fetcher=tile, parcel_fetcher=shape)
            self.assertEqual(svc.offline, offline)
            for fn, args in [(svc.tile, ("satellite",10,294,393)),
                             (svc.overlay_tile, ("contours",14,4712,6300)),
                             (svc.parcel_tile, (15, *parcel_map._latlon_to_tile(38.54,-76.59,15))),
                             (svc.parcel_shape, ("01-100001",))]:
                with self.assertRaises(AppError) as err:
                    fn(*args, cache_only=not offline)
                self.assertEqual(err.exception.status, 404)
            tile.assert_not_called()
            shape.assert_not_called()
            svc.close()

    def test_issue_dates_and_job_overrides(self):
        prop = self.db.create_property({"county":"Calvert", "parcel_id":"01-100001"})
        path = self.base / "old survey.dwg"
        path.write_bytes(b"test")
        os.utime(path, (1112400000, 1112400000))
        self.db.catalog_reference(path, prop["id"])
        self.assertEqual(self.svc.parcel({"account":"01-100001"})["status_label"],
                         "Work on file · date unknown")
        exercise_status(self, self.db, prop, self.svc)

    def test_watch_seen_and_repairs(self):
        root = self.base / "survey"
        root.mkdir()
        file = root / "plan.dwg"
        worker = Indexer(self.db)
        sid = worker.register(root, {"name":"Survey"})["id"]
        wid = workflows.add_watchlist(self.db, {"kind":"source","target_key":sid})["id"]
        file.write_bytes(b"dwg")
        worker.run_once()
        self.assertEqual(workflows.list_watchlists(self.db)["total_alerts"], 1)
        file.unlink()
        worker.command(sid, "scan")
        worker.run_once()
        workflows.ack_watchlist(self.db, wid)
        report = workflows.list_watchlists(self.db)
        self.assertEqual((report["total_alerts"],report["total_unresolved"]), (0,1))
        self.assertEqual(workflows.watch_details(self.db, wid, {})["items"][0]["missing"], 1)
        file.write_bytes(b"restored")
        worker.command(sid, "scan")
        worker.run_once()
        self.assertEqual(workflows.list_watchlists(self.db)["total_unresolved"], 0)

    def test_full_export(self):
        with self.db.connection(write=True) as conn:
            conn.executemany("""INSERT INTO properties(address,city,state,zip,parcel_id,county,owner,notes,updated_at)
                VALUES('TEST','','MD','',?,'Calvert','','','')""", [(str(i),) for i in range(5001)])
        rows = workflows.export_properties_csv(self.db, {}).decode("utf-8-sig")
        self.assertEqual(len(list(csv.reader(StringIO(rows)))), 5002)

    def test_county_scoped_alias(self):
        exercise_scope(self, self.db)

    def test_workflows(self):
        exercise_workflows(self, self.db)


def exercise_scope(case, db):
    meta = {"county_slug":"charles","alias":"BPE","canonical":"Bay Point Estates"}
    for county in ("Calvert","Charles"):
        prop = db.create_property({"county":county, "parcel_id":"01-111111",
                                   "subdivision":meta["canonical"], "lot":"50"})
        db.add_document(BytesIO(b"123"),3,"Charles survey.pdf",{"property_id":prop["id"]})
    with db.connection() as conn:
        before = matching.revision(conn)
    preview = workflows.add_subdivision_alias(db,meta,preview=True)
    case.assertEqual(preview["total"],1)
    case.assertEqual(preview["samples"][0]["county"],"Charles")
    alias = workflows.add_subdivision_alias(db,meta)
    case.assertEqual(db.search_properties({"q":"BPE 50"})["total"],1)
    case.assertEqual(db.search_documents({"q":"BPE 50","format":"PDF"})["total"],1)
    doc = db.add_document(BytesIO(b"123"),3,"Survey.pdf",{})
    with db.connection(write=True) as conn:
        case.assertGreater(matching.revision(conn),before)
        matcher = matching.Matcher(conn)
        matcher.suggest(conn,doc["id"],"Survey.pdf",{"lot":"50","subdivision":"BPE"})
        rows = conn.execute("SELECT property_id FROM match_candidates WHERE document_id=?",(doc["id"],))
        case.assertEqual([r[0] for r in rows],[prop["id"]])
        matcher.suggest(conn,doc["id"],"0901111111.dwg")
        row = conn.execute("SELECT property_id,confidence FROM match_candidates WHERE document_id=?",
                           (doc["id"],)).fetchone()
        case.assertEqual(tuple(row),(prop["id"],"High"))
        matcher.suggest(conn,doc["id"],"01-111111.dwg")
        rows = conn.execute("SELECT confidence FROM match_candidates WHERE document_id=?",(doc["id"],))
        case.assertEqual([r[0] for r in rows],["Review","Review"])
        current = matching.revision(conn)
    workflows.delete_subdivision_alias(db,alias["id"])
    with db.connection() as conn:
        case.assertGreater(matching.revision(conn),current)


def exercise_workflows(case, db):
    prop = db.create_property({"address":"10 Test Rd","subdivision":"Chesapeake Ranch Estates","lot":"14"})
    workflows.add_subdivision_alias(db, {"alias":"CRE","canonical":"Chesapeake Ranch Estates"})
    wid = workflows.add_watchlist(db, {"kind":"property","target_key":prop["id"]})["id"]
    db.add_document(BytesIO(b"123"), 3, "Site plan.pdf", {"property_id":prop["id"]})
    case.assertEqual(workflows.watch_details(db,wid,{})["total"],1)
    case.assertEqual(workflows.list_watchlists(db)["total_alerts"],1)
    case.assertEqual(db.search_properties({"q":"CRE 14"})["total"],1)
    case.assertEqual(db.search_documents({"q":"CRE"})["total"],1)
    case.assertIn(b"Site plan",workflows.export_documents_csv(db,{"q":"CRE"}))
    case.assertIn(b"10 Test",workflows.export_properties_csv(db,{"q":"CRE"}))
    case.assertIn(b"Site plan",workflows.export_property_history_csv(db,prop["id"]))
    for f in ({"drawings":"1","source_id":"2"},{"starred":"1"},{"property_id":str(prop["id"])}):
        workflows.create_saved_search(db, {"name":"Test","filters":f})
        case.assertEqual(workflows.list_saved_searches(db)["items"][0]["filters"],f)


def exercise_status(case, db, prop, svc):
    db.add_document(BytesIO(b"pdf"),3,"Permit.pdf",
                    {"property_id":prop["id"], "project_number":"CE-11", "doc_date":"2006-11-15"})
    for state, expected in (("active","active"),("closed","previous"),("auto","previous")):
        workflows.set_project_state(db, {"project":"ce-11","state":state})
        case.assertEqual(svc.parcel({"account":"01-100001"})["status"], expected)


@unittest.skipUnless(os.environ.get("SITEFILE_TEST_POSTGRES_DSN"), "Disposable PostgreSQL required")
class Phase11PostgresTests(unittest.TestCase):
    def test_exports_map_projects_and_watches(self):
        from sitefile_postgres import PostgresLibrary
        import psycopg
        dsn = os.environ["SITEFILE_TEST_POSTGRES_DSN"]
        schema = "phase11_test_" + uuid.uuid4().hex
        with tempfile.TemporaryDirectory() as tmp, psycopg.connect(dsn) as server:
            db = PostgresLibrary(tmp,dsn,schema=schema)
            try:
                exercise_workflows(self,db)
                exercise_scope(self,db)
                prop = db.create_property({"county":"Calvert", "parcel_id":"01-100001"})
                hub = county_data(db)
                svc = parcel_map.MapService(db, hub.get("calvert"), hub=hub)
                try:
                    exercise_status(self,db,prop,svc)
                    self.assertEqual(len(svc.viewport({})["items"]),1)
                finally:
                    svc.close()
                    hub.close()
            finally:
                server.execute(f'DROP SCHEMA "{schema}" CASCADE')
