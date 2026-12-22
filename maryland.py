"""Local Calvert reference directory. Refreshes never edit the company catalog."""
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

from calvert import URL, KEYS, ADDRESS, open_portal, account_id
from library import AppError, clean, default_data_dir, paged, query_terms, timestamp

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
          "parcel_mdp_field_parcel_sdat_field_44")
META_URL = "https://opendata.maryland.gov/api/views/ed4q-f8tm.json"
PARCEL_URL = "https://mdgeodata.md.gov/imap/rest/services/PlanningCadastre/MD_ParcelBoundaries/MapServer/0/query"
POLYGON_BATCH = 1000
COUNTIES = {
    "calvert": {
        "code": "05", "jurscode": "CALV", "name": "Calvert County", "short": "Calvert",
        "file": "calvert-directory.sqlite3",
        "bounds": {"minLat": 38.316, "maxLat": 38.769, "minLon": -76.695, "maxLon": -76.381},
    },
    "anne-arundel": {
        "code": "02", "jurscode": "ANNE", "name": "Anne Arundel County", "short": "Anne Arundel",
        "file": "anne-arundel-directory.sqlite3",
        "bounds": {"minLat": 38.710, "maxLat": 39.240, "minLon": -76.840, "maxLon": -76.400},
    },
    "prince-georges": {
        "code": "17", "jurscode": "PRIN", "name": "Prince George's County", "short": "Prince George's",
        "file": "prince-georges-directory.sqlite3",
        "bounds": {"minLat": 38.530, "maxLat": 39.130, "minLon": -77.120, "maxLon": -76.670},
    },
    "charles": {
        "code": "09", "jurscode": "CHAR", "name": "Charles County", "short": "Charles",
        "file": "charles-directory.sqlite3",
        "bounds": {"minLat": 38.280, "maxLat": 38.720, "minLon": -77.280, "maxLon": -76.720},
    },
    "st-marys": {
        "code": "19", "jurscode": "STMA", "name": "St. Mary's County", "short": "St. Mary's",
        "file": "st-marys-directory.sqlite3",
        "bounds": {"minLat": 38.030, "maxLat": 38.520, "minLon": -76.950, "maxLon": -76.320},
    },
}
COUNTY_BY_CODE = {info["code"]: (slug, info) for slug, info in COUNTIES.items()}
COUNTY_NAMES = {slug: info["name"] for slug, info in COUNTIES.items()}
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


def parse_legal_details(record):
    """Extract subdivision and missing lot/block/section/plat conservatively from SDAT legal text."""
    legal = (record.get("legal") or "").strip()
    city = (record.get("city") or "").strip().upper()
    out = {"subdivision_name": "", "parsed_lot": "", "parsed_block": "", "parsed_section": "", "parsed_plat": ""}
    if not legal:
        return out
    cleaned = re.sub(r"^IMPS\s*\(Improvements\)\.?\s*", "", legal, flags=re.I).strip()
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
        if re.match(r"^\d+\s+", seg) and _ROAD_SUFFIX.search(seg):
            continue
        if _ROAD_SUFFIX.search(seg) and not re.search(r"\b(?:EST|ESTATES|CREEK|HARBOR|HEIGHTS|WOODS|RIDGE|COVE|MEADOWS?|POINT|LANDING|BAY|SHORES|VILLAGE|HILLS?|GARDENS?|PARK)\b", seg, re.I):
            continue
        # Skip pure "LT 5 SEC 8" / "PARCEL 499R" segments
        if re.fullmatch(r"(?:[NSEW]\s+1/2\s+)?(?:LT|LOT|BLK|BLOCK|SEC|SECTION|PLAT|PARCEL|PT|PART)[\sA-Z0-9./&-]*", seg, re.I):
            continue
        if not has_clue and not has_area_seg and not re.search(r"\b(?:EST|ESTATES|SUBD|HEIGHTS|WOODS|SHORES|COVE|LANDING|VILLAGE|RANCH|CREEK|ACRES|FARMS?|MANOR|TERRACE|HILLS?|COMMONS|HARBOR)\b", seg, re.I):
            continue
        if has_area_seg and not has_clue and any(ch.isdigit() for ch in seg):
            continue
        if not any(ch.isalpha() for ch in seg) or len(seg) < 3 or len(seg) > 80:
            continue
        out["subdivision_name"] = seg.title()
        break
    return out


def format_county_account(code: str, district: str, number: str) -> str:
    """Format an SDAT account key cleanly across Calvert/Charles/St. Mary's and AA/PG."""
    if code in ("05", "09", "19") and len(district) == 2 and re.fullmatch(r"\d{6}", number):
        return f"{district}-{number}"
    # Anne Arundel (02) and Prince George's (17) have longer account numbers.
    return f"{district}-{number}" if district and number else (district + number)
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


def _read_url(url, *, limit=16 * 1024**2, timeout=60, label="Maryland Open Data"):
    req = Request(url, headers={"User-Agent": "Sitefile/1.0 (local civil engineering catalog)", "Accept": "application/json"})
    last_error = ""
    for attempt in range(4):
        try:
            with open_portal(req, timeout=timeout) as response:
                return json.loads(response.read(limit))
        except HTTPError as exc:
            last_error = f"HTTP {exc.code}"
            if exc.code not in (403, 408, 429, 500, 502, 503, 504) or attempt == 3:
                break
            delay = min(16.0, 2.0 * (2 ** attempt))
            if exc.code == 429 and exc.headers.get("Retry-After", "").isdigit():
                delay = max(delay, min(30.0, float(exc.headers["Retry-After"])))
            time.sleep(delay)
        except (ValueError, OSError) as exc:
            last_error = type(exc).__name__
            if attempt == 3:
                break
            time.sleep(1.5 * (2 ** attempt))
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
        if not 0 < total <= 600000 or not stamp or not set(FIELDS).issubset(names):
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
    if unit not in ("S", "A") or not re.fullmatch(r"\d{1,12}(?:\.\d{1,10})?", area):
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
     lot, area, measure, lat, lon, legal1, legal2, legal3, tax_map, grid, parcel_no) = [_value(row, f) for f in FIELDS]
    legal = (legal1, legal2, legal3)
    if county != county_code or not key.startswith(county_code) or not re.fullmatch(r"[0-9]{8,20}", key):
        raise AppError("Encountered a mismatched Maryland tax account.")
    if county_code == "05" and (key != county + district + number or not re.fullmatch(r"05[0-9]{8}", key) or len(district) != 2):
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
    for label, field in (("tax map", "tax_map"), ("map", "tax_map"), ("grid", "grid"), ("parcel", "parcel_no")):
        if record.get(field):
            terms.extend([label, record[field]])
    # Expand explicit labels for search only. Never infer a confirmed lot or subdivision.
    for name, pattern in (("lot", "LT|LOT"), ("block", "BLK|BLOCK"), ("section", "SEC|SECTION")):
        for value in re.findall(r"\b(?:" + pattern + r")\.?\s+([A-Z0-9]+)\b", record["legal"], re.I):
            terms.extend([name, value])
    return " ".join(terms)


def _terms(query):
    # A lot number must match the label as a phrase, not an unrelated street or section number.
    tokens = re.findall(r"[^\W_]+", clean(query, 300))
    labels = {"lot": "lot", "lt": "lot", "section": "section", "sec": "section",
              "block": "block", "blk": "block", "plat": "plat"}
    clauses = []
    i = 0
    while i < len(tokens):
        label = labels.get(tokens[i].lower())
        if (label and i + 1 < len(tokens) and
                re.fullmatch(r"(?:[A-Za-z]{0,2}\d+[A-Za-z]{0,3}|[A-Za-z])", tokens[i+1])):
            clauses.append(f'"{label} {tokens[i+1]}"')
            i += 2
        else:
            clauses.append(query_terms(tokens[i]))
            i += 1
    return " AND ".join(clauses)


def _connect(path):
    conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _snapshot(conn):
    row = conn.execute("SELECT * FROM info").fetchone()
    return dict(row) if row else {"total": 0, "refreshed": "", "source_stamp": 0}


def sync(path, progress=lambda n, total: None, cancelled=lambda: False, sample=None, county_code="05"):
    """Publish the complete new snapshot in one transaction. Readers see the previous commit."""
    where_base = KEYS[0] + f"='{county_code}'"
    with closing(_connect(path)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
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
                conn.execute(
                    "INSERT INTO accounts(rowid,account,address,city,record,lat,lon,"
                    "subdivision_name,parsed_lot,parsed_block,parsed_section,parsed_plat) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (count, record["parcel_id"], record["address"], record["city"],
                     json.dumps(record, ensure_ascii=False), *sp),
                )
                conn.execute("INSERT INTO directory_search(rowid,body) VALUES(?,?)", (count, _body(record)))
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


def _extract_poly_rings(geom):
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    if gtype == "Polygon" and coords and coords[0]:
        return [[[round(float(pt[0]), 6), round(float(pt[1]), 6)] for pt in coords[0]]]
    if gtype == "MultiPolygon" and coords:
        return [[[round(float(pt[0]), 6), round(float(pt[1]), 6)] for pt in poly[0]] for poly in coords if poly and poly[0]]
    return []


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
    offset = 0
    fetched = 0
    while True:
        if cancelled():
            raise AppError("Polygon download cancelled.")
        query = urlencode({
            "where": where,
            "outFields": "ACCTID,JURSCODE",
            "outSR": "4326",
            "returnGeometry": "true",
            "geometryPrecision": "6",
            "resultOffset": str(offset),
            "resultRecordCount": str(POLYGON_BATCH),
            "f": "geojson",
        })
        payload = _read_url(PARCEL_URL + "?" + query, limit=24 * 1024**2, timeout=60, label="MD iMAP")
        features = payload.get("features")
        if not isinstance(features, list) or not features:
            break
        for feat in features:
            props = feat.get("properties") or {}
            acct = str(props.get("ACCTID") or "").strip()
            if not acct or acct.upper() in ("ROW", "NO ID"):
                continue
            pan = normalize_county_account(county_slug, acct)
            if not pan:
                continue
            rings = _extract_poly_rings(feat.get("geometry") or {})
            if not rings:
                continue
            existing = merged.get(pan)
            if existing is None:
                merged[pan] = rings
            else:
                existing.extend(rings)
        fetched += len(features)
        progress(min(fetched, expected), expected)
        if len(features) < POLYGON_BATCH:
            break
        offset += len(features)
        time.sleep(0.1)
    if cancelled():
        raise AppError("Polygon download cancelled.")
    if not merged:
        raise AppError(f"MD iMAP returned no parcel polygons for {meta['name']}.")
    rows = []
    for pan, rings in merged.items():
        xs = [pt[0] for ring in rings for pt in ring]
        ys = [pt[1] for ring in rings for pt in ring]
        if not xs or not ys:
            continue
        blob = zlib.compress(json.dumps(rings, separators=(",", ":")).encode("ascii"), level=6)
        rows.append((pan, min(xs), max(xs), min(ys), max(ys), blob))
    stamp = timestamp()
    with closing(_connect(path)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("CREATE TABLE IF NOT EXISTS polygon_info (total INTEGER NOT NULL, refreshed TEXT NOT NULL)")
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
    return {"total": len(rows), "refreshed": stamp}


_COUNTY_MATCHERS = {
    "calvert": ("calvert", "calvert county"),
    "anne-arundel": ("anne arundel", "anne arundel county"),
    "prince-georges": ("prince george's", "prince georges", "prince george's county", "prince georges county", "pg", "pg county"),
    "charles": ("charles", "charles county"),
    "st-marys": ("st. mary's", "st mary's", "st marys", "saint mary's", "saint marys", "st. mary's county", "st marys county", "saint mary's county"),
}


def county_slug_for_property(prop) -> str:
    """Return the Maryland county slug for a company property, or '' if outside the 5 supported counties."""
    state = (prop["state"] or "").strip().lower()
    if state not in ("md", "maryland", ""):
        return ""
    county = (prop["county"] or "").strip().lower()
    for slug, names in _COUNTY_MATCHERS.items():
        if county in names:
            return slug
    return ""


def normalize_county_account(county_slug: str, value: str) -> str:
    """Normalize a tax account string into DD-... matching accounts.account for that county."""
    meta = COUNTIES.get(county_slug)
    if not meta:
        return ""
    compact = re.sub(r"[\s.-]", "", (value or "").strip())
    if not re.fullmatch(r"\d{6,20}", compact):
        return ""
    code = meta["code"]
    if county_slug == "calvert":
        try:
            return account_id(compact)
        except ValueError:
            return ""
    # Strip optional leading 2-digit county code when length indicates it's included.
    if county_slug in ("charles", "st-marys"):
        if len(compact) == 10 and compact.startswith(code):
            compact = compact[2:]
        if len(compact) == 8:
            return f"{compact[:2]}-{compact[2:]}"
        return ""
    # Anne Arundel (02) and Prince George's (17) have longer district+account IDs.
    raw_value = (value or "").strip()
    if "-" in raw_value:
        parts = [re.sub(r"\D", "", p) for p in raw_value.split("-") if p.strip()]
        if len(parts) == 3 and parts[0] == code and len(parts[1]) == 2:
            return f"{parts[1]}-{parts[2]}"
        if len(parts) == 2 and len(parts[0]) == 2 and len(parts[1]) >= 5:
            return f"{parts[0]}-{parts[1]}"
    if compact.startswith(code) and len(compact) >= 10:
        compact = compact[2:]
    if len(compact) >= 8:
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
    normalized = "replace(replace(replace(trim(parcel_id),'-',''),'.',''),' ','')"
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
            "0021", "0014", f"010{n}"))))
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
        snapshot = dict(total=0, refreshed="", source_stamp=0, polygons_total=0, polygons_refreshed="")
        if self.path.exists():
            with closing(_connect(self.path)) as conn:
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "info" in tables:
                    snapshot.update(_snapshot(conn))
                if "polygon_info" in tables:
                    prow = conn.execute("SELECT total, refreshed FROM polygon_info LIMIT 1").fetchone()
                    if prow:
                        snapshot["polygons_total"] = int(prow[0] or 0)
                        snapshot["polygons_refreshed"] = prow[1] or ""
        with self.lock:
            return {**snapshot, **self.job}

    def start(self):
        if self.demo:
            raise AppError("The sample directory uses fictional accounts only.", 403)
        with self.lock:
            if self.job["running"]:
                raise AppError(f"A {self.county_name} refresh is already running.", 409)
            self.stop.clear()
            self.job.update(running=True, queued=self.download_lock.locked(), stage="accounts",
                            loaded=0, expected=0, error="")
            self.thread = threading.Thread(target=self._run, args=(False,), name=f"{self.county_slug} directory", daemon=True)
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
            self.thread = threading.Thread(target=self._run, args=(True,), name=f"{self.county_slug} polygons", daemon=True)
            self.thread.start()
        return self.status()

    def _progress(self, loaded, total):
        with self.lock:
            self.job.update(loaded=loaded, expected=total, queued=False)

    def _run(self, polygons_only=False):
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
            elif polygons_only:
                with self.lock:
                    self.job.update(queued=False, stage="polygons", loaded=0, expected=0)
                sync_polygons(self.path, self.county_slug, self._progress, self.stop.is_set)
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
                            sync_polygons(self.path, self.county_slug, self._progress, self.stop.is_set)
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
                self.job.update(running=False, queued=False, stage="", error=error)

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=2)

    def search(self, params):
        status = self.status()
        if not status["total"]:
            return dict(total=0, items=[], page=1, limit=30, status=status)
        terms = _terms(params.get("q", ""))
        with closing(_connect(self.path)) as conn:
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
                clauses.append("a.account=?")
                args.append(account_id(params["account"]))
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

    def adopt(self, meta):
        raw_account = meta.get("account") or ""
        pan = normalize_county_account(self.county_slug, raw_account)
        if not pan:
            raise AppError(f"Choose a valid {self.county_name} tax account.")
        if not self.path.exists():
            raise AppError("Refresh the directory first.", 409)
        with closing(_connect(self.path)) as ref:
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
    opts = parser.parse_args()
    opts.data_dir.mkdir(parents=True, exist_ok=True)
    try:
        print(sync(opts.data_dir / "calvert-directory.sqlite3", lambda n, t: print(n, "/", t, flush=True)))
    except (AppError, sqlite3.Error) as exc:
        raise SystemExit(str(exc))
