"""Interactive Calvert County parcel map built on the local Maryland snapshot.

Works offline without modifying source files, the county directory, or the catalog.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
import datetime as dt
import json
import math
import os
import re
import sqlite3
import struct
import threading
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import uuid

from calvert import account_id
from library import AppError, CATEGORIES, clean, positive
import maryland

EARTH_RADIUS_FT = 20_902_231.0
FEET_PER_DEG_LAT = math.pi * EARTH_RADIUS_FT / 180.0
DEFAULT_ACTIVE_DAYS = 90
DEMO_ACTIVE_DAYS = 10
MAX_PUBLIC_POINTS = 2500
MAX_NEIGHBORS = 100
MAX_TILE_BYTES = 2 * 1024 * 1024
MAX_PARCEL_BYTES = 4 * 1024 * 1024
PARCEL_TILE_ZOOM = 15
DEFAULT_CACHE_MB = 250
PARCEL_QUERY_URL = "https://mdgeodata.md.gov/imap/rest/services/PlanningCadastre/MD_ParcelBoundaries/MapServer/0/query"
TILE_BOUNDS = (36.5, 41.5, -80.5, -73.5)  # Broad Maryland / Chesapeake bounding box.
CACHE_LAYERS = ("road", "satellite", "labels", "roads", "parcels", "shapes", "overlays")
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
        "?bbox={bbox}&bboxSR=3857&imageSR=3857&size=256,256&layers=show:2&format=png32&transparent=true&f=image",
        "USGS contours",
    ),
    "easements": (
        "https://mdgeodata.md.gov/imap/rest/services/Environment/MD_ProtectedLands/MapServer/export"
        "?bbox={bbox}&bboxSR=3857&imageSR=3857&size=256,256&format=png32&transparent=true&f=image",
        "MD protected lands & easements",
    ),
}
ALL_JURSCODES = "'CALV','ANNE','PRIN','CHAR','STMA'"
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
    "active": "Active project",
    "previous": "Previous work",
    "none": "No company records",
}
_CALVERT_COUNTIES = ("calvert", "calvert county")
_MD_STATES = ("md", "maryland", "")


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


class _SqlSnapshot:
    """Zero-RAM-bloat SQLite R-tree + FTS5 + binary blob snapshot for real counties."""
    __slots__ = ("path", "county_slug", "county_short", "refreshed", "total", "bounds", "bg_bytes", "demo")

    def __init__(self, path, county_slug: str, refreshed: str):
        self.path = path
        self.county_slug = county_slug
        self.county_short = maryland.COUNTIES[county_slug]["short"]
        self.refreshed = refreshed
        self.demo = False
        with closing(sqlite3.connect(path, timeout=5)) as conn:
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
        return sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=5)

    def contains(self, pan: str) -> bool:
        with closing(self._connect()) as conn:
            return conn.execute(
                "SELECT 1 FROM accounts WHERE account=? AND lat IS NOT NULL LIMIT 1", (pan,)
            ).fetchone() is not None

    def get(self, pan: str):
        with closing(self._connect()) as conn:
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
        with closing(self._connect()) as conn:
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
        terms = maryland._terms(q_raw)
        if not terms:
            return [], 0, False
        items = []
        total = 0
        truncated = False
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT a.account,a.address,a.city,a.record,a.lat,a.lon,a.subdivision_name,"
                "a.parsed_lot,a.parsed_block,a.parsed_section,a.parsed_plat "
                "FROM directory_search s JOIN accounts a ON a.rowid=s.rowid "
                "WHERE directory_search MATCH ? AND a.lat IS NOT NULL "
                "ORDER BY rank, a.address='', a.address LIMIT ?",
                (terms, limit * 2 + 50),
            )
            for row in rows:
                if exclude and row[0] in exclude:
                    continue
                total += 1
                if len(items) < limit:
                    items.append(self._row_to_rec(row))
                else:
                    truncated = True
        return items, total, truncated

    def find_neighbors(self, lat, lon, exclude_pan, radius_ft):
        dlat = radius_ft / FEET_PER_DEG_LAT
        cos_lat = max(0.2, math.cos(math.radians(lat)))
        dlon = radius_ft / (FEET_PER_DEG_LAT * cos_lat)
        out = []
        with closing(self._connect()) as conn:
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
        with closing(self._connect()) as conn:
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


def _normalize_pan(value: str) -> str:
    compact = re.sub(r"[\s.-]", "", value or "")
    try:
        return account_id(compact)
    except ValueError:
        return ""


def _property_metrics(db, active_days: int, demo: bool, snaps):
    """Build live per-parcel company metrics across one or more Maryland county snapshots.

    Accepts either a single snapshot (backwards compatible) or a {slug: snapshot} dict.
    Returns (overlay_by_key, props_info) where key is (county_slug, parcel_id) when
    passed a dict, or parcel_id when passed a single snapshot.
    """
    multi = isinstance(snaps, dict)
    snap_map = snaps if multi else {"calvert": snaps}
    today = dt.date.today()
    cutoff = (today - dt.timedelta(days=active_days)).isoformat()
    with db.connection() as conn:
        by_key = defaultdict(list)
        if demo and "calvert" in snap_map:
            for pan, pids in _demo_links(db, snap_map["calvert"].records).items():
                key = ("calvert", pan) if multi else pan
                by_key[key].extend(pids)
        for row in conn.execute("SELECT id, parcel_id, county, state FROM properties"):
            slug = maryland.county_slug_for_property(row)
            if not slug or slug not in snap_map:
                continue
            snap = snap_map[slug]
            if not snap or not snap.total:
                continue
            pan = maryland.normalize_county_account(slug, row["parcel_id"])
            if pan and snap.contains(pan):
                key = (slug, pan) if multi else pan
                if row["id"] not in by_key[key]:
                    by_key[key].append(row["id"])
        by_pan = by_key

        all_pids = sorted({pid for pids in by_pan.values() for pid in pids})
        if not all_pids:
            return {}, {}

        # Load document facts, missing flags, PDF failures, and pending suggestions.
        props_info = {}
        placeholders = ",".join("?" for _ in all_pids)
        for row in conn.execute(
                f"SELECT id, address, parcel_id, city, state, owner, subdivision, lot, block, section "
                f"FROM properties WHERE id IN ({placeholders})", all_pids):
            props_info[row["id"]] = dict(row)

        doc_stats = {pid: {
            "documents": 0, "projects": set(), "missing": 0, "failed_pdf": 0,
            "pending": 0, "review_matches": 0, "latest_date": "",
            "categories": Counter(), "cad": 0,
        } for pid in all_pids}

        rows = conn.execute(f"""
            SELECT d.property_id, d.category, d.project_number, d.doc_date, d.updated_at,
                   v.format, coalesce(sf.missing, 0) AS missing, coalesce(pj.state, '') AS pdf_state
            FROM documents d
            JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
            LEFT JOIN source_files sf ON sf.version_id=v.id
            LEFT JOIN sources src ON src.id=sf.source_id
            LEFT JOIN pdf_jobs pj ON pj.document_id=d.id
            WHERE d.property_id IN ({placeholders}) AND coalesce(src.state,'')<>'disabled'
        """, all_pids)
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
            stamp = (row["doc_date"] or row["updated_at"][:10] or "")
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
        """, all_pids)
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
        elif docs and latest_date >= cutoff:
            status = "active"
        elif docs:
            status = "previous"
        else:
            status = "none"

        overlay[pan] = {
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


def _tiles_for_bounds(bounds: dict, min_z: int, max_z: int):
    tiles = []
    for z in range(min_z, max_z + 1):
        x0, y0 = _latlon_to_tile(bounds["maxLat"], bounds["minLon"], z)
        x1, y1 = _latlon_to_tile(bounds["minLat"], bounds["maxLon"], z)
        for y in range(y0, y1 + 1):
            for x in range(x0, x1 + 1):
                tiles.append((z, x, y))
    return tiles


def _default_cache_limit() -> int:
    raw = os.environ.get("SITEFILE_MAP_CACHE_MB", str(DEFAULT_CACHE_MB))
    try:
        mb = int(raw)
    except ValueError:
        mb = DEFAULT_CACHE_MB
    return max(20, min(5000, mb)) * 1024 * 1024


def _tile_bbox_3857(z: int, x: int, y: int) -> str:
    half = 20037508.342789244
    n = 1 << z
    size = (2.0 * half) / n
    return f"{-half + x * size:.2f},{half - (y + 1) * size:.2f},{-half + (x + 1) * size:.2f},{half - y * size:.2f}"


def _compact_polygon_features(raw_json: bytes):
    """Strip MD iMAP GeoJSON down to compact {id, county, g} lot rings for fast caching and drawing."""
    payload = json.loads(raw_json)
    items = []
    for feat in payload.get("features") or []:
        props = feat.get("properties") or {}
        geom = feat.get("geometry") or {}
        acct = (props.get("ACCTID") or "").strip()
        jur = (props.get("JURSCODE") or "").strip().upper()
        if acct.upper() == "ROW" or acct.upper() == "NO ID":
            continue
        county_slug = _JUR_TO_SLUG.get(jur, "calvert")
        pan = ""
        if len(acct) >= 8 and acct[:2] in _CODE_TO_SLUG and acct.isdigit():
            county_slug = _CODE_TO_SLUG[acct[:2]]
            body = acct[2:]
            pan = f"{body[:2]}-{body[2:]}" if len(body) > 2 else body
        elif re.fullmatch(r"05\d{8}", acct):
            pan = acct[2:4] + "-" + acct[4:]
        elif acct:
            pan = _normalize_pan(acct)
        if not pan:
            continue
        gtype = geom.get("type")
        coords = geom.get("coordinates")
        if gtype == "Polygon" and coords:
            rings = [[[round(pt[0], 6), round(pt[1], 6)] for pt in coords[0]]]
        elif gtype == "MultiPolygon" and coords:
            rings = [[[round(pt[0], 6), round(pt[1], 6)] for pt in poly[0]] for poly in coords if poly]
        else:
            continue
        items.append({"id": pan, "county": county_slug, "g": rings})
    return items


def _fetch_parcels(params: dict) -> list[dict]:
    query = urlencode({
        **params,
        "outFields": "ACCTID",
        "outSR": "4326",
        "returnGeometry": "true",
        "geometryPrecision": "6",
        "f": "geojson",
    })
    req = Request(PARCEL_QUERY_URL + "?" + query, headers={
        "User-Agent": "Sitefile/0.9 (local civil engineering catalog)",
        "Accept": "application/json",
    })
    try:
        with urlopen(req, timeout=12) as response:
            raw = response.read(MAX_PARCEL_BYTES + 1)
    except (OSError, URLError) as exc:
        raise AppError("Parcel boundaries are unavailable offline.", 502) from exc
    if len(raw) > MAX_PARCEL_BYTES:
        raise AppError("Parcel boundary response exceeded size limit.", 502)
    try:
        return _compact_polygon_features(raw)
    except (ValueError, TypeError, KeyError, IndexError) as exc:
        raise AppError("Unexpected parcel boundary response.", 502) from exc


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
    return {"id": rec["parcel_id"], "g": [ring]}


def _fetch_tile(url: str, magic: bytes) -> bytes:
    req = Request(url, headers={
        "User-Agent": "Sitefile/0.9 (local civil engineering catalog)",
        "Accept": "image/png,image/jpeg,*/*;q=0.5",
    })
    try:
        with urlopen(req, timeout=8) as response:
            data = response.read(MAX_TILE_BYTES + 1)
    except (OSError, URLError) as exc:
        raise AppError("Map imagery is unavailable offline. Switch to Plain view or retry later.", 502) from exc
    if len(data) > MAX_TILE_BYTES or not data.startswith(magic):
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
        self._write_count = 0
        self._cache_key = None
        self._snapshot = None
        self._county_cache = {}
        self._prefetch_lock = threading.Lock()
        self._prefetch_stop = threading.Event()
        self._prefetch_thread = None
        self._prefetch_state = dict(
            running=False, layer="", min_zoom=10, max_zoom=13,
            done=0, total=0, downloaded=0, cached=0, failed=0, error="",
        )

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
        if slug == "calvert" or self.hub is None:
            return self._get_snapshot()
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

    def overlay_tile(self, layer: str, z: int, x: int, y: int):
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
        cache_path = self.tile_dir / "overlays" / layer / str(z) / str(x) / f"{y}.png"
        if cache_path.is_file():
            data = cache_path.read_bytes()
            if data.startswith(magic):
                self._touch(cache_path)
                return data, "image/png"
        url = spec[0].format(bbox=_tile_bbox_3857(z, x, y))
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
            if self._write_count % 32 == 0:
                self.prune_cache()
        except OSError:
            pass

    def _touch(self, path):
        try:
            os.utime(path, None)
        except OSError:
            pass

    def _iter_cache_files(self):
        root = self.tile_dir
        if not root.exists():
            return
        resolved_root = root.resolve()
        for dirpath, _dirnames, filenames in os.walk(resolved_root, followlinks=False):
            dp = os.path.realpath(dirpath)
            if not dp.startswith(str(resolved_root)):
                continue
            for name in filenames:
                if name.endswith(".tmp"):
                    continue
                full = os.path.join(dp, name)
                if os.path.islink(full):
                    continue
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                rel = os.path.relpath(full, resolved_root)
                layer = rel.split(os.sep, 1)[0]
                if layer in CACHE_LAYERS:
                    yield full, layer, st.st_size, st.st_mtime

    def prune_cache(self, max_bytes: int | None = None):
        """Evict oldest cached tiles/polygons when total size exceeds the cap."""
        cap = self.cache_limit_bytes if max_bytes is None else max_bytes
        entries = list(self._iter_cache_files())
        total = sum(size for _, _, size, _ in entries)
        if total <= cap:
            return 0
        entries.sort(key=lambda item: item[3])  # oldest mtime first
        removed = 0
        for full, _, size, _ in entries:
            if total <= cap:
                break
            try:
                os.unlink(full)
                total -= size
                removed += 1
            except OSError:
                continue
        return removed

    def cache_status(self):
        counts = {k: {"files": 0, "bytes": 0} for k in CACHE_LAYERS}
        total_files = total_bytes = 0
        for _, layer, size, _ in self._iter_cache_files():
            counts[layer]["files"] += 1
            counts[layer]["bytes"] += size
            total_files += 1
            total_bytes += size
        with self._prefetch_lock:
            prefetch = dict(self._prefetch_state)
        return {
            "files": total_files,
            "bytes": total_bytes,
            "limit_mb": round(self.cache_limit_bytes / (1024 * 1024)),
            "layers": counts,
            "prefetch": prefetch,
            "demo": self.directory.demo,
        }

    def clear_cache(self):
        self.cancel_prefetch()
        removed = 0
        for full, _, _, _ in list(self._iter_cache_files()):
            try:
                os.unlink(full)
                removed += 1
            except OSError:
                continue
        return {"removed": removed, **self.cache_status()}

    def start_prefetch(self, meta: dict):
        if self.directory.demo:
            raise AppError("Prefetch is disabled in the sample library.", 403)
        snap = self._get_snapshot()
        if not snap.total:
            raise AppError("Download the Calvert County directory first.", 409)
        layer = meta.get("layer", "road")
        if layer not in ("road", "satellite", "hybrid", "both"):
            raise AppError("Choose road, satellite, hybrid, or both.")
        try:
            min_z = int(meta.get("min_zoom", 10))
            max_z = int(meta.get("max_zoom", 13))
        except (TypeError, ValueError):
            raise AppError("Invalid zoom range.") from None
        if not (9 <= min_z <= max_z <= 14):
            raise AppError("Choose a zoom range between 9 and 14.")
        layer_list = {
            "road": ("road",),
            "satellite": ("satellite",),
            "hybrid": ("satellite", "roads", "labels"),
            "both": ("road", "satellite", "roads", "labels"),
        }[layer]
        coords = _tiles_for_bounds(snap.bounds, min_z, max_z)
        jobs = [(name, z, x, y) for name in layer_list for z, x, y in coords]
        if len(jobs) > 2500:
            raise AppError("Selected zoom range is too large. Choose zoom 14 or lower.")
        with self._prefetch_lock:
            if self._prefetch_state["running"]:
                raise AppError("A prefetch is already running.", 409)
            self._prefetch_stop.clear()
            self._prefetch_state.update(
                running=True, layer=layer, min_zoom=min_z, max_zoom=max_z,
                done=0, total=len(jobs), downloaded=0, cached=0, failed=0, error="",
            )
            self._prefetch_thread = threading.Thread(
                target=self._run_prefetch, args=(jobs,), name="Map tile prefetch", daemon=True)
            self._prefetch_thread.start()
        return self.cache_status()

    def _run_prefetch(self, jobs):
        error = ""
        try:
            for layer, z, x, y in jobs:
                if self._prefetch_stop.is_set():
                    break
                spec = TILE_LAYERS[layer]
                cache_path = self.tile_dir / layer / str(z) / str(x) / f"{y}.{spec[2]}"
                if cache_path.is_file():
                    with self._prefetch_lock:
                        self._prefetch_state["done"] += 1
                        self._prefetch_state["cached"] += 1
                    continue
                try:
                    self.tile(layer, z, x, y)
                    with self._prefetch_lock:
                        self._prefetch_state["downloaded"] += 1
                except AppError:
                    with self._prefetch_lock:
                        self._prefetch_state["failed"] += 1
                with self._prefetch_lock:
                    self._prefetch_state["done"] += 1
                self._prefetch_stop.wait(0.06)
            self.prune_cache()
        except Exception:
            error = "Prefetch stopped unexpectedly. Check storage and connection."
        finally:
            with self._prefetch_lock:
                self._prefetch_state.update(running=False, error=error)

    def cancel_prefetch(self):
        self._prefetch_stop.set()
        thread = self._prefetch_thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2)
        return self.cache_status()

    def close(self):
        self._prefetch_stop.set()
        thread = self._prefetch_thread
        if thread and thread.is_alive():
            thread.join(timeout=1.5)

    def tile(self, layer: str, z: int, x: int, y: int):
        """Return (bytes, content_type) for a cached Maryland Web Mercator tile."""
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
        if cache_path.is_file():
            data = cache_path.read_bytes()
            if data.startswith(magic):
                self._touch(cache_path)
                return data, mime
        url = url_tmpl.format(z=z, x=x, y=y)
        data = self.tile_fetcher(url, magic)
        if len(data) > MAX_TILE_BYTES or not data.startswith(magic):
            raise AppError("Unexpected map tile response.", 502)
        self._safe_write(cache_path, data)
        return data, mime

    def parcel_tile(self, z: int, x: int, y: int):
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
        cache_path = self.tile_dir / "parcels" / str(z) / str(x) / f"{y}.json"
        if cache_path.is_file():
            try:
                data = json.loads(cache_path.read_text(encoding="utf8"))
                if isinstance(data, list):
                    self._touch(cache_path)
                    return data
            except (ValueError, OSError):
                pass
        items = self.parcel_fetcher({
            "geometry": f"{min_lon:.6f},{min_lat:.6f},{max_lon:.6f},{max_lat:.6f}",
            "geometryType": "esriGeometryEnvelope",
            "inSR": "4326",
            "spatialRel": "esriSpatialRelIntersects",
            "where": f"JURSCODE IN ({ALL_JURSCODES}) AND ACCTID IS NOT NULL AND ACCTID<>'ROW' AND ACCTID<>'NO ID'",
            "resultRecordCount": "1000",
        })
        self._safe_write(cache_path, json.dumps(items, separators=(",", ":")).encode("utf8"))
        return items

    def parcel_shape(self, account: str, county: str = "calvert"):
        """Return the exact boundary polygon for one Maryland county tax account."""
        slug = county if county in maryland.COUNTIES else "calvert"
        meta = maryland.COUNTIES[slug]
        compact = re.sub(r"[\s.-]", "", account or "")
        if not re.fullmatch(r"\d{6,18}", compact):
            raise AppError("Invalid Maryland tax account.")
        if slug == "calvert":
            pan = _normalize_pan(account)
            if not pan:
                raise AppError("Invalid Calvert County tax account.")
            acctid = "05" + pan.replace("-", "")
        else:
            pan = account.strip()
            acctid = compact if compact.startswith(meta["code"]) else meta["code"] + compact
        if self.directory.demo:
            snap = self._get_snapshot()
            idx = snap.by_account.get(pan)
            if idx is None:
                return None
            return _sample_lot_polygon(snap.records[idx])
        cache_path = self.tile_dir / "shapes" / f"{slug}-{re.sub(r'[^0-9A-Za-z-]', '', pan)}.json"
        if cache_path.is_file():
            try:
                data = json.loads(cache_path.read_text(encoding="utf8"))
                self._touch(cache_path)
                return data
            except (ValueError, OSError):
                pass
        items = self.parcel_fetcher({
            "where": f"JURSCODE='{meta['jurscode']}' AND ACCTID='{acctid}'",
            "resultRecordCount": "1",
        })
        shape = items[0] if items else None
        if shape:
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

    def background_bytes(self, county: str = "calvert") -> bytes:
        slug = county if county in maryland.COUNTIES else "calvert"
        return self._get_county_snapshot(slug).bg_bytes

    def summary(self, params=None):
        params = params or {}
        slugs = self._parse_counties(params)
        calvert_snap = self._get_snapshot()
        snap_map = {slug: (calvert_snap if slug == "calvert" else self._get_county_snapshot(slug)) for slug in slugs}
        overlay, _ = _property_metrics(self.db, self._active_days(), self.directory.demo, snap_map)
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
            counts[info["status"]] += 1
            for cat, n in info["categories"].items():
                if n > 0:
                    cat_counts[cat] += 1
            if info["cad"] > 0:
                cat_counts["CAD"] += 1
        linked_total = sum(counts[s] for s in ("review", "pending", "active", "previous"))
        counts["none"] = max(0, total - linked_total)
        bounds = (
            {"minLat": round(min_lat, 6), "maxLat": round(max_lat, 6),
             "minLon": round(min_lon, 6), "maxLon": round(max_lon, 6)}
            if total else maryland.COUNTIES["calvert"]["bounds"]
        )
        return {
            "available": total > 0,
            "demo": self.directory.demo,
            "total": total,
            "refreshed": calvert_snap.refreshed,
            "bounds": bounds,
            "active_days": self._active_days(),
            "counts": dict(counts),
            "categories": {k: cat_counts[k] for k in (*CATEGORIES, "CAD") if cat_counts[k]},
            "labels": STATUS_LABELS,
            "counties": slugs,
            "available_counties": self.counties_status(),
            "overlays": [{"key": k, "label": label} for k, (_, label) in OVERLAY_LAYERS.items()],
        }

    def viewport(self, params):
        slugs = self._parse_counties(params)
        calvert_snap = self._get_snapshot()
        snaps = [(s, calvert_snap if s == "calvert" else self._get_county_snapshot(s)) for s in slugs]
        snaps = [(s, sn) for s, sn in snaps if sn.total]
        if not snaps:
            return {"items": [], "public": [], "total_in_view": 0, "truncated": False, "matches": 0}
        b = snaps[0][1].bounds
        min_lat = _float_param(params, "minLat", 37.0, 41.0, b["minLat"] - 0.5)
        max_lat = _float_param(params, "maxLat", 37.0, 41.0, b["maxLat"] + 0.5)
        min_lon = _float_param(params, "minLon", -80.0, -74.0, b["minLon"] - 0.5)
        max_lon = _float_param(params, "maxLon", -80.0, -74.0, b["maxLon"] + 0.5)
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
        overlay, _ = _property_metrics(self.db, self._active_days(), self.directory.demo, snap_map)

        # Always include matching company parcels inside bounds (or globally when searching).
        company_items = []
        for (slug, pan), info in overlay.items():
            snap = snap_map[slug]
            rec = snap.get(pan)
            if rec is None:
                continue
            if not q_tokens and not (min_lat <= rec["lat"] <= max_lat and min_lon <= rec["lon"] <= max_lon):
                continue
            if status_filter and info["status"] != status_filter:
                continue
            if not _matches_category(info, category_filter):
                continue
            if q_tokens:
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

    def _find_neighbors(self, snap, overlay: dict, lat: float, lon: float,
                        exclude_pan: str, radius_ft: float, work_only: bool,
                        category: str, limit: int):
        candidates = []
        for dist, rec in snap.find_neighbors(lat, lon, exclude_pan, radius_ft):
            info = overlay.get(rec["parcel_id"])
            if work_only and (not info or info["status"] == "none" and not info["documents"]):
                continue
            if category and not _matches_category(info, category):
                continue
            item = _compact_point(rec, info)
            item["distance_ft"] = round(dist)
            item["distance_label"] = (f"{dist / 5280.0:.2f} mi" if dist >= 1320
                                      else f"{round(dist):,} ft")
            candidates.append(item)
        candidates.sort(key=lambda item: (item["distance_ft"], item["parcel_id"]))
        return candidates[:limit], len(candidates)

    def _parcel_payload(self, snap: _Snapshot, overlay: dict, props_info: dict, rec: dict,
                        radius_ft: float, work_only: bool, category: str):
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
                    ORDER BY CASE WHEN d.doc_date<>'' THEN d.doc_date ELSE d.updated_at END DESC, d.id DESC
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
        neighbors, total_neighbors = self._find_neighbors(
            snap, overlay, rec["lat"], rec["lon"], pan, radius_ft, work_only, category, 25)
        return {
            "parcel": {k: rec.get(k, "") for k in (
                "parcel_id", "county_slug", "county", "address", "unit", "city", "state", "zip",
                "lot", "block", "section", "plat", "parsed_lot", "parsed_block", "parsed_section",
                "parsed_plat", "subdivision_name", "subdivision_code", "acres", "legal", "lat", "lon",
            )},
            "status": info["status"] if info else "none",
            "status_label": STATUS_LABELS[info["status"] if info else "none"],
            "summary": info or {
                "documents": 0, "projects": 0, "pending": 0, "missing": 0,
                "failed_pdf": 0, "review_reasons": [], "cad": 0, "categories": {},
            },
            "properties": company_props,
            "documents": documents,
            "pending_matches": pending_items,
            "neighbors": neighbors,
            "neighbors_total": total_neighbors,
            "radius_ft": radius_ft,
            "demo": self.directory.demo,
            "refreshed": snap.refreshed,
        }

    def parcel(self, params):
        slugs = self._parse_counties(params)
        target_county = (params.get("county") or "").strip().lower()
        if target_county and target_county not in maryland.COUNTIES:
            raise AppError("Unknown Maryland county.")
        if target_county and target_county not in slugs:
            slugs.append(target_county)
        calvert_snap = self._get_snapshot()
        snaps = {s: (calvert_snap if s == "calvert" else self._get_county_snapshot(s)) for s in slugs}
        available = [(s, sn) for s, sn in snaps.items() if sn.total]
        if not available:
            raise AppError("Download a Maryland county directory to open parcel details.", 404)
        snap_map = {s: sn for s, sn in available}
        overlay, props_info = _property_metrics(self.db, self._active_days(), self.directory.demo, snap_map)
        radius_ft = _float_param(params, "radius_ft", 50.0, 26_400.0, 1000.0)
        work_only = params.get("work_only") == "1"
        category = clean(params.get("category", ""), 80)
        if category and category not in (*CATEGORIES, "CAD"):
            raise AppError("Invalid document category filter.")
        account = params.get("account", "").strip()
        if account:
            search_slugs = [target_county] if target_county else [s for s, _ in available]
            for s in search_slugs:
                snap = snaps.get(s)
                if not snap or not snap.total:
                    continue
                pan = maryland.normalize_county_account(s, account)
                rec = snap.get(pan) if pan else None
                if rec is not None:
                    use_overlay = {p: info for (sl, p), info in overlay.items() if sl == s}
                    return self._parcel_payload(snap, use_overlay, props_info,
                                                rec, radius_ft, work_only, category)
            raise AppError("Parcel not found in the local map snapshot.", 404)
        lat = _float_param(params, "lat", 37.0, 41.0)
        lon = _float_param(params, "lon", -80.0, -74.0)
        max_dist = _float_param(params, "max_ft", 50.0, 10_000.0, 1500.0)
        best_rec = best_snap = None
        best_slug = "calvert"
        best_dist = max_dist
        for s, snap in available:
            rec, dist = snap.nearest(lat, lon, best_dist)
            if rec is not None and dist <= best_dist:
                best_dist = dist
                best_rec = rec
                best_snap = snap
                best_slug = s
        if best_rec is None:
            raise AppError("No parcel near that location. Zoom in and click a parcel dot.", 404)
        use_overlay = {p: info for (sl, p), info in overlay.items() if sl == best_slug}
        payload = self._parcel_payload(best_snap, use_overlay, props_info,
                                       best_rec, radius_ft, work_only, category)
        payload["click_distance_ft"] = round(best_dist)
        return payload

    def neighbors(self, params):
        snap = self._get_snapshot()
        if not snap.total:
            return {"items": [], "total": 0, "radius_ft": 1000}
        overlay, _ = _property_metrics(self.db, self._active_days(), self.directory.demo, snap)
        radius_ft = _float_param(params, "radius_ft", 50.0, 26_400.0, 1000.0)
        work_only = params.get("work_only") == "1"
        category = clean(params.get("category", ""), 80)
        if category and category not in (*CATEGORIES, "CAD"):
            raise AppError("Invalid document category filter.")
        limit = min(positive(params.get("limit", 25), "limit"), MAX_NEIGHBORS)
        account = params.get("account", "").strip()
        exclude_pan = ""
        if account:
            pan = _normalize_pan(account)
            rec = snap.get(pan)
            if rec is None:
                raise AppError("Parcel not found in the local map snapshot.", 404)
            lat, lon = rec["lat"], rec["lon"]
            exclude_pan = pan
        else:
            lat = _float_param(params, "lat", 37.0, 41.0)
            lon = _float_param(params, "lon", -80.0, -74.0)
        items, total = self._find_neighbors(snap, overlay, lat, lon, exclude_pan,
                                            radius_ft, work_only, category, limit)
        return {"items": items, "total": total, "radius_ft": radius_ft}
