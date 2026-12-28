"""Maryland parcel map, spatial county snapshots and optional online GIS layers."""
from __future__ import annotations

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, ExitStack, nullcontext
from copy import copy
import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import struct
import threading
import time
import zlib
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import uuid

from filemap_env import setting
from library import AppError, CATEGORIES, clean, positive, tune_sqlite
import maryland
import mvt_encoder

EARTH_RADIUS_FT = 20_902_231.0
FEET_PER_DEG_LAT = math.pi * EARTH_RADIUS_FT / 180.0
DEFAULT_ACTIVE_DAYS = 90
DEMO_ACTIVE_DAYS = 10
MAX_PUBLIC_POINTS = 2500
MAX_NEIGHBORS = 100
MAX_TILE_BYTES = 2 * 1024 * 1024
MAX_PARCEL_BYTES = 4 * 1024 * 1024
PARCEL_TILE_ZOOM = 15
PARCEL_MVT_ZOOMS = (13, 14, 15)
PARCEL_PAGE_SIZE = 1000
PARCEL_MAX_PAGES = 200
PARCEL_FETCH_TIMEOUT = 30.0
PARCEL_FETCH_RETRIES = 3
_PARCEL_FETCH_GATE = threading.Semaphore(4)
OVERLAY_META_GRID = 4
OVERLAY_META_PX = 256 * OVERLAY_META_GRID
MAX_OVERLAY_META_BYTES = 4 * 1024 * 1024
OVERLAY_FORMATS = {"wetlands": "png8"}
DEFAULT_CACHE_MB = 250
PARCEL_QUERY_URL = "https://mdgeodata.md.gov/imap/rest/services/PlanningCadastre/MD_ParcelBoundaries/MapServer/0/query"
TILE_BOUNDS = (36.5, 41.5, -80.5, -73.5)  # Broad Maryland / Chesapeake bounding box.
MAP_QUERY_BOUNDS = TILE_BOUNDS  # Viewport, click, and neighbor queries use the same padded window.
CACHE_LAYERS = ("road", "satellite", "labels", "roads", "parcels", "shapes", "overlays", "mvt")
OVERLAY_LAYERS = {
    "flood": (
        "https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/export"
        "?bbox={bbox}&bboxSR=3857&imageSR=3857&size=256,256&layers=show:28&format=png32&transparent=true&f=image",
        "FEMA flood zones",
    ),
    "wetlands": (
        "https://mdgeodata.md.gov/imap/rest/services/Hydrology/MD_Wetlands/MapServer/export"
        "?bbox={bbox}&bboxSR=3857&imageSR=3857&size=256,256&layers=show:1,2,3&format=png32&transparent=true&f=image",
        "MD DNR / NWI wetlands",
    ),
    "contours": (
        "https://carto.nationalmap.gov/arcgis/rest/services/contours/MapServer/export"
        "?bbox={bbox}&bboxSR=3857&imageSR=3857&size=256,256&format=png32&transparent=true&f=image",
        "USGS contours",
    ),
    "easements": (
        "https://mdgeodata.md.gov/imap/rest/services/Environment/MD_ProtectedLands/MapServer/export"
        "?bbox={bbox}&bboxSR=3857&imageSR=3857&size=256,256&format=png32&transparent=true&f=image",
        "MD protected lands & easements",
    ),
}
ALL_JURSCODES = ",".join(f"'{info['jurscode']}'" for info in maryland.COUNTIES.values())
_JUR_TO_SLUG = {info["jurscode"]: slug for slug, info in maryland.COUNTIES.items()}
_CODE_TO_SLUG = {info["code"]: slug for slug, info in maryland.COUNTIES.items()}
TILE_LAYERS = {
    "road": ("https://tile.openstreetmap.org/{z}/{x}/{y}.png", "image/png", "png", b"\x89PNG\r\n\x1a\n"),
    "satellite": ("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
                  "image/jpeg", "jpg", b"\xff\xd8\xff"),
    "labels": ("https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}",
               "image/png", "png", b"\x89PNG\r\n\x1a\n"),
    "roads": ("https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Transportation/MapServer/tile/{z}/{y}/{x}",
              "image/png", "png", b"\x89PNG\r\n\x1a\n"),
}
STATUS_ORDER = ("review", "pending", "active", "previous", "none")
STATUS_LABELS = {
    "review": "Needs review",
    "pending": "Potential matches",
    "active": "Active or recently issued",
    "previous": "Previous work",
    "none": "No company records",
}
_CALVERT_COUNTIES = ("calvert", "calvert county")
_MD_STATES = ("md", "maryland", "")


def _ring_contains(lon: float, lat: float, ring) -> bool:
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if (yi > lat) != (yj > lat):
            denom = yj - yi
            if denom and lon < ((xj - xi) * (lat - yi)) / denom + xi:
                inside = not inside
        j = i
    return inside


def _parcel_parts(blob):
    parts = json.loads(zlib.decompress(blob).decode("ascii"))
    return parts if isinstance(parts,dict) else {"g":parts,"h":[]}


def _parcel_contains(lon,lat,parts):
    holes = set(parts.get("h",()))
    hit = False
    for i,ring in enumerate(parts["g"]):
        if i not in holes:
            if hit:
                return True
            hit = _ring_contains(lon,lat,ring)
        elif hit and _ring_contains(lon,lat,ring):
            hit = False
    return hit


def _distance_ft(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Haversine distance in US survey/international feet."""
    r_lat1 = math.radians(lat1)
    r_lat2 = math.radians(lat2)
    d_lat = r_lat2 - r_lat1
    d_lon = math.radians(lon2 - lon1)
    a = (math.sin(d_lat / 2.0) ** 2
         + math.cos(r_lat1) * math.cos(r_lat2) * math.sin(d_lon / 2.0) ** 2)
    return 2.0 * EARTH_RADIUS_FT * math.asin(min(1.0, math.sqrt(a)))


def _float_param(params, name, low, high, default=None):
    raw = params.get(name)
    if raw in (None, ""):
        if default is not None:
            return default
        raise AppError(f"Missing {name}.")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise AppError(f"Invalid {name}.") from None
    if not math.isfinite(value) or not (low <= value <= high):
        raise AppError(f"Invalid {name} range.")
    return value


def _sample_parcels():
    """Deterministic fictional Calvert-style neighborhood grid for /demo/#map.

    Uses fictional identifiers and illustrative coordinates inside Calvert County's
    general bounding box. Never contacts Maryland Open Data.
    """
    clusters = (
        # (district, base_lat, base_lon, street_prefix, city, subdivision, cols, rows, dlat, dlon)
        ("98", 38.5450, -76.5920, "Willow Creek Ln", "Briar Glen", "Pine Ridge", 5, 4, 0.0014, 0.0018),
        ("98", 38.5320, -76.5640, "Meadow Ridge Dr", "Westhaven", "Heron Cove", 5, 4, 0.0014, 0.0018),
        ("98", 38.3480, -76.4620, "Harbor Point Rd", "Cedar Vale", "Harbor Point", 4, 4, 0.0013, 0.0017),
        ("98", 38.6880, -76.6180, "Linden Ct", "Briar Glen", "Alder Woods", 4, 4, 0.0015, 0.0019),
        ("98", 38.4580, -76.5280, "Oak Bend Ave", "Westhaven", "Oak Bend", 4, 3, 0.0014, 0.0018),
        ("98", 38.6120, -76.5440, "Foundry Way", "Cedar Vale", "Foundry Commons", 4, 3, 0.0014, 0.0018),
    )
    records = []
    seq = 1
    for district, base_lat, base_lon, street, city, subdiv, cols, rows, dlat, dlon in clusters:
        for r in range(rows):
            for c in range(cols):
                pan = f"{district}-{seq:06d}"
                num = 100 + seq * 4
                lat = round(base_lat + r * dlat + (c % 2) * 0.00018, 6)
                lon = round(base_lon + c * dlon - (r % 2) * 0.00014, 6)
                lot = str(1 + r * cols + c)
                block = chr(ord("A") + (r % 3))
                section = str(1 + (seq % 4))
                acres = round(0.28 + ((seq * 17) % 140) / 100.0, 2)
                records.append({
                    "parcel_id": pan,
                    "county": "Calvert",
                    "state": "MD",
                    "address": f"{num} {street}",
                    "city": city,
                    "zip": "20678" if lat > 38.5 else "20688",
                    "unit": "",
                    "subdivision_code": "",
                    "plat": str(40 + (seq % 20)),
                    "section": section,
                    "block": block,
                    "lot": lot,
                    "tax_map": f"{10 + (seq % 40):04d}",
                    "grid": f"{1 + (r % 24):04d}",
                    "parcel_no": f"{100 + seq:04d}",
                    "plat_liber": str(10 + (seq % 20)),
                    "plat_folio": str(1 + (seq % 90)),
                    "deed_clerk": "KLP",
                    "deed_liber": str(4000 + seq * 3),
                    "deed_folio": str(10 + (seq % 450)),
                    "area": str(acres),
                    "measure": "A",
                    "acres": str(acres),
                    "latitude": f"{lat:.6f}",
                    "longitude": f"{lon:.6f}",
                    "legal": f"LT {lot} BLK {block} SEC {section} · {subdiv.upper()} · FICTIONAL SAMPLE",
                    "subdivision": subdiv,
                })
                seq += 1
    return records


def _demo_links(db, records):
    """Map fictional demo properties onto representative fictional map parcels."""
    # Spread the 8 demo properties across the fictional clusters so engineers can
    # test pan/zoom, status filtering, and neighboring-survey lookup immediately.
    anchors = [0, 20, 40, 56, 72, 84, 5, 25]
    with db.connection() as conn:
        props = list(conn.execute("""SELECT id,address,parcel_id,city,state,zip,subdivision,lot,block,section
            FROM properties ORDER BY id LIMIT 8"""))
    linked = defaultdict(list)
    for prop, idx in zip(props, anchors):
        if idx < len(records):
            linked[records[idx]["parcel_id"]].append(prop["id"])
    return linked


class _Snapshot:
    __slots__ = ("refreshed", "total", "bounds", "records", "by_account", "coords", "bg_bytes", "demo")

    def __init__(self, refreshed: str, records: list[dict], demo: bool = False):
        self.refreshed = refreshed
        self.demo = demo
        self.records = []
        self.by_account = {}
        self.coords = []
        buf = bytearray()
        min_lat = min_lon = float("inf")
        max_lat = max_lon = float("-inf")
        for raw in records:
            lat_s = raw.get("latitude", "")
            lon_s = raw.get("longitude", "")
            if not lat_s or not lon_s:
                continue
            try:
                lat = float(lat_s)
                lon = float(lon_s)
            except ValueError:
                continue
            if not (37.0 < lat < 41.0 and -80.0 < lon < -74.0):
                continue
            parsed = maryland.parse_legal_details(raw)
            subdiv_name = raw.get("subdivision_name") or parsed["subdivision_name"]
            lot_val = raw.get("lot") or parsed["parsed_lot"]
            blk_val = raw.get("block") or parsed["parsed_block"]
            sec_val = raw.get("section") or parsed["parsed_section"]
            plat_val = raw.get("plat") or parsed["parsed_plat"]
            c_slug = _CODE_TO_SLUG.get(raw.get("county_code", "05"), "calvert")
            rec = {
                "parcel_id": raw["parcel_id"],
                "county_slug": c_slug,
                "county": raw.get("county") or maryland.COUNTIES[c_slug]["short"],
                "address": raw.get("address", ""),
                "unit": raw.get("unit", ""),
                "city": raw.get("city", ""),
                "state": raw.get("state", "MD"),
                "zip": raw.get("zip", ""),
                "lot": raw.get("lot", ""),
                "block": raw.get("block", ""),
                "section": raw.get("section", ""),
                "plat": raw.get("plat", ""),
                "tax_map": raw.get("tax_map", ""),
                "grid": raw.get("grid", ""),
                "parcel_no": raw.get("parcel_no", ""),
                "plat_liber": raw.get("plat_liber", ""),
                "plat_folio": raw.get("plat_folio", ""),
                "deed_clerk": raw.get("deed_clerk", ""),
                "deed_liber": raw.get("deed_liber", ""),
                "deed_folio": raw.get("deed_folio", ""),
                "parsed_lot": lot_val,
                "parsed_block": blk_val,
                "parsed_section": sec_val,
                "parsed_plat": plat_val,
                "subdivision_name": subdiv_name,
                "subdivision_code": raw.get("subdivision_code", ""),
                "acres": raw.get("acres", ""),
                "legal": raw.get("legal", ""),
                "lat": lat,
                "lon": lon,
                "search": " ".join(filter(None, (
                    raw.get("parcel_id", ""),
                    raw.get("parcel_id", "").replace("-", ""),
                    raw.get("address", ""),
                    raw.get("city", ""),
                    subdiv_name,
                    lot_val and f"lot {lot_val}",
                    blk_val and f"block {blk_val}",
                    sec_val and f"section {sec_val}",
                    plat_val and f"plat {plat_val}",
                    raw.get("legal", ""),
                ))).lower(),
            }
            idx = len(self.records)
            self.records.append(rec)
            self.by_account[rec["parcel_id"]] = idx
            self.coords.append((lon, lat))
            buf.extend(struct.pack("<ff", lon, lat))
            if lat < min_lat:
                min_lat = lat
            if lat > max_lat:
                max_lat = lat
            if lon < min_lon:
                min_lon = lon
            if lon > max_lon:
                max_lon = lon
        self.total = len(self.records)
        self.bg_bytes = bytes(buf)
        if self.total:
            self.bounds = {
                "minLat": round(min_lat, 6), "maxLat": round(max_lat, 6),
                "minLon": round(min_lon, 6), "maxLon": round(max_lon, 6),
            }
        else:
            self.bounds = {"minLat": 38.316, "maxLat": 38.769, "minLon": -76.695, "maxLon": -76.381}


    def contains(self, pan: str) -> bool:
        return pan in self.by_account

    def get(self, pan: str):
        idx = self.by_account.get(pan)
        return self.records[idx] if idx is not None else None

    def query_bbox(self, min_lat, max_lat, min_lon, max_lon, limit, exclude=None):
        items = []
        total = 0
        truncated = False
        for rec in self.records:
            if not (min_lat <= rec["lat"] <= max_lat and min_lon <= rec["lon"] <= max_lon):
                continue
            if exclude and rec["parcel_id"] in exclude:
                continue
            total += 1
            if len(items) < limit:
                items.append(rec)
            else:
                truncated = True
                if total > limit * 2:
                    break
        return items, total, truncated

    def query_text(self, q_raw: str, limit: int, exclude=None):
        q_tokens = re.findall(r"[^\W_]+", q_raw.lower())
        items = []
        total = 0
        truncated = False
        for rec in self.records:
            if exclude and rec["parcel_id"] in exclude:
                continue
            if not all(tok in rec["search"] for tok in q_tokens):
                continue
            total += 1
            if len(items) < limit:
                items.append(rec)
            else:
                truncated = True
        return items, total, truncated

    def find_neighbors(self, lat, lon, exclude_pan, radius_ft):
        dlat = radius_ft / FEET_PER_DEG_LAT
        cos_lat = max(0.2, math.cos(math.radians(lat)))
        dlon = radius_ft / (FEET_PER_DEG_LAT * cos_lat)
        out = []
        for rec in self.records:
            if rec["parcel_id"] == exclude_pan:
                continue
            if abs(rec["lat"] - lat) > dlat or abs(rec["lon"] - lon) > dlon:
                continue
            dist = _distance_ft(lat, lon, rec["lat"], rec["lon"])
            if dist <= radius_ft:
                out.append((dist, rec))
        return out

    def nearest(self, lat, lon, max_dist):
        dlat = max_dist / FEET_PER_DEG_LAT
        dlon = max_dist / (FEET_PER_DEG_LAT * max(0.2, math.cos(math.radians(lat))))
        best_rec = None
        best_dist = max_dist
        for rec in self.records:
            if abs(rec["lat"] - lat) > dlat or abs(rec["lon"] - lon) > dlon:
                continue
            d = _distance_ft(lat, lon, rec["lat"], rec["lon"])
            if d <= best_dist:
                best_dist = d
                best_rec = rec
        return best_rec, best_dist


def _natural_address_key(addr: str):
    if not addr:
        return (1, ())
    parts = re.split(r"(\d+)", addr.upper())
    return (0, tuple((0, int(p)) if p.isdigit() else (1, p) for p in parts if p))


class _SqlSnapshot:
    """Zero-RAM-bloat SQLite R-tree + FTS5 + binary blob snapshot for real counties."""
    __slots__ = ("_reader", "path", "county_slug", "county_short", "refreshed", "total", "bounds", "bg_bytes", "demo")

    def __init__(self, path, county_slug: str, refreshed: str):
        self._reader = None
        self.path = path
        self.county_slug = county_slug
        self.county_short = maryland.COUNTIES[county_slug]["short"]
        self.refreshed = refreshed
        self.demo = False
        with closing(_county_connect(path)) as conn:
            row = conn.execute("SELECT total, bounds, coords FROM map_cache WHERE key='bg'").fetchone()
            if row:
                self.total = row[0]
                self.bounds = json.loads(row[1])
                self.bg_bytes = bytes(row[2])
            else:
                self.total = 0
                self.bounds = maryland.COUNTIES[county_slug]["bounds"]
                self.bg_bytes = b""

    def _row_to_rec(self, row) -> dict:
        account, addr, city, blob, lat, lon, subdiv, plot, pblk, psec, pplat = row
        raw = json.loads(blob)
        return {
            "parcel_id": account,
            "county_slug": self.county_slug,
            "account_key": raw.get("account_key", ""),
            "county": raw.get("county") or self.county_short,
            "address": addr,
            "unit": raw.get("unit", ""),
            "city": city,
            "state": raw.get("state", "MD"),
            "zip": raw.get("zip", ""),
            "lot": raw.get("lot", ""),
            "block": raw.get("block", ""),
            "section": raw.get("section", ""),
            "plat": raw.get("plat", ""),
            "tax_map": raw.get("tax_map", ""),
            "grid": raw.get("grid", ""),
            "parcel_no": raw.get("parcel_no", ""),
            "plat_liber": raw.get("plat_liber", ""),
            "plat_folio": raw.get("plat_folio", ""),
            "deed_clerk": raw.get("deed_clerk", ""),
            "deed_liber": raw.get("deed_liber", ""),
            "deed_folio": raw.get("deed_folio", ""),
            "parsed_lot": plot or raw.get("lot", ""),
            "parsed_block": pblk or raw.get("block", ""),
            "parsed_section": psec or raw.get("section", ""),
            "parsed_plat": pplat or raw.get("plat", ""),
            "subdivision_name": subdiv or raw.get("subdivision_name", ""),
            "subdivision_code": raw.get("subdivision_code", ""),
            "acres": raw.get("acres", ""),
            "legal": raw.get("legal", ""),
            "lat": lat,
            "lon": lon,
        }

    def _connect(self):
        return _county_connect(self.path)

    def read_view(self, stack):
        # Share the immutable coordinate buffer, never a connection across requests.
        view = copy(self)
        view._reader = stack.enter_context(closing(self._connect()))
        view._reader.execute("BEGIN")
        return view

    def _connection(self):
        return nullcontext(self._reader) if self._reader is not None else closing(self._connect())

    def accounts(self, bounds=None, query=""):
        with self._connection() as conn:
            if query:
                terms = maryland._terms(query)
                if not terms:
                    return set()
                rows = conn.execute("""SELECT a.account FROM directory_search s
                    JOIN accounts a ON a.rowid=s.rowid WHERE directory_search MATCH ?
                    AND a.lat IS NOT NULL""", (terms,))
            elif bounds:
                rows = conn.execute("""SELECT a.account FROM parcel_rtree r
                    JOIN accounts a ON a.rowid=r.id WHERE r.max_lon>=? AND r.min_lon<=?
                    AND r.max_lat>=? AND r.min_lat<=?""", bounds)
            else:
                rows = conn.execute("SELECT account FROM accounts WHERE lat IS NOT NULL")
            return {r[0] for r in rows}

    def existing(self, accounts):
        found = set()
        if accounts:
            with self._connection() as conn:
                for batch in _batches(accounts):
                    placeholders = ",".join("?" for _ in batch)
                    for row in conn.execute(
                            f"SELECT account FROM accounts WHERE account IN ({placeholders}) AND lat IS NOT NULL",
                            batch):
                        found.add(row[0])
        return found

    def records_for(self, accounts):
        records = {}
        if accounts:
            with self._connection() as conn:
                for batch in _batches(accounts):
                    sql = """SELECT account,address,city,record,lat,lon,subdivision_name,
                        parsed_lot,parsed_block,parsed_section,parsed_plat FROM accounts
                        WHERE account IN (""" + ",".join("?" for _ in batch) + ")"
                    for row in conn.execute(sql, batch):
                        records[row[0]] = self._row_to_rec(row)
        return records

    def contains(self, pan: str) -> bool:
        with self._connection() as conn:
            return conn.execute(
                "SELECT 1 FROM accounts WHERE account=? AND lat IS NOT NULL LIMIT 1", (pan,)
            ).fetchone() is not None

    def get(self, pan: str):
        with self._connection() as conn:
            row = conn.execute(
                "SELECT account,address,city,record,lat,lon,subdivision_name,"
                "parsed_lot,parsed_block,parsed_section,parsed_plat "
                "FROM accounts WHERE account=? AND lat IS NOT NULL LIMIT 1", (pan,)
            ).fetchone()
            return self._row_to_rec(row) if row else None

    def query_bbox(self, min_lat, max_lat, min_lon, max_lon, limit, exclude=None):
        items = []
        total = 0
        truncated = False
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT a.account,a.address,a.city,a.record,a.lat,a.lon,a.subdivision_name,"
                "a.parsed_lot,a.parsed_block,a.parsed_section,a.parsed_plat "
                "FROM parcel_rtree r JOIN accounts a ON a.rowid=r.id "
                "WHERE r.max_lon>=? AND r.min_lon<=? AND r.max_lat>=? AND r.min_lat<=? "
                "LIMIT ?",
                (min_lon, max_lon, min_lat, max_lat, limit * 2 + 50),
            )
            for row in rows:
                if exclude and row[0] in exclude:
                    continue
                total += 1
                if len(items) < limit:
                    items.append(self._row_to_rec(row))
                else:
                    truncated = True
                    if total > limit * 2:
                        break
        return items, total, truncated

    def query_text(self, q_raw: str, limit: int, exclude=None):
        q_stripped = q_raw.strip()
        if len(q_stripped) < 2 and not q_stripped.isdigit():
            return [], 0, False
        terms = maryland._terms(q_raw)
        if not terms:
            return [], 0, False
        items = []
        total = 0
        truncated = False
        cap = limit * 2 + 50
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT a.account,a.address,a.city,a.record,a.lat,a.lon,a.subdivision_name,"
                "a.parsed_lot,a.parsed_block,a.parsed_section,a.parsed_plat "
                "FROM directory_search s JOIN accounts a ON a.rowid=s.rowid "
                "WHERE directory_search MATCH ? AND a.lat IS NOT NULL "
                "LIMIT ?",
                (terms, cap),
            )
            for row in rows:
                if exclude and row[0] in exclude:
                    continue
                total += 1
                if len(items) < limit:
                    items.append(self._row_to_rec(row))
                else:
                    truncated = True
        items.sort(key=lambda r: (*_natural_address_key(r["address"]), r["parcel_id"]))
        return items, total, truncated

    def find_neighbors(self, lat, lon, exclude_pan, radius_ft):
        dlat = radius_ft / FEET_PER_DEG_LAT
        cos_lat = max(0.2, math.cos(math.radians(lat)))
        dlon = radius_ft / (FEET_PER_DEG_LAT * cos_lat)
        out = []
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT a.account,a.address,a.city,a.record,a.lat,a.lon,a.subdivision_name,"
                "a.parsed_lot,a.parsed_block,a.parsed_section,a.parsed_plat "
                "FROM parcel_rtree r JOIN accounts a ON a.rowid=r.id "
                "WHERE r.max_lon>=? AND r.min_lon<=? AND r.max_lat>=? AND r.min_lat<=?",
                (lon - dlon, lon + dlon, lat - dlat, lat + dlat),
            )
            for row in rows:
                if row[0] == exclude_pan:
                    continue
                dist = _distance_ft(lat, lon, row[4], row[5])
                if dist <= radius_ft:
                    out.append((dist, self._row_to_rec(row)))
        return out

    def nearest(self, lat, lon, max_dist):
        dlat = max_dist / FEET_PER_DEG_LAT
        dlon = max_dist / (FEET_PER_DEG_LAT * max(0.2, math.cos(math.radians(lat))))
        best_rec = None
        best_dist = max_dist
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT a.account,a.address,a.city,a.record,a.lat,a.lon,a.subdivision_name,"
                "a.parsed_lot,a.parsed_block,a.parsed_section,a.parsed_plat "
                "FROM parcel_rtree r JOIN accounts a ON a.rowid=r.id "
                "WHERE r.max_lon>=? AND r.min_lon<=? AND r.max_lat>=? AND r.min_lat<=?",
                (lon - dlon, lon + dlon, lat - dlat, lat + dlat),
            )
            for row in rows:
                d = _distance_ft(lat, lon, row[4], row[5])
                if d <= best_dist:
                    best_dist = d
                    best_rec = self._row_to_rec(row)
        return best_rec, best_dist


def _load_snapshot(directory):
    if directory.demo:
        return _Snapshot(dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                         _sample_parcels(), demo=True)
    status = directory.status()
    if not status["total"] or not directory.path.exists():
        return _Snapshot("", [], demo=False)
    maryland.ensure_spatial_index(directory.path)
    return _SqlSnapshot(directory.path, directory.county_slug, status["refreshed"])


def _county_connect(path):
    conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    tune_sqlite(conn, readonly=True)
    return conn


def batches(values, size=400):
    from library import batches as _shared_batches
    return _shared_batches(values, size)


_batches = batches


def property_rows(conn, allowed):
    select = "SELECT id, parcel_id, county, state FROM properties"
    if sum(map(len, allowed.values())) > 5000:
        yield from conn.execute(select)
        return
    codes = {prefix + pan.replace("-", "") for slug, pans in allowed.items()
             for pan in pans for prefix in ("", maryland.COUNTIES[slug]["code"])}
    for batch in batches(codes):
        placeholders = ",".join("?" for _ in batch)
        yield from conn.execute(select + f"""
            WHERE replace(replace(replace(trim(parcel_id),'-',''),'.',''),' ','') IN ({placeholders})""", batch)


def _catalog_stamp(db):
    with db.connection() as conn:
        props = conn.execute("SELECT count(*), coalesce(max(updated_at),'') FROM properties").fetchone()
        docs = conn.execute("SELECT count(*), coalesce(max(updated_at),'') FROM documents").fetchone()
        missing = conn.execute("SELECT coalesce(sum(missing),0) FROM source_files").fetchone()[0]
        pending = conn.execute("SELECT count(*) FROM match_candidates WHERE decision='pending'").fetchone()[0]
        failed = conn.execute("SELECT count(*) FROM pdf_jobs WHERE state='failed'").fetchone()[0]
        projects = tuple(conn.execute("SELECT project_key, state FROM project_states ORDER BY project_key"))
        sources = tuple(conn.execute("SELECT id, state FROM sources ORDER BY id"))
        from matching import revision
        return (props[0], props[1], docs[0], docs[1], missing, pending, failed, projects, sources,
                revision(conn), dt.date.today().isoformat())


def _property_metrics(db, active_days: int, demo: bool, snaps, allowed=None):
    """Build live per-parcel company metrics across one or more Maryland county snapshots.

    Starts from the company properties table (O(company_properties)) rather than
    scanning entire county directories unless an explicit `allowed` filter is passed.
    Accepts either a single snapshot (backwards compatible) or a {slug: snapshot} dict.
    Returns (overlay_by_key, props_info) where key is (county_slug, parcel_id) when
    passed a dict, or parcel_id when passed a single snapshot.
    """
    multi = isinstance(snaps, dict)
    snap_map = snaps if multi else {"calvert": snaps}
    if allowed is not None and not any(allowed.values()):
        return {}, {}
    today = dt.date.today()
    cutoff = (today - dt.timedelta(days=active_days)).isoformat()
    with db.connection() as conn:
        by_key = defaultdict(list)
        if demo and "calvert" in snap_map:
            for pan, pids in _demo_links(db, snap_map["calvert"].records).items():
                key = ("calvert", pan) if multi else pan
                by_key[key].extend(pids)
        if allowed is None:
            candidates_by_slug = defaultdict(list)
            candidate_pans = defaultdict(set)
            for row in conn.execute("SELECT id, parcel_id, county, state FROM properties WHERE trim(parcel_id)<>''"):
                slug = maryland.county_slug_for_property(row)
                if not slug or slug not in snap_map:
                    continue
                snap = snap_map[slug]
                if not snap or not snap.total:
                    continue
                pan = maryland.normalize_county_account(slug, row["parcel_id"])
                if pan:
                    candidates_by_slug[slug].append((pan, row["id"]))
                    candidate_pans[slug].add(pan)
            for slug, items in candidates_by_slug.items():
                snap = snap_map[slug]
                present = snap.existing(candidate_pans[slug]) if isinstance(snap, _SqlSnapshot) else set(snap.by_account)
                for pan, pid in items:
                    if pan in present:
                        key = (slug, pan) if multi else pan
                        if pid not in by_key[key]:
                            by_key[key].append(pid)
        else:
            for row in property_rows(conn, allowed):
                slug = maryland.county_slug_for_property(row)
                if not slug or slug not in snap_map:
                    continue
                snap = snap_map[slug]
                if not snap or not snap.total:
                    continue
                pan = maryland.normalize_county_account(slug, row["parcel_id"])
                if pan and pan in allowed[slug]:
                    key = (slug, pan) if multi else pan
                    if row["id"] not in by_key[key]:
                        by_key[key].append(row["id"])
        by_pan = by_key

        all_pids = sorted({pid for pids in by_pan.values() for pid in pids})
        if not all_pids:
            return {}, {}

        # Load document facts, missing flags, PDF failures, and pending suggestions.
        props_info = {}
        doc_stats = {}
        for batch in _batches(all_pids):
            placeholders = ",".join("?" for _ in batch)
            for row in conn.execute(
                    f"SELECT id, address, parcel_id, city, state, owner, subdivision, lot, block, section, "
                    f"tax_map, grid, parcel_no "
                    f"FROM properties WHERE id IN ({placeholders})", batch):
                props_info[row["id"]] = dict(row)

            doc_stats.update({pid: {
                "documents": 0, "projects": set(), "missing": 0, "failed_pdf": 0,
                "pending": 0, "review_matches": 0, "latest_date": "",
                "categories": Counter(), "cad": 0, "confirmed": False, "recent": False,
            } for pid in batch})

            rows = conn.execute(f"""
                SELECT d.property_id, d.category, d.project_number, d.doc_date, ps.state AS project_state,
                       v.format, coalesce(sf.missing, 0) AS missing, coalesce(pj.state, '') AS pdf_state
                FROM documents d
                LEFT JOIN project_states ps ON ps.project_key=lower(trim(d.project_number))
                JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
                LEFT JOIN source_files sf ON sf.version_id=v.id
                LEFT JOIN sources src ON src.id=sf.source_id
                LEFT JOIN pdf_jobs pj ON pj.document_id=d.id
                WHERE d.property_id IN ({placeholders}) AND coalesce(src.state,'')<>'disabled'
            """, batch)
            for row in rows:
                st = doc_stats[row["property_id"]]
                st["documents"] += 1
                if row["project_number"].strip():
                    st["projects"].add(row["project_number"].strip().lower())
                if row["missing"]:
                    st["missing"] += 1
                if row["pdf_state"] == "failed":
                    st["failed_pdf"] += 1
                cat = row["category"] or "Other"
                st["categories"][cat] += 1
                if row["format"] == "CAD":
                    st["cad"] += 1
                stamp = row["doc_date"]
                if row["project_state"] == "active":
                    st["confirmed"] = True
                elif not row["project_state"] and cutoff <= stamp <= today.isoformat():
                    st["recent"] = True
                if stamp > st["latest_date"]:
                    st["latest_date"] = stamp

            match_rows = conn.execute(f"""
                SELECT m.property_id, m.confidence
                FROM match_candidates m
                JOIN documents d ON d.id=m.document_id
                JOIN properties p ON p.id=m.property_id
                JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
                LEFT JOIN source_files sf ON sf.version_id=v.id
                LEFT JOIN sources src ON src.id=sf.source_id
                WHERE m.property_id IN ({placeholders})
                  AND m.decision='pending' AND d.property_id IS NULL AND v.storage='link'
                  AND p.updated_at=m.property_updated AND coalesce(sf.missing,0)=0
                  AND coalesce(src.state,'')<>'disabled'
            """, batch)
            for row in match_rows:
                st = doc_stats[row["property_id"]]
                st["pending"] += 1
                if row["confidence"] == "Review":
                    st["review_matches"] += 1

    overlay = {}
    for pan, pids in by_pan.items():
        docs = missing = failed_pdf = pending = review_matches = cad = 0
        projects = set()
        categories = Counter()
        latest_date = ""
        for pid in pids:
            st = doc_stats[pid]
            docs += st["documents"]
            projects |= st["projects"]
            missing += st["missing"]
            failed_pdf += st["failed_pdf"]
            pending += st["pending"]
            review_matches += st["review_matches"]
            cad += st["cad"]
            categories.update(st["categories"])
            if st["latest_date"] > latest_date:
                latest_date = st["latest_date"]

        reasons = []
        if len(pids) > 1:
            reasons.append("Multiple company properties share this tax account")
        if missing:
            reasons.append(f"{missing} missing file{'s' if missing != 1 else ''}")
        if failed_pdf:
            reasons.append(f"{failed_pdf} failed PDF extraction{'s' if failed_pdf != 1 else ''}")
        if review_matches:
            reasons.append(f"{review_matches} conflicting match suggestion{'s' if review_matches != 1 else ''}")

        if reasons:
            status = "review"
        elif pending:
            status = "pending"
        elif any(doc_stats[pid]["confirmed"] or doc_stats[pid]["recent"] for pid in pids):
            status = "active"
        elif docs:
            status = "previous"
        else:
            status = "none"

        confirmed = any(doc_stats[pid]["confirmed"] for pid in pids)
        detail = STATUS_LABELS[status]
        if status == "active":
            detail = "Confirmed active project" if confirmed else "Recent issue date"
        elif status == "previous" and not latest_date:
            detail = "Work on file · date unknown"
        overlay[pan] = {
            "status_detail": detail,
            "status": status,
            "property_ids": pids,
            "documents": docs,
            "projects": len(projects),
            "pending": pending,
            "missing": missing,
            "failed_pdf": failed_pdf,
            "review_reasons": reasons,
            "cad": cad,
            "latest_date": latest_date,
            "categories": dict(categories),
            "has_boundary": categories.get("Boundary survey", 0) > 0,
            "has_site_plan": categories.get("Site plan", 0) > 0,
            "has_house_loc": categories.get("House location", 0) > 0,
            "has_permit": categories.get("Permit", 0) > 0,
            "company_address": props_info[pids[0]]["address"] if pids else "",
            "owner": props_info[pids[0]]["owner"] if pids else "",
        }
    return overlay, props_info


def _matches_category(info: dict | None, category: str) -> bool:
    if not category:
        return True
    if not info or not info["documents"]:
        return False
    if category == "CAD":
        return info["cad"] > 0
    return info["categories"].get(category, 0) > 0


def _compact_point(rec: dict, info: dict | None) -> dict:
    point = {
        "parcel_id": rec["parcel_id"],
        "county_slug": rec.get("county_slug", "calvert"),
        "county": rec.get("county", "Calvert"),
        "lat": rec["lat"],
        "lon": rec["lon"],
        "address": rec["address"],
        "city": rec["city"],
        "subdivision_name": rec.get("subdivision_name", ""),
        "lot": rec.get("parsed_lot") or rec["lot"],
        "block": rec.get("parsed_block") or rec["block"],
        "section": rec.get("parsed_section") or rec["section"],
        "acres": rec["acres"],
        "status": info["status"] if info else "none",
    }
    if info:
        point.update({
            "documents": info["documents"],
            "projects": info["projects"],
            "pending": info["pending"],
            "cad": info["cad"],
            "has_boundary": info["has_boundary"],
            "property_id": info["property_ids"][0] if info["property_ids"] else None,
        })
    return point


def _tile_bounds(z: int, x: int, y: int):
    """Geographic bounds (minLat, maxLat, minLon, maxLon) of a Web Mercator tile."""
    n = 1 << z
    min_lon = x / n * 360.0 - 180.0
    max_lon = (x + 1) / n * 360.0 - 180.0
    max_lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / n))))
    min_lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * (y + 1) / n))))
    return min_lat, max_lat, min_lon, max_lon


def _latlon_to_tile(lat: float, lon: float, z: int):
    n = 1 << z
    x = int((lon + 180.0) / 360.0 * n)
    rad = math.radians(max(-85.05112878, min(85.05112878, lat)))
    y = int((1.0 - math.log(math.tan(rad) + 1.0 / math.cos(rad)) / math.pi) / 2.0 * n)
    return max(0, min(n - 1, x)), max(0, min(n - 1, y))


def _default_cache_limit() -> int:
    raw = setting("MAP_CACHE_MB", str(DEFAULT_CACHE_MB))
    try:
        mb = int(raw)
    except ValueError:
        mb = DEFAULT_CACHE_MB
    return max(20, min(5000, mb)) * 1024 * 1024


def _meta_tile_bounds(z: int, mx: int, my: int, grid: int = OVERLAY_META_GRID):
    """Geographic bounds (minLat, maxLat, minLon, maxLon) covering a grid x grid block of tiles."""
    x0, y0 = mx * grid, my * grid
    n = 1 << z
    min_lon = x0 / n * 360.0 - 180.0
    max_lon = (x0 + grid) / n * 360.0 - 180.0
    max_lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * y0 / n))))
    min_lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * (y0 + grid) / n))))
    return min_lat, max_lat, min_lon, max_lon


def _meta_tile_bbox_3857(z: int, mx: int, my: int, grid: int = OVERLAY_META_GRID) -> str:
    half = 20037508.342789244
    n = 1 << z
    size = (2.0 * half) / n
    x0, y0 = mx * grid, my * grid
    return (
        f"{-half + x0 * size:.2f},{half - (y0 + grid) * size:.2f},"
        f"{-half + (x0 + grid) * size:.2f},{half - y0 * size:.2f}"
    )


def _tile_bbox_3857(z: int, x: int, y: int) -> str:
    half = 20037508.342789244
    n = 1 << z
    size = (2.0 * half) / n
    return f"{-half + x * size:.2f},{half - (y + 1) * size:.2f},{-half + (x + 1) * size:.2f},{half - y * size:.2f}"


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
        if math.isfinite(lon) and math.isfinite(lat):
            out.append([round(lon, precision), round(lat, precision)])
    return out


def _exceeded_transfer_limit(payload) -> bool:
    if not isinstance(payload, dict):
        return False
    if payload.get("exceededTransferLimit"):
        return True
    props = payload.get("properties")
    return isinstance(props, dict) and bool(props.get("exceededTransferLimit"))


def _compact_polygon_features(raw_json: bytes):
    """Strip MD iMAP GeoJSON down to compact {id, county, g} lot rings for fast caching and drawing."""
    payload = json.loads(raw_json)
    if not isinstance(payload, dict) or not isinstance(payload.get("features"), list) or payload.get("error"):
        raise ValueError("Invalid parcel response")
    items = []
    for feat in payload["features"]:
        props = feat.get("properties") or {}
        geom = feat.get("geometry") or {}
        acct = (props.get("ACCTID") or "").strip()
        jur = (props.get("JURSCODE") or "").strip().upper()
        if acct.upper() == "ROW" or acct.upper() == "NO ID":
            continue
        county_slug = _JUR_TO_SLUG.get(jur) if jur else _CODE_TO_SLUG.get(acct[:2])
        if not county_slug:
            continue
        pan = maryland.normalize_county_account(county_slug, acct)
        if not pan:
            continue
        parts = maryland.parcel_parts(geom)
        if not parts["g"]:
            continue
        item = {"id": pan, "county": county_slug, **parts}
        if re.fullmatch(r"\d{2}[0-9A-Za-z ]{6,22}", acct):
            item["account_key"] = acct
        for out_key, src_key in (
            ("tax_map", "MAP"), ("grid", "GRID"), ("parcel_no", "PARCEL"),
            ("plat_liber", "PLTLIBER"), ("plat_folio", "PLTFOLIO"),
            ("deed_liber", "DR1LIBER"), ("deed_folio", "DR1FOLIO"),
        ):
            val = str(props.get(src_key) or "").strip()
            if val:
                item[out_key] = val[:40]
        items.append(item)
    return items


def _read_parcel_page(params: dict) -> tuple[list[dict], dict]:
    query = urlencode({
        **params,
        "outFields": "ACCTID,JURSCODE,MAP,GRID,PARCEL,PLTLIBER,PLTFOLIO,DR1LIBER,DR1FOLIO",
        "outSR": "4326",
        "returnGeometry": "true",
        "geometryPrecision": "6",
        "orderByFields": params.get("orderByFields") or "OBJECTID",
        "f": "geojson",
    })
    req = Request(PARCEL_QUERY_URL + "?" + query, headers={
        "User-Agent": "FileMapMD/0.9 (local civil engineering catalog)",
        "Accept": "application/json",
    })
    last_exc = None
    raw = b""
    with _PARCEL_FETCH_GATE:
        for attempt in range(PARCEL_FETCH_RETRIES + 1):
            try:
                with urlopen(req, timeout=PARCEL_FETCH_TIMEOUT) as response:
                    raw = response.read(MAX_PARCEL_BYTES + 1)
                last_exc = None
                break
            except HTTPError as exc:
                last_exc = exc
                if exc.code not in (408, 429, 500, 502, 503, 504) or attempt == PARCEL_FETCH_RETRIES:
                    break
                delay = min(8.0, 0.4 * (2 ** attempt))
                retry_after = exc.headers.get("Retry-After", "") if exc.headers else ""
                if exc.code == 429 and str(retry_after).isdigit():
                    delay = max(delay, min(20.0, float(retry_after)))
                time.sleep(delay)
            except (OSError, URLError) as exc:
                last_exc = exc
                if attempt == PARCEL_FETCH_RETRIES:
                    break
                time.sleep(min(8.0, 0.4 * (2 ** attempt)))
    if last_exc is not None:
        raise AppError("Parcel boundaries are unavailable offline.", 502) from last_exc
    if len(raw) > MAX_PARCEL_BYTES:
        raise AppError("Parcel boundary response exceeded size limit.", 502)
    try:
        payload = json.loads(raw)
        items = _compact_polygon_features(raw)
    except (ValueError, TypeError, KeyError, IndexError) as exc:
        raise AppError("Unexpected parcel boundary response.", 502) from exc
    if not isinstance(payload, dict):
        raise AppError("Unexpected parcel boundary response.", 502)
    return items, payload


def _parcel_query_count(params: dict) -> int | None:
    query = urlencode({
        "where": params.get("where") or "1=1",
        **{k: params[k] for k in ("geometry", "geometryType", "inSR", "spatialRel") if k in params},
        "returnCountOnly": "true",
        "f": "json",
    })
    req = Request(PARCEL_QUERY_URL + "?" + query, headers={
        "User-Agent": "FileMapMD/0.9 (local civil engineering catalog)",
        "Accept": "application/json",
    })
    try:
        with _PARCEL_FETCH_GATE:
            with urlopen(req, timeout=PARCEL_FETCH_TIMEOUT) as response:
                payload = json.loads(response.read(MAX_PARCEL_BYTES + 1))
        count = payload.get("count")
        return int(count) if count is not None else None
    except (OSError, URLError, ValueError, TypeError, json.JSONDecodeError):
        return None


def _merge_parcel_pages(pages: list[list[dict]]) -> list[dict]:
    merged = {}
    for items in pages:
        for item in items:
            key = (item.get("county",""), item.get("id",""))
            if key not in merged:
                merged[key] = {**item,"g":list(item["g"])}
                if "h" in item:
                    merged[key]["h"] = list(item["h"])
                continue
            existing = merged[key]
            if existing["g"] == item["g"]:
                continue
            offset = len(existing["g"])
            if item.get("h"):
                existing.setdefault("h",[]).extend(offset+i for i in item["h"])
            existing["g"].extend(item["g"])
    return list(merged.values())


def _fetch_parcels(params: dict) -> list[dict]:
    """Fetch every MD iMAP parcel intersecting the query, paging past maxRecordCount."""
    # Single-record lookups (parcel_shape) stay unpaged.
    requested = str(params.get("resultRecordCount") or "")
    if requested == "1" and "geometry" not in params:
        items, _payload = _read_parcel_page(params)
        return items
    count = _parcel_query_count(params) if "geometry" in params else None
    if count == 0:
        return []
    if count is not None and count > 0:
        pages_needed = (count + PARCEL_PAGE_SIZE - 1) // PARCEL_PAGE_SIZE
        if pages_needed > PARCEL_MAX_PAGES:
            raise AppError("Parcel boundary query exceeded the page limit.", 502)
        offsets = [i * PARCEL_PAGE_SIZE for i in range(pages_needed)]

        def _page(offset):
            items, _payload = _read_parcel_page({
                **params,
                "resultOffset": str(offset),
                "resultRecordCount": str(PARCEL_PAGE_SIZE),
            })
            return items

        if len(offsets) == 1:
            return _merge_parcel_pages([_page(0)])
        with ThreadPoolExecutor(max_workers=4) as pool:
            return _merge_parcel_pages(list(pool.map(_page, offsets)))
    merged = []
    seen = set()
    offset = 0
    for _page in range(PARCEL_MAX_PAGES):
        page_params = {
            **params,
            "resultOffset": str(offset),
            "resultRecordCount": str(PARCEL_PAGE_SIZE),
        }
        items, payload = _read_parcel_page(page_params)
        features = payload.get("features") if isinstance(payload.get("features"), list) else []
        if not features:
            break
        for item in items:
            key = (item.get("county", ""), item.get("id", ""))
            if key in seen:
                continue
            seen.add(key)
            merged.append(item)
        exceeded = _exceeded_transfer_limit(payload)
        if len(features) < PARCEL_PAGE_SIZE and not exceeded:
            break
        offset += len(features)
    else:
        raise AppError("Parcel boundary query exceeded the page limit.", 502)
    return merged


def _sample_lot_polygon(rec: dict):
    """Deterministic fictional lot polygon for /demo/#map."""
    # Size proportional to fictional acreage so demo lots look realistic.
    try:
        acres = float(rec.get("acres") or 0.45)
    except ValueError:
        acres = 0.45
    side_ft = max(90.0, min(260.0, math.sqrt(acres * 43560.0)))
    dlat = (side_ft * 0.44) / FEET_PER_DEG_LAT
    dlon = (side_ft * 0.54) / (FEET_PER_DEG_LAT * max(0.3, math.cos(math.radians(rec["lat"]))))
    lat, lon = rec["lat"], rec["lon"]
    ring = [
        [round(lon - dlon, 6), round(lat - dlat, 6)],
        [round(lon + dlon, 6), round(lat - dlat * 0.94, 6)],
        [round(lon + dlon * 0.95, 6), round(lat + dlat, 6)],
        [round(lon - dlon * 0.95, 6), round(lat + dlat * 0.96, 6)],
        [round(lon - dlon, 6), round(lat - dlat, 6)],
    ]
    return {
        "id": rec["parcel_id"], "county": "calvert", "g": [ring],
        "tax_map": rec.get("tax_map", ""), "grid": rec.get("grid", ""), "parcel_no": rec.get("parcel_no", ""),
        "plat_liber": rec.get("plat_liber", ""), "plat_folio": rec.get("plat_folio", ""),
        "deed_clerk": rec.get("deed_clerk", ""), "deed_liber": rec.get("deed_liber", ""),
        "deed_folio": rec.get("deed_folio", ""),
    }


def _fetch_tile(url: str, magic: bytes, *, max_bytes: int = MAX_TILE_BYTES, timeout: float = 10.0, retries: int = 1) -> bytes:
    req = Request(url, headers={
        "User-Agent": "FileMapMD/0.9 (local civil engineering catalog)",
        "Accept": "image/png,image/jpeg,*/*;q=0.5",
    })
    last_exc = None
    for attempt in range(retries + 1):
        try:
            with urlopen(req, timeout=timeout) as response:
                data = response.read(max_bytes + 1)
            last_exc = None
            break
        except (OSError, URLError) as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(0.25 * (attempt + 1))
    if last_exc is not None:
        raise AppError("Map imagery is unavailable offline. Switch to Plain view or retry later.", 502) from last_exc
    if len(data) > max_bytes or not data.startswith(magic):
        raise AppError("Unexpected map tile response.", 502)
    return data


class MapService:
    """Thread-safe cache and query layer for the interactive parcel map."""

    def __init__(self, db, directory, *, hub=None, tile_fetcher=None, parcel_fetcher=None, cache_limit_bytes=None):
        self.db = db
        self.directory = directory
        self.hub = hub
        self.tile_dir = db.data_dir / "map-tiles"
        self.tile_fetcher = tile_fetcher or _fetch_tile
        self.parcel_fetcher = parcel_fetcher or _fetch_parcels
        self.cache_limit_bytes = int(cache_limit_bytes) if cache_limit_bytes is not None else _default_cache_limit()
        self._lock = threading.Lock()
        self._inflight_lock = threading.Lock()
        self._inflight = {}
        self._write_count = 0
        self._cache_stats = None
        self._cache_stats_at = 0.0
        self._cache_key = None
        self._snapshot = None
        self._county_cache = {}
        self._metrics_cache = {}
        self._mvt_stamp = 0.0
        self._mvt_stamp_at = 0.0
        self._mvt_warm = {"running": False, "county": "", "done": 0, "total": 0, "error": ""}
        self._mvt_warm_lock = threading.Lock()
        self._offline_file = db.data_dir / "map-offline"
        self.force_offline = setting("MAP_OFFLINE") == "1"
        self.offline = self.force_offline or self._offline_file.exists()

    def set_offline(self, enabled):
        if not isinstance(enabled, bool) or self.force_offline and not enabled:
            raise AppError("Offline mode is required or the setting is invalid.", 403)
        with self._lock:
            if enabled:
                self._offline_file.touch()
            else:
                self._offline_file.unlink(missing_ok=True)
            self.offline = enabled
        return {"offline": enabled}

    def _require_online(self, cache_only):
        if self.offline or cache_only:
            raise AppError("This layer is unavailable in the local cache.", 404)

    def _usable(self, path, cache_only):
        # Keep the original download time. Access time is used only for eviction.
        try:
            return path.is_file() and (cache_only or self.offline or
                                       time.time() - path.stat().st_mtime < 7 * 86400)
        except OSError:
            return False

    def _directory_for(self, slug: str):
        if slug == "calvert" or self.hub is None:
            return self.directory
        return self.hub.get(slug)

    def _parse_counties(self, params) -> list[str]:
        raw = (params.get("counties") or "calvert").strip()
        if not raw:
            return ["calvert"]
        slugs = []
        for token in raw.split(","):
            s = token.strip().lower()
            if not s:
                continue
            if s not in maryland.COUNTIES:
                raise AppError("Unknown Maryland county.")
            if s not in slugs:
                slugs.append(s)
        return slugs or ["calvert"]

    def _get_county_snapshot(self, slug: str) -> _Snapshot:
        if slug == "calvert":
            return self._get_snapshot()
        if self.hub is None or self.directory.demo:
            return _Snapshot("", [])
        directory = self.hub.get(slug)
        st = directory.status()
        key = (str(directory.path), st["refreshed"], st["total"])
        with self._lock:
            cached = self._county_cache.get(slug)
            if cached and cached[0] == key:
                return cached[1]
            snap = _load_snapshot(directory)
            self._county_cache[slug] = (key, snap)
            return snap

    def counties_status(self):
        if self.hub is not None:
            return self.hub.statuses()
        st = self.directory.status()
        info = maryland.COUNTIES["calvert"]
        return [{
            "slug": "calvert", "name": info["name"], "short": info["short"],
            "code": info["code"], "jurscode": info["jurscode"], "bounds": info["bounds"],
            "downloaded": st["total"] > 0, **st,
        }]

    def _singleflight_lock(self, key: str) -> threading.Lock:
        with self._inflight_lock:
            lock = self._inflight.get(key)
            if lock is None:
                lock = threading.Lock()
                self._inflight[key] = lock
            return lock

    def overlay_meta(self, layer: str, z: int, mx: int, my: int, *, cache_only=False):
        """Return (png_bytes, 'image/png') for a 4x4 (1024x1024) GIS overlay meta-tile."""
        spec = OVERLAY_LAYERS.get(layer)
        if spec is None or not (8 <= z <= 19):
            raise AppError("Invalid overlay layer or zoom level.", 404)
        grid = OVERLAY_META_GRID
        n = (1 << z) // grid
        if not (0 <= mx < n and 0 <= my < n):
            raise AppError("Invalid overlay coordinates.", 404)
        min_lat, max_lat, min_lon, max_lon = _meta_tile_bounds(z, mx, my, grid)
        b_min_lat, b_max_lat, b_min_lon, b_max_lon = TILE_BOUNDS
        if max_lat < b_min_lat or min_lat > b_max_lat or max_lon < b_min_lon or min_lon > b_max_lon:
            raise AppError("Overlays are limited to the Maryland region.", 403)
        magic = b"\x89PNG\r\n\x1a\n"
        cache_path = self.tile_dir / "overlays" / "meta" / layer / str(z) / str(mx) / f"{my}.png"
        if self._usable(cache_path, cache_only):
            try:
                cached = cache_path.read_bytes()
                if cached.startswith(magic):
                    self._touch(cache_path)
                    return cached, "image/png"
            except OSError:
                pass
        self._require_online(cache_only)
        flight_key = f"meta/{layer}/{z}/{mx}/{my}"
        with self._singleflight_lock(flight_key):
            if self._usable(cache_path, cache_only):
                try:
                    cached = cache_path.read_bytes()
                    if cached.startswith(magic):
                        self._touch(cache_path)
                        return cached, "image/png"
                except OSError:
                    pass
            fmt = OVERLAY_FORMATS.get(layer, "png32")
            url = (
                spec[0]
                .format(bbox=_meta_tile_bbox_3857(z, mx, my, grid))
                .replace("size=256,256", f"size={OVERLAY_META_PX},{OVERLAY_META_PX}")
                .replace("format=png32", f"format={fmt}")
            )
            if self.tile_fetcher is _fetch_tile:
                data = _fetch_tile(url, magic, max_bytes=MAX_OVERLAY_META_BYTES, timeout=15.0, retries=1)
            else:
                data = self.tile_fetcher(url, magic)
            if len(data) > MAX_OVERLAY_META_BYTES or not data.startswith(magic):
                raise AppError("Unexpected overlay tile response.", 502)
            self._safe_write(cache_path, data)
            return data, "image/png"

    def overlay_tile(self, layer: str, z: int, x: int, y: int, *, cache_only=False):
        """Return (png_bytes, 'image/png') for a cached transparent MD/FEMA GIS overlay tile."""
        spec = OVERLAY_LAYERS.get(layer)
        if spec is None or not (8 <= z <= 19):
            raise AppError("Invalid overlay layer or zoom level.", 404)
        n = 1 << z
        if not (0 <= x < n and 0 <= y < n):
            raise AppError("Invalid overlay coordinates.", 404)
        min_lat, max_lat, min_lon, max_lon = _tile_bounds(z, x, y)
        b_min_lat, b_max_lat, b_min_lon, b_max_lon = TILE_BOUNDS
        if max_lat < b_min_lat or min_lat > b_max_lat or max_lon < b_min_lon or min_lon > b_max_lon:
            raise AppError("Overlays are limited to the Maryland region.", 403)
        magic = b"\x89PNG\r\n\x1a\n"
        cache_path = self.tile_dir / "overlays" / "v2" / layer / str(z) / str(x) / f"{y}.png"
        if self._usable(cache_path, cache_only):
            try:
                cached = cache_path.read_bytes()
                if cached.startswith(magic):
                    self._touch(cache_path)
                    return cached, "image/png"
            except OSError:
                pass
        url = spec[0].format(bbox=_tile_bbox_3857(z, x, y))
        self._require_online(cache_only)
        data = self.tile_fetcher(url, magic)
        if len(data) > MAX_TILE_BYTES or not data.startswith(magic):
            raise AppError("Unexpected overlay tile response.", 502)
        self._safe_write(cache_path, data)
        return data, "image/png"

    def _safe_write(self, cache_path, data: bytes):
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache_path.with_name(f"{cache_path.name}.{uuid.uuid4().hex}.tmp")
            tmp.write_bytes(data)
            os.replace(tmp, cache_path)
            self._write_count += 1
            self._cache_stats = None
            if self._write_count % 32 == 0:
                self.prune_cache()
        except OSError:
            pass

    def _touch(self, path):
        try:
            os.utime(path, (time.time(), path.stat().st_mtime))
        except OSError:
            pass

    def _iter_cache_files(self):
        root = self.tile_dir
        if not root.exists():
            return
        resolved_root = root.resolve()
        stack = [resolved_root]
        while stack:
            current = stack.pop()
            try:
                with os.scandir(current) as entries:
                    for entry in entries:
                        try:
                            if entry.is_symlink():
                                continue
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(Path(entry.path))
                                continue
                            if not entry.is_file(follow_symlinks=False) or entry.name.endswith(".tmp"):
                                continue
                            st = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        rel = os.path.relpath(entry.path, resolved_root)
                        layer = rel.split(os.sep, 1)[0]
                        if layer in CACHE_LAYERS:
                            yield entry.path, layer, st.st_size, st.st_atime
            except OSError:
                continue

    def prune_cache(self, max_bytes: int | None = None):
        """Evict least-recently-used cached tiles/polygons when over the cap."""
        cap = self.cache_limit_bytes if max_bytes is None else max_bytes
        entries = list(self._iter_cache_files())
        total = sum(size for _, _, size, _ in entries)
        if total <= cap:
            return 0
        entries.sort(key=lambda item: item[3])
        removed = 0
        for full, _layer, size, _atime in entries:
            if total <= cap:
                break
            try:
                os.unlink(full)
                total -= size
                removed += 1
            except OSError:
                continue
        if removed:
            with self._lock:
                self._cache_stats = None
        return removed

    def cache_status(self):
        now = time.monotonic()
        with self._lock:
            if self._cache_stats is not None and now - self._cache_stats_at < 10.0:
                return {**self._cache_stats, "offline": self.offline, "forced": self.force_offline}
        counts = {k: {"files": 0, "bytes": 0} for k in CACHE_LAYERS}
        total_files = total_bytes = 0
        for _full, layer, size, _atime in self._iter_cache_files():
            counts[layer]["files"] += 1
            counts[layer]["bytes"] += size
            total_files += 1
            total_bytes += size
        result = {
            "files": total_files,
            "bytes": total_bytes,
            "limit_mb": round(self.cache_limit_bytes / (1024 * 1024)),
            "layers": counts,
            "demo": self.directory.demo,
        }
        with self._lock:
            self._cache_stats = result
            self._cache_stats_at = now
        return {**result, "offline": self.offline, "forced": self.force_offline}

    def clear_cache(self):
        removed = 0
        for full, _layer, _size, _atime in list(self._iter_cache_files()):
            try:
                os.unlink(full)
                removed += 1
            except OSError:
                continue
        with self._lock:
            self._cache_stats = None
        return {"removed": removed, **self.cache_status()}

    def start_prefetch(self, meta):
        raise AppError("Public basemaps support interactive viewing only.", 403)

    def close(self):
        self._county_cache.clear()
        self._snapshot = None

    def tile(self, layer: str, z: int, x: int, y: int, *, cache_only=False):
        """Return (bytes, content_type) for a cached Maryland Web Mercator tile."""
        if layer == "road":
            self._require_online(cache_only)
        spec = TILE_LAYERS.get(layer)
        if spec is None or not (7 <= z <= 19):
            raise AppError("Invalid map tile layer or zoom level.", 404)
        n = 1 << z
        if not (0 <= x < n and 0 <= y < n):
            raise AppError("Invalid map tile coordinates.", 404)
        min_lat, max_lat, min_lon, max_lon = _tile_bounds(z, x, y)
        b_min_lat, b_max_lat, b_min_lon, b_max_lon = TILE_BOUNDS
        if max_lat < b_min_lat or min_lat > b_max_lat or max_lon < b_min_lon or min_lon > b_max_lon:
            raise AppError("Map tiles are limited to the Maryland region.", 403)
        url_tmpl, mime, ext, magic = spec
        cache_path = self.tile_dir / layer / str(z) / str(x) / f"{y}.{ext}"
        if self._usable(cache_path, cache_only):
            try:
                cached = cache_path.read_bytes()
                if cached.startswith(magic):
                    self._touch(cache_path)
                    return cached, mime
            except OSError:
                pass
        url = url_tmpl.format(z=z, x=x, y=y)
        self._require_online(cache_only)
        data = self.tile_fetcher(url, magic)
        if len(data) > MAX_TILE_BYTES or not data.startswith(magic):
            raise AppError("Unexpected map tile response.", 502)
        self._safe_write(cache_path, data)
        return data, mime

    def gis_layer(self, params):
        """Return local vector GIS overlay polygons overlapping viewport, plus uncovered counties."""
        layer = (params.get("layer") or "").strip().lower()
        if layer not in maryland.LOCAL_GIS_LAYERS:
            raise AppError("Unknown local GIS overlay layer.", 404)
        if self.directory.demo:
            return {"layer": layer, "covered": [], "uncovered": [], "saved_at": {}, "items": [], "truncated": False}
        slugs = self._parse_counties(params)
        min_lat = _float_param(params, "minLat", 36.5, 41.5)
        max_lat = _float_param(params, "maxLat", 36.5, 41.5)
        min_lon = _float_param(params, "minLon", -80.5, -73.5)
        max_lon = _float_param(params, "maxLon", -80.5, -73.5)
        if min_lat > max_lat or min_lon > max_lon:
            raise AppError("Invalid map bounds.")
        cap = 1500
        covered = []
        uncovered = []
        saved_at = {}
        items = []
        truncated = False
        for slug in slugs:
            b = maryland.COUNTIES[slug]["bounds"]
            if max_lat < b["minLat"] or min_lat > b["maxLat"] or max_lon < b["minLon"] or min_lon > b["maxLon"]:
                continue
            d = self._directory_for(slug)
            if not d.path.exists():
                uncovered.append(slug)
                continue
            try:
                with closing(_county_connect(d.path)) as conn:
                    has_info = conn.execute("SELECT 1 FROM sqlite_master WHERE name='gis_info'").fetchone()
                    if not has_info:
                        uncovered.append(slug)
                        continue
                    info = conn.execute("SELECT total, refreshed, counts FROM gis_info LIMIT 1").fetchone()
                    if not info or not info[0]:
                        uncovered.append(slug)
                        continue
                    try:
                        counts = json.loads(info[2] or "{}")
                    except ValueError:
                        counts = {}
                    if not counts.get(layer):
                        uncovered.append(slug)
                        continue
                    covered.append(slug)
                    saved_at[slug] = (info[1] or "")[:10]
                    remaining = cap - len(items)
                    if remaining <= 0:
                        truncated = True
                        continue
                    extra_where = " AND NOT (f.kind='X' AND f.label NOT LIKE '%0.2%')" if layer == "flood" else ""
                    rows = conn.execute(
                        "SELECT f.kind, f.label, f.geom FROM gis_rtree r "
                        "JOIN gis_features f ON f.rowid=r.id "
                        f"WHERE f.layer=?{extra_where} "
                        "AND r.max_lon>=? AND r.min_lon<=? AND r.max_lat>=? AND r.min_lat<=? "
                        "ORDER BY (r.max_lon-r.min_lon)*(r.max_lat-r.min_lat) DESC LIMIT ?",
                        (layer, min_lon, max_lon, min_lat, max_lat, remaining + 1),
                    ).fetchall()
                    if len(rows) > remaining:
                        truncated = True
                        rows = rows[:remaining]
                    for kind, flabel, blob in rows:
                        rings = json.loads(zlib.decompress(blob).decode("ascii"))
                        items.append({"c": slug, "k": kind, "l": flabel, "g": rings})
            except (OSError, sqlite3.Error, ValueError, zlib.error):
                uncovered.append(slug)
                continue
        return {
            "layer": layer,
            "covered": covered,
            "uncovered": uncovered,
            "saved_at": saved_at,
            "items": items,
            "truncated": truncated,
        }

    def _local_gis_hits(self, slug: str, lat, lon):
        if self.directory.demo or lat in ("", None) or lon in ("", None):
            return None
        d = self._directory_for(slug)
        if not d.path.exists():
            return None
        try:
            clat, clon = float(lat), float(lon)
            with closing(_county_connect(d.path)) as conn:
                if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='gis_info'").fetchone():
                    return None
                info = conn.execute("SELECT total, refreshed FROM gis_info LIMIT 1").fetchone()
                if not info or not info[0]:
                    return None
                pad = 0.0001
                rows = conn.execute(
                    "SELECT f.layer, f.kind, f.label, f.geom FROM gis_rtree r "
                    "JOIN gis_features f ON f.rowid=r.id "
                    "WHERE r.max_lon>=? AND r.min_lon<=? AND r.max_lat>=? AND r.min_lat<=? LIMIT 120",
                    (clon - pad, clon + pad, clat - pad, clat + pad),
                )
                hits = {"flood": [], "wetlands": [], "easements": [], "saved_at": (info[1] or "")[:10]}
                seen = set()
                for layer, kind, flabel, blob in rows:
                    if layer not in hits:
                        continue
                    rings = json.loads(zlib.decompress(blob).decode("ascii"))
                    if any(_ring_contains(clon, clat, ring) for ring in rings):
                        key = (layer, flabel)
                        if key not in seen:
                            seen.add(key)
                            hits[layer].append({"kind": kind, "label": flabel})
                return hits
        except (OSError, sqlite3.Error, ValueError, TypeError, zlib.error):
            return None

    def _local_polygons_for_bbox(self, min_lon, max_lon, min_lat, max_lat, limit: int | None = None):
        """Read polygons from local county SQLite DBs overlapping bbox, tracking uncovered counties."""
        found_items = []
        covered_slugs = set()
        uncovered_slugs = set()
        for slug, info in maryland.COUNTIES.items():
            b = info["bounds"]
            if max_lat < b["minLat"] or min_lat > b["maxLat"] or max_lon < b["minLon"] or min_lon > b["maxLon"]:
                continue
            d = self._directory_for(slug)
            if not d.path.exists():
                uncovered_slugs.add(slug)
                continue
            try:
                with closing(_county_connect(d.path)) as conn:
                    has = conn.execute(
                        "SELECT total FROM polygon_info LIMIT 1"
                    ).fetchone() if conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE name='polygon_info'"
                    ).fetchone() else None
                    if not has or not has[0]:
                        uncovered_slugs.add(slug)
                        continue
                    covered_slugs.add(slug)
                    sql = (
                        "SELECT p.account, p.geom FROM polygon_rtree r JOIN polygons p ON p.rowid=r.id "
                        "WHERE r.max_lon>=? AND r.min_lon<=? AND r.max_lat>=? AND r.min_lat<=?"
                    )
                    params = [min_lon, max_lon, min_lat, max_lat]
                    if limit is not None:
                        sql += " LIMIT ?"
                        params.append(limit)
                    rows = conn.execute(sql, params)
                    for account, blob in rows:
                        found_items.append({"id":account,"county":slug,**_parcel_parts(blob)})
            except (OSError, sqlite3.Error, ValueError, zlib.error):
                uncovered_slugs.add(slug)
                continue
        return found_items, covered_slugs, uncovered_slugs

    def hover_parcel(self, county_slug: str, account: str):
        """Fast public parcel lookup for map hover tooltips (never leaks company data)."""
        if county_slug not in maryland.COUNTIES:
            raise AppError("Unknown Maryland county.", 404)
        pan = maryland.normalize_county_account(county_slug, account)
        if not pan:
            return {"found": False}
        if self.directory.demo:
            snap = self._get_snapshot()
            idx = snap.by_account.get(pan)
            if idx is None:
                return {"found": False}
            r = snap.records[idx]
            return {"found": True, "parcel_id": pan, "county": maryland.COUNTIES[county_slug]["short"],
                    "address": r.get("address", ""), "city": r.get("city", ""),
                    "subdivision_name": r.get("subdivision_name", ""),
                    "lot": r.get("lot", ""), "block": r.get("block", ""),
                    "section": r.get("section", ""), "acres": r.get("acres", "")}
        if county_slug != "calvert" and self.hub is None:
            return {"found": False}
        d = self._directory_for(county_slug)
        if not d.path.exists():
            return {"found": False}
        try:
            with closing(_county_connect(d.path)) as conn:
                row = conn.execute(
                    "SELECT address, city, subdivision_name, parsed_lot, parsed_block, parsed_section, record "
                    "FROM accounts WHERE account=? LIMIT 1", (pan,),
                ).fetchone()
                if not row:
                    return {"found": False}
                rec = json.loads(row[6]) if row[6] else {}
                return {
                    "found": True, "parcel_id": pan, "county": maryland.COUNTIES[county_slug]["short"],
                    "address": row[0] or rec.get("address", ""),
                    "city": row[1] or rec.get("city", ""),
                    "subdivision_name": row[2] or rec.get("subdivision_name", ""),
                    "lot": row[3] or rec.get("lot", ""),
                    "block": row[4] or rec.get("block", ""),
                    "section": row[5] or rec.get("section", ""),
                    "acres": rec.get("acres", ""),
                }
        except (OSError, sqlite3.Error, ValueError):
            return {"found": False}

    def mvt_prewarm_status(self):
        with self._mvt_warm_lock:
            return dict(self._mvt_warm)

    def start_mvt_prewarm(self, county_slug: str, zooms=(13, 14)):
        """Pre-generate local z=13..14 MVT vector tiles for a downloaded county in the background."""
        if self.directory.demo:
            raise AppError("Vector tile pre-warm is disabled in the sample library.", 403)
        if county_slug not in maryland.COUNTIES:
            raise AppError("Unknown Maryland county.", 404)
        if county_slug != "calvert" and self.hub is None:
            raise AppError("Download this county's lot lines first.", 409)
        d = self._directory_for(county_slug)
        if not d.path.exists():
            raise AppError("Download this county's lot lines first.", 409)
        bounds = maryland.COUNTIES[county_slug]["bounds"]
        coords = []
        for z in zooms:
            if z not in PARCEL_MVT_ZOOMS:
                continue
            x0, y0 = _latlon_to_tile(bounds["maxLat"], bounds["minLon"], z)
            x1, y1 = _latlon_to_tile(bounds["minLat"], bounds["maxLon"], z)
            for ty in range(min(y0, y1), max(y0, y1) + 1):
                for tx in range(min(x0, x1), max(x0, x1) + 1):
                    coords.append((z, tx, ty))
        with self._mvt_warm_lock:
            if self._mvt_warm["running"]:
                raise AppError("A vector tile pre-warm is already running.", 409)
            self._mvt_warm = {"running": True, "county": county_slug, "done": 0, "total": len(coords), "error": ""}

        def _worker():
            try:
                for idx, (z, tx, ty) in enumerate(coords, 1):
                    try:
                        self.parcel_mvt_tile(z, tx, ty, cache_only=False)
                    except AppError:
                        pass
                    if idx % 4 == 0 or idx == len(coords):
                        with self._mvt_warm_lock:
                            self._mvt_warm["done"] = idx
            except Exception as exc:
                with self._mvt_warm_lock:
                    self._mvt_warm["error"] = str(exc)[:200]
            finally:
                with self._mvt_warm_lock:
                    self._mvt_warm["running"] = False

        threading.Thread(target=_worker, name=f"mvt-warm-{county_slug}", daemon=True).start()
        return self.mvt_prewarm_status()

    def _local_polygon_db_stamp(self) -> float:
        now = time.monotonic()
        if now - self._mvt_stamp_at < 5.0:
            return self._mvt_stamp
        stamp = 0.0
        for slug in maryland.COUNTIES:
            try:
                d = self._directory_for(slug)
                if d.path.exists():
                    mt = d.path.stat().st_mtime
                    if mt > stamp:
                        stamp = mt
            except OSError:
                continue
        self._mvt_stamp = stamp
        self._mvt_stamp_at = now
        return stamp

    def parcel_mvt_tile(self, z: int, x: int, y: int, *, cache_only=False) -> bytes:
        """Return a binary MVT v2.1 vector tile of local Maryland parcel boundaries."""
        if z not in PARCEL_MVT_ZOOMS:
            raise AppError("Parcel vector tiles use zooms 13 through 15.", 404)
        n = 1 << z
        if not (0 <= x < n and 0 <= y < n):
            raise AppError("Invalid parcel tile coordinates.", 404)
        min_lat, max_lat, min_lon, max_lon = _tile_bounds(z, x, y)
        b_min_lat, b_max_lat, b_min_lon, b_max_lon = TILE_BOUNDS
        if max_lat < b_min_lat or min_lat > b_max_lat or max_lon < b_min_lon or min_lon > b_max_lon:
            raise AppError("Parcel boundaries are limited to Maryland.", 403)
        if self.directory.demo:
            snap = self._get_snapshot()
            pad = 0.002
            items = [
                _sample_lot_polygon(rec) for rec in snap.records
                if min_lat - pad <= rec["lat"] <= max_lat + pad
                and min_lon - pad <= rec["lon"] <= max_lon + pad
            ]
            return mvt_encoder.encode_parcels_tile(items, z, x, y)
        cache_path = self.tile_dir / "mvt" / "v4" / str(z) / str(x) / f"{y}.pbf"
        db_stamp = self._local_polygon_db_stamp()
        try:
            if cache_path.exists():
                st = cache_path.stat()
                if st.st_mtime >= db_stamp and self._usable(cache_path,cache_only):
                    self._touch(cache_path)
                    return cache_path.read_bytes()
        except OSError:
            pass
        flight_key = f"mvt/{z}/{x}/{y}"
        with self._singleflight_lock(flight_key):
            try:
                if cache_path.exists():
                    st = cache_path.stat()
                    if st.st_mtime >= db_stamp and self._usable(cache_path,cache_only):
                        self._touch(cache_path)
                        return cache_path.read_bytes()
            except OSError:
                pass
            items, complete = self._parcel_items_for_bbox(
                min_lon, max_lon, min_lat, max_lat, cache_only=cache_only
            )
            data = mvt_encoder.encode_parcels_tile(items, z, x, y)
            if complete:
                self._safe_write(cache_path, data)
            return data

    def _parcel_items_for_bbox(self, min_lon, max_lon, min_lat, max_lat, *, cache_only=False):
        """Return (items, complete) for a parcel tile bbox from local DBs and optional remote paging."""
        local_items, covered, uncovered = self._local_polygons_for_bbox(
            min_lon, max_lon, min_lat, max_lat
        )
        if covered and not uncovered:
            return local_items, True
        if self.offline or cache_only:
            if local_items or covered:
                return local_items, False
            self._require_online(cache_only)
        target_jurs = (
            ",".join(f"'{maryland.COUNTIES[s]['jurscode']}'" for s in sorted(uncovered))
            if covered else ALL_JURSCODES
        )
        try:
            remote_items = self.parcel_fetcher({
                "geometry": f"{min_lon:.6f},{min_lat:.6f},{max_lon:.6f},{max_lat:.6f}",
                "geometryType": "esriGeometryEnvelope",
                "inSR": "4326",
                "spatialRel": "esriSpatialRelIntersects",
                "where": f"JURSCODE IN ({target_jurs}) AND ACCTID IS NOT NULL AND ACCTID<>'ROW' AND ACCTID<>'NO ID'",
            })
        except AppError:
            if local_items or covered:
                return local_items, False
            raise
        if not covered:
            return remote_items, True
        seen = {(it.get("county", ""), it.get("id", "")) for it in local_items}
        merged = list(local_items)
        for it in remote_items:
            key = (it.get("county", ""), it.get("id", ""))
            if key not in seen and key[0] not in covered:
                seen.add(key)
                merged.append(it)
        return merged, True

    def _local_polygon_at(self, slugs, lon: float, lat: float):
        """Return (county_slug, account) for the smallest local parcel polygon containing (lon, lat)."""
        best = None
        best_area = None
        for slug in slugs:
            info = maryland.COUNTIES.get(slug)
            if not info:
                continue
            b = info["bounds"]
            if lat < b["minLat"] or lat > b["maxLat"] or lon < b["minLon"] or lon > b["maxLon"]:
                continue
            d = self._directory_for(slug)
            if not d.path.exists():
                continue
            try:
                with closing(_county_connect(d.path)) as conn:
                    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='polygon_rtree'").fetchone():
                        continue
                    rows = conn.execute(
                        "SELECT p.account, p.geom, (r.max_lon - r.min_lon) * (r.max_lat - r.min_lat) AS area "
                        "FROM polygon_rtree r JOIN polygons p ON p.rowid = r.id "
                        "WHERE r.min_lon <= ? AND r.max_lon >= ? AND r.min_lat <= ? AND r.max_lat >= ? "
                        "ORDER BY area ASC LIMIT 24",
                        (lon, lon, lat, lat),
                    )
                    for account, blob, area in rows:
                        if best_area is not None and area >= best_area:
                            break
                        parts = _parcel_parts(blob)
                        if _parcel_contains(lon,lat,parts):
                            best = (slug, account)
                            best_area = area
                            break
            except (OSError, sqlite3.Error, ValueError, zlib.error):
                continue
        return best

    def _local_polygon_shape(self, slug: str, pan: str):
        d = self._directory_for(slug)
        if not d.path.exists():
            return None
        try:
            with closing(_county_connect(d.path)) as conn:
                if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='polygons'").fetchone():
                    return None
                row = conn.execute("SELECT geom FROM polygons WHERE account=? LIMIT 1", (pan,)).fetchone()
                if not row:
                    return None
                saved_at = ""
                if conn.execute("SELECT 1 FROM sqlite_master WHERE name='polygon_info'").fetchone():
                    info_row = conn.execute("SELECT refreshed FROM polygon_info LIMIT 1").fetchone()
                    if info_row and info_row[0]:
                        saved_at = info_row[0][:10]
                return {"id":pan,"county":slug,**_parcel_parts(row[0]),"source": "local", "saved_at": saved_at,
                        "tax_map": "", "grid": "", "parcel_no": ""}
        except (OSError, sqlite3.Error, ValueError, zlib.error):
            return None

    def parcel_tile(self, z: int, x: int, y: int, *, cache_only=False):
        """Return compact parcel boundary polygons for a z=15 Web Mercator tile."""
        if z != PARCEL_TILE_ZOOM:
            raise AppError("Parcel boundary tiles use zoom 15.", 404)
        n = 1 << z
        if not (0 <= x < n and 0 <= y < n):
            raise AppError("Invalid parcel tile coordinates.", 404)
        min_lat, max_lat, min_lon, max_lon = _tile_bounds(z, x, y)
        b_min_lat, b_max_lat, b_min_lon, b_max_lon = TILE_BOUNDS
        if max_lat < b_min_lat or min_lat > b_max_lat or max_lon < b_min_lon or min_lon > b_max_lon:
            raise AppError("Parcel boundaries are limited to Maryland.", 403)
        if self.directory.demo:
            snap = self._get_snapshot()
            pad = 0.002
            items = [
                _sample_lot_polygon(rec) for rec in snap.records
                if min_lat - pad <= rec["lat"] <= max_lat + pad
                and min_lon - pad <= rec["lon"] <= max_lon + pad
            ]
            return items
        local_items, covered, uncovered = self._local_polygons_for_bbox(min_lon, max_lon, min_lat, max_lat)
        if covered and not uncovered:
            return local_items
        cache_path = self.tile_dir / "parcels" / "v3" / str(z) / str(x) / f"{y}.json"
        if self._usable(cache_path, cache_only):
            try:
                data = json.loads(cache_path.read_text("utf8"))
                if isinstance(data, list):
                    self._touch(cache_path)
                    remote_items = data
                    if not covered:
                        return remote_items
                    seen = {(it.get("county", ""), it.get("id", "")) for it in local_items}
                    merged = list(local_items)
                    for it in remote_items:
                        key = (it.get("county", ""), it.get("id", ""))
                        if key not in seen and key[0] not in covered:
                            seen.add(key)
                            merged.append(it)
                    return merged
            except (OSError, ValueError):
                pass
        items, complete = self._parcel_items_for_bbox(
            min_lon, max_lon, min_lat, max_lat, cache_only=cache_only
        )
        if complete:
            self._safe_write(cache_path, json.dumps(items, separators=(",", ":")).encode("utf8"))
        return items

    def parcel_shape(self, account: str, county: str = "calvert", *, cache_only=False):
        """Return the GIS reference polygon for one Maryland county tax account."""
        if county not in maryland.COUNTIES:
            raise AppError("Unknown Maryland county.")
        slug = county
        meta = maryland.COUNTIES[slug]
        pan = maryland.normalize_county_account(slug, account)
        if not pan:
            raise AppError("Invalid Maryland tax account.")
        acctid = meta["code"] + pan.replace("-", "")
        if self.directory.demo:
            snap = self._get_snapshot()
            idx = snap.by_account.get(pan)
            if idx is None:
                return None
            return _sample_lot_polygon(snap.records[idx])
        local_shape = self._local_polygon_shape(slug, pan)
        if local_shape is not None:
            return local_shape
        cache_path = self.tile_dir / "shapes" / "v2" / f"{slug}-{re.sub(r'[^0-9A-Za-z-]', '', pan)}.json"
        if self._usable(cache_path, cache_only):
            try:
                data = json.loads(cache_path.read_text("utf8"))
                if cache_only or "tax_map" in data:
                    self._touch(cache_path)
                    return data
            except (OSError, ValueError):
                pass
        self._require_online(cache_only)
        snapshot = self._get_county_snapshot(slug)
        if snapshot.total:
            rec = snapshot.get(pan)
            original = rec.get("account_key", "") if rec else ""
            if re.fullmatch(r"\d{2}[0-9A-Za-z ]{6,22}", original) and original.startswith(meta["code"]):
                acctid = original
        items = self.parcel_fetcher({
            "where": f"JURSCODE='{meta['jurscode']}' AND ACCTID='{acctid}'",
            "resultRecordCount": "1",
        })
        shape = next((item for item in items if item.get("county", slug) == slug and
                      (item.get("account_key") == acctid if item.get("account_key") else item["id"] == pan)), None)
        if shape:
            shape = dict(shape, id=pan, county=slug)
            for fk in ("tax_map", "grid", "parcel_no", "plat_liber", "plat_folio", "deed_liber", "deed_folio"):
                shape.setdefault(fk, "")
            self._safe_write(cache_path, json.dumps(shape, separators=(",", ":")).encode("utf8"))
        return shape

    def _get_snapshot(self) -> _Snapshot:
        if self.directory.demo:
            key = ("demo", 1)
        else:
            st = self.directory.status()
            key = (str(self.directory.path), st["refreshed"], st["total"])
        with self._lock:
            if self._cache_key != key or self._snapshot is None:
                self._snapshot = _load_snapshot(self.directory)
                self._cache_key = key
            return self._snapshot

    def _active_days(self) -> int:
        return DEMO_ACTIVE_DAYS if self.directory.demo else DEFAULT_ACTIVE_DAYS

    def _metrics(self, snaps, allowed=None):
        snap_map = snaps if isinstance(snaps, dict) else {"calvert": snaps}
        snap_key = tuple(sorted(
            (slug, getattr(snap, "refreshed", ""), getattr(snap, "total", 0))
            for slug, snap in snap_map.items()
        ))
        allowed_key = None if allowed is None else tuple(
            (slug, tuple(sorted(pans))) for slug, pans in sorted(allowed.items())
        )
        key = (_catalog_stamp(self.db), self._active_days(), self.directory.demo, snap_key, allowed_key)
        with self._lock:
            cached = self._metrics_cache.get(key)
            if cached is not None:
                return cached
        result = _property_metrics(self.db, self._active_days(), self.directory.demo, snaps, allowed)
        with self._lock:
            if len(self._metrics_cache) > 32:
                self._metrics_cache.clear()
            self._metrics_cache[key] = result
        return result

    def background_bytes(self, county: str = "calvert") -> bytes:
        slug = county if county in maryland.COUNTIES else "calvert"
        return self._get_county_snapshot(slug).bg_bytes

    def summary(self, params=None):
        params = params or {}
        slugs = self._parse_counties(params)
        category_filter = clean(params.get("category", ""), 80)
        if category_filter and category_filter not in (*CATEGORIES, "CAD"):
            raise AppError("Invalid document category filter.")
        snap_map = {slug: self._get_county_snapshot(slug) for slug in slugs}
        overlay, _ = self._metrics(snap_map)
        counts = Counter({s: 0 for s in STATUS_ORDER})
        cat_counts = Counter()
        total = 0
        min_lat = min_lon = float("inf")
        max_lat = max_lon = float("-inf")
        for slug in slugs:
            snap = snap_map[slug]
            if snap.total:
                total += snap.total
                min_lat = min(min_lat, snap.bounds["minLat"])
                max_lat = max(max_lat, snap.bounds["maxLat"])
                min_lon = min(min_lon, snap.bounds["minLon"])
                max_lon = max(max_lon, snap.bounds["maxLon"])
        for info in overlay.values():
            for cat, n in info["categories"].items():
                if n > 0:
                    cat_counts[cat] += 1
            if info["cad"] > 0:
                cat_counts["CAD"] += 1
            if category_filter and not _matches_category(info, category_filter):
                continue
            counts[info["status"]] += 1
        linked_total = sum(counts[s] for s in ("review", "pending", "active", "previous"))
        counts["none"] = 0 if category_filter else max(0, total - linked_total)
        bounds = (
            {"minLat": round(min_lat, 6), "maxLat": round(max_lat, 6),
             "minLon": round(min_lon, 6), "maxLon": round(max_lon, 6)}
            if total else maryland.COUNTIES["calvert"]["bounds"]
        )
        return {
            "available": total > 0,
            "offline": self.offline, "forced": self.force_offline,
            "demo": self.directory.demo,
            "total": total,
            "refreshed": snap_map[slugs[0]].refreshed,
            "bounds": bounds,
            "active_days": self._active_days(),
            "counts": dict(counts),
            "categories": {k: cat_counts[k] for k in (*CATEGORIES, "CAD") if cat_counts[k]},
            "labels": STATUS_LABELS,
            "counties": slugs,
            "available_counties": self.counties_status(),
            "overlays": [{"key": k, "label": label} for k, (_, label) in OVERLAY_LAYERS.items()],
        }

    def read_views(self, slugs, stack):
        views = {}
        for slug in slugs:
            snap = self._get_county_snapshot(slug)
            views[slug] = snap.read_view(stack) if isinstance(snap, _SqlSnapshot) and snap.total else snap
        return views

    def viewport(self, params):
        with ExitStack() as stack:
            views = self.read_views(self._parse_counties(params), stack)
            return self._viewport(params, [(s, sn) for s, sn in views.items() if sn.total])

    def _viewport(self, params, snaps):
        if not snaps:
            return {"items": [], "public": [], "total_in_view": 0, "truncated": False, "matches": 0}
        b = snaps[0][1].bounds
        qmin_lat, qmax_lat, qmin_lon, qmax_lon = MAP_QUERY_BOUNDS
        min_lat = _float_param(params, "minLat", qmin_lat, qmax_lat, b["minLat"] - 0.5)
        max_lat = _float_param(params, "maxLat", qmin_lat, qmax_lat, b["maxLat"] + 0.5)
        min_lon = _float_param(params, "minLon", qmin_lon, qmax_lon, b["minLon"] - 0.5)
        max_lon = _float_param(params, "maxLon", qmin_lon, qmax_lon, b["maxLon"] + 0.5)
        if min_lat > max_lat or min_lon > max_lon:
            raise AppError("Invalid map bounds.")
        status_filter = clean(params.get("status", ""), 20)
        if status_filter and status_filter not in STATUS_ORDER:
            raise AppError("Invalid status filter.")
        category_filter = clean(params.get("category", ""), 80)
        if category_filter and category_filter not in (*CATEGORIES, "CAD"):
            raise AppError("Invalid document category filter.")
        q_raw = clean(params.get("q", ""), 160).lower()
        q_tokens = re.findall(r"[^\W_]+", q_raw) if q_raw else []
        include_public = params.get("include_public", "1") != "0"

        snap_map = {s: sn for s, sn in snaps}
        if not q_tokens:
            overlapping = {
                s: sn for s, sn in snaps
                if not (max_lat < sn.bounds["minLat"] or min_lat > sn.bounds["maxLat"]
                        or max_lon < sn.bounds["minLon"] or min_lon > sn.bounds["maxLon"])
            }
            if not overlapping:
                return {"items": [], "public": [], "total_in_view": 0, "truncated": False, "matches": 0}
            snap_map = overlapping
        overlay, _ = self._metrics(snap_map)
        records = {}
        for slug, sn in snaps:
            if isinstance(sn, _SqlSnapshot):
                need = [pan for county, pan in overlay if county == slug]
                if need:
                    records[slug] = sn.records_for(need)

        # Always include matching company parcels inside bounds (or globally when searching).
        company_items = []
        for (slug, pan), info in overlay.items():
            snap = snap_map[slug]
            rec = records[slug].get(pan) if slug in records else snap.get(pan)
            if rec is None:
                continue
            if not q_tokens and not (min_lat <= rec["lat"] <= max_lat and min_lon <= rec["lon"] <= max_lon):
                continue
            if status_filter and info["status"] != status_filter:
                continue
            if not _matches_category(info, category_filter):
                continue
            if q_tokens and not isinstance(snap, _SqlSnapshot):
                haystack = " ".join(filter(None, (
                    rec["parcel_id"], rec["parcel_id"].replace("-", ""),
                    rec["address"], rec["city"], rec.get("subdivision_name", ""), rec["legal"],
                ))).lower()
                if not all(tok in haystack for tok in q_tokens):
                    continue
            company_items.append(_compact_point(rec, info))

        priority = {s: i for i, s in enumerate(STATUS_ORDER)}
        company_items.sort(key=lambda item: (priority.get(item["status"], 9), item["parcel_id"]))

        public_items = []
        total_in_view = 0
        truncated = False
        if include_public and not category_filter and status_filter in ("", "none"):
            cap = 60 if q_tokens else MAX_PUBLIC_POINTS
            for slug, snap in snaps:
                remaining = cap - len(public_items)
                if remaining <= 0:
                    truncated = True
                    break
                exclude = {pan for (s, pan) in overlay if s == slug}
                if q_tokens:
                    found, count, cut = snap.query_text(q_raw, remaining, exclude=exclude)
                else:
                    found, count, cut = snap.query_bbox(min_lat, max_lat, min_lon, max_lon, remaining, exclude=exclude)
                total_in_view += count
                truncated = truncated or cut
                public_items.extend(_compact_point(rec, None) for rec in found)
        return {
            "items": company_items,
            "public": public_items,
            "total_in_view": total_in_view + len(company_items),
            "truncated": truncated,
            "matches": len(company_items) + len(public_items),
        }

    def _parcel_payload(self, snap: _Snapshot, overlay: dict, props_info: dict, rec: dict,
                        radius_ft: float):
        pan = rec["parcel_id"]
        info = overlay.get(pan)
        company_props = []
        documents = []
        pending_items = []
        if info:
            pids = info["property_ids"]
            for pid in pids:
                if pid in props_info:
                    company_props.append(props_info[pid])
            placeholders = ",".join("?" for _ in pids)
            with self.db.connection() as conn:
                doc_rows = conn.execute(f"""
                    SELECT d.id, d.title, d.category, d.project_number, d.doc_date,
                           v.id AS version_id, v.filename, v.format, v.revision, v.storage,
                           coalesce(sf.missing, 0) AS missing, coalesce(pj.state, '') AS pdf_state
                    FROM documents d
                    JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
                    LEFT JOIN source_files sf ON sf.version_id=v.id
                    LEFT JOIN sources src ON src.id=sf.source_id
                    LEFT JOIN pdf_jobs pj ON pj.document_id=d.id
                    WHERE d.property_id IN ({placeholders}) AND coalesce(src.state,'')<>'disabled'
                    ORDER BY d.doc_date DESC, d.id DESC
                    LIMIT 40
                """, pids)
                documents = [dict(r) for r in doc_rows]
                m_rows = conn.execute(f"""
                    SELECT m.document_id, m.property_id, m.reason, m.confidence, d.title, v.filename
                    FROM match_candidates m
                    JOIN documents d ON d.id=m.document_id
                    JOIN properties p ON p.id=m.property_id
                    JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
                    LEFT JOIN source_files sf ON sf.version_id=v.id
                    LEFT JOIN sources src ON src.id=sf.source_id
                    WHERE m.property_id IN ({placeholders})
                      AND m.decision='pending' AND d.property_id IS NULL AND v.storage='link'
                      AND p.updated_at=m.property_updated AND coalesce(sf.missing,0)=0
                      AND coalesce(src.state,'')<>'disabled'
                    ORDER BY m.confidence, m.document_id
                    LIMIT 15
                """, pids)
                pending_items = [dict(r) for r in m_rows]
        return {
            "parcel": {
                **{k: rec.get(k, "") for k in (
                    "parcel_id", "county_slug", "county", "account_key", "address", "unit", "city", "state", "zip",
                    "lot", "block", "section", "plat", "tax_map", "grid", "parcel_no",
                    "plat_liber", "plat_folio", "deed_clerk", "deed_liber", "deed_folio",
                    "parsed_lot", "parsed_block", "parsed_section",
                    "parsed_plat", "subdivision_name", "subdivision_code", "acres", "legal", "lat", "lon",
                )},
                "plats_cid": maryland.COUNTIES.get(rec.get("county_slug", "calvert"), maryland.COUNTIES["calvert"])["plats_cid"],
            },
            "status": info["status"] if info else "none",
            "status_label": info["status_detail"] if info else STATUS_LABELS["none"],
            "summary": info or {
                "documents": 0, "projects": 0, "pending": 0, "missing": 0,
                "failed_pdf": 0, "review_reasons": [], "cad": 0, "categories": {},
            },
            "properties": company_props,
            "documents": documents,
            "pending_matches": pending_items,
            "gis_hits": self._local_gis_hits(rec.get("county_slug", "calvert"), rec.get("lat"), rec.get("lon")),
            "radius_ft": radius_ft,
            "demo": self.directory.demo,
            "refreshed": snap.refreshed,
        }

    def parcel(self, params, limit=25):
        slugs = self._parse_counties(params)
        target_county = (params.get("county") or "").strip().lower()
        if target_county and target_county not in maryland.COUNTIES:
            raise AppError("Unknown Maryland county.")
        if target_county and target_county not in slugs:
            slugs.append(target_county)
        with ExitStack() as stack:
            snaps = self.read_views(slugs, stack)
            return self._parcel(params, limit, target_county, snaps)

    def _parcel(self, params, limit, target_county, snaps):
        available = [(s, sn) for s, sn in snaps.items() if sn.total]
        if not available:
            raise AppError("Download a Maryland county directory to open parcel details.", 404)
        snap_map = {s: sn for s, sn in available}
        radius_ft = _float_param(params, "radius_ft", 50.0, 26_400.0, 1000.0)
        work_only = params.get("work_only") == "1"
        category = clean(params.get("category", ""), 80)
        if category and category not in (*CATEGORIES, "CAD"):
            raise AppError("Invalid document category filter.")
        account = params.get("account", "").strip()
        if account:
            search_slugs = [target_county] if target_county else [s for s, _ in available]
            hits = []
            for slug in search_slugs:
                snap = snaps.get(slug)
                pan = maryland.normalize_county_account(slug, account)
                rec = snap.get(pan) if snap and snap.total and pan else None
                if rec:
                    hits.append((slug, rec))
            if not hits:
                raise AppError("Parcel not found in the local map snapshot.", 404)
            if len(hits) > 1:
                raise AppError("This account exists in multiple counties. Choose a county.", 409)
            slug, rec = hits[0]
            return self._detail(snap_map, slug, rec, radius_ft, work_only, category, limit)
        qmin_lat, qmax_lat, qmin_lon, qmax_lon = MAP_QUERY_BOUNDS
        lat = _float_param(params, "lat", qmin_lat, qmax_lat)
        lon = _float_param(params, "lon", qmin_lon, qmax_lon)
        # Prefer exact polygon containment so clicking anywhere inside a lot selects that lot.
        if self.directory.demo:
            for s, snap in available:
                for rec in snap.records:
                    if abs(rec["lat"] - lat) <= 0.002 and abs(rec["lon"] - lon) <= 0.002:
                        poly = _sample_lot_polygon(rec)
                        if any(_ring_contains(lon, lat, ring) for ring in poly["g"]):
                            payload = self._detail(snap_map, s, rec, radius_ft, work_only, category, limit)
                            payload["click_distance_ft"] = 0
                            return payload
        else:
            hit = self._local_polygon_at([s for s, _ in available], lon, lat)
            if hit:
                hit_slug, hit_pan = hit
                hit_snap = snap_map.get(hit_slug)
                hit_rec = hit_snap.get(hit_pan) if hit_snap else None
                if hit_rec is not None:
                    payload = self._detail(snap_map, hit_slug, hit_rec, radius_ft, work_only, category, limit)
                    payload["click_distance_ft"] = 0
                    return payload
        max_dist = _float_param(params, "max_ft", 50.0, 10_000.0, 1500.0)
        best_rec = None
        best_slug = "calvert"
        best_dist = max_dist
        for s, snap in available:
            rec, dist = snap.nearest(lat, lon, best_dist)
            if rec is not None and dist <= best_dist:
                shape = self._local_polygon_shape(s,rec["parcel_id"])
                if shape and shape.get("h") and any(_ring_contains(lon,lat,shape["g"][i]) for i in shape["h"]):
                    continue
                best_dist = dist
                best_rec = rec
                best_slug = s
        if best_rec is None:
            raise AppError("No parcel near that location. Zoom in and click a parcel dot.", 404)
        payload = self._detail(snap_map, best_slug, best_rec, radius_ft, work_only, category, limit)
        payload["click_distance_ft"] = round(best_dist)
        return payload

    def _detail(self, snaps, slug, rec, radius_ft, work_only, category, limit):
        nearby = []
        allowed = {s: set() for s in snaps}
        allowed[slug].add(rec["parcel_id"])
        for s, snap in snaps.items():
            for dist, other in snap.find_neighbors(rec["lat"], rec["lon"],
                                                   rec["parcel_id"] if s == slug else "", radius_ft):
                allowed[s].add(other["parcel_id"])
                nearby.append((s, dist, other))
        overlay, props = self._metrics(snaps, allowed)
        result = self._parcel_payload(snaps[slug], {pan: v for (s, pan), v in overlay.items() if s == slug},
                                      props, rec, radius_ft)
        items = []
        for s, dist, other in nearby:
            info = overlay.get((s, other["parcel_id"]))
            if work_only and (not info or info["status"] == "none" and not info["documents"]):
                continue
            if category and not _matches_category(info, category):
                continue
            item = _compact_point(other, info)
            item.update(distance_ft=round(dist), distance_label=(f"{dist/5280:.2f} mi" if dist >= 1320
                                                                else f"{round(dist):,} ft"))
            items.append(item)
        items.sort(key=lambda x: (x["distance_ft"], x["county_slug"], x["parcel_id"]))
        result.update(neighbors=items[:limit], neighbors_total=len(items))
        return result

    def neighbors(self, params):
        radius_ft = _float_param(params, "radius_ft", 50.0, 26_400.0, 1000.0)
        work_only = params.get("work_only") == "1"
        category = clean(params.get("category", ""), 80)
        if category and category not in (*CATEGORIES, "CAD"):
            raise AppError("Invalid document category filter.")
        limit = min(positive(params.get("limit", 25), "limit"), MAX_NEIGHBORS)
        if params.get("account"):
            result = self.parcel(params, limit=limit)
        else:
            slugs = self._parse_counties(params)
            snaps = {s: self._get_county_snapshot(s) for s in slugs}
            qmin_lat, qmax_lat, qmin_lon, qmax_lon = MAP_QUERY_BOUNDS
            rec = dict(parcel_id="", lat=_float_param(params, "lat", qmin_lat, qmax_lat),
                       lon=_float_param(params, "lon", qmin_lon, qmax_lon))
            result = self._detail(snaps, slugs[0], rec, radius_ft, work_only, category, limit)
        return dict(items=result["neighbors"], total=result["neighbors_total"], radius_ft=radius_ft)
