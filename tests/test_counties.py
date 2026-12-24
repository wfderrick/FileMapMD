"""All 24 Maryland jurisdictions: codes, metadata, download pipeline, and selection."""
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import json
import threading

from app import Server
from library import AppError, Library
import maryland as md
import parcel_map


EXPECTED = {
    "allegany": ("01", "ALLE", "001", "AL"),
    "anne-arundel": ("02", "ANNE", "003", "AA"),
    "baltimore-county": ("04", "BACO", "005", "BA"),
    "baltimore-city": ("03", "BACI", "510", "BC"),
    "calvert": ("05", "CALV", "009", "CA"),
    "caroline": ("06", "CARO", "011", "CO"),
    "carroll": ("07", "CARR", "013", "CR"),
    "cecil": ("08", "CECI", "015", "CE"),
    "charles": ("09", "CHAR", "017", "CH"),
    "dorchester": ("10", "DORC", "019", "DO"),
    "frederick": ("11", "FRED", "021", "FR"),
    "garrett": ("12", "GARR", "023", "GA"),
    "harford": ("13", "HARF", "025", "HA"),
    "howard": ("14", "HOWA", "027", "HO"),
    "kent": ("15", "KENT", "029", "KE"),
    "montgomery": ("16", "MONT", "031", "MO"),
    "prince-georges": ("17", "PRIN", "033", "PG"),
    "queen-annes": ("18", "QUEE", "035", "QA"),
    "st-marys": ("19", "STMA", "037", "SM"),
    "somerset": ("20", "SOME", "039", "SO"),
    "talbot": ("21", "TALB", "041", "TA"),
    "washington": ("22", "WASH", "043", "WA"),
    "wicomico": ("23", "WICO", "045", "WI"),
    "worcester": ("24", "WORC", "047", "WO"),
}


def _row(code, district, number, address, city, lat, lon):
    row = {k: "" for k in md.FIELDS}
    row[md.ACCOUNT] = code + district + number
    row[md.KEYS[0]], row[md.KEYS[1]], row[md.KEYS[2]] = code, district, number
    row["mdp_street_address_mdp_field_address"] = address
    row["mdp_street_address_city_mdp_field_city"] = city
    row["mdp_latitude_mdp_field_digycord_converted_to_wgs84"] = lat
    row["mdp_longitude_mdp_field_digxcord_converted_to_wgs84"] = lon
    return row


class MarylandJurisdictionTests(TestCase):
    def test_catalog_covers_all_24_jurisdictions(self):
        self.assertEqual(set(md.COUNTIES), set(EXPECTED))
        self.assertEqual(len(md.COUNTIES), 24)
        codes, jurs, fips, files = set(), set(), set(), set()
        for slug, (code, jur, fips_code, plats) in EXPECTED.items():
            info = md.COUNTIES[slug]
            self.assertEqual(info["code"], code, slug)
            self.assertEqual(info["jurscode"], jur, slug)
            self.assertEqual(info["fips"], fips_code, slug)
            self.assertEqual(info["plats_cid"], plats, slug)
            self.assertEqual(info["file"], f"{slug}-directory.sqlite3")
            bounds = info["bounds"]
            self.assertLess(bounds["minLat"], bounds["maxLat"])
            self.assertLess(bounds["minLon"], bounds["maxLon"])
            self.assertGreater(bounds["minLat"], 37.8)
            self.assertLess(bounds["maxLat"], 39.8)
            self.assertGreater(bounds["minLon"], -79.6)
            self.assertLess(bounds["maxLon"], -74.9)
            codes.add(code)
            jurs.add(jur)
            fips.add(fips_code)
            files.add(info["file"])
        self.assertEqual(len(codes), 24)
        self.assertEqual(len(jurs), 24)
        self.assertEqual(len(files), 24)
        self.assertIn("'BACO'", parcel_map.ALL_JURSCODES)
        self.assertIn("'BACI'", parcel_map.ALL_JURSCODES)
        self.assertIn("'QUEE'", parcel_map.ALL_JURSCODES)
        self.assertEqual(parcel_map.ALL_JURSCODES.count("'"), 48)

    def test_property_matching_and_account_normalization_for_every_county(self):
        samples = {
            "allegany": ("Allegany", "01-12-345678", "12-345678"),
            "baltimore-city": ("Baltimore City", "03-15-000123", "15-000123"),
            "baltimore-county": ("Baltimore County", "04-08-112233", "08-112233"),
            "montgomery": ("Montgomery", "1603123456", "03-123456"),
            "queen-annes": ("Queen Anne's", "18-04-998877", "04-998877"),
            "worcester": ("Worcester County", "24-01-445566", "01-445566"),
        }
        for slug, (county, raw, expected) in samples.items():
            self.assertEqual(md.county_slug_for_property({"state": "MD", "county": county}), slug)
            self.assertEqual(md.normalize_county_account(slug, raw), expected)
        self.assertEqual(md.county_slug_for_property({"state": "MD", "county": "Baltimore"}), "baltimore-county")
        self.assertEqual(md.normalize_county_account("calvert", "05-01-000012"), "01-000012")
        self.assertEqual(md.normalize_county_account("charles", "0906351583"), "06-351583")
        # Baltimore City alphanumeric block/lot suffixes and spaces must match SDAT formatting.
        self.assertEqual(md.normalize_county_account("baltimore-city", "0302051780 063"), "02-051780063")
        self.assertEqual(md.normalize_county_account("baltimore-city", "0309013903B009"), "09-013903B009")
        self.assertEqual(md.normalize_county_account("baltimore-city", "0311100549 030A"), "11-100549030A")
        self.assertEqual(md.normalize_county_account("baltimore-city", "0322020688A011A"), "22-020688A011A")
        self.assertEqual(md.format_county_account("03", "11", "100549 030A"), "11-100549030A")
        self.assertEqual(md.normalize_county_account("baltimore-county", "0407019466HAR"), "07-019466HAR")
        for noise in ("WATER", "ROW", "NO ID", "NOT LOCATED", "C001612"):
            self.assertEqual(md.normalize_county_account("baltimore-city", noise), "")
        self.assertEqual(md.normalize_county_account("anne-arundel", "020316190236487"), "03-16190236487")
        self.assertEqual(md.normalize_county_account("prince-georges", "17-03-0192062"), "03-0192062")

    def test_download_pipeline_and_search_for_each_jurisdiction(self):
        with TemporaryDirectory() as tmp:
            db = Library(Path(tmp))
            hub = md.CountyHub(db)
            self.addCleanup(hub.close)
            statuses = {item["slug"]: item for item in hub.statuses()}
            self.assertEqual(set(statuses), set(EXPECTED))
            self.assertTrue(all(not item["downloaded"] for item in statuses.values()))
            for slug, (code, jur, _fips, _plats) in EXPECTED.items():
                directory = hub.get(slug)
                number = "000111" if slug in ("calvert", "charles", "st-marys") else "123456"
                sample = [_row(code, "07", number, f"10 {slug} TEST RD", "TESTVILLE", "38.900", "-76.800")]
                md.sync(directory.path, sample=sample, county_code=code)
                found = directory.search({"q": slug})
                self.assertEqual(found["total"], 1, slug)
                self.assertEqual(found["items"][0]["county_code"], code)
                self.assertEqual(found["status"]["slug"], slug)
                self.assertTrue(directory.path.name.endswith(f"{slug}-directory.sqlite3"))
                compact = parcel_map._compact_polygon_features(json.dumps({"features": [{
                    "properties": {"JURSCODE": jur, "ACCTID": code + "07" + number},
                    "geometry": {"type": "Polygon", "coordinates": [[[-76.8, 38.9], [-76.79, 38.9], [-76.79, 38.91], [-76.8, 38.9]]]},
                }]}).encode())
                self.assertEqual(compact[0]["county"], slug)
            refreshed = {item["slug"]: item for item in hub.statuses()}
            self.assertTrue(all(item["downloaded"] for item in refreshed.values()))
            hits = hub.search_quick("TEST RD", limit=24)
            self.assertGreaterEqual(len({item["county_slug"] for item in hits}), 1)

    def test_county_directory_api_selects_any_jurisdiction(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        server = Server(Path(tmp.name), port=0, worker=False)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        host, port = server.server_address[:2]

        def get(path, status=200):
            conn = HTTPConnection(host, port, timeout=5)
            conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})
            response = conn.getresponse()
            data = response.read()
            conn.close()
            self.assertEqual(response.status, status, data[:200])
            return json.loads(data)

        listing = get("/api/counties")
        self.assertEqual(len(listing["items"]), 24)
        self.assertEqual({item["slug"] for item in listing["items"]}, set(EXPECTED))
        unknown = get("/api/calvert/status?county=not-a-county", status=400)
        self.assertIn("Unknown", unknown["error"])
        for slug in ("montgomery", "baltimore-city", "allegany", "worcester"):
            status = get("/api/calvert/status?county=" + slug)
            self.assertEqual(status["slug"], slug)
            self.assertEqual(status["total"], 0)
            directory = get("/api/calvert/directory?county=" + slug)
            self.assertEqual(directory["status"]["slug"], slug)
            self.assertEqual(directory["total"], 0)

        conn = HTTPConnection(host, port, timeout=5)
        body = json.dumps({"county": "not-a-county"}).encode()
        conn.request("POST", "/api/calvert/refresh", body=body, headers={
            "Host": f"127.0.0.1:{port}", "X-Sitefile": "1", "Content-Type": "application/json",
            "Content-Length": str(len(body)), "Origin": f"http://127.0.0.1:{port}",
        })
        response = conn.getresponse()
        payload = json.loads(response.read())
        conn.close()
        self.assertEqual(response.status, 400, payload)
        self.assertIn("Unknown", payload["error"])

    def test_unknown_county_refresh_is_rejected(self):
        with TemporaryDirectory() as tmp:
            db = Library(Path(tmp))
            hub = md.CountyHub(db)
            self.addCleanup(hub.close)
            with self.assertRaises(AppError):
                hub.get("not-a-county")
            with self.assertRaises(AppError):
                md.sync_polygons(Path(tmp) / "x.sqlite3", "not-a-county")
