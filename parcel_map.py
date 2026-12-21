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
TILE_BOUNDS = (36.5, 41.5, -80.5, -73.5)  # Broad Maryland / Chesapeake bounding box.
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
            rec = {
                "parcel_id": raw["parcel_id"],
                "address": raw.get("address", ""),
                "unit": raw.get("unit", ""),
                "city": raw.get("city", ""),
                "state": raw.get("state", "MD"),
                "zip": raw.get("zip", ""),
                "lot": raw.get("lot", ""),
                "block": raw.get("block", ""),
                "section": raw.get("section", ""),
                "plat": raw.get("plat", ""),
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
                    raw.get("lot", "") and f"lot {raw['lot']}",
                    raw.get("block", "") and f"block {raw['block']}",
                    raw.get("section", "") and f"section {raw['section']}",
                    raw.get("plat", "") and f"plat {raw['plat']}",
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


def _load_snapshot(directory) -> _Snapshot:
    if directory.demo:
        return _Snapshot(dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                         _sample_parcels(), demo=True)
    status = directory.status()
    if not status["total"] or not directory.path.exists():
        return _Snapshot("", [], demo=False)
    records = []
    with closing(sqlite3.connect(directory.path, timeout=5)) as conn:
        for (blob,) in conn.execute("SELECT record FROM accounts"):
            records.append(json.loads(blob))
    return _Snapshot(status["refreshed"], records, demo=False)


def _normalize_pan(value: str) -> str:
    compact = re.sub(r"[\s.-]", "", value or "")
    try:
        return account_id(compact)
    except ValueError:
        return ""


def _property_metrics(db, active_days: int, demo: bool, snapshot: _Snapshot):
    """Build live per-parcel company metrics from the SQLite or PostgreSQL catalog."""
    today = dt.date.today()
    cutoff = (today - dt.timedelta(days=active_days)).isoformat()
    with db.connection() as conn:
        if demo:
            by_pan = _demo_links(db, snapshot.records)
            # Also match any Calvert account explicitly added in /demo/.
            for row in conn.execute("SELECT id, parcel_id, county, state FROM properties"):
                if (row["county"].strip().lower() in _CALVERT_COUNTIES
                        and row["state"].strip().lower() in _MD_STATES):
                    pan = _normalize_pan(row["parcel_id"])
                    if pan and pan in snapshot.by_account and row["id"] not in by_pan[pan]:
                        by_pan[pan].append(row["id"])
        else:
            by_pan = defaultdict(list)
            for row in conn.execute("SELECT id, parcel_id, county, state FROM properties"):
                if (row["county"].strip().lower() in _CALVERT_COUNTIES
                        and row["state"].strip().lower() in _MD_STATES):
                    pan = _normalize_pan(row["parcel_id"])
                    if pan and pan in snapshot.by_account:
                        by_pan[pan].append(row["id"])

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
        "lat": rec["lat"],
        "lon": rec["lon"],
        "address": rec["address"],
        "city": rec["city"],
        "lot": rec["lot"],
        "block": rec["block"],
        "section": rec["section"],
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

    def __init__(self, db, directory, *, tile_fetcher=None):
        self.db = db
        self.directory = directory
        self.tile_dir = db.data_dir / "map-tiles"
        self.tile_fetcher = tile_fetcher or _fetch_tile
        self._lock = threading.Lock()
        self._cache_key = None
        self._snapshot = None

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
                return data, mime
        url = url_tmpl.format(z=z, x=x, y=y)
        data = self.tile_fetcher(url, magic)
        if len(data) > MAX_TILE_BYTES or not data.startswith(magic):
            raise AppError("Unexpected map tile response.", 502)
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache_path.with_name(f"{cache_path.name}.{uuid.uuid4().hex}.tmp")
            tmp.write_bytes(data)
            os.replace(tmp, cache_path)
        except OSError:
            pass
        return data, mime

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

    def background_bytes(self) -> bytes:
        return self._get_snapshot().bg_bytes

    def summary(self):
        snap = self._get_snapshot()
        overlay, _ = _property_metrics(self.db, self._active_days(), self.directory.demo, snap)
        counts = Counter({s: 0 for s in STATUS_ORDER})
        cat_counts = Counter()
        for info in overlay.values():
            counts[info["status"]] += 1
            for cat, n in info["categories"].items():
                if n > 0:
                    cat_counts[cat] += 1
            if info["cad"] > 0:
                cat_counts["CAD"] += 1
        linked_total = sum(counts[s] for s in ("review", "pending", "active", "previous"))
        counts["none"] = max(0, snap.total - linked_total)
        return {
            "available": snap.total > 0,
            "demo": self.directory.demo,
            "total": snap.total,
            "refreshed": snap.refreshed,
            "bounds": snap.bounds,
            "active_days": self._active_days(),
            "counts": dict(counts),
            "categories": {k: cat_counts[k] for k in (*CATEGORIES, "CAD") if cat_counts[k]},
            "labels": STATUS_LABELS,
        }

    def viewport(self, params):
        snap = self._get_snapshot()
        if not snap.total:
            return {"items": [], "public": [], "total_in_view": 0, "truncated": False, "matches": 0}
        b = snap.bounds
        min_lat = _float_param(params, "minLat", 37.0, 41.0, b["minLat"] - 0.05)
        max_lat = _float_param(params, "maxLat", 37.0, 41.0, b["maxLat"] + 0.05)
        min_lon = _float_param(params, "minLon", -80.0, -74.0, b["minLon"] - 0.05)
        max_lon = _float_param(params, "maxLon", -80.0, -74.0, b["maxLon"] + 0.05)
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

        overlay, _ = _property_metrics(self.db, self._active_days(), self.directory.demo, snap)

        # Always include matching company parcels inside bounds (or globally when searching).
        company_items = []
        for pan, info in overlay.items():
            idx = snap.by_account.get(pan)
            if idx is None:
                continue
            rec = snap.records[idx]
            if not q_tokens and not (min_lat <= rec["lat"] <= max_lat and min_lon <= rec["lon"] <= max_lon):
                continue
            if status_filter and info["status"] != status_filter:
                continue
            if not _matches_category(info, category_filter):
                continue
            if q_tokens and not all(tok in rec["search"] for tok in q_tokens):
                continue
            company_items.append(_compact_point(rec, info))

        # Prioritize review/pending/active on top when rendering.
        priority = {s: i for i, s in enumerate(STATUS_ORDER)}
        company_items.sort(key=lambda item: (priority.get(item["status"], 9), item["parcel_id"]))

        public_items = []
        total_in_view = 0
        truncated = False
        if include_public and not category_filter and status_filter in ("", "none"):
            want_public = status_filter == "none" or not status_filter
            if want_public:
                for rec in snap.records:
                    in_box = min_lat <= rec["lat"] <= max_lat and min_lon <= rec["lon"] <= max_lon
                    if not in_box and not q_tokens:
                        continue
                    if rec["parcel_id"] in overlay:
                        continue
                    if q_tokens and not all(tok in rec["search"] for tok in q_tokens):
                        continue
                    total_in_view += 1
                    if len(public_items) < (60 if q_tokens else MAX_PUBLIC_POINTS):
                        public_items.append(_compact_point(rec, None))
                    else:
                        truncated = True
                        if not q_tokens and total_in_view > MAX_PUBLIC_POINTS * 2:
                            break
        return {
            "items": company_items,
            "public": public_items,
            "total_in_view": total_in_view + len(company_items),
            "truncated": truncated,
            "matches": len(company_items) + len(public_items),
        }

    def _find_neighbors(self, snap: _Snapshot, overlay: dict, lat: float, lon: float,
                        exclude_pan: str, radius_ft: float, work_only: bool,
                        category: str, limit: int):
        dlat = radius_ft / FEET_PER_DEG_LAT
        cos_lat = max(0.2, math.cos(math.radians(lat)))
        dlon = radius_ft / (FEET_PER_DEG_LAT * cos_lat)
        candidates = []
        for rec in snap.records:
            if rec["parcel_id"] == exclude_pan:
                continue
            if abs(rec["lat"] - lat) > dlat or abs(rec["lon"] - lon) > dlon:
                continue
            info = overlay.get(rec["parcel_id"])
            if work_only and (not info or info["status"] == "none" and not info["documents"]):
                continue
            if category and not _matches_category(info, category):
                continue
            dist = _distance_ft(lat, lon, rec["lat"], rec["lon"])
            if dist <= radius_ft:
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
            "parcel": {k: rec[k] for k in (
                "parcel_id", "address", "unit", "city", "state", "zip",
                "lot", "block", "section", "plat", "subdivision_code",
                "acres", "legal", "lat", "lon",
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
        snap = self._get_snapshot()
        if not snap.total:
            raise AppError("Download the Calvert County directory to open parcel details.", 404)
        overlay, props_info = _property_metrics(self.db, self._active_days(), self.directory.demo, snap)
        radius_ft = _float_param(params, "radius_ft", 50.0, 26_400.0, 1000.0)
        work_only = params.get("work_only") == "1"
        category = clean(params.get("category", ""), 80)
        if category and category not in (*CATEGORIES, "CAD"):
            raise AppError("Invalid document category filter.")
        account = params.get("account", "").strip()
        if account:
            pan = _normalize_pan(account)
            idx = snap.by_account.get(pan)
            if idx is None:
                raise AppError("Parcel not found in the local map snapshot.", 404)
            return self._parcel_payload(snap, overlay, props_info, snap.records[idx],
                                        radius_ft, work_only, category)
        lat = _float_param(params, "lat", 37.0, 41.0)
        lon = _float_param(params, "lon", -80.0, -74.0)
        max_dist = _float_param(params, "max_ft", 50.0, 10_000.0, 1500.0)
        # Prefer nearby company-linked parcels slightly only if exact distance is close?
        # Keep strict nearest Euclidean/Haversine hit testing for predictable clicks.
        best_rec = None
        best_dist = max_dist
        dlat = max_dist / FEET_PER_DEG_LAT
        dlon = max_dist / (FEET_PER_DEG_LAT * max(0.2, math.cos(math.radians(lat))))
        for rec in snap.records:
            if abs(rec["lat"] - lat) > dlat or abs(rec["lon"] - lon) > dlon:
                continue
            d = _distance_ft(lat, lon, rec["lat"], rec["lon"])
            if d <= best_dist:
                best_dist = d
                best_rec = rec
        if best_rec is None:
            raise AppError("No parcel near that location. Zoom in and click a parcel dot.", 404)
        payload = self._parcel_payload(snap, overlay, props_info, best_rec,
                                       radius_ft, work_only, category)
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
            idx = snap.by_account.get(pan)
            if idx is None:
                raise AppError("Parcel not found in the local map snapshot.", 404)
            lat, lon = snap.records[idx]["lat"], snap.records[idx]["lon"]
            exclude_pan = pan
        else:
            lat = _float_param(params, "lat", 37.0, 41.0)
            lon = _float_param(params, "lon", -80.0, -74.0)
        items, total = self._find_neighbors(snap, overlay, lat, lon, exclude_pan,
                                            radius_ft, work_only, category, limit)
        return {"items": items, "total": total, "radius_ft": radius_ft}
