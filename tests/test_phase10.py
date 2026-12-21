"""Offline tests for subdivision parsing, 5-county map support, GIS overlays, and Phase 10 workflows."""
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from unittest.mock import patch

from app import Server
from library import AppError, Library
import maryland as md
import matching
import parcel_map
import workflows


class SubdivisionAndCountyTests(unittest.TestCase):
    def test_legal_subdivision_and_plat_parsing(self):
        cases = [
            ({"city": "SOLOMONS", "legal": "IMPS (Improvements). LT 5 SEC 8 · 14370 SEDWICK AVE · AVONDALE"},
             "Avondale", "5", "8", ""),
            ({"city": "SOLOMONS", "legal": "IMPS (Improvements). LT 16 PLAT 6 · 14560 SOLOMONS ISLAND RD · BACK CREEK"},
             "Back Creek", "16", "", "6"),
            ({"city": "LUSBY", "legal": "IMPS (Improvements). LT 1 · MARTHA ADAMS EST"},
             "Martha Adams Est", "1", "", ""),
            ({"city": "LUSBY", "legal": "IMPS (Improvements). 3.72 AC · 2056 TURNER RD · LUSBY"},
             "", "", "", ""),
            ({"city": "ST LEONARD", "legal": "IMPS (Improvements). 5.92 AC · W/S RT 4 · ST LEONARD"},
             "", "", "", ""),
        ]
        for rec, exp_sub, exp_lot, exp_sec, exp_plat in cases:
            parsed = md.parse_legal_details(rec)
            self.assertEqual(parsed["subdivision_name"], exp_sub, rec["legal"])
            self.assertEqual(parsed["parsed_lot"], exp_lot, rec["legal"])
            self.assertEqual(parsed["parsed_section"], exp_sec, rec["legal"])
            self.assertEqual(parsed["parsed_plat"], exp_plat, rec["legal"])

    def test_five_counties_hub_and_gis_overlays(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Library(Path(tmp))
            hub = md.CountyHub(db)
            self.addCleanup(hub.close)
            statuses = hub.statuses()
            slugs = {s["slug"] for s in statuses}
            self.assertEqual(slugs, {"calvert", "anne-arundel", "prince-georges", "charles", "st-marys"})
            self.assertTrue(all(not s["downloaded"] for s in statuses))

            # Normalize Anne Arundel longer account cleanly
            aa_row = {k: "" for k in md.FIELDS}
            aa_row[md.ACCOUNT] = "020316190236487"
            aa_row[md.KEYS[0]] = "02"
            aa_row[md.KEYS[1]] = "03"
            aa_row[md.KEYS[2]] = "16190236487"
            aa_row["mdp_street_address_city_mdp_field_city"] = "ANNAPOLIS"
            norm = md.normalize(aa_row, "02")
            self.assertEqual(norm["county"], "Anne Arundel")
            self.assertEqual(norm["parcel_id"], "03-16190236487")

            # GIS overlay proxy enforces allowlist, Maryland bounds, PNG magic, and caches on disk
            calls = []
            png = b"\x89PNG\r\n\x1a\noverlay"

            def fake_fetch(url, magic):
                calls.append(url)
                return png

            svc = parcel_map.MapService(db, hub.get("calvert"), hub=hub, tile_fetcher=fake_fetch)
            for layer in ("flood", "wetlands", "contours", "easements"):
                data, mime = svc.overlay_tile(layer, 14, 4712, 6300)
                self.assertEqual((data, mime), (png, "image/png"))
            self.assertEqual(len(calls), 4)
            # Second hit served from disk cache
            svc.overlay_tile("flood", 14, 4712, 6300)
            self.assertEqual(len(calls), 4)

            with self.assertRaises(AppError):
                svc.overlay_tile("bogus", 14, 4712, 6300)
            with self.assertRaises(AppError):
                svc.overlay_tile("flood", 14, 100, 100)  # outside Maryland

    def test_five_county_company_property_matching_on_map(self):
        # Verify normalization across all 5 supported counties
        self.assertEqual(md.normalize_county_account("calvert", "05-01-000012"), "01-000012")
        self.assertEqual(md.normalize_county_account("charles", "0906351583"), "06-351583")
        self.assertEqual(md.normalize_county_account("st-marys", "19-05-182005"), "05-182005")
        self.assertEqual(md.normalize_county_account("anne-arundel", "020316190236487"), "03-16190236487")
        self.assertEqual(md.normalize_county_account("prince-georges", "17-03-0192062"), "03-0192062")

        with tempfile.TemporaryDirectory() as tmp:
            db = Library(Path(tmp))
            hub = md.CountyHub(db)
            self.addCleanup(hub.close)

            # Seed one synthetic parcel in Anne Arundel and one in Charles
            def row(code, dist, num, addr, city, lat, lon):
                r = {k: "" for k in md.FIELDS}
                r[md.ACCOUNT] = code + dist + num
                r[md.KEYS[0]], r[md.KEYS[1]], r[md.KEYS[2]] = code, dist, num
                r["mdp_street_address_mdp_field_address"] = addr
                r["mdp_street_address_city_mdp_field_city"] = city
                r["mdp_latitude_mdp_field_digycord_converted_to_wgs84"] = lat
                r["mdp_longitude_mdp_field_digxcord_converted_to_wgs84"] = lon
                return r

            md.sync(hub.get("anne-arundel").path, sample=[row("02", "03", "16190236487", "10 BAY RD", "ANNAPOLIS", "38.978", "-76.492")], county_code="02")
            md.sync(hub.get("charles").path, sample=[row("09", "06", "351583", "20 WALDORF WAY", "WALDORF", "38.624", "-76.939")], county_code="09")

            # Add matching company properties + docs in Anne Arundel & Charles
            aa_prop = db.create_property({"parcel_id": "020316190236487", "address": "10 Bay Rd", "county": "Anne Arundel County", "state": "MD"})
            db.add_document(BytesIO(b"plan"), 4, "AA Site Plan.pdf", {"property_id": aa_prop["id"], "category": "Site plan", "doc_date": "2026-12-15"})
            ch_prop = db.create_property({"parcel_id": "06-351583", "address": "20 Waldorf Way", "county": "Charles", "state": "MD"})
            db.add_document(BytesIO(b"bnd"), 3, "Boundary.dwg", {"property_id": ch_prop["id"], "category": "Boundary survey", "doc_date": "2024-01-10"})

            svc = parcel_map.MapService(db, hub.get("calvert"), hub=hub)
            summary = svc.summary({"counties": "anne-arundel,charles"})
            self.assertEqual(summary["total"], 2)
            self.assertEqual(summary["counts"]["active"], 1)    # Anne Arundel recent doc
            self.assertEqual(summary["counts"]["previous"], 1)  # Charles older doc

            vp = svc.viewport({"counties": "anne-arundel,charles"})
            by_slug = {p["county_slug"]: p for p in vp["items"]}
            self.assertEqual(by_slug["anne-arundel"]["status"], "active")
            self.assertEqual(by_slug["charles"]["status"], "previous")

            detail = svc.parcel({"counties": "anne-arundel", "county": "anne-arundel", "account": "03-16190236487"})
            self.assertEqual(detail["status"], "active")
            self.assertEqual(len(detail["documents"]), 1)

            # County directory search also shows linked company history
            aa_dir = hub.get("anne-arundel").search({"q": "BAY"})
            self.assertEqual(len(aa_dir["items"][0]["company"]), 1)
            self.assertEqual(aa_dir["items"][0]["company"][0]["documents"], 1)


class Phase10WorkflowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Library(Path(tmp.name))

    def test_saved_searches_watchlists_aliases_and_csv(self):
        # Saved searches with pin ordering
        s1 = workflows.create_saved_search(self.db, {"name": "All CAD", "scope": "documents", "filters": {"format": "CAD"}, "pinned": False})
        s2 = workflows.create_saved_search(self.db, {"name": "Solomons Permits", "scope": "documents", "query": "Solomons", "pinned": True})
        items = workflows.list_saved_searches(self.db)["items"]
        self.assertEqual([i["id"] for i in items], [s2["id"], s1["id"]])
        workflows.toggle_saved_search_pin(self.db, s1["id"])
        self.assertTrue(any(i["id"] == s1["id"] and i["pinned"] for i in workflows.list_saved_searches(self.db)["items"]))
        workflows.delete_saved_search(self.db, s2["id"])
        self.assertEqual(len(workflows.list_saved_searches(self.db)["items"]), 1)

        # Watchlist detects new docs and clears after ack
        prop = self.db.create_property({"address": "10 Cove Rd", "subdivision": "Chesapeake Ranch Estates", "lot": "14"})
        watch = workflows.add_watchlist(self.db, {"kind": "property", "target_key": str(prop["id"])})
        self.assertEqual(workflows.list_watchlists(self.db)["total_alerts"], 0)
        self.db.add_document(BytesIO(b"plan"), 4, "plan.pdf", {"property_id": prop["id"], "title": "=CMD|'/C calc'!A0", "project_number": "CE-200"})
        wl = workflows.list_watchlists(self.db)
        self.assertEqual(wl["total_alerts"], 1)
        self.assertEqual(wl["items"][0]["new_docs"], 1)
        workflows.ack_watchlist(self.db, watch["id"])
        self.assertEqual(workflows.list_watchlists(self.db)["total_alerts"], 0)

        # Formula-injection-safe CSV export
        csv_bytes = workflows.export_documents_csv(self.db, {})
        text = csv_bytes.decode("utf-8-sig")
        self.assertIn("'=CMD", text)
        self.assertNotIn(",=CMD", text)

        # Subdivision alias dictionary integrates directly with matching.Matcher
        alias = workflows.add_subdivision_alias(self.db, {"alias": "CRE", "canonical": "Chesapeake Ranch Estates"})
        doc = self.db.add_document(BytesIO(b"d"), 1, "HL.dwg", {"category": "House location"})
        with self.db.connection(write=True) as conn:
            conn.execute("UPDATE versions SET storage='link', source_key='k1', mtime_ns=1, location='\\\\s\\CRE\\Lot 14\\HL.dwg' WHERE id=?",
                         (doc["version_id"],))
            matcher = matching.Matcher(conn)
            matcher.suggest(conn, doc["id"], "CRE/Lot 14/HL.dwg", {"subdivision": "CRE", "lot": "14"})
        q_high = matching.queue(self.db, {"q": "Chesapeake"})
        self.assertEqual(q_high["total"], 1)
        self.assertEqual(matching.queue(self.db, {"q": "nonexistent"})["total"], 0)
        workflows.delete_subdivision_alias(self.db, alias["id"])


class Phase10HttpTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, SITEFILE_POSTGRES_DSN="")
        env.start()
        self.addCleanup(env.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        server = Server(Path(temp.name), port=0)
        self.addCleanup(server.server_close)
        self.port = server.server_port
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    def req(self, path, body=None, status=200):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            headers = {}
            if body is not None:
                headers = {"X-Sitefile": "1", "Content-Type": "application/json"}
                body = json.dumps(body).encode()
            conn.request("GET" if body is None else "POST", path, body=body, headers=headers)
            res = conn.getresponse()
            data = res.read()
            self.assertEqual(res.status, status, (path, data[:200]))
            return res.headers, data
        finally:
            conn.close()

    def test_routes_assets_and_isolation(self):
        for asset in ("/workflows.js", "/workflows.css"):
            self.req(asset)
        _, raw_c = self.req("/api/counties")
        self.assertEqual(len(json.loads(raw_c)["items"]), 5)
        self.req("/api/saved-searches", {"name": "Live Search", "scope": "documents"}, status=201)
        _, raw_demo = self.req("/demo/api/saved-searches")
        self.assertEqual(json.loads(raw_demo)["items"], [])
        headers, csv_data = self.req("/demo/api/export/documents.csv")
        self.assertIn("text/csv", headers["Content-Type"])
        self.assertIn(b"Willow Creek", csv_data)
        self.req("/api/map/overlay/badlayer/14/4712/6300", status=404)
        self.req("/api/map/overlay/flood/14/100/100", status=403)
