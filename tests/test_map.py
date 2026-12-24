"""Offline tests for Phase 9 interactive parcel map. No real county data or network calls."""
import datetime as dt
from io import BytesIO
import json
import os
from pathlib import Path
import struct
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from unittest.mock import patch

from app import Server
from library import AppError, Library, timestamp
import maryland as md
import parcel_map


def _make_county_rows():
    rows = []
    # Six nearby Calvert parcels around Prince Frederick with real WGS84 coordinates.
    coords = [
        ("01", "100001", "100 MAIN ST", "38.538000", "-76.584000", "1", "A", "1"),
        ("01", "100002", "104 MAIN ST", "38.538300", "-76.584200", "2", "A", "1"),
        ("01", "100003", "108 MAIN ST", "38.538600", "-76.584400", "3", "A", "1"),
        ("01", "100004", "112 MAIN ST", "38.538900", "-76.584600", "4", "A", "1"),
        ("01", "100005", "116 MAIN ST", "38.539200", "-76.584800", "5", "A", "1"),
        ("01", "100006", "200 FAR RD", "38.565000", "-76.595000", "6", "B", "2"),
        ("01", "100007", "300 NO COORDS RD", "", "", "7", "B", "2"),
    ]
    for dist, num, addr, lat, lon, lot, blk, sec in coords:
        rows.append(dict(zip(md.FIELDS, (
            f"05{dist}{num}", "05", dist, num, addr, "Prince Frederick", "20678", "",
            "1234", "55", sec, blk, lot, "43560", "S", lat, lon,
            "EXAMPLE ESTATES", f"LT {lot} BLK {blk} SEC {sec}", "SYNTHETIC TEST",
        ))))
    return rows


class ParcelMapTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Library(Path(tmp.name))
        self.dir = md.Directory(self.db)
        self.addCleanup(self.dir.close)
        md.sync(self.dir.path, sample=_make_county_rows())
        self.map = parcel_map.MapService(self.db, self.dir)

    def _add_prop(self, parcel_id, address="100 MAIN ST"):
        return self.db.create_property({
            "parcel_id": parcel_id, "address": address,
            "county": "Calvert", "state": "MD", "city": "Prince Frederick",
        })

    def _add_doc(self, pid, name, category, days_ago=0, project="CE-100"):
        issued = (dt.date.today() - dt.timedelta(days=days_ago)).isoformat()
        return self.db.add_document(BytesIO(name.encode()), len(name.encode()), name, {
            "property_id": pid, "category": category, "doc_date": issued, "project_number": project,
        })

    def test_metrics_cache_reuses_unchanged_catalog(self):
        prop = self._add_prop("01-100001")
        self._add_doc(prop["id"], "Boundary.dwg", "Boundary survey", days_ago=400)
        first = self.map.summary({"counties": "calvert"})
        second = self.map.summary({"counties": "calvert"})
        self.assertEqual(first["counts"], second["counts"])
        self.assertTrue(self.map._metrics_cache)

    def test_all_five_status_colors_and_filters(self):
        # 1. Previous work (Green): doc older than 90 days
        p_prev = self._add_prop("01-100001", "100 MAIN ST")
        self._add_doc(p_prev["id"], "Boundary.dwg", "Boundary survey", days_ago=400, project="CE-010")

        # 2. Active project (Blue): doc within 90 days
        p_act = self._add_prop("01-100002", "104 MAIN ST")
        self._add_doc(p_act["id"], "Site Plan.pdf", "Site plan", days_ago=10, project="CE-020")

        # 3. Potential match (Yellow): pending suggestion linked to unassigned file
        p_pend = self._add_prop("01-100003", "108 MAIN ST")
        unassigned = self.db.add_document(BytesIO(b"dwg"), 3, "House.dwg", {"category": "House location"})
        with self.db.connection(write=True) as conn:
            conn.execute("UPDATE versions SET storage='link', source_key='k1', mtime_ns=1, location='\\\\s\\h.dwg' WHERE id=?",
                         (unassigned["version_id"],))
            conn.execute("""INSERT INTO match_candidates(document_id,property_id,reason,confidence,property_updated,decision)
                VALUES(?,?,?,?,?,'pending')""", (unassigned["id"], p_pend["id"], "Address", "High", p_pend["updated_at"]))

        # 4. Review (Red): duplicate tax account (two company properties share 01-100004)
        self._add_prop("01-100004", "112 MAIN ST A")
        self._add_prop("01-100004", "112 MAIN ST B")

        # 5. Review (Red) via failed PDF on 01-100005
        p_fail = self._add_prop("01-100005", "116 MAIN ST")
        pdf_doc = self._add_doc(p_fail["id"], "Permit.pdf", "Permit", days_ago=5, project="CE-050")
        with self.db.connection(write=True) as conn:
            conn.execute("""INSERT INTO pdf_jobs(document_id,version_id,mode,state,updated_at)
                VALUES(?,?,'auto','failed',?)""", (pdf_doc["id"], pdf_doc["version_id"], timestamp()))

        summary = self.map.summary()
        self.assertTrue(summary["available"])
        self.assertEqual(summary["total"], 6)  # 7th record has no coords
        self.assertEqual(summary["counts"], {
            "review": 2, "pending": 1, "active": 1, "previous": 1, "none": 1,
        })
        self.assertEqual(summary["categories"]["Boundary survey"], 1)
        self.assertEqual(summary["categories"]["CAD"], 1)
        self.assertEqual(summary["categories"]["Permit"], 1)

        # Background Float32Array has 6 (lon, lat) pairs = 48 bytes
        bg = self.map.background_bytes()
        self.assertEqual(len(bg), 6 * 8)
        lon0, lat0 = struct.unpack("<ff", bg[:8])
        self.assertAlmostEqual(lat0, 38.538, places=4)
        self.assertAlmostEqual(lon0, -76.584, places=4)

        # Status & category filters
        only_review = self.map.viewport({"status": "review"})
        self.assertEqual({p["parcel_id"] for p in only_review["items"]}, {"01-100004", "01-100005"})
        self.assertEqual(only_review["public"], [])

        only_boundary = self.map.viewport({"category": "Boundary survey"})
        self.assertEqual([p["parcel_id"] for p in only_boundary["items"]], ["01-100001"])

        only_cad = self.map.viewport({"category": "CAD"})
        self.assertEqual([p["parcel_id"] for p in only_cad["items"]], ["01-100001"])

        # Search query returns matching parcel regardless of tight viewport
        search = self.map.viewport({"q": "200 far", "minLat": "38.53", "maxLat": "38.54"})
        self.assertEqual([p["parcel_id"] for p in search["public"]], ["01-100006"])

        # Detailed parcel payload includes review reasons & documents
        fail_detail = self.map.parcel({"account": "01-100005"})
        self.assertEqual(fail_detail["status"], "review")
        self.assertIn("failed PDF", fail_detail["summary"]["review_reasons"][0])
        self.assertEqual(len(fail_detail["documents"]), 1)

    def test_neighbor_search_radius_and_boundary_filter(self):
        p1 = self._add_prop("01-100001", "100 MAIN ST")
        self._add_doc(p1["id"], "Old Boundary.dwg", "Boundary survey", days_ago=500)
        p2 = self._add_prop("01-100002", "104 MAIN ST")
        self._add_doc(p2["id"], "Site Plan.pdf", "Site plan", days_ago=20)

        # From 01-100003, 01-100002 is closest (~123 ft), 01-100001 is ~245 ft, 01-100006 is > 1 mile away.
        res = self.map.neighbors({"account": "01-100003", "radius_ft": "1000"})
        ids = [item["parcel_id"] for item in res["items"]]
        self.assertNotIn("01-100003", ids)
        self.assertNotIn("01-100006", ids)
        self.assertEqual(set(ids), {"01-100001", "01-100002", "01-100004", "01-100005"})
        self.assertLessEqual(res["items"][0]["distance_ft"], res["items"][1]["distance_ft"])

        # Filter neighbors to company work with boundary surveys only
        boundary = self.map.neighbors({
            "account": "01-100003", "radius_ft": "1000", "work_only": "1", "category": "Boundary survey",
        })
        self.assertEqual([item["parcel_id"] for item in boundary["items"]], ["01-100001"])

        # Click hit-testing near 01-100001 resolves cleanly
        clicked = self.map.parcel({"lat": "38.53802", "lon": "-76.58402", "max_ft": "500"})
        self.assertEqual(clicked["parcel"]["parcel_id"], "01-100001")

    def test_validation_rejects_bad_parameters(self):
        with self.assertRaises(AppError):
            self.map.viewport({"status": "bogus"})
        with self.assertRaises(AppError):
            self.map.viewport({"minLat": "39", "maxLat": "38"})
        with self.assertRaises(AppError):
            self.map.viewport({"category": "Unknown"})
        with self.assertRaises(AppError):
            self.map.parcel({"account": "99-999999"})
        with self.assertRaises(AppError):
            self.map.neighbors({"account": "01-100001", "radius_ft": "999999"})

    def test_tile_proxy_bounds_validation_and_disk_cache(self):
        calls = []
        png = b"\x89PNG\r\n\x1a\nfake-tile"
        jpg = b"\xff\xd8\xff\xe0fake-sat"

        def fake_fetch(url, magic):
            calls.append(url)
            return jpg if url.endswith("/294") and "Imagery" in url else png

        svc = parcel_map.MapService(self.db, self.dir, tile_fetcher=fake_fetch)
        # Calvert County at z=10, x=294, y=393 is inside the Maryland bounding box.
        data1, mime1 = svc.tile("road", 10, 294, 393)
        data2, mime2 = svc.tile("road", 10, 294, 393)
        self.assertEqual((data1, mime1), (png, "image/png"))
        self.assertEqual((data2, mime2), (png, "image/png"))
        self.assertEqual(len(calls), 1)  # Second request served from local cache.

        sat, sat_mime = svc.tile("satellite", 10, 294, 393)
        self.assertEqual((sat, sat_mime), (jpg, "image/jpeg"))
        self.assertEqual(len(calls), 2)

        # Reject bad layer, out-of-range zoom, out-of-range coordinates, and outside-Maryland tile.
        with self.assertRaises(AppError):
            svc.tile("other", 10, 294, 393)
        with self.assertRaises(AppError):
            svc.tile("road", 3, 1, 1)
        with self.assertRaises(AppError):
            svc.tile("road", 10, 9999, 393)
        with self.assertRaises(AppError) as ctx:
            svc.tile("road", 10, 100, 100)  # Far outside Maryland
        self.assertEqual(ctx.exception.status, 403)

        # Reject mismatched magic bytes without caching.
        bad = parcel_map.MapService(self.db, self.dir, tile_fetcher=lambda *_: b"not-an-image")
        with self.assertRaises(AppError) as ctx:
            bad.tile("labels", 10, 294, 393)
        self.assertEqual(ctx.exception.status, 502)

    def test_parcel_polygons_cache_cap_lru_and_prefetch(self):
        import time
        fetched = []

        def fake_parcels(params):
            fetched.append(params)
            return [{"id": "01-100001", "g": [[[-76.584, 38.538], [-76.583, 38.538],
                                               [-76.583, 38.539], [-76.584, 38.539],
                                               [-76.584, 38.538]]]}]

        # Sample Calvert parcel tile at zoom 15 (near Solomons, MD)
        tx, ty = parcel_map._latlon_to_tile(38.326, -76.460, 15)
        svc = parcel_map.MapService(self.db, self.dir, parcel_fetcher=fake_parcels)
        items1 = svc.parcel_tile(15, tx, ty)
        items2 = svc.parcel_tile(15, tx, ty)
        self.assertEqual(len(items1), 1)
        self.assertEqual(items1, items2)
        self.assertEqual(len(fetched), 1)  # Cached on disk

        shape1 = svc.parcel_shape("01-100001")
        shape2 = svc.parcel_shape("01-100001")
        self.assertEqual(shape1, shape2)
        self.assertEqual(len(fetched), 2)

        with self.assertRaises(AppError):
            svc.parcel_tile(14, tx // 2, ty // 2)
        with self.assertRaises(AppError):
            svc.parcel_tile(15, 100, 100)  # Outside Maryland

        # Compact GeoJSON strips ROW corridors and converts 05-prefixed ACCTIDs
        sample_geo = json.dumps({"features": [
            {"properties": {"ACCTID": "ROW"}, "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]}},
            {"properties": {"ACCTID": "0501000012"}, "geometry": {"type": "Polygon", "coordinates": [[[-76.46, 38.32], [-76.459, 38.32], [-76.459, 38.321], [-76.46, 38.32]]]}},
        ]}).encode()
        compacted = parcel_map._compact_polygon_features(sample_geo)
        self.assertEqual([c["id"] for c in compacted], ["01-000012"])

        # LRU cache eviction keeps newest files under cap
        png = b"\x89PNG\r\n\x1a\n" + b"x" * 200
        cap_svc = parcel_map.MapService(self.db, self.dir, tile_fetcher=lambda *_: png, cache_limit_bytes=450)
        cap_svc.clear_cache()
        cap_svc.tile("road", 10, 294, 393)
        time.sleep(0.02)
        cap_svc.tile("road", 10, 294, 394)
        time.sleep(0.02)
        cap_svc.tile("road", 10, 294, 395)
        removed = cap_svc.prune_cache()
        self.assertGreaterEqual(removed, 1)
        self.assertLessEqual(cap_svc.cache_status()["bytes"], 450)

        for layer in ("road", "both", "satellite"):
            with self.assertRaises(AppError) as blocked:
                cap_svc.start_prefetch({"layer": layer})
            self.assertEqual(blocked.exception.status, 403)
        cleared = cap_svc.clear_cache()
        self.assertEqual(cleared["files"], 0)

    def test_legacy_db_upgrades_to_rtree_and_sql_snapshot(self):
        from contextlib import closing
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            legacy_db = Library(Path(tmp))
            legacy_dir = md.Directory(legacy_db)
            self.addCleanup(legacy_dir.close)
            # Create a legacy-schema snapshot without lat/lon columns, parcel_rtree, or map_cache.
            with closing(sqlite3.connect(legacy_dir.path)) as conn:
                conn.executescript("""
                    CREATE TABLE info (total INTEGER, refreshed TEXT, source_stamp INTEGER);
                    CREATE TABLE accounts (account TEXT PRIMARY KEY, address TEXT NOT NULL, city TEXT NOT NULL, record TEXT NOT NULL);
                    CREATE VIRTUAL TABLE directory_search USING fts5(body, tokenize='unicode61 remove_diacritics 2');
                """)
                rec = {
                    "parcel_id": "01-000012", "county": "Calvert", "state": "MD",
                    "address": "14370 SEDWICK AVE", "city": "SOLOMONS", "zip": "20688",
                    "unit": "", "subdivision_code": "", "plat": "", "section": "", "block": "", "lot": "",
                    "acres": "0.22", "latitude": "38.326159", "longitude": "-76.460381",
                    "legal": "IMPS (Improvements). LT 5 SEC 8 · 14370 SEDWICK AVE · AVONDALE",
                }
                conn.execute("INSERT INTO accounts VALUES(?,?,?,?)", ("01-000012", rec["address"], rec["city"], json.dumps(rec)))
                conn.execute("INSERT INTO directory_search(rowid,body) VALUES(1,?)", ("14370 SEDWICK AVE SOLOMONS AVONDALE LT 5 SEC 8",))
                conn.execute("INSERT INTO info VALUES(1,'2026-12-21T00:00:00+00:00',1)")
                conn.commit()
            self.assertTrue(md.ensure_spatial_index(legacy_dir.path))
            self.assertFalse(md.ensure_spatial_index(legacy_dir.path))  # Idempotent!
            svc = parcel_map.MapService(legacy_db, legacy_dir)
            self.assertEqual(svc.summary()["total"], 1)
            self.assertEqual(len(svc.background_bytes()), 8)
            vp = svc.viewport({"minLat": "38.32", "maxLat": "38.33", "minLon": "-76.47", "maxLon": "-76.45"})
            self.assertEqual([p["parcel_id"] for p in vp["public"]], ["01-000012"])
            self.assertEqual(vp["public"][0]["subdivision_name"], "Avondale")
            self.assertEqual(vp["public"][0]["lot"], "5")
            detail = svc.parcel({"lat": "38.3262", "lon": "-76.4604", "max_ft": "500"})
            self.assertEqual(detail["parcel"]["parcel_id"], "01-000012")
            found = svc.viewport({"q": "Avondale"})
            self.assertEqual([p["parcel_id"] for p in found["public"]], ["01-000012"])

    def test_western_maryland_viewport_and_click_bounds(self):
        # Garrett / Deep Creek sits west of -79.3; padded queries must stay valid.
        garrett = {"minLat": "39.20", "maxLat": "39.73", "minLon": "-79.50", "maxLon": "-78.92"}
        vp = self.map.viewport(garrett)
        self.assertEqual(vp["public"], [])
        self.assertEqual(vp["items"], [])
        padded = {"minLat": "37.00", "maxLat": "40.70", "minLon": "-80.40", "maxLon": "-74.10"}
        self.map.viewport(padded)
        with self.assertRaises(AppError) as missing:
            self.map.parcel({"lat": "39.508", "lon": "-79.380", "max_ft": "500"})
        self.assertNotIn("range", str(missing.exception).lower())
        self.assertIn("parcel", str(missing.exception).lower())
        qmin_lat, qmax_lat, qmin_lon, qmax_lon = parcel_map.MAP_QUERY_BOUNDS
        self.assertLessEqual(qmin_lon, -79.49)
        self.assertGreaterEqual(qmax_lon, -75.04)
        self.assertLessEqual(qmin_lat, 37.88)
        self.assertGreaterEqual(qmax_lat, 39.73)
        js = Path(__file__).resolve().parents[1].joinpath("static", "map.js").read_text(encoding="utf-8")
        self.assertIn("minLon: -80.4", js)
        self.assertIn("maxLon: -74.1", js)
        self.assertNotIn("minLon: -78.8", js)
        self.assertNotIn("maxLon: -75.1", js)


class MapHttpTests(unittest.TestCase):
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

    def get(self, path, status=200):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            conn.request("GET", path)
            res = conn.getresponse()
            data = res.read()
            self.assertEqual(res.status, status, (path, data[:200]))
            return res.headers, data
        finally:
            conn.close()

    def test_live_and_demo_map_routes_are_isolated(self):
        for asset in ("/map.js", "/map.css", "/vendor/maplibre-gl.js", "/vendor/maplibre-gl.css",
                      "/vendor/maplibre-gl-csp-worker.js", "/vendor/maplibre-gl-LICENSE.txt"):
            headers, body = self.get(asset)
            self.assertTrue(body)
            self.assertTrue(headers["ETag"])
        _, map_js = self.get("/map.js")
        _, map_css = self.get("/map.css")
        _, libre_js = self.get("/vendor/maplibre-gl.js")
        self.assertIn(b"maplibregl", libre_js)
        self.assertIn(b"mapLibreInit", map_js)
        self.assertIn(b"/vendor/maplibre-gl.js", map_js)
        self.assertIn(b"MAP_LOT_LINE", map_js)
        self.assertIn(b"rgba(200, 16, 46, 0.92)", map_js)
        self.assertIn(b"rgba(255, 77, 90, 0.96)", map_js)
        self.assertIn(b"mapLotStroke", map_js)
        self.assertIn(b"mapLotSwatch", map_js)
        self.assertIn(b"MD_VIEW_BOUNDS", map_js)
        self.assertIn(b"minLon: -80.4", map_js)
        self.assertIn(b"maxLon: -74.1", map_js)
        self.assertNotIn(b"minLon: -78.8", map_js)
        self.assertIn(b".mapLotSwatch", map_css)
        self.assertIn(b"var(--md-red-2)", map_css)
        # Empty live library has no county snapshot yet.
        _, raw_live = self.get("/api/map/summary")
        live = json.loads(raw_live)
        self.assertFalse(live["available"])
        self.assertEqual(live["total"], 0)
        # Demo library serves deterministic fictional neighborhood parcels.
        _, raw_demo = self.get("/demo/api/map/summary")
        demo_summary = json.loads(raw_demo)
        self.assertTrue(demo_summary["available"])
        self.assertTrue(demo_summary["demo"])
        self.assertGreater(demo_summary["total"], 50)
        self.assertGreater(demo_summary["counts"]["pending"], 0)
        self.assertGreater(demo_summary["counts"]["active"] + demo_summary["counts"]["previous"], 0)
        # Binary background matches total parcel count * 8 bytes.
        headers, bg = self.get("/demo/api/map/background")
        self.assertEqual(headers["Content-Type"], "application/octet-stream")
        self.assertEqual(len(bg), demo_summary["total"] * 8)
        # Clicking a demo parcel returns documents and neighbors.
        _, raw_vp = self.get("/demo/api/map/viewport")
        vp = json.loads(raw_vp)
        self.assertEqual(len(vp["items"]), 8)
        pan = vp["items"][0]["parcel_id"]
        _, raw_detail = self.get("/demo/api/map/parcel?account=" + pan)
        detail = json.loads(raw_detail)
        self.assertEqual(detail["parcel"]["parcel_id"], pan)
        self.assertGreater(len(detail["documents"]), 0)
        self.assertGreater(detail["neighbors_total"], 0)
        # Live endpoint stays isolated from demo.
        self.get("/api/map/parcel?account=" + pan, status=404)
        # Tile route rejects invalid layers and outside-Maryland tiles.
        self.get("/api/map/tile/evil/10/294/393", status=404)
        self.get("/api/map/tile/road/10/100/100", status=403)
        # Demo parcel polygons return fictional lot shapes; cache prefetch disabled in demo.
        tx, ty = parcel_map._latlon_to_tile(38.545, -76.592, 15)
        _, raw_poly = self.get(f"/demo/api/map/parcels/15/{tx}/{ty}")
        self.assertGreater(len(json.loads(raw_poly)), 0)
        # Binary MVT vector tile endpoint serves valid protobuf for z=13..15 and rejects invalid coords.
        mvt_headers, raw_mvt = self.get(f"/demo/api/map/parcels/15/{tx}/{ty}.pbf")
        self.assertEqual(mvt_headers["Content-Type"], "application/x-protobuf")
        self.assertGreater(len(raw_mvt), 20)
        self.assertEqual(raw_mvt[0], 0x1A)  # Field 3 (layer), wire type 2
        self.get(f"/demo/api/map/parcels/12/100/100.pbf", status=404)
        self.get(f"/api/map/parcels/15/100/100.pbf", status=403)
        # Statewide demo MVT tiles succeed for every supported zoom, including border counties.
        for lat, lon in (
            (39.508, -79.380),  # Garrett
            (39.652, -78.762),  # Allegany
            (38.336, -75.085),  # Worcester
            (38.200, -76.450),  # St. Mary's
            (39.290, -76.612),  # Baltimore City
        ):
            for z in (13, 14, 15):
                x, y = parcel_map._latlon_to_tile(lat, lon, z)
                conn = HTTPConnection("127.0.0.1", self.port, timeout=15)
                try:
                    conn.request("GET", f"/demo/api/map/parcels/{z}/{x}/{y}.pbf")
                    res = conn.getresponse()
                    body = res.read()
                    self.assertIn(res.status, (200, 204), (lat, lon, z, res.status, body[:120]))
                    if res.status == 200:
                        self.assertEqual(res.headers["Content-Type"], "application/x-protobuf")
                        self.assertEqual(body[0], 0x1A)
                finally:
                    conn.close()
        _, map_js = self.get("/map.js")
        self.assertIn(b"minzoom: 13", map_js)
        self.assertIn(b"maxzoom: 15", map_js)
        self.assertIn(b"LOT_MIN_ZOOM_LIBRE = 13.0", map_js)
        self.assertIn(b"tileSize: 256", map_js)
        _, raw_cache = self.get("/api/map/cache")
        self.assertIn("limit_mb", json.loads(raw_cache))


def _write_local_polygons(path, rows):
    import sqlite3
    import zlib
    from contextlib import closing
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS polygon_info (total INTEGER NOT NULL, refreshed TEXT NOT NULL)")
        conn.execute("""CREATE TABLE IF NOT EXISTS polygons (
            account TEXT PRIMARY KEY, min_lon REAL NOT NULL, max_lon REAL NOT NULL,
            min_lat REAL NOT NULL, max_lat REAL NOT NULL, geom BLOB NOT NULL
        )""")
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS polygon_rtree USING rtree(id, min_lon, max_lon, min_lat, max_lat)")
        conn.execute("DELETE FROM polygons")
        conn.execute("DELETE FROM polygon_rtree")
        packed = []
        for account, rings in rows:
            xs = [pt[0] for ring in rings for pt in ring]
            ys = [pt[1] for ring in rings for pt in ring]
            packed.append((account, min(xs), max(xs), min(ys), max(ys),
                           zlib.compress(json.dumps(rings, separators=(",", ":")).encode("ascii"))))
        conn.executemany(
            "INSERT INTO polygons(account,min_lon,max_lon,min_lat,max_lat,geom) VALUES(?,?,?,?,?,?)",
            packed,
        )
        conn.execute("""INSERT INTO polygon_rtree(id,min_lon,max_lon,min_lat,max_lat)
            SELECT rowid, min_lon, max_lon, min_lat, max_lat FROM polygons""")
        conn.execute("DELETE FROM polygon_info")
        conn.execute("INSERT INTO polygon_info(total,refreshed) VALUES(?,?)", (len(packed), "2026-12-24T00:00:00+00:00"))
        conn.commit()


class ParcelTileRegressionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Library(Path(tmp.name))
        self.dir = md.Directory(self.db)
        self.addCleanup(self.dir.close)
        md.sync(self.dir.path, sample=_make_county_rows())

    def test_maryland_border_tiles_are_accepted_at_parcel_zooms(self):
        svc = parcel_map.MapService(self.db, self.dir, parcel_fetcher=lambda params: [])
        samples = []
        for slug, info in md.COUNTIES.items():
            b = info["bounds"]
            samples.append((slug, (b["minLat"] + b["maxLat"]) / 2, (b["minLon"] + b["maxLon"]) / 2))
            samples.append((slug + "-sw", b["minLat"] + 0.01, b["minLon"] + 0.01))
            samples.append((slug + "-ne", b["maxLat"] - 0.01, b["maxLon"] - 0.01))
        for slug, lat, lon in samples:
            for z in (13, 14, 15):
                x, y = parcel_map._latlon_to_tile(lat, lon, z)
                data = svc.parcel_mvt_tile(z, x, y)
                self.assertIsInstance(data, (bytes, bytearray), slug)
                items = svc.parcel_tile(15, *parcel_map._latlon_to_tile(lat, lon, 15))
                self.assertIsInstance(items, list, slug)

    def test_dense_local_tile_returns_every_parcel_without_zoom_cap(self):
        lat, lon = 38.538, -76.584
        rows = []
        for i in range(80):
            d = 0.00015
            plat = lat + (i % 10) * d
            plon = lon + (i // 10) * d
            ring = [[plon, plat], [plon + d, plat], [plon + d, plat + d], [plon, plat + d], [plon, plat]]
            rows.append((f"01-{i:06d}", [ring]))
        _write_local_polygons(self.dir.path, rows)
        svc = parcel_map.MapService(self.db, self.dir, parcel_fetcher=lambda params: [])
        tx, ty = parcel_map._latlon_to_tile(lat, lon, 13)
        min_lat, max_lat, min_lon, max_lon = parcel_map._tile_bounds(13, tx, ty)
        items, covered, _uncovered = svc._local_polygons_for_bbox(min_lon, max_lon, min_lat, max_lat)
        self.assertGreaterEqual(len({item["id"] for item in items}), 80)
        self.assertIn("calvert", covered)
        mvt = svc.parcel_mvt_tile(13, tx, ty)
        self.assertGreater(len(mvt), 20)
        for z in (13, 14, 15):
            data = svc.parcel_mvt_tile(z, *parcel_map._latlon_to_tile(lat, lon, z))
            self.assertGreater(len(data), 20, z)
        js = Path(__file__).resolve().parents[1].joinpath("static", "map.js").read_text(encoding="utf-8")
        self.assertIn("minzoom: 13", js)
        self.assertIn("maxzoom: 15", js)
        self.assertIn("LOT_MIN_ZOOM_LIBRE = 13.0", js)
        self.assertNotIn("PARCEL_MVT_LIMITS", Path(parcel_map.__file__).read_text(encoding="utf-8"))

    def test_mvt_encoder_skips_degenerate_and_invalid_geometry(self):
        import mvt_encoder
        z, x, y = 15, *parcel_map._latlon_to_tile(38.535, -76.585, 15)
        good = [[-76.586, 38.534], [-76.584, 38.534], [-76.584, 38.536], [-76.586, 38.534]]
        items = [
            {"id": "01-1", "county": "calvert", "g": [good]},
            {"id": "01-2", "county": "calvert", "g": []},
            {"id": "01-3", "county": "calvert", "g": [[[None, 1], [2, 3], [4, 5]]]},
            {"id": "01-4", "county": "calvert", "g": [[[-76.586, 38.534, 12], [-76.584, 38.534, 12], [-76.584, 38.536, 12], [-76.586, 38.534, 12]]]},
            {"id": "01-5", "county": "café", "g": [good]},
            {"id": None, "county": None, "g": [good]},
            {"id": "01-6", "county": "calvert", "g": [[[float("nan"), 38.5], [-76.58, 38.53], [-76.58, 38.54], [float("nan"), 38.5]]]},
        ]
        data = mvt_encoder.encode_parcels_tile(items, z, x, y)
        self.assertGreater(len(data), 20)
        self.assertEqual(data[0], 0x1A)

    def test_transient_upstream_failure_is_not_cached(self):
        calls = {"n": 0}
        parcel = {"id": "01-100001", "county": "calvert", "g": [[[-76.584, 38.538], [-76.583, 38.538],
                                                              [-76.583, 38.539], [-76.584, 38.539],
                                                              [-76.584, 38.538]]]}

        def flaky(params):
            calls["n"] += 1
            if calls["n"] == 1:
                raise AppError("Parcel boundaries are unavailable offline.", 502)
            return [parcel]

        svc = parcel_map.MapService(self.db, self.dir, parcel_fetcher=flaky)
        tx, ty = parcel_map._latlon_to_tile(38.326, -76.460, 15)
        with self.assertRaises(AppError) as first:
            svc.parcel_tile(15, tx, ty)
        self.assertEqual(first.exception.status, 502)
        items = svc.parcel_tile(15, tx, ty)
        self.assertEqual(items[0]["id"], "01-100001")
        again = svc.parcel_tile(15, tx, ty)
        self.assertEqual(again, items)
        self.assertEqual(calls["n"], 2)
        mvt_calls = {"n": 0}

        def flaky_mvt(params):
            mvt_calls["n"] += 1
            if mvt_calls["n"] == 1:
                raise AppError("Parcel boundaries are unavailable offline.", 502)
            return [parcel]

        mvt_svc = parcel_map.MapService(self.db, self.dir, parcel_fetcher=flaky_mvt)
        mx, my = parcel_map._latlon_to_tile(38.538, -76.584, 15)
        with self.assertRaises(AppError):
            mvt_svc.parcel_mvt_tile(15, mx, my)
        data = mvt_svc.parcel_mvt_tile(15, mx, my)
        self.assertGreater(len(data), 20)
        cached = mvt_svc.parcel_mvt_tile(15, mx, my)
        self.assertEqual(cached, data)
        self.assertEqual(mvt_calls["n"], 2)

    def test_fetch_parcels_pages_past_max_record_count(self):
        pages = {
            0: {
                "features": [
                    {"properties": {"ACCTID": "0501000012", "JURSCODE": "CALV"},
                     "geometry": {"type": "Polygon", "coordinates": [[[-76.46, 38.32], [-76.459, 38.32], [-76.459, 38.321], [-76.46, 38.32]]]}},
                ] * 1000,
                "exceededTransferLimit": True,
            },
            1000: {
                "features": [
                    {"properties": {"ACCTID": "0501000099", "JURSCODE": "CALV"},
                     "geometry": {"type": "Polygon", "coordinates": [[[-76.46, 38.32], [-76.459, 38.32], [-76.459, 38.321], [-76.46, 38.32]]]}},
                ],
            },
        }

        class FakeResponse:
            def __init__(self, payload):
                self._payload = json.dumps(payload).encode()
            def read(self, _n=None):
                return self._payload
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=0):
            from urllib.parse import parse_qs, urlsplit
            query = parse_qs(urlsplit(req.full_url).query)
            if query.get("returnCountOnly", ["false"])[0] == "true":
                return FakeResponse({"count": 1001})
            offset = int(query.get("resultOffset", ["0"])[0])
            return FakeResponse(pages[offset])

        with patch("parcel_map.urlopen", fake_urlopen):
            items = parcel_map._fetch_parcels({
                "geometry": "-76.46,38.32,-76.45,38.33",
                "geometryType": "esriGeometryEnvelope",
                "inSR": "4326",
                "spatialRel": "esriSpatialRelIntersects",
                "where": "1=1",
            })
        ids = {item["id"] for item in items}
        self.assertEqual(ids, {"01-000012", "01-000099"})
