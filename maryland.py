"""Local Maryland county reference directories. Refreshes never edit the company catalog."""
import argparse
from contextlib import closing
from decimal import Decimal, InvalidOperation
import json
import re
import sqlite3
import struct
import threading
import time
import zlib
from urllib.error import HTTPError
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request

from calvert import URL, KEYS, ADDRESS, open_portal, account_id, reset_ssl_context
from library import AppError, clean, default_data_dir, paged, query_terms, timestamp, tune_sqlite

ACCOUNT = "account_id_mdp_field_acctid"
FIELDS = (ACCOUNT, *KEYS, *ADDRESS,
          "mdp_street_address_units_mdp_field_strtunt",
          "subdivision_code_mdp_field_subdivsn_sdat_field_37",
          "plat_number_mdp_field_plat_sdat_field_38",
          "section_mdp_field_section_sdat_field_39",
          "block_mdp_field_block_sdat_field_40", "lot_mdp_field_lot_sdat_field_41",
          "c_a_m_a_system_data_land_area_mdp_field_landarea_sdat_field_242",
          "c_a_m_a_system_data_land_unit_of_measure_mdp_field_luom_sdat_field_243",
          "mdp_latitude_mdp_field_digycord_converted_to_wgs84",
          "mdp_longitude_mdp_field_digxcord_converted_to_wgs84",
          *(f"legal_description_line_{i}_mdp_field_legal{i}_sdat_field_{16+i}" for i in (1, 2, 3)),
          "map_mdp_field_map_sdat_field_42",
          "grid_mdp_field_grid_sdat_field_43",
          "parcel_mdp_field_parcel_sdat_field_44",
          "plat_reference_liber_mdp_field_pltliber_sdat_field_267",
          "plat_reference_folio_mdp_field_pltfolio_sdat_field_268",
          "deed_reference_1_clerk_initials_mdp_field_dr1clerk_sdat_field_29",
          "deed_reference_1_liber_mdp_field_dr1liber_sdat_field_30",
          "deed_reference_1_folio_mdp_field_dr1folio_sdat_field_31")
META_URL = "https://opendata.maryland.gov/api/views/ed4q-f8tm.json"
PARCEL_URL = "https://mdgeodata.md.gov/imap/rest/services/PlanningCadastre/MD_ParcelBoundaries/MapServer/0/query"
POLYGON_BATCH = 1000
LOCAL_GIS_LAYERS = ("flood", "wetlands", "easements")
GIS_SOURCES = {
    "flood": (
        ("https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/28",
         "FEMA", "FLD_ZONE,ZONE_SUBTY,SFHA_TF", 1500),
    ),
    "wetlands": (
        ("https://mdgeodata.md.gov/imap/rest/services/Hydrology/MD_Wetlands/MapServer/1",
         "DNR", "Type,Class", 5000),
        ("https://mdgeodata.md.gov/imap/rest/services/Hydrology/MD_Wetlands/MapServer/2",
         "NWI", "Wetland,Code", 5000),
        ("https://mdgeodata.md.gov/imap/rest/services/Hydrology/MD_Wetlands/MapServer/3",
         "SSC", "Type", 5000),
    ),
    "easements": (
        ("https://mdgeodata.md.gov/imap/rest/services/Environment/MD_ProtectedLands/MapServer/0",
         "DNR", "DNRName,DNRType", 5000),
        ("https://mdgeodata.md.gov/imap/rest/services/Environment/MD_ProtectedLands/MapServer/1",
         "Rural Legacy", "RLArea", 5000),
        ("https://mdgeodata.md.gov/imap/rest/services/Environment/MD_ProtectedLands/MapServer/2",
         "MET", "Easement", 5000),
        ("https://mdgeodata.md.gov/imap/rest/services/Environment/MD_ProtectedLands/MapServer/3",
         "FCA", "Name,Type", 5000),
        ("https://mdgeodata.md.gov/imap/rest/services/Environment/MD_ProtectedLands/MapServer/4",
         "MALPF", "Loc_Nm,Category", 5000),
        ("https://mdgeodata.md.gov/imap/rest/services/Environment/MD_ProtectedLands/MapServer/5",
         "Local", "Loc_Nm,Category", 5000),
    ),
}


def _county(slug, code, jurscode, plats_cid, fips, name, short, bounds):
    return {
        "code": code, "jurscode": jurscode, "plats_cid": plats_cid, "fips": fips,
        "name": name, "short": short, "file": f"{slug}-directory.sqlite3", "bounds": bounds,
    }


# All 23 Maryland counties plus Baltimore City. SDAT codes, MD iMAP JURSCODE values,
# Census FIPS county codes, and WGS84 envelopes from MD iMAP physical boundaries.
COUNTIES = {
    "allegany": _county("allegany", "01", "ALLE", "AL", "001", "Allegany County", "Allegany",
                        {"minLat": 39.431, "maxLat": 39.733, "minLon": -79.077, "maxLon": -78.305}),
    "anne-arundel": _county("anne-arundel", "02", "ANNE", "AA", "003", "Anne Arundel County", "Anne Arundel",
                            {"minLat": 38.710, "maxLat": 39.240, "minLon": -76.840, "maxLon": -76.400}),
    "baltimore-county": _county("baltimore-county", "04", "BACO", "BA", "005", "Baltimore County", "Baltimore County",
                                {"minLat": 39.192, "maxLat": 39.731, "minLon": -76.901, "maxLon": -76.320}),
    "baltimore-city": _county("baltimore-city", "03", "BACI", "BC", "510", "Baltimore City", "Baltimore City",
                              {"minLat": 39.187, "maxLat": 39.382, "minLon": -76.721, "maxLon": -76.520}),
    "calvert": _county("calvert", "05", "CALV", "CA", "009", "Calvert County", "Calvert",
                       {"minLat": 38.316, "maxLat": 38.769, "minLon": -76.695, "maxLon": -76.381}),
    "caroline": _county("caroline", "06", "CARO", "CO", "011", "Caroline County", "Caroline",
                        {"minLat": 38.625, "maxLat": 39.152, "minLon": -76.023, "maxLon": -75.697}),
    "carroll": _county("carroll", "07", "CARR", "CR", "013", "Carroll County", "Carroll",
                       {"minLat": 39.345, "maxLat": 39.731, "minLon": -77.322, "maxLon": -76.779}),
    "cecil": _county("cecil", "08", "CECI", "CE", "015", "Cecil County", "Cecil",
                     {"minLat": 39.361, "maxLat": 39.732, "minLon": -76.243, "maxLon": -75.757}),
    "charles": _county("charles", "09", "CHAR", "CH", "017", "Charles County", "Charles",
                       {"minLat": 38.280, "maxLat": 38.720, "minLon": -77.280, "maxLon": -76.720}),
    "dorchester": _county("dorchester", "10", "DORC", "DO", "019", "Dorchester County", "Dorchester",
                          {"minLat": 38.138, "maxLat": 38.708, "minLon": -76.343, "maxLon": -75.692}),
    "frederick": _county("frederick", "11", "FRED", "FR", "021", "Frederick County", "Frederick",
                         {"minLat": 39.213, "maxLat": 39.730, "minLon": -77.687, "maxLon": -77.097}),
    "garrett": _county("garrett", "12", "GARR", "GA", "023", "Garrett County", "Garrett",
                       {"minLat": 39.196, "maxLat": 39.733, "minLon": -79.497, "maxLon": -78.918}),
    "harford": _county("harford", "13", "HARF", "HA", "025", "Harford County", "Harford",
                       {"minLat": 39.292, "maxLat": 39.731, "minLon": -76.579, "maxLon": -76.050}),
    "howard": _county("howard", "14", "HOWA", "HO", "027", "Howard County", "Howard",
                      {"minLat": 39.093, "maxLat": 39.374, "minLon": -77.195, "maxLon": -76.686}),
    "kent": _county("kent", "15", "KENT", "KE", "029", "Kent County", "Kent",
                    {"minLat": 38.998, "maxLat": 39.388, "minLon": -76.288, "maxLon": -75.746}),
    "montgomery": _county("montgomery", "16", "MONT", "MO", "031", "Montgomery County", "Montgomery",
                          {"minLat": 38.926, "maxLat": 39.364, "minLon": -77.527, "maxLon": -76.878}),
    "prince-georges": _county("prince-georges", "17", "PRIN", "PG", "033", "Prince George's County", "Prince George's",
                              {"minLat": 38.530, "maxLat": 39.130, "minLon": -77.120, "maxLon": -76.670}),
    "queen-annes": _county("queen-annes", "18", "QUEE", "QA", "035", "Queen Anne's County", "Queen Anne's",
                           {"minLat": 38.829, "maxLat": 39.271, "minLon": -76.385, "maxLon": -75.738}),
    "st-marys": _county("st-marys", "19", "STMA", "SM", "037", "St. Mary's County", "St. Mary's",
                        {"minLat": 38.030, "maxLat": 38.520, "minLon": -76.950, "maxLon": -76.320}),
    "somerset": _county("somerset", "20", "SOME", "SO", "039", "Somerset County", "Somerset",
                        {"minLat": 37.914, "maxLat": 38.304, "minLon": -76.067, "maxLon": -75.531}),
    "talbot": _county("talbot", "21", "TALB", "TA", "041", "Talbot County", "Talbot",
                      {"minLat": 38.563, "maxLat": 38.954, "minLon": -76.353, "maxLon": -75.886}),
    "washington": _county("washington", "22", "WASH", "WA", "043", "Washington County", "Washington",
                          {"minLat": 39.314, "maxLat": 39.732, "minLon": -78.373, "maxLon": -77.459}),
    "wicomico": _county("wicomico", "23", "WICO", "WI", "045", "Wicomico County", "Wicomico",
                        {"minLat": 38.217, "maxLat": 38.571, "minLon": -75.931, "maxLon": -75.297}),
    "worcester": _county("worcester", "24", "WORC", "WO", "047", "Worcester County", "Worcester",
                         {"minLat": 37.985, "maxLat": 38.462, "minLon": -75.670, "maxLon": -75.039}),
}
COUNTY_BY_CODE = {info["code"]: (slug, info) for slug, info in COUNTIES.items()}
COUNTY = KEYS[0] + "='05'"
BATCH = 2500

_NOISE_SUBDIV = {
    "IMPS", "IMPROVEMENTS", "VACANT", "LAND", "LOT", "PROP", "PROPERTY", "POWER LINE",
    "NO ID", "UNKNOWN", "FICTIONAL SAMPLE", "SYNTHETIC TEST", "NONE", "N/A", "DEED",
    "WATERFRONT", "RESIDENTIAL", "COMMERCIAL", "INDUSTRIAL", "AGRICULTURAL",
    "FARM", "MARSH", "TIMBER", "WOODED", "CONDO", "CONDOMINIUM", "ROW", "ACCESS",
    "EASEMENT", "CEMETERY", "CHURCH", "SCHOOL", "COUNTY", "STATE", "TOWN", "CITY",
    "SOLOMONS ISLAND", "CHESAPEAKE BAY", "PATUXENT RIVER",
}
_ROAD_SUFFIX = re.compile(
    r"\b(?:RD|ROAD|ST|STREET|AVE|AVENUE|LN|LANE|DR|DRIVE|CT|COURT|WAY|BLVD|PKWY|HWY|RT|RTE|PL|PLACE|CIR|CIRCLE|TRL|TRAIL|PT|POINT)\b\.?$",
    re.I,
)
_AREA_TOKEN = re.compile(r"^\d[\d,.]*(?:\s*(?:AC|ACRES?|SF|SQ\.?\s*FT\.?|SQFT))?(?:\s+PARTS?\b.*)?$", re.I)
_DIR_PREFIX = re.compile(r"^(?:[NSEW]/[S]|END|OFF|ADJ|NEAR|OPPOSITE)\b", re.I)
_PLAT_CLUE = re.compile(r"\b(?:LT|LOT|BLK|BLOCK|SEC|SECTION|PLAT|SUBD|SUBDIV|EST|ESTATES|PROP|PARCEL)\b", re.I)
_LEGAL_LOT = re.compile(r"\b(?:LT|LOT)\.?\s+([0-9]+[A-Z]?|[A-Z])\b", re.I)
_LEGAL_BLK = re.compile(r"\b(?:BLK|BLOCK)\.?\s+([A-Z0-9]{1,5})\b", re.I)
_LEGAL_SEC = re.compile(r"\b(?:SEC|SECTION)\.?\s+([A-Z0-9]{1,5})\b", re.I)
_LEGAL_PLAT = re.compile(r"\bPLAT\.?\s+([A-Z0-9-]{1,10})\b", re.I)
_BODY_LABELS = (
    ("lot", re.compile(r"\b(?:LT|LOT)\.?\s+([A-Z0-9]+)\b", re.I)),
    ("block", re.compile(r"\b(?:BLK|BLOCK)\.?\s+([A-Z0-9]+)\b", re.I)),
    ("section", re.compile(r"\b(?:SEC|SECTION)\.?\s+([A-Z0-9]+)\b", re.I)),
)
_IMPS_PREFIX = re.compile(r"^IMPS\s*\(Improvements\)\.?\s*", re.I)
_SUBDIV_PLACE = re.compile(
    r"\b(?:EST|ESTATES|CREEK|HARBOR|HEIGHTS|WOODS|RIDGE|COVE|MEADOWS?|POINT|LANDING|BAY|SHORES|VILLAGE|HILLS?|GARDENS?|PARK)\b",
    re.I,
)
_SUBDIV_HINT = re.compile(
    r"\b(?:EST|ESTATES|SUBD|HEIGHTS|WOODS|SHORES|COVE|LANDING|VILLAGE|RANCH|CREEK|ACRES|FARMS?|MANOR|TERRACE|HILLS?|COMMONS|HARBOR)\b",
    re.I,
)
_LOT_SEGMENT = re.compile(
    r"(?:[NSEW]\s+1/2\s+)?(?:LT|LOT|BLK|BLOCK|SEC|SECTION|PLAT|PARCEL|PT|PART)[\sA-Z0-9./&-]*",
    re.I,
)
_HOUSE_NUMBER = re.compile(r"^\d+\s+")
_QUERY_TOKEN = re.compile(r"[^\W_]+")
_QUERY_VALUE = re.compile(r"(?:[A-Za-z]{0,2}\d+[A-Za-z]{0,3}|[A-Za-z])")
_ACREAGE = re.compile(r"\d{1,12}(?:\.\d{1,10})?")
_ACCOUNT_KEY = re.compile(r"[0-9]{2}[0-9A-Za-z ]{6,22}")
_CALVERT_KEY = re.compile(r"05[0-9]{8}")


def parse_legal_details(record):
    """Extract subdivision and missing lot/block/section/plat conservatively from SDAT legal text."""
    legal = (record.get("legal") or "").strip()
    city = (record.get("city") or "").strip().upper()
    out = {"subdivision_name": "", "parsed_lot": "", "parsed_block": "", "parsed_section": "", "parsed_plat": ""}
    if not legal:
        return out
    cleaned = _IMPS_PREFIX.sub("", legal).strip()
    if m := _LEGAL_LOT.search(cleaned):
        out["parsed_lot"] = m.group(1).upper()
    if m := _LEGAL_BLK.search(cleaned):
        out["parsed_block"] = m.group(1).upper()
    if m := _LEGAL_SEC.search(cleaned):
        out["parsed_section"] = m.group(1).upper()
    if m := _LEGAL_PLAT.search(cleaned):
        out["parsed_plat"] = m.group(1).upper()

    has_clue = bool(_PLAT_CLUE.search(cleaned) or record.get("lot") or record.get("section") or record.get("plat"))
    segments = [seg.strip(" .") for seg in cleaned.split("·") if seg.strip(" .")]
    has_area_seg = any(_AREA_TOKEN.match(seg) for seg in segments)
    # Prefer the last non-address, non-area, non-city segment when there's a plat/lot/estate/area clue.
    for seg in reversed(segments):
        upper = seg.upper()
        if upper in _NOISE_SUBDIV or (city and upper == city):
            continue
        if _AREA_TOKEN.match(seg) or _DIR_PREFIX.match(seg):
            continue
        if _HOUSE_NUMBER.match(seg) and _ROAD_SUFFIX.search(seg):
            continue
        if _ROAD_SUFFIX.search(seg) and not _SUBDIV_PLACE.search(seg):
            continue
        # Skip pure "LT 5 SEC 8" / "PARCEL 499R" segments
        if _LOT_SEGMENT.fullmatch(seg):
            continue
        if not has_clue and not has_area_seg and not _SUBDIV_HINT.search(seg):
            continue
        if has_area_seg and not has_clue and any(ch.isdigit() for ch in seg):
            continue
        if not any(ch.isalpha() for ch in seg) or len(seg) < 3 or len(seg) > 80:
            continue
        out["subdivision_name"] = seg.title()
        break
    return out


def format_county_account(code: str, district: str, number: str) -> str:
    """Format an SDAT account key as district-account for any Maryland jurisdiction."""
    clean_num = re.sub(r"\s+", "", number).upper() if code not in ("05", "09", "19") else number
    if code in ("05", "09", "19") and len(district) == 2 and re.fullmatch(r"\d{6}", clean_num):
        return f"{district}-{clean_num}"
    return f"{district}-{clean_num}" if district and clean_num else (district + clean_num)
SCHEMA = """
CREATE TABLE IF NOT EXISTS info (total INTEGER, refreshed TEXT, source_stamp INTEGER);
CREATE TABLE IF NOT EXISTS accounts (
    account TEXT PRIMARY KEY, address TEXT NOT NULL, city TEXT NOT NULL, record TEXT NOT NULL,
    lat REAL, lon REAL, subdivision_name TEXT NOT NULL DEFAULT '',
    parsed_lot TEXT NOT NULL DEFAULT '', parsed_block TEXT NOT NULL DEFAULT '',
    parsed_section TEXT NOT NULL DEFAULT '', parsed_plat TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS by_street ON accounts(address,city,account);
CREATE INDEX IF NOT EXISTS by_subdivision ON accounts(subdivision_name);
CREATE VIRTUAL TABLE IF NOT EXISTS directory_search USING fts5(body, tokenize='unicode61 remove_diacritics 2');
CREATE VIRTUAL TABLE IF NOT EXISTS parcel_rtree USING rtree(id, min_lon, max_lon, min_lat, max_lat);
CREATE TABLE IF NOT EXISTS map_cache (
    key TEXT PRIMARY KEY, total INTEGER NOT NULL, bounds TEXT NOT NULL, coords BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS polygon_info (total INTEGER NOT NULL, refreshed TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS polygons (
    account TEXT PRIMARY KEY,
    min_lon REAL NOT NULL, max_lon REAL NOT NULL,
    min_lat REAL NOT NULL, max_lat REAL NOT NULL,
    geom BLOB NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS polygon_rtree USING rtree(id, min_lon, max_lon, min_lat, max_lat);
"""
_EXTRA_ACCOUNT_COLS = (
    ("lat", "REAL"),
    ("lon", "REAL"),
    ("subdivision_name", "TEXT NOT NULL DEFAULT ''"),
    ("parsed_lot", "TEXT NOT NULL DEFAULT ''"),
    ("parsed_block", "TEXT NOT NULL DEFAULT ''"),
    ("parsed_section", "TEXT NOT NULL DEFAULT ''"),
    ("parsed_plat", "TEXT NOT NULL DEFAULT ''"),
)


def _spatial_fields(record):
    lat_s = record.get("latitude", "")
    lon_s = record.get("longitude", "")
    lat = lon = None
    if lat_s and lon_s:
        try:
            la, lo = float(lat_s), float(lon_s)
            if 37.0 < la < 41.0 and -80.0 < lo < -74.0:
                lat, lon = la, lo
        except ValueError:
            pass
    parsed = parse_legal_details(record)
    subdiv = record.get("subdivision_name") or parsed["subdivision_name"]
    return (
        lat, lon, subdiv,
        record.get("lot") or parsed["parsed_lot"],
        record.get("block") or parsed["parsed_block"],
        record.get("section") or parsed["parsed_section"],
        record.get("plat") or parsed["parsed_plat"],
    )


def _rebuild_map_cache(conn):
    """Build the SQLite R-tree and packed Float32Array background blob in one pass."""
    conn.execute("DELETE FROM parcel_rtree")
    buf = bytearray()
    total = 0
    min_lat = min_lon = float("inf")
    max_lat = max_lon = float("-inf")
    rows = conn.execute("SELECT rowid, lat, lon FROM accounts WHERE lat IS NOT NULL AND lon IS NOT NULL ORDER BY rowid")
    rtree_batch = []
    for rowid, lat, lon in rows:
        rtree_batch.append((rowid, lon, lon, lat, lat))
        buf.extend(struct.pack("<ff", lon, lat))
        total += 1
        if lat < min_lat:
            min_lat = lat
        if lat > max_lat:
            max_lat = lat
        if lon < min_lon:
            min_lon = lon
        if lon > max_lon:
            max_lon = lon
        if len(rtree_batch) >= 5000:
            conn.executemany("INSERT INTO parcel_rtree(id,min_lon,max_lon,min_lat,max_lat) VALUES(?,?,?,?,?)", rtree_batch)
            rtree_batch.clear()
    if rtree_batch:
        conn.executemany("INSERT INTO parcel_rtree(id,min_lon,max_lon,min_lat,max_lat) VALUES(?,?,?,?,?)", rtree_batch)
    bounds = (
        {"minLat": round(min_lat, 6), "maxLat": round(max_lat, 6),
         "minLon": round(min_lon, 6), "maxLon": round(max_lon, 6)}
        if total else COUNTIES["calvert"]["bounds"]
    )
    conn.execute(
        "INSERT OR REPLACE INTO map_cache(key,total,bounds,coords) VALUES('bg',?,?,?)",
        (total, json.dumps(bounds), bytes(buf)),
    )
    return total, bounds


def ensure_spatial_index(path) -> bool:
    """Upgrade an existing county snapshot in-place with SQL lat/lon columns, R-tree, and blob cache."""
    if not Path(path).exists():
        return False
    with closing(_connect(path)) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(accounts)")}
        if not cols:
            return False
        has_all_cols = all(name in cols for name, _ in _EXTRA_ACCOUNT_COLS)
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        has_cache = (
            "map_cache" in tables and "parcel_rtree" in tables
            and conn.execute("SELECT 1 FROM map_cache WHERE key='bg'").fetchone() is not None
        )
        if has_all_cols and has_cache:
            return False
        conn.execute("BEGIN IMMEDIATE")
        for name, ddl in _EXTRA_ACCOUNT_COLS:
            if name not in cols:
                conn.execute(f"ALTER TABLE accounts ADD COLUMN {name} {ddl}")
        conn.execute("CREATE INDEX IF NOT EXISTS by_subdivision ON accounts(subdivision_name)")
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS parcel_rtree USING rtree(id, min_lon, max_lon, min_lat, max_lat)")
        conn.execute("CREATE TABLE IF NOT EXISTS map_cache (key TEXT PRIMARY KEY, total INTEGER NOT NULL, bounds TEXT NOT NULL, coords BLOB NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS polygon_info (total INTEGER NOT NULL, refreshed TEXT NOT NULL)")
        conn.execute("""CREATE TABLE IF NOT EXISTS polygons (
            account TEXT PRIMARY KEY, min_lon REAL NOT NULL, max_lon REAL NOT NULL,
            min_lat REAL NOT NULL, max_lat REAL NOT NULL, geom BLOB NOT NULL
        )""")
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS polygon_rtree USING rtree(id, min_lon, max_lon, min_lat, max_lat)")
        if not has_all_cols:
            updates = []
            for rowid, blob in conn.execute("SELECT rowid, record FROM accounts"):
                rec = json.loads(blob)
                updates.append((*_spatial_fields(rec), rowid))
                if len(updates) >= 5000:
                    conn.executemany(
                        "UPDATE accounts SET lat=?,lon=?,subdivision_name=?,"
                        "parsed_lot=?,parsed_block=?,parsed_section=?,parsed_plat=? WHERE rowid=?",
                        updates,
                    )
                    updates.clear()
            if updates:
                conn.executemany(
                    "UPDATE accounts SET lat=?,lon=?,subdivision_name=?,"
                    "parsed_lot=?,parsed_block=?,parsed_section=?,parsed_plat=? WHERE rowid=?",
                    updates,
                )
        _rebuild_map_cache(conn)
        conn.commit()
        return True


def _read_url(url, *, limit=16 * 1024**2, timeout=90, label="Maryland Open Data"):
    req = Request(url, headers={"User-Agent": "FileMapMD/1.0 (local civil engineering catalog)", "Accept": "application/json"})
    last_error = ""
    for attempt in range(5):
        try:
            with open_portal(req, timeout=timeout) as response:
                return json.loads(response.read(limit))
        except HTTPError as exc:
            last_error = f"HTTP {exc.code}"
            if exc.code not in (403, 408, 429, 500, 502, 503, 504) or attempt == 4:
                break
            delay = min(20.0, 2.0 * (2 ** attempt))
            if exc.code == 429 and exc.headers.get("Retry-After", "").isdigit():
                delay = max(delay, min(30.0, float(exc.headers["Retry-After"])))
            time.sleep(delay)
        except (ValueError, OSError) as exc:
            reason = getattr(exc, "reason", None)
            if reason is not None:
                detail = type(reason).__name__ if isinstance(reason, BaseException) else str(reason)[:60]
                last_error = f"{type(exc).__name__}: {detail}"
                if "SSLCert" in detail:
                    reset_ssl_context()
            else:
                last_error = type(exc).__name__
            if attempt == 4:
                break
            time.sleep(min(16.0, 2.0 * (2 ** attempt)))
    detail = f" ({last_error})" if last_error else ""
    raise AppError(f"{label} was unavailable or rate-limited{detail}. Retry in a moment.")


def _read(params=None):
    url = META_URL if params is None else URL + "?" + urlencode(params)
    return _read_url(url)


def _source(county_code="05"):
    where = KEYS[0] + f"='{county_code}'"
    metadata = _read()
    counts = _read({"$select": "count(*) as total", "$where": where})
    try:
        stamp = int(metadata["rowsUpdatedAt"])
        total = int(counts[0]["total"])
        names = {c["fieldName"] for c in metadata["columns"]}
        if not 0 < total <= 800000 or not stamp or not set(FIELDS).issubset(names):
            raise ValueError
    except (KeyError, IndexError, TypeError, ValueError):
        raise AppError("The Maryland dataset structure or account count could not be verified.") from None
    return total, stamp


def _value(row, key):
    value = row.get(key)
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > 1000 or "\0" in value:
        raise AppError("The portal returned an invalid property field.")
    return " ".join(value.split())


def _acreage(area, unit):
    if unit not in ("S", "A") or not _ACREAGE.fullmatch(area):
        return ""
    value = Decimal(area)
    if not value:
        return ""
    if unit == "S":
        value /= 43560
    return format(value, ".5f").rstrip("0").rstrip(".") or ""


def normalize(row, county_code="05"):
    if not isinstance(row, dict):
        raise AppError("Invalid Maryland record.")
    (key, county, district, number, address, city, postal, unit, subdivision, plat, section, block,
     lot, area, measure, lat, lon, legal1, legal2, legal3, tax_map, grid, parcel_no,
     plat_liber, plat_folio, deed_clerk, deed_liber, deed_folio) = [_value(row, f) for f in FIELDS]
    legal = (legal1, legal2, legal3)
    if county != county_code or not key.startswith(county_code) or not _ACCOUNT_KEY.fullmatch(key):
        raise AppError("Encountered a mismatched Maryland tax account.")
    if county_code == "05" and (key != county + district + number or not _CALVERT_KEY.fullmatch(key) or len(district) != 2):
        raise AppError("Encountered a mismatched Calvert County tax account.")
    try:
        if not (37 < Decimal(lat) < 41 and -80 < Decimal(lon) < -74):
            lat = lon = ""
    except InvalidOperation:
        lat = lon = ""
    slug_info = COUNTY_BY_CODE.get(county_code)
    county_name = slug_info[1]["short"] if slug_info else "Calvert"
    record = dict(
        parcel_id=format_county_account(county_code, district, number),
        account_key=key,
        county_code=county_code,
        county=county_name, state="MD",
        address=address, city=city, zip=postal, unit=unit,
        subdivision_code="" if subdivision == "0000" else subdivision,
        plat=plat, section=section, block=block, lot=lot,
        tax_map=tax_map, grid=grid, parcel_no=parcel_no,
        plat_liber=plat_liber, plat_folio=plat_folio,
        deed_clerk=deed_clerk, deed_liber=deed_liber, deed_folio=deed_folio,
        area=area, measure=measure, acres=_acreage(area, measure),
        latitude=lat, longitude=lon, legal=" · ".join(filter(None, legal)),
    )
    parsed = parse_legal_details(record)
    if parsed["subdivision_name"]:
        record["subdivision_name"] = parsed["subdivision_name"]
    return record


def _body(record):
    account = record["parcel_id"].replace("-", "")
    code = record.get("county_code", "05")
    terms = [record[k] for k in ("address", "unit", "city", "zip", "parcel_id", "county", "state", "legal")]
    terms.extend([account, code + account, code + " " + record["parcel_id"]])
    if record.get("account_key") and record["account_key"] != code + account:
        terms.append(record["account_key"])
    if record.get("subdivision_name"):
        terms.append(record["subdivision_name"])
    for field in ("subdivision_code", "plat", "lot", "block", "section"):
        if record[field]:
            terms.extend([field.replace("_", " "), record[field]])
    for label, field in (("tax map", "tax_map"), ("map", "tax_map"), ("grid", "grid"), ("parcel", "parcel_no"),
                         ("liber", "plat_liber"), ("folio", "plat_folio"), ("liber", "deed_liber"), ("folio", "deed_folio")):
        if record.get(field):
            terms.extend([label, record[field]])
    # Expand explicit labels for search only. Never infer a confirmed lot or subdivision.
    for name, pattern in _BODY_LABELS:
        for value in pattern.findall(record["legal"]):
            terms.extend([name, value])
    return " ".join(terms)


def _terms(query):
    # A lot number must match the label as a phrase, not an unrelated street or section number.
    tokens = _QUERY_TOKEN.findall(clean(query, 300))
    labels = {"lot": "lot", "lt": "lot", "section": "section", "sec": "section",
              "block": "block", "blk": "block", "plat": "plat"}
    clauses = []
    i = 0
    while i < len(tokens):
        label = labels.get(tokens[i].lower())
        if (label and i + 1 < len(tokens) and
                _QUERY_VALUE.fullmatch(tokens[i+1])):
            clauses.append(f'"{label} {tokens[i+1]}"')
            i += 2
        else:
            clauses.append(query_terms(tokens[i]))
            i += 1
    return " AND ".join(clauses)


def _connect(path, *, readonly=False, mmap=True):
    if readonly:
        conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    else:
        conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    tune_sqlite(conn, readonly=readonly)
    if not mmap:
        conn.execute("PRAGMA mmap_size=0")
    return conn


def _snapshot(conn):
    row = conn.execute("SELECT * FROM info").fetchone()
    return dict(row) if row else {"total": 0, "refreshed": "", "source_stamp": 0}


def sync(path, progress=lambda n, total: None, cancelled=lambda: False, sample=None, county_code="05"):
    """Publish the complete new snapshot in one transaction. Readers see the previous commit."""
    where_base = KEYS[0] + f"='{county_code}'"
    with closing(_connect(path)) as conn:
        tune_sqlite(conn, wal=True)
        conn.executescript(SCHEMA)
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            raise AppError("Another directory refresh is in progress.") from None
        total, stamp = (_source() if county_code == "05" else _source(county_code)) if sample is None else (len(sample), 0)
        progress(0, total)
        conn.execute("DELETE FROM accounts")
        conn.execute("DELETE FROM directory_search")
        conn.execute("DELETE FROM parcel_rtree")
        conn.execute("DELETE FROM map_cache")
        previous, count = "", 0
        account_rows, search_rows = [], []

        def flush_rows():
            if not account_rows:
                return
            conn.executemany(
                "INSERT INTO accounts(rowid,account,address,city,record,lat,lon,"
                "subdivision_name,parsed_lot,parsed_block,parsed_section,parsed_plat) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                account_rows,
            )
            conn.executemany("INSERT INTO directory_search(rowid,body) VALUES(?,?)", search_rows)
            account_rows.clear()
            search_rows.clear()

        while count < total:
            if cancelled():
                raise AppError("Refresh cancelled.")
            where = where_base + (f" AND {ACCOUNT}>'{previous}'" if previous else "")
            rows = _read({"$select": ",".join(FIELDS), "$where": where, "$order": ACCOUNT,
                          "$limit": min(BATCH, total - count)}) if sample is None else sample
            if not isinstance(rows, list) or not rows or len(rows) > total - count:
                raise AppError("Incomplete county response. Refresh stopped.")
            for row in rows:
                record = normalize(row, county_code)
                key = record.get("account_key") or (county_code + record["parcel_id"].replace("-", ""))
                if key <= previous:
                    raise AppError("Duplicate or out-of-order tax account. Refresh stopped.")
                previous = key
                count += 1
                sp = _spatial_fields(record)
                account_rows.append(
                    (count, record["parcel_id"], record["address"], record["city"],
                     json.dumps(record, ensure_ascii=False), *sp)
                )
                search_rows.append((count, _body(record)))
                if len(account_rows) >= 500:
                    flush_rows()
            flush_rows()
            progress(count, total)
            if sample is None and count < total:
                time.sleep(0.15)  # Polite pacing to avoid Socrata rate-limiting.
        if sample is None and (total, stamp) != (_source() if county_code == "05" else _source(county_code)):
            raise AppError("Maryland updated the source during refresh. Please retry.")
        if cancelled():
            raise AppError("Refresh cancelled.")
        _rebuild_map_cache(conn)
        conn.execute("DELETE FROM info")
        conn.execute("INSERT INTO info VALUES(?,?,?)", (total, timestamp(), stamp))
        conn.commit()
        return _snapshot(conn)


def _ring_lonlat(ring, precision=6):
    out = []
    if not ring:
        return out
    for pt in ring:
        try:
            lon = float(pt[0])
            lat = float(pt[1])
        except (TypeError, ValueError, IndexError):
            continue
        if lon == lon and lat == lat and abs(lon) != float("inf") and abs(lat) != float("inf"):
            out.append([round(lon, precision), round(lat, precision)])
    return out


def parcel_parts(geom):
    """Flat exterior rings followed by their holes. h stores the interior ring indices."""
    coords = geom.get("coordinates") or []
    polygons = [coords] if geom.get("type") == "Polygon" else coords if geom.get("type") == "MultiPolygon" else []
    rings, holes = [], []
    for polygon in polygons:
        for i, raw in enumerate(polygon):
            ring = _ring_lonlat(raw)
            if len(ring) < 3 or len(ring) != len(raw):
                return {"g": [], "h": []}
            if ring[0] != ring[-1]:
                ring.append(ring[0])
            if len(ring) < 4:
                return {"g": [], "h": []}
            if i:
                holes.append(len(rings))
            rings.append(ring)
    return {"g":rings, "h":holes}


def _extract_poly_rings(geom, precision=6):
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    if gtype == "Polygon" and coords and coords[0]:
        ring = _ring_lonlat(coords[0], precision)
        return [ring] if len(ring) >= 3 else []
    if gtype == "MultiPolygon" and coords:
        rings = []
        for poly in coords:
            if not poly or not poly[0]:
                continue
            ring = _ring_lonlat(poly[0], precision)
            if len(ring) >= 3:
                rings.append(ring)
        return rings
    return []


def _exceeded_transfer_limit(payload) -> bool:
    if not isinstance(payload, dict):
        return False
    if payload.get("exceededTransferLimit"):
        return True
    props = payload.get("properties")
    return isinstance(props, dict) and bool(props.get("exceededTransferLimit"))


def _gis_clip(value, limit):
    text = " ".join(str(value or "").replace("\x00", "").split())
    if len(text) <= limit:
        return text
    return text[:limit - 1].rstrip() + "…"


def _gis_feature_meta(layer, source_tag, props):
    if layer == "flood":
        zone = _gis_clip(props.get("FLD_ZONE"), 24).upper()
        sub = _gis_clip(props.get("ZONE_SUBTY"), 80)
        if not zone:
            return "", ""
        if sub and "MINIMAL" not in sub.upper():
            label = f"Zone {zone} · {sub}"
        elif zone == "X":
            label = "Zone X (minimal)"
        else:
            label = f"Zone {zone}"
        return zone, _gis_clip(label, 100)
    if layer == "wetlands":
        detail = next(
            (str(props.get(k) or "").strip() for k in ("Type", "Wetland", "Class", "Code") if props.get(k)),
            "",
        )
        if detail.lower() == "upland":
            return "", ""
        return source_tag, _gis_clip(f"{source_tag} · {detail}" if detail else source_tag, 100)
    detail = next(
        (str(props.get(k) or "").strip() for k in ("Name", "DNRName", "RLArea", "Easement", "Loc_Nm", "Category", "DNRType", "Type") if props.get(k)),
        "",
    )
    return source_tag, _gis_clip(f"{source_tag} · {detail}" if detail else source_tag, 100)


def sync_gis_overlays(path, county_slug, progress=lambda done, total: None, cancelled=lambda: False,
                      fetcher=None, layers=LOCAL_GIS_LAYERS):
    """Download FEMA flood zones, MD wetlands, and protected lands/easements into the county SQLite DB."""
    if county_slug not in COUNTIES:
        raise AppError("Unknown Maryland county.")
    meta = COUNTIES[county_slug]
    b = meta["bounds"]
    env = f"{b['minLon']},{b['minLat']},{b['maxLon']},{b['maxLat']}"
    read_json = fetcher or (lambda url, limit=24 * 1024**2, timeout=60, label="GIS service":
                            _read_url(url, limit=limit, timeout=timeout, label=label))
    specs = []
    expected = 0
    for layer in layers:
        for base_url, tag, out_fields, batch in GIS_SOURCES.get(layer, ()):
            label = "FEMA NFHL" if layer == "flood" else "MD iMAP"
            count_url = base_url + "/query?" + urlencode({
                "where": "1=1", "geometry": env, "geometryType": "esriGeometryEnvelope",
                "inSR": "4326", "spatialRel": "esriSpatialRelIntersects",
                "returnCountOnly": "true", "f": "json",
            })
            resp = read_json(count_url, limit=2 * 1024**2, timeout=30, label=label)
            cnt = int(resp.get("count") or 0)
            if cnt > 0:
                specs.append((layer, base_url, tag, out_fields, batch, cnt, label))
                expected += cnt
    if not expected:
        raise AppError(f"No public GIS overlay features returned for {meta['name']}.")
    progress(0, expected)
    rows = []
    counts = {layer: 0 for layer in layers}
    fetched = 0
    for layer, base_url, tag, out_fields, batch, cnt, label in specs:
        if layer == "flood":
            ids_resp = read_json(base_url + "/query?" + urlencode({
                "where": "1=1",
                "geometry": env,
                "geometryType": "esriGeometryEnvelope",
                "inSR": "4326",
                "spatialRel": "esriSpatialRelIntersects",
                "returnIdsOnly": "true",
                "f": "json",
            }), limit=8 * 1024**2, timeout=45, label=label)
            oids = ids_resp.get("objectIds") or []
            if not isinstance(oids, list):
                oids = []
            chunks = [oids[i:i + 200] for i in range(0, len(oids), 200)]
            for oid_batch in chunks:
                if cancelled():
                    raise AppError("GIS overlay download cancelled.")
                query = urlencode({
                    "objectIds": ",".join(str(x) for x in oid_batch),
                    "outFields": out_fields,
                    "outSR": "4326",
                    "returnGeometry": "true",
                    "geometryPrecision": "5",
                    "maxAllowableOffset": "0.00003",
                    "f": "geojson",
                })
                payload = read_json(base_url + "/query?" + query, limit=32 * 1024**2, timeout=60, label=label)
                features = payload.get("features")
                if not isinstance(features, list) or not features:
                    continue
                for feat in features:
                    rings = _extract_poly_rings(feat.get("geometry") or {}, precision=5)
                    if not rings:
                        continue
                    kind, flabel = _gis_feature_meta(layer, tag, feat.get("properties") or {})
                    if not kind:
                        continue
                    xs = [pt[0] for ring in rings for pt in ring]
                    ys = [pt[1] for ring in rings for pt in ring]
                    if not xs or not ys:
                        continue
                    blob = zlib.compress(json.dumps(rings, separators=(",", ":")).encode("ascii"), level=6)
                    rows.append((layer, kind, flabel, min(xs), max(xs), min(ys), max(ys), blob))
                    counts[layer] += 1
                fetched += len(features)
                progress(min(fetched, expected), expected)
                time.sleep(0.15)
            continue
        offset = 0
        while True:
            if cancelled():
                raise AppError("GIS overlay download cancelled.")
            query = urlencode({
                "where": "1=1",
                "geometry": env,
                "geometryType": "esriGeometryEnvelope",
                "inSR": "4326",
                "spatialRel": "esriSpatialRelIntersects",
                "outFields": out_fields,
                "outSR": "4326",
                "returnGeometry": "true",
                "geometryPrecision": "5",
                "maxAllowableOffset": "0.00003",
                "resultOffset": str(offset),
                "resultRecordCount": str(batch),
                "f": "geojson",
            })
            payload = read_json(base_url + "/query?" + query, limit=32 * 1024**2, timeout=75, label=label)
            features = payload.get("features")
            if not isinstance(features, list) or not features:
                break
            for feat in features:
                geom = feat.get("geometry") or {}
                rings = _extract_poly_rings(geom, precision=5)
                if not rings:
                    continue
                kind, flabel = _gis_feature_meta(layer, tag, feat.get("properties") or {})
                if not kind:
                    continue
                xs = [pt[0] for ring in rings for pt in ring]
                ys = [pt[1] for ring in rings for pt in ring]
                if not xs or not ys:
                    continue
                blob = zlib.compress(json.dumps(rings, separators=(",", ":")).encode("ascii"), level=6)
                rows.append((layer, kind, flabel, min(xs), max(xs), min(ys), max(ys), blob))
                counts[layer] += 1
            fetched += len(features)
            progress(min(fetched, expected), expected)
            if len(features) < batch or not payload.get("exceededTransferLimit", len(features) >= batch):
                if len(features) < batch:
                    break
            offset += len(features)
            time.sleep(0.12)
    if cancelled():
        raise AppError("GIS overlay download cancelled.")
    if not rows:
        raise AppError(f"No GIS overlay polygons saved for {meta['name']}.")
    stamp = timestamp()
    with closing(_connect(path)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""CREATE TABLE IF NOT EXISTS gis_info (
            total INTEGER NOT NULL, refreshed TEXT NOT NULL, counts TEXT NOT NULL DEFAULT '{}'
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS gis_features (
            layer TEXT NOT NULL, kind TEXT NOT NULL, label TEXT NOT NULL,
            min_lon REAL NOT NULL, max_lon REAL NOT NULL,
            min_lat REAL NOT NULL, max_lat REAL NOT NULL, geom BLOB NOT NULL
        )""")
        conn.execute("CREATE INDEX IF NOT EXISTS gis_features_layer ON gis_features(layer)")
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS gis_rtree USING rtree(id, min_lon, max_lon, min_lat, max_lat)")
        conn.execute("DELETE FROM gis_features")
        conn.execute("DELETE FROM gis_rtree")
        conn.executemany(
            "INSERT INTO gis_features(layer,kind,label,min_lon,max_lon,min_lat,max_lat,geom) VALUES(?,?,?,?,?,?,?,?)",
            rows,
        )
        conn.execute("""INSERT INTO gis_rtree(id,min_lon,max_lon,min_lat,max_lat)
            SELECT rowid, min_lon, max_lon, min_lat, max_lat FROM gis_features""")
        conn.execute("DELETE FROM gis_info")
        conn.execute("INSERT INTO gis_info(total,refreshed,counts) VALUES(?,?,?)",
                     (len(rows), stamp, json.dumps(counts)))
        conn.commit()
    return {"total": len(rows), "refreshed": stamp, "counts": counts}


def sync_polygons(path, county_slug, progress=lambda done, total: None, cancelled=lambda: False):
    """Download MD iMAP parcel boundary polygons into the county's local SQLite DB."""
    if county_slug not in COUNTIES:
        raise AppError("Unknown Maryland county.")
    meta = COUNTIES[county_slug]
    jur = meta["jurscode"]
    where = f"JURSCODE='{jur}' AND ACCTID IS NOT NULL AND ACCTID<>'ROW' AND ACCTID<>'NO ID'"
    count_url = PARCEL_URL + "?" + urlencode({"where": where, "returnCountOnly": "true", "f": "json"})
    count_resp = _read_url(count_url, limit=2 * 1024**2, timeout=30, label="MD iMAP")
    expected = int(count_resp.get("count") or 0)
    if expected <= 0:
        raise AppError(f"MD iMAP returned no parcel count for {meta['name']}.")
    progress(0, expected)
    merged = {}
    seen = set()
    skipped = 0
    offset = 0
    fetched = 0
    while fetched < expected:
        if cancelled():
            raise AppError("Polygon download cancelled.")
        query = urlencode({
            "where": where,
            "outFields": "OBJECTID,ACCTID,JURSCODE",
            "outSR": "4326",
            "returnGeometry": "true",
            "geometryPrecision": "6",
            "orderByFields": "OBJECTID",
            "resultOffset": str(offset),
            "resultRecordCount": str(POLYGON_BATCH),
            "f": "geojson",
        })
        payload = _read_url(PARCEL_URL + "?" + query, limit=24 * 1024**2, timeout=60, label="MD iMAP")
        features = payload.get("features")
        if not isinstance(features,list) or not features or fetched+len(features)>expected:
            raise AppError(f"Incomplete parcel download ({fetched} of {expected}). Previous boundaries retained.")
        for feat in features:
            props = feat.get("properties") or {}
            oid = props.get("OBJECTID",feat.get("id"))
            identity = str(oid) if oid is not None else json.dumps(feat,sort_keys=True)
            if identity in seen:
                raise AppError("Repeated parcel feature. Previous boundaries retained.")
            seen.add(identity)
            pan = normalize_county_account(county_slug,str(props.get("ACCTID") or ""))
            parts = parcel_parts(feat.get("geometry") or {})
            if not pan or not parts["g"]:
                skipped += 1
                continue
            group = merged.setdefault(pan,{"g":[],"h":[]})
            base = len(group["g"])
            group["h"].extend(base+n for n in parts["h"])
            group["g"].extend(parts["g"])
        fetched += len(features)
        progress(fetched,expected)
        if fetched == expected:
            break
        if len(features)<POLYGON_BATCH and not _exceeded_transfer_limit(payload):
            raise AppError(f"Incomplete parcel download ({fetched} of {expected}). Previous boundaries retained.")
        offset += len(features)
        time.sleep(0.1)
    if cancelled():
        raise AppError("Polygon download cancelled.")
    if not merged:
        raise AppError(f"MD iMAP returned no parcel polygons for {meta['name']}.")
    rows = []
    for pan, parts in merged.items():
        rings = parts["g"]
        xs = [pt[0] for ring in rings for pt in ring]
        ys = [pt[1] for ring in rings for pt in ring]
        if not xs or not ys:
            skipped += 1
            continue
        min_lon, max_lon, min_lat, max_lat = min(xs), max(xs), min(ys), max(ys)
        if not (36.0 <= min_lat <= max_lat <= 42.0 and -81.0 <= min_lon <= max_lon <= -73.0):
            skipped += 1
            continue
        blob = zlib.compress(json.dumps(parts, separators=(",", ":")).encode("ascii"), level=6)
        rows.append((pan, min_lon, max_lon, min_lat, max_lat, blob))
    if not rows:
        raise AppError(f"MD iMAP returned no valid parcel polygons for {meta['name']}. Previous boundaries retained.")
    if fetched >= 20 and len(rows) < fetched * 0.55:
        raise AppError(
            f"Parcel geometry coverage dropped ({len(rows)} valid of {fetched} fetched). Previous boundaries retained."
        )
    stamp = timestamp()
    with closing(_connect(path)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("CREATE TABLE IF NOT EXISTS polygon_info (total INTEGER NOT NULL, refreshed TEXT NOT NULL)")
        prev_row = conn.execute("SELECT total FROM polygon_info LIMIT 1").fetchone()
        prev_total = int(prev_row[0]) if prev_row and prev_row[0] else 0
        if prev_total >= 20 and len(rows) < prev_total * 0.75:
            conn.rollback()
            raise AppError(
                f"Parcel geometry count dropped sharply ({len(rows)} vs {prev_total} cached). Previous boundaries retained."
            )
        conn.execute("""CREATE TABLE IF NOT EXISTS polygons (
            account TEXT PRIMARY KEY, min_lon REAL NOT NULL, max_lon REAL NOT NULL,
            min_lat REAL NOT NULL, max_lat REAL NOT NULL, geom BLOB NOT NULL
        )""")
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS polygon_rtree USING rtree(id, min_lon, max_lon, min_lat, max_lat)")
        conn.execute("DELETE FROM polygons")
        conn.execute("DELETE FROM polygon_rtree")
        conn.executemany(
            "INSERT INTO polygons(account,min_lon,max_lon,min_lat,max_lat,geom) VALUES(?,?,?,?,?,?)",
            rows,
        )
        conn.execute("""INSERT INTO polygon_rtree(id,min_lon,max_lon,min_lat,max_lat)
            SELECT rowid, min_lon, max_lon, min_lat, max_lat FROM polygons""")
        conn.execute("DELETE FROM polygon_info")
        conn.execute("INSERT INTO polygon_info(total,refreshed) VALUES(?,?)", (len(rows), stamp))
        conn.commit()
    return {"total": len(rows), "refreshed": stamp, "features": fetched, "skipped": skipped}


_COUNTY_ALIAS_EXTRAS = {
    "anne-arundel": ("anne arundel", "aa", "aa county"),
    "baltimore-county": ("baltimore", "baltimore county", "baco"),
    "baltimore-city": ("baltimore city", "baltimore city county", "baci", "city of baltimore"),
    "prince-georges": ("prince george's", "prince georges", "prince george's county", "prince georges county", "pg", "pg county"),
    "queen-annes": ("queen anne's", "queen annes", "queen anne", "queen anne's county", "queen annes county"),
    "st-marys": ("st. mary's", "st mary's", "st marys", "saint mary's", "saint marys",
                 "st. mary's county", "st marys county", "saint mary's county"),
}


def _county_matchers():
    matchers = {}
    for slug, info in COUNTIES.items():
        names = {
            slug.replace("-", " "),
            info["short"].lower(),
            info["name"].lower(),
            info["jurscode"].lower(),
        }
        names.update(_COUNTY_ALIAS_EXTRAS.get(slug, ()))
        matchers[slug] = tuple(sorted(n for n in names if n))
    return matchers


_COUNTY_MATCHERS = _county_matchers()


def county_slug_for_property(prop) -> str:
    """Return the Maryland jurisdiction slug for a company property, or '' if unmatched."""
    state = (prop["state"] or "").strip().lower()
    if state not in ("md", "maryland", ""):
        return ""
    county = (prop["county"] or "").strip().lower()
    if county in _COUNTY_MATCHERS["baltimore-city"]:
        return "baltimore-city"
    for slug, names in _COUNTY_MATCHERS.items():
        if slug == "baltimore-city":
            continue
        if county in names:
            return slug
    return ""


def normalize_county_account(county_slug: str, value: str) -> str:
    """Normalize a tax account string into DD-... matching accounts.account for that county."""
    meta = COUNTIES.get(county_slug)
    if not meta:
        return ""
    raw_value = (value or "").strip()
    compact = re.sub(r"[\s.-]", "", raw_value).upper()
    code = meta["code"]
    if county_slug == "calvert":
        if not re.fullmatch(r"\d{6,20}", compact):
            return ""
        try:
            return account_id(compact)
        except ValueError:
            return ""
    # Strip optional leading 2-digit county code when length indicates it's included.
    if county_slug in ("charles", "st-marys"):
        if not re.fullmatch(r"\d{6,20}", compact):
            return ""
        if len(compact) == 10 and compact.startswith(code):
            compact = compact[2:]
        if len(compact) == 8:
            return f"{compact[:2]}-{compact[2:]}"
        return ""
    # Remaining Maryland jurisdictions use a 2-digit district plus a variable-length account,
    # which can include block/lot suffix letters (e.g., Baltimore City 0311100549 030A).
    if not re.fullmatch(r"\d{2}[0-9A-Z]{4,18}", compact):
        return ""
    if "-" in raw_value:
        parts = [re.sub(r"[^0-9A-Za-z]", "", p).upper() for p in raw_value.split("-") if p.strip()]
        if len(parts) == 3 and parts[0] == code and re.fullmatch(r"\d{2}", parts[1]):
            return f"{parts[1]}-{parts[2]}"
        if len(parts) == 2 and re.fullmatch(r"\d{2}", parts[0]) and len(parts[1]) >= 4:
            return f"{parts[0]}-{parts[1]}"
    if compact.startswith(code) and len(compact) >= 8:
        compact = compact[2:]
    if len(compact) >= 6 and compact[:2].isdigit():
        return f"{compact[:2]}-{compact[2:]}"
    return ""


def _company(conn, accounts, county_slug="calvert"):
    """Match exact Maryland county tax accounts to company properties."""
    if not accounts or county_slug not in COUNTIES:
        return {}
    meta = COUNTIES[county_slug]
    code = meta["code"]
    names = _COUNTY_MATCHERS[county_slug]
    codes = [prefix + pan.replace("-", "") for pan in accounts for prefix in ("", code)]
    normalized = "replace(replace(replace(upper(trim(parcel_id)),'-',''),'.',''),' ','')"
    rows = conn.execute(
        f"""SELECT p.id,p.address,p.parcel_id,
        (SELECT count(*) FROM documents d WHERE d.property_id=p.id) AS documents,
        (SELECT count(DISTINCT lower(trim(d.project_number))) FROM documents d
            WHERE d.property_id=p.id AND trim(d.project_number)<>'') AS projects
        FROM properties p WHERE {normalized} IN ({','.join('?' for _ in codes)})
        AND lower(trim(county)) IN ({','.join('?' for _ in names)})
        AND lower(trim(state)) IN ('md','maryland','') ORDER BY p.id""",
        [*codes, *names],
    )
    linked = {}
    for row in rows:
        pan = normalize_county_account(county_slug, row["parcel_id"])
        if pan:
            linked.setdefault(pan, []).append(dict(row))
    return linked


def account_for(prop):
    if (prop["county"].strip().lower() in ("calvert", "calvert county")
            and prop["state"].strip().lower() in ("md", "maryland", "")):
        try:
            return account_id(re.sub(r"[\s.-]", "", prop["parcel_id"]))
        except ValueError:
            pass
    return ""


def _fictional():
    rows = []
    for n, street, lot, block, section in (
            (1, "10 Heron Reach Way", "14", "B", "3"),
            (2, "12 Heron Reach Way", "15", "B", "3"),
            (3, "5 Osprey Walk", "14", "C", "2"),
            (4, "", "16", "B", "3")):
        rows.append(dict(zip(FIELDS, ("0599" + f"{n:06}", "05", "99", f"{n:06}", street,
            "Sample Harbor", "00000", "", "1234", "82", section, block, lot, "54450", "S",
            "", "", "HERON REACH", f"LT {lot} BLK {block} SEC {section}", "FICTIONAL SAMPLE",
            "0021", "0014", f"010{n}", "12", "45", "KLP", "4120", "188"))))
    return rows


class Directory:
    def __init__(self, db, demo=False, county_slug="calvert", download_lock=None):
        self.db = db
        self.demo = demo
        self.county_slug = county_slug if county_slug in COUNTIES else "calvert"
        meta = COUNTIES[self.county_slug]
        self.county_code = meta["code"]
        self.county_name = meta["name"]
        self.path = db.data_dir / meta["file"]
        self.lock = threading.Lock()
        self.download_lock = download_lock or threading.Lock()
        self.stop = threading.Event()
        self.thread = None
        self.job = dict(running=False, queued=False, stage="", loaded=0, expected=0, error="")
        if demo and self.county_slug == "calvert":
            sync(self.path, sample=_fictional())

    def status(self):
        snapshot = dict(
            total=0, refreshed="", source_stamp=0,
            polygons_total=0, polygons_refreshed="",
            gis_total=0, gis_refreshed="", gis_counts={},
        )
        if self.path.exists():
            with closing(_connect(self.path, readonly=True, mmap=False)) as conn:
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "info" in tables:
                    snapshot.update(_snapshot(conn))
                if "polygon_info" in tables:
                    prow = conn.execute("SELECT total, refreshed FROM polygon_info LIMIT 1").fetchone()
                    if prow:
                        snapshot["polygons_total"] = int(prow[0] or 0)
                        snapshot["polygons_refreshed"] = prow[1] or ""
                if "gis_info" in tables:
                    grow = conn.execute("SELECT total, refreshed, counts FROM gis_info LIMIT 1").fetchone()
                    if grow:
                        snapshot["gis_total"] = int(grow[0] or 0)
                        snapshot["gis_refreshed"] = grow[1] or ""
                        try:
                            snapshot["gis_counts"] = json.loads(grow[2] or "{}")
                        except ValueError:
                            snapshot["gis_counts"] = {}
        with self.lock:
            meta = COUNTIES[self.county_slug]
            return {
                **snapshot, **self.job,
                "slug": self.county_slug, "name": meta["name"], "short": meta["short"],
                "code": meta["code"], "plats_cid": meta["plats_cid"], "fips": meta["fips"],
            }

    def start(self):
        if self.demo:
            raise AppError("The sample directory uses fictional accounts only.", 403)
        with self.lock:
            if self.job["running"]:
                raise AppError(f"A {self.county_name} refresh is already running.", 409)
            self.stop.clear()
            self.job.update(running=True, queued=self.download_lock.locked(), stage="accounts",
                            loaded=0, expected=0, error="")
            self.thread = threading.Thread(target=self._run, args=("accounts",), name=f"{self.county_slug} directory", daemon=True)
            self.thread.start()
        return self.status()

    def start_polygons(self):
        if self.demo:
            raise AppError("The sample directory uses fictional accounts only.", 403)
        if not self.path.exists():
            raise AppError(f"Download {self.county_name} property records first.", 409)
        with self.lock:
            if self.job["running"]:
                raise AppError(f"A {self.county_name} download is already running.", 409)
            self.stop.clear()
            self.job.update(running=True, queued=self.download_lock.locked(), stage="polygons",
                            loaded=0, expected=0, error="")
            self.thread = threading.Thread(target=self._run, args=("polygons",), name=f"{self.county_slug} polygons", daemon=True)
            self.thread.start()
        return self.status()

    def start_gis_overlays(self):
        if self.demo:
            raise AppError("The sample directory uses fictional accounts only.", 403)
        if not self.path.exists():
            raise AppError(f"Download {self.county_name} property records first.", 409)
        with self.lock:
            if self.job["running"]:
                raise AppError(f"A {self.county_name} download is already running.", 409)
            self.stop.clear()
            self.job.update(running=True, queued=self.download_lock.locked(), stage="gis",
                            loaded=0, expected=0, error="")
            self.thread = threading.Thread(target=self._run, args=("gis",), name=f"{self.county_slug} gis overlays", daemon=True)
            self.thread.start()
        return self.status()

    def _progress(self, loaded, total):
        with self.lock:
            self.job.update(loaded=loaded, expected=total, queued=False)

    def _refresh_boundaries(self):
        result = sync_polygons(self.path,self.county_slug,self._progress,self.stop.is_set)
        with self.lock:
            self.job.update(skipped_features=result["skipped"],failed_at="")

    def _run(self, mode="accounts"):
        if mode is True:
            mode = "polygons"
        elif mode is False:
            mode = "accounts"
        error = ""
        acquired = False
        try:
            # Serialize county downloads so Maryland Open Data isn't hammered in parallel.
            while not self.stop.is_set():
                if self.download_lock.acquire(timeout=0.3):
                    acquired = True
                    break
                with self.lock:
                    self.job["queued"] = True
            if self.stop.is_set():
                error = "Refresh cancelled."
            elif mode == "polygons":
                with self.lock:
                    self.job.update(queued=False, stage="polygons", loaded=0, expected=0)
                self._refresh_boundaries()
            elif mode == "gis":
                with self.lock:
                    self.job.update(queued=False, stage="gis", loaded=0, expected=0)
                sync_gis_overlays(self.path, self.county_slug, self._progress, self.stop.is_set)
            else:
                with self.lock:
                    self.job.update(queued=False, stage="accounts", loaded=0, expected=0)
                sync(self.path, self._progress, self.stop.is_set, county_code=self.county_code)
                if not self.demo:
                    from property_coordinates import refresh
                    refresh(self.db, self.county_slug)
                    if not self.stop.is_set():
                        with self.lock:
                            self.job.update(stage="polygons", loaded=0, expected=0)
                        try:
                            self._refresh_boundaries()
                        except AppError as exc:
                            # Keep downloaded property records even if polygon download fails.
                            error = f"Property data saved; lot lines failed: {exc}"
        except AppError as exc:
            error = str(exc)
        except Exception as exc:
            error = f"Could not refresh {self.county_name} ({type(exc).__name__}). Check storage and portal access."
        finally:
            if acquired:
                self.download_lock.release()
            with self.lock:
                self.job.update(running=False, queued=False, stage="", error=error, failed_at=timestamp() if error else "")

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=2)

    def search(self, params):
        status = self.status()
        if not status["total"]:
            return dict(total=0, items=[], page=1, limit=30, status=status)
        terms = _terms(params.get("q", ""))
        with closing(_connect(self.path, readonly=True)) as conn:
            conn.execute("BEGIN")
            status.update(_snapshot(conn))
            # Prefix matching across the street, account, plat, lot and legal text.
            source = "FROM accounts a"
            order = "a.address='',a.address,a.city,a.account"
            args, clauses = [], []
            if terms:
                source += " JOIN directory_search ON directory_search.rowid=a.rowid"
                clauses.append("directory_search MATCH ?")
                args.append(terms)
                order = "rank," + order
            if params.get("account"):
                pan = normalize_county_account(self.county_slug, params["account"])
                if not pan:
                    raise AppError(f"Choose a valid {self.county_name} tax account.")
                clauses.append("a.account=?")
                args.append(pan)
            result = paged(conn, params, "a.record", source, clauses, args, order)
        records = [json.loads(row["record"]) for row in result["items"]]
        if records:
            for row in records:
                if not row.get("subdivision_name"):
                    parsed = parse_legal_details(row)
                    if parsed["subdivision_name"]:
                        row["subdivision_name"] = parsed["subdivision_name"]
            with self.db.connection() as conn:
                linked = _company(conn, [r["parcel_id"] for r in records], self.county_slug)
            for row in records:
                row["company"] = linked.get(row["parcel_id"], [])
        return {**result, "items": records, "status": status}

    def ensure_property(self, raw_account, extra=None, *, connection=None):
        """Return the existing company property for a county parcel, or create it automatically."""
        pan = normalize_county_account(self.county_slug, raw_account)
        if not pan:
            raise AppError(f"Choose a valid {self.county_name} tax account.")
        if not self.path.exists():
            raise AppError(f"Download {self.county_name} property records first.", 409)
        extra = extra or {}
        with closing(_connect(self.path, readonly=True)) as ref:
            ref.execute("BEGIN")
            stamp = _snapshot(ref)["refreshed"]
            row = ref.execute("SELECT record FROM accounts WHERE account=?", (pan,)).fetchone()
            if not row:
                raise AppError(f"Tax account {pan} was not found in {self.county_name}.", 404)
            record = json.loads(row[0])
        from contextlib import nullcontext
        with (nullcontext(connection) if connection is not None else self.db.connection(write=True)) as conn:
            existing = _company(conn, [pan], self.county_slug).get(pan)
            if existing:
                return self.db._property(conn, existing[0]["id"])
            fields = {k: record[k] for k in ("county", "state", "parcel_id", "address", "city", "zip",
                                             "lot", "block", "section")}
            parsed = parse_legal_details(record)
            fields["lot"] = fields["lot"] or parsed["parsed_lot"]
            fields["block"] = fields["block"] or parsed["parsed_block"]
            fields["section"] = fields["section"] or parsed["parsed_section"]
            fields["tax_map"] = clean(str(extra.get("tax_map", "") or record.get("tax_map", "")), 40)
            fields["grid"] = clean(str(extra.get("grid", "") or record.get("grid", "")), 40)
            fields["parcel_no"] = clean(str(extra.get("parcel_no", "") or record.get("parcel_no", "")), 40)
            fields["subdivision"] = (
                clean(str(extra.get("subdivision", "")), 200)
                or record.get("subdivision_name")
                or parsed["subdivision_name"]
            )
            fields["notes"] = ("Fictional sample." if self.demo else
                               "Auto-created from Maryland Open Data ed4q-f8tm" + (f" · {stamp[:10]}" if stamp else "") + ".")
            if record.get("unit"):
                fields["notes"] += " Unit " + record["unit"] + "."
            return self.db.save_property_in(conn, None, fields)

    def adopt(self, meta):
        raw_account = meta.get("account") or ""
        pan = normalize_county_account(self.county_slug, raw_account)
        if not pan:
            raise AppError(f"Choose a valid {self.county_name} tax account.")
        if not self.path.exists():
            raise AppError("Refresh the directory first.", 409)
        with closing(_connect(self.path, readonly=True)) as ref:
            ref.execute("BEGIN")
            stamp = _snapshot(ref)["refreshed"]
            row = ref.execute("SELECT record FROM accounts WHERE account=?", (pan,)).fetchone()
            if not row or not stamp or meta.get("refreshed") != stamp:
                raise AppError("This directory result is out of date. Search again before adding.", 409)
            record = json.loads(row[0])
        fields = {k: record[k] for k in ("county", "state", "parcel_id", "address", "city", "zip",
                                         "lot", "block", "section")}
        parsed = parse_legal_details(record)
        fields["lot"] = fields["lot"] or parsed["parsed_lot"]
        fields["block"] = fields["block"] or parsed["parsed_block"]
        fields["section"] = fields["section"] or parsed["parsed_section"]
        fields["tax_map"] = clean(str(meta.get("tax_map", "") or record.get("tax_map", "")), 40)
        fields["grid"] = clean(str(meta.get("grid", "") or record.get("grid", "")), 40)
        fields["parcel_no"] = clean(str(meta.get("parcel_no", "") or record.get("parcel_no", "")), 40)
        fields["subdivision"] = meta.get("subdivision", "") or record.get("subdivision_name") or parsed["subdivision_name"]
        fields["notes"] = ("Fictional sample." if self.demo else
                           "Maryland Open Data ed4q-f8tm. Imported " + stamp[:10] + ".")
        if record["unit"]:
            fields["notes"] += " Unit " + record["unit"] + "."
        with self.db.connection(write=True) as conn:
            if _company(conn, [pan], self.county_slug):
                raise AppError("This tax account is already in Properties. Refresh to open it.", 409)
            return self.db.save_property_in(conn, None, fields)


class CountyHub:
    """Manages per-county local Maryland property snapshots lazily."""

    def __init__(self, db, demo=False):
        self.db = db
        self.demo = demo
        self.download_lock = threading.Lock()
        self.directories = {
            slug: Directory(db, demo=demo, county_slug=slug, download_lock=self.download_lock)
            for slug in COUNTIES
        }

    def get(self, slug: str) -> Directory:
        if slug not in self.directories:
            raise AppError("Unknown Maryland county.", 404)
        return self.directories[slug]

    def search_quick(self, query: str, limit: int = 6):
        """Return compact matches across downloaded county directories for fast pickers."""
        q = clean(query, 160).strip()
        if len(q) < 2:
            return []
        terms = _terms(q)
        if not terms:
            return []
        out = []
        for slug, info in COUNTIES.items():
            d = self.directories[slug]
            if not d.path.exists():
                continue
            try:
                with closing(_connect(d.path, readonly=True)) as conn:
                    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='directory_search'").fetchone():
                        continue
                    rows = conn.execute(
                        "SELECT a.account, a.address, a.city, a.subdivision_name, "
                        "a.parsed_lot, a.parsed_block, a.parsed_section, a.record "
                        "FROM directory_search s JOIN accounts a ON a.rowid=s.rowid "
                        "WHERE directory_search MATCH ? ORDER BY rank, a.address='', a.address LIMIT ?",
                        (terms, max(1, limit - len(out))),
                    ).fetchall()
                    for row in rows:
                        rec = json.loads(row[7])
                        out.append({
                            "county_slug": slug,
                            "county": info["short"],
                            "parcel_id": row[0],
                            "address": row[1],
                            "city": row[2],
                            "state": "MD",
                            "subdivision": row[3] or rec.get("subdivision_name", ""),
                            "lot": row[4] or rec.get("lot", ""),
                            "block": row[5] or rec.get("block", ""),
                            "section": row[6] or rec.get("section", ""),
                        })
                        if len(out) >= limit:
                            return out
            except (OSError, sqlite3.Error, ValueError):
                continue
        return out

    def statuses(self):
        items = []
        for slug, info in COUNTIES.items():
            d = self.directories[slug]
            st = d.status()
            items.append({
                "slug": slug,
                "name": info["name"],
                "short": info["short"],
                "code": info["code"],
                "jurscode": info["jurscode"],
                "fips": info["fips"],
                "plats_cid": info["plats_cid"],
                "bounds": info["bounds"],
                "downloaded": st["total"] > 0,
                **st,
            })
        return items

    def close(self):
        for d in self.directories.values():
            d.close()



if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=default_data_dir())
    parser.add_argument("--refresh", action="store_true", required=True)
    parser.add_argument("--county", default="calvert", choices=sorted(COUNTIES),
                        help="Maryland jurisdiction slug. Defaults to calvert.")
    opts = parser.parse_args()
    opts.data_dir.mkdir(parents=True, exist_ok=True)
    info = COUNTIES[opts.county]
    try:
        print(sync(opts.data_dir / info["file"], lambda n, t: print(n, "/", t, flush=True),
                   county_code=info["code"]))
    except (AppError, sqlite3.Error) as exc:
        raise SystemExit(str(exc))
