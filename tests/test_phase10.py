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
            self.assertEqual(len(slugs), 24)
            self.assertTrue({"calvert", "anne-arundel", "prince-georges", "charles", "st-marys",
                             "montgomery", "baltimore-city", "baltimore-county", "allegany"} <= slugs)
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

            # 4x4 (1024x1024) overlay meta-tiles coalesce requests, use png8 for wetlands, and cache on disk
            meta_calls = []
            def fake_meta(url, magic):
                meta_calls.append(url)
                return png

            msvc = parcel_map.MapService(db, hub.get("calvert"), hub=hub, tile_fetcher=fake_meta)
            data, mime = msvc.overlay_meta("wetlands", 14, 4712 // 4, 6300 // 4)
            self.assertEqual((data, mime), (png, "image/png"))
            self.assertIn("size=1024,1024", meta_calls[0])
            self.assertIn("format=png8", meta_calls[0])
            msvc.overlay_meta("contours", 14, 4712 // 4, 6300 // 4)
            self.assertIn("format=png32", meta_calls[1])
            # Cached hit never refetches
            msvc.overlay_meta("wetlands", 14, 4712 // 4, 6300 // 4)
            self.assertEqual(len(meta_calls), 2)
            with self.assertRaises(AppError):
                msvc.overlay_meta("flood", 14, 25, 25)  # outside Maryland

            # Local GIS overlay storage (flood, wetlands, easements), R-tree query, and parcel hit badges
            calv_dir = hub.get("calvert")
            def fake_gis_fetch(url, limit=0, timeout=0, label=""):
                if "returnCountOnly=true" in url:
                    return {"count": 1}
                if "returnIdsOnly=true" in url:
                    return {"objectIdFieldName": "OBJECTID", "objectIds": [1, 2]}
                if "NFHL" in url:
                    return {"features": [
                        {"properties": {"FLD_ZONE": "AE", "ZONE_SUBTY": "", "SFHA_TF": "T"},
                         "geometry": {"type": "Polygon", "coordinates": [[[-76.585, 38.537], [-76.583, 38.537], [-76.583, 38.539], [-76.585, 38.539], [-76.585, 38.537]]]}},
                        {"properties": {"FLD_ZONE": "X", "ZONE_SUBTY": "AREA OF MINIMAL FLOOD HAZARD", "SFHA_TF": "F"},
                         "geometry": {"type": "Polygon", "coordinates": [[[-76.590, 38.537], [-76.586, 38.537], [-76.586, 38.539], [-76.590, 38.539], [-76.590, 38.537]]]}},
                    ]}
                if "MD_Wetlands" in url:
                    return {"features": [
                        {"properties": {"Type": "Estuarine"},
                         "geometry": {"type": "Polygon", "coordinates": [[[-76.585, 38.537], [-76.583, 38.537], [-76.583, 38.539], [-76.585, 38.539], [-76.585, 38.537]]]}},
                    ]}
                return {"features": [
                    {"properties": {"Name": "Heron Woods FCA " + "X" * 140},
                     "geometry": {"type": "Polygon", "coordinates": [[[-76.585, 38.537], [-76.583, 38.537], [-76.583, 38.539], [-76.585, 38.539], [-76.585, 38.537]]]}},
                ]}

            saved = md.sync_gis_overlays(calv_dir.path, "calvert", fetcher=fake_gis_fetch)
            self.assertEqual(saved["counts"]["flood"], 2)
            self.assertGreater(saved["counts"]["wetlands"], 0)
            self.assertGreater(saved["counts"]["easements"], 0)
            st = calv_dir.status()
            self.assertEqual(st["gis_total"], saved["total"])

            # Map query skips minimal-hazard Zone X on canvas but keeps AE
            fl = msvc.gis_layer({"layer": "flood", "counties": "calvert",
                                 "minLat": "38.53", "maxLat": "38.55", "minLon": "-76.60", "maxLon": "-76.57"})
            self.assertEqual(fl["covered"], ["calvert"])
            self.assertEqual(fl["uncovered"], [])
            self.assertEqual([it["k"] for it in fl["items"]], ["AE"])

            # Parcel centroid hit check returns exact flood/wetland/easement matches
            hits = msvc._local_gis_hits("calvert", 38.538, -76.584)
            self.assertEqual(hits["flood"][0]["kind"], "AE")
            self.assertTrue(hits["wetlands"])
            self.assertTrue(hits["easements"])
            xhits = msvc._local_gis_hits("calvert", 38.538, -76.588)
            self.assertEqual(xhits["flood"][0]["kind"], "X")
            with self.assertRaises(AppError):
                msvc.gis_layer({"layer": "contours", "counties": "calvert",
                                "minLat": "38.53", "maxLat": "38.55", "minLon": "-76.60", "maxLon": "-76.57"})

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
        self.assertEqual(len(json.loads(raw_c)["items"]), 24)
        self.req("/api/saved-searches", {"name": "Live Search", "scope": "documents"}, status=201)
        _, raw_demo = self.req("/demo/api/saved-searches")
        self.assertEqual(json.loads(raw_demo)["items"], [])
        headers, csv_data = self.req("/demo/api/export/documents.csv")
        self.assertIn("text/csv", headers["Content-Type"])
        self.assertIn(b"Willow Creek", csv_data)
        self.req("/api/map/overlay/badlayer/14/4712/6300", status=404)
        self.req("/api/map/overlay/flood/14/100/100", status=403)
        self.req("/api/map/overlay-meta/badlayer/14/1178/1575", status=404)
        self.req("/api/map/overlay-meta/flood/14/25/25", status=403)
        self.req("/api/map/gis-layer?layer=contours&minLat=38.5&maxLat=38.6&minLon=-76.6&maxLon=-76.5", status=404)
        _, raw_gl = self.req("/api/map/gis-layer?layer=flood&minLat=38.5&maxLat=38.6&minLon=-76.6&maxLon=-76.5")
        self.assertIn("uncovered", json.loads(raw_gl))
        _, raw_cs = self.req("/api/counties/search?q=heron")
        self.assertIn("items", json.loads(raw_cs))
        _, raw_cm = self.req("/api/matches/county")
        self.assertIn("items", json.loads(raw_cm))
        _, raw_ms = self.req("/api/matches/settings")
        self.assertFalse(json.loads(raw_ms)["auto_assign_exact"])
        _, raw_mg = self.req("/api/matches/groups?mode=folder")
        self.assertIn("items", json.loads(raw_mg))

    def test_smart_matching_pdf_cad_plat_groups_and_auto_assign(self):
        from io import BytesIO
        import matching
        from library import timestamp
        with tempfile.TemporaryDirectory() as tmp:
            db = Library(Path(tmp))
            hub = md.CountyHub(db)
            self.addCleanup(hub.close)
            calv_dir = hub.get("calvert")
            sample = [
                dict(zip(md.FIELDS, (
                    "0501100001", "05", "01", "100001", "1234 Bay View Rd", "Prince Frederick", "20678", "",
                    "0000", "12", "3", "B", "14", "43560", "S", "38.538", "-76.584",
                    "PINE RIDGE", "LT 14 BLK B SEC 3", "SYNTHETIC",
                    "0025", "0010", "0101", "4", "18", "KLP", "2100", "45",
                ))),
                dict(zip(md.FIELDS, (
                    "0501100002", "05", "01", "100002", "5678 Harbor Ln", "Solomons", "20688", "",
                    "0000", "14", "1", "A", "7", "21780", "S", "38.326", "-76.460",
                    "HARBOR POINT", "LT 7 BLK A SEC 1", "SYNTHETIC",
                    "0040", "0008", "0202", "9", "32", "KLP", "3200", "88",
                ))),
            ]
            md.sync(calv_dir.path, sample=sample)

            # 1. Meaningless PDF filename matched via PDF cover page text (Tax Map / Parcel)
            scan_pdf = db.add_document(BytesIO(b"pdf"), 3, "SCAN00482.pdf", {"category": "Boundary survey"})
            with db.connection(write=True) as conn:
                conn.execute("UPDATE versions SET storage='link', source_key='p1', mtime_ns=1, location=? WHERE id=?",
                             (r"\\srv\scans\SCAN00482.pdf", scan_pdf["version_id"]))
                conn.execute("INSERT INTO pdf_jobs(document_id,version_id,mode,state,updated_at) VALUES(?,?,'auto','done',?)",
                             (scan_pdf["id"], scan_pdf["version_id"], timestamp()))
                conn.execute("INSERT INTO pdf_pages(document_id,page_number,method,content) VALUES(?,1,'ocr',?)",
                             (scan_pdf["id"], "CALVERT SURVEY Tax Map 25 Grid 10 Parcel 101"))

            # 2. Meaningless CAD filename matched via CAD title block text (Plat Liber / Folio)
            cad_doc = db.add_document(BytesIO(b"dwg"), 3, "FINAL_REV2.dwg", {"category": "Site plan"})
            with db.connection(write=True) as conn:
                conn.execute("UPDATE versions SET storage='link', source_key='c1', mtime_ns=1, location=? WHERE id=?",
                             (r"\\srv\cad\FINAL_REV2.dwg", cad_doc["version_id"]))
                conn.execute("INSERT INTO cad_reports(document_id,version_id,checked_at,report,body) VALUES(?,?,?,?,?)",
                             (cad_doc["id"], cad_doc["version_id"], timestamp(), "{}", "TITLE BLOCK Plat Liber 9 Folio 32"))

            res = matching.suggest_from_counties(db, hub)
            self.assertEqual(res["found"], 2)
            q = matching.county_queue(db, {})
            by_doc = {it["document_id"]: it for it in q["items"]}
            self.assertEqual(by_doc[scan_pdf["id"]]["parcel_id"], "01-100001")
            self.assertIn("PDF text", by_doc[scan_pdf["id"]]["reason"])
            self.assertEqual(by_doc[cad_doc["id"]]["parcel_id"], "01-100002")
            self.assertIn("CAD drawing", by_doc[cad_doc["id"]]["reason"])

            # 3. One-click Assign all High assigns both cleanly
            hi = matching.accept_high_county(db, hub)
            self.assertEqual(hi["count"], 2)
            self.assertIsNotNone(db.get_document(scan_pdf["id"])["property_id"])
            self.assertIsNotNone(db.get_document(cad_doc["id"])["property_id"])

            # 4. Folder grouping + bulk assign assigns all sibling files in one call
            folder_docs = []
            for idx, name in enumerate(("a.pdf", "b.dwg", "c.pdf")):
                d = db.add_document(BytesIO(name.encode()), len(name), name, {"project_number": "21-0482"})
                with db.connection(write=True) as conn:
                    conn.execute("UPDATE versions SET storage='link', source_key=?, mtime_ns=1, location=? WHERE id=?",
                                 (f"f{idx}", rf"\\srv\Projects\21-0482\{name}", d["version_id"]))
                    db._index(conn, d["id"])
                folder_docs.append(d)
            groups = matching.unassigned_groups(db, {"mode": "folder"})
            self.assertEqual(groups["items"][0]["count"], 3)
            assigned = matching.assign_group(db, hub, "folder", r"\\srv\Projects\21-0482",
                                             county_slug="calvert", account="01-100001")
            self.assertEqual(assigned["count"], 3)

            # 5. Opt-in auto-assign exact full MD account & confirmed project number
            matching.save_settings(db, {"auto_assign_exact": True, "auto_assign_project": True})
            exact_doc = db.add_document(BytesIO(b"deed"), 4, "Deed_05-01-100002.pdf", {})
            proj_doc = db.add_document(BytesIO(b"follow"), 6, "Followup.pdf", {"project_number": "21-0482"})
            with db.connection(write=True) as conn:
                conn.execute("UPDATE versions SET storage='link', source_key='e1', mtime_ns=1, location=? WHERE id=?",
                             (r"\\srv\misc\Deed_05-01-100002.pdf", exact_doc["version_id"]))
                conn.execute("UPDATE versions SET storage='link', source_key='e2', mtime_ns=1, location=? WHERE id=?",
                             (r"\\srv\misc\Followup.pdf", proj_doc["version_id"]))
            auto = matching.suggest_from_counties(db, hub)
            self.assertEqual(auto["auto_assigned_exact"], 1)
            self.assertEqual(auto["auto_assigned_project"], 1)
            self.assertIsNotNone(db.get_document(exact_doc["id"])["property_id"])
            self.assertIsNotNone(db.get_document(proj_doc["id"])["property_id"])

    def test_auto_create_on_assign_and_county_matching(self):
        from io import BytesIO
        import matching
        from library import timestamp
        with tempfile.TemporaryDirectory() as tmp:
            db = Library(Path(tmp))
            hub = md.CountyHub(db)
            self.addCleanup(hub.close)
            calv_dir = hub.get("calvert")
            sample = [
                dict(zip(md.FIELDS, (
                    "0501100001", "05", "01", "100001", "1234 Bay View Rd", "Prince Frederick", "20678", "",
                    "0000", "12", "3", "B", "14", "43560", "S", "38.538", "-76.584",
                    "PINE RIDGE", "LT 14 BLK B SEC 3", "SYNTHETIC",
                    "0025", "0010", "0101", "4", "18", "KLP", "2100", "45",
                ))),
                dict(zip(md.FIELDS, (
                    "0501100002", "05", "01", "100002", "5678 Harbor Ln", "Solomons", "20688", "",
                    "0000", "14", "1", "A", "7", "21780", "S", "38.326", "-76.460",
                    "HARBOR POINT", "LT 7 BLK A SEC 1", "SYNTHETIC",
                    "0040", "0008", "0202", "9", "32", "KLP", "3200", "88",
                ))),
            ]
            md.sync(calv_dir.path, sample=sample)

            # County quick search returns matches for propertyPicker
            hits = hub.search_quick("bay view")
            self.assertEqual([h["parcel_id"] for h in hits], ["01-100001"])

            # ensure_property auto-creates once and is idempotent
            p1 = calv_dir.ensure_property("01-100001")
            p2 = calv_dir.ensure_property("01-100001")
            self.assertEqual(p1["id"], p2["id"])
            self.assertEqual(p1["tax_map"], "0025")

            # Direct assign-parcel auto-creates property for 01-100002 and links document
            doc = db.add_document(BytesIO(b"pdf"), 3, "Boundary.pdf", {"category": "Boundary survey"})
            res = matching.assign_document_to_parcel(db, hub, doc["id"], "calvert", "01-100002")
            self.assertEqual(res["property"]["parcel_id"], "01-100002")
            self.assertEqual(db.get_document(doc["id"])["property_id"], res["property"]["id"])

            # County-directory matching finds unassigned linked file by street address & auto-creates on accept
            sample2 = [
                *sample,
                dict(zip(md.FIELDS, (
                    "0501100003", "05", "01", "100003", "9100 Cedar Creek Ct", "Chesapeake Beach", "20732", "",
                    "0000", "16", "2", "C", "9", "30000", "S", "38.688", "-76.544",
                    "CEDAR CREEK", "LT 9 BLK C SEC 2", "SYNTHETIC",
                    "0011", "0005", "0303", "2", "9", "KLP", "4100", "12",
                ))),
            ]
            md.sync(calv_dir.path, sample=sample2)
            linked_doc = db.add_document(BytesIO(b"dwg"), 3, "House.dwg", {"category": "House location"})
            with db.connection(write=True) as conn:
                conn.execute(
                    "UPDATE versions SET storage='link', source_key='c1', mtime_ns=1, location=? WHERE id=?",
                    (r"\\server\surveys\9100 Cedar Creek Ct\House.dwg", linked_doc["version_id"]),
                )
            scan = matching.suggest_from_counties(db, hub)
            self.assertEqual(scan["found"], 1)
            q = matching.county_queue(db, {})
            self.assertEqual(q["total"], 1)
            self.assertEqual(q["items"][0]["parcel_id"], "01-100003")
            accepted = matching.decide_county(db, hub, linked_doc["id"], "calvert", "01-100003", "accept")
            self.assertEqual(accepted["decision"], "accepted")
            self.assertEqual(db.get_document(linked_doc["id"])["property_id"], accepted["property"]["id"])
