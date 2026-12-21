"""Phase 10: Saved searches, watchlists/change alerts, subdivision aliases, and safe CSV exports."""
from __future__ import annotations

import csv
import io
import json
import re

from library import AppError, clean, positive, timestamp

SCHEMA = """
CREATE TABLE IF NOT EXISTS saved_searches (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    scope TEXT NOT NULL CHECK(scope IN ('documents','properties','map')),
    query TEXT NOT NULL DEFAULT '',
    filters_json TEXT NOT NULL DEFAULT '{}',
    pinned INTEGER NOT NULL DEFAULT 0 CHECK(pinned IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS saved_searches_order ON saved_searches(pinned DESC, updated_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS watchlists (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK(kind IN ('property','project','source')),
    target_key TEXT NOT NULL,
    label TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(kind, target_key)
);

CREATE TABLE IF NOT EXISTS subdivision_aliases (
    id INTEGER PRIMARY KEY,
    alias TEXT NOT NULL,
    canonical TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(alias)
);
"""

_ALLOWED_FILTERS = {"category", "format", "storage", "source_id", "coverage", "pdf_state",
                    "from", "to", "project_number", "sort", "unassigned", "drawings", "status"}
_MAX_EXPORT_ROWS = 5000


def _csv_cell(value) -> str:
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def _build_csv(headers: list[str], rows: list[list]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(headers)
    for row in rows:
        writer.writerow([_csv_cell(v) for v in row])
    return buf.getvalue().encode("utf-8-sig")


# --- Saved searches ---

def list_saved_searches(db):
    with db.connection() as conn:
        rows = conn.execute(
            "SELECT id,name,scope,query,filters_json,pinned,created_at,updated_at "
            "FROM saved_searches ORDER BY pinned DESC, updated_at DESC, id DESC"
        )
        items = []
        for row in rows:
            try:
                filters = json.loads(row["filters_json"] or "{}")
            except ValueError:
                filters = {}
            items.append({
                "id": row["id"], "name": row["name"], "scope": row["scope"],
                "query": row["query"], "filters": filters,
                "pinned": bool(row["pinned"]),
                "created_at": row["created_at"], "updated_at": row["updated_at"],
            })
        return {"items": items}


def create_saved_search(db, meta):
    name = clean(meta.get("name", ""), 120)
    if not name:
        raise AppError("Give this saved search a name.")
    scope = clean(meta.get("scope", "documents"), 20)
    if scope not in ("documents", "properties", "map"):
        raise AppError("Choose documents, properties, or map.")
    query = clean(meta.get("query", ""), 300)
    raw_filters = meta.get("filters") or {}
    if not isinstance(raw_filters, dict):
        raise AppError("Invalid search filters.")
    filters = {}
    for k, v in raw_filters.items():
        if k in _ALLOWED_FILTERS and isinstance(v, (str, int, bool)) and str(v).strip():
            filters[k] = clean(str(v), 200) if isinstance(v, str) else v
    pinned = 1 if meta.get("pinned") else 0
    now = timestamp()
    with db.connection(write=True) as conn:
        sid = conn.execute(
            """INSERT INTO saved_searches(name,scope,query,filters_json,pinned,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?)""",
            (name, scope, query, json.dumps(filters, separators=(",", ":")), pinned, now, now),
        ).lastrowid
        return {
            "id": sid, "name": name, "scope": scope, "query": query,
            "filters": filters, "pinned": bool(pinned), "created_at": now, "updated_at": now,
        }


def toggle_saved_search_pin(db, search_id):
    sid = positive(search_id, "saved search")
    now = timestamp()
    with db.connection(write=True) as conn:
        row = conn.execute("SELECT pinned FROM saved_searches WHERE id=?", (sid,)).fetchone()
        if not row:
            raise AppError("Saved search not found.", 404)
        new_pin = 0 if row["pinned"] else 1
        conn.execute("UPDATE saved_searches SET pinned=?, updated_at=? WHERE id=?", (new_pin, now, sid))
        return {"id": sid, "pinned": bool(new_pin)}


def delete_saved_search(db, search_id):
    sid = positive(search_id, "saved search")
    with db.connection(write=True) as conn:
        row = conn.execute("DELETE FROM saved_searches WHERE id=? RETURNING id", (sid,)).fetchone()
        if not row:
            raise AppError("Saved search not found.", 404)
        return {"id": sid, "deleted": True}


# --- Watchlists & live change alerts ---

def list_watchlists(db):
    items = []
    total_alerts = 0
    with db.connection() as conn:
        rows = list(conn.execute(
            "SELECT id,kind,target_key,label,last_seen_at,created_at FROM watchlists ORDER BY id DESC"
        ))
        for row in rows:
            kind, key, seen = row["kind"], row["target_key"], row["last_seen_at"]
            new_docs = missing = failed_pdf = pending = 0
            if kind == "property":
                if not re.fullmatch(r"[1-9]\d{0,17}", key):
                    continue
                pid = int(key)
                new_docs = conn.execute(
                    "SELECT count(*) FROM documents WHERE property_id=? AND updated_at>?", (pid, seen)
                ).fetchone()[0]
                missing = conn.execute(
                    """SELECT count(*) FROM documents d
                       JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
                       LEFT JOIN source_files sf ON sf.version_id=v.id
                       WHERE d.property_id=? AND coalesce(sf.missing,0)=1""", (pid,)
                ).fetchone()[0]
                failed_pdf = conn.execute(
                    "SELECT count(*) FROM documents d JOIN pdf_jobs pj ON pj.document_id=d.id "
                    "WHERE d.property_id=? AND pj.state='failed'", (pid,)
                ).fetchone()[0]
                pending = conn.execute(
                    """SELECT count(*) FROM match_candidates m
                       JOIN documents d ON d.id=m.document_id
                       JOIN properties p ON p.id=m.property_id
                       WHERE m.property_id=? AND m.decision='pending'
                         AND d.property_id IS NULL AND p.updated_at=m.property_updated""", (pid,)
                ).fetchone()[0]
            elif kind == "project":
                new_docs = conn.execute(
                    "SELECT count(*) FROM documents WHERE lower(trim(project_number))=lower(?) AND updated_at>?",
                    (key, seen),
                ).fetchone()[0]
                missing = conn.execute(
                    """SELECT count(*) FROM documents d
                       JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
                       LEFT JOIN source_files sf ON sf.version_id=v.id
                       WHERE lower(trim(d.project_number))=lower(?) AND coalesce(sf.missing,0)=1""", (key,)
                ).fetchone()[0]
                failed_pdf = conn.execute(
                    "SELECT count(*) FROM documents d JOIN pdf_jobs pj ON pj.document_id=d.id "
                    "WHERE lower(trim(d.project_number))=lower(?) AND pj.state='failed'", (key,)
                ).fetchone()[0]
            elif kind == "source":
                if not re.fullmatch(r"[1-9]\d{0,17}", key):
                    continue
                sid = int(key)
                new_docs = conn.execute(
                    """SELECT count(*) FROM documents d
                       JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
                       JOIN source_files sf ON sf.version_id=v.id
                       WHERE sf.source_id=? AND d.updated_at>?""", (sid, seen)
                ).fetchone()[0]
                missing = conn.execute(
                    "SELECT count(*) FROM source_files WHERE source_id=? AND missing=1", (sid,)
                ).fetchone()[0]
                failed_pdf = conn.execute(
                    """SELECT count(*) FROM source_files sf
                       JOIN versions v ON v.id=sf.version_id
                       JOIN pdf_jobs pj ON pj.version_id=v.id
                       WHERE sf.source_id=? AND pj.state='failed'""", (sid,)
                ).fetchone()[0]
            alerts = new_docs + missing + failed_pdf + pending
            total_alerts += alerts
            items.append({
                "id": row["id"], "kind": kind, "target_key": key, "label": row["label"],
                "last_seen_at": seen, "created_at": row["created_at"],
                "new_docs": new_docs, "missing": missing, "failed_pdf": failed_pdf,
                "pending": pending, "alerts": alerts,
            })
    return {"items": items, "total_alerts": total_alerts}


def add_watchlist(db, meta):
    kind = clean(meta.get("kind", ""), 20)
    if kind not in ("property", "project", "source"):
        raise AppError("Choose property, project, or source.")
    raw_key = clean(str(meta.get("target_key", "")), 120)
    if not raw_key:
        raise AppError("Specify what to watch.")
    if kind in ("property", "source"):
        key = str(positive(raw_key, kind))
    else:
        key = raw_key
    label = clean(meta.get("label", "") or raw_key, 160)
    now = timestamp()
    with db.connection(write=True) as conn:
        if kind == "property":
            row = conn.execute("SELECT address, parcel_id FROM properties WHERE id=?", (int(key),)).fetchone()
            if not row:
                raise AppError("Property not found.", 404)
            if not meta.get("label"):
                label = row["address"] or row["parcel_id"] or f"Property #{key}"
        elif kind == "source":
            row = conn.execute("SELECT name FROM sources WHERE id=?", (int(key),)).fetchone()
            if not row:
                raise AppError("Source not found.", 404)
            if not meta.get("label"):
                label = row["name"]
        wid = conn.execute(
            """INSERT INTO watchlists(kind,target_key,label,last_seen_at,created_at)
               VALUES(?,?,?,?,?)
               ON CONFLICT(kind,target_key) DO UPDATE SET label=excluded.label
               RETURNING id""",
            (kind, key, label, now, now),
        ).fetchone()[0]
    return {"id": wid, "kind": kind, "target_key": key, "label": label, "last_seen_at": now}


def ack_watchlist(db, watch_id):
    wid = positive(watch_id, "watchlist item")
    now = timestamp()
    with db.connection(write=True) as conn:
        row = conn.execute("UPDATE watchlists SET last_seen_at=? WHERE id=? RETURNING id", (now, wid)).fetchone()
        if not row:
            raise AppError("Watchlist item not found.", 404)
    return {"id": wid, "last_seen_at": now}


def delete_watchlist(db, watch_id):
    wid = positive(watch_id, "watchlist item")
    with db.connection(write=True) as conn:
        row = conn.execute("DELETE FROM watchlists WHERE id=? RETURNING id", (wid,)).fetchone()
        if not row:
            raise AppError("Watchlist item not found.", 404)
    return {"id": wid, "deleted": True}


# --- Subdivision alias dictionary ---

def _alias_key(text: str) -> str:
    return re.sub(r"[^\w]+", " ", text.casefold()).strip()


def load_alias_map(conn) -> dict[str, str]:
    """Return normalized alias -> normalized canonical subdivision name."""
    try:
        rows = conn.execute("SELECT alias, canonical FROM subdivision_aliases")
        return {_alias_key(r["alias"]): _alias_key(r["canonical"]) for r in rows}
    except Exception:
        return {}


def list_subdivision_aliases(db):
    with db.connection() as conn:
        rows = conn.execute("SELECT id,alias,canonical,created_at FROM subdivision_aliases ORDER BY lower(alias)")
        return {"items": [dict(r) for r in rows]}


def add_subdivision_alias(db, meta):
    alias = clean(meta.get("alias", ""), 120)
    canonical = clean(meta.get("canonical", ""), 200)
    if not alias or not canonical:
        raise AppError("Enter both an abbreviation/nickname and the full subdivision name.")
    if _alias_key(alias) == _alias_key(canonical):
        raise AppError("Alias and full subdivision name must be different.")
    now = timestamp()
    norm_alias = _alias_key(alias)
    with db.connection(write=True) as conn:
        existing = conn.execute("SELECT id FROM subdivision_aliases WHERE lower(alias)=lower(?)", (alias,)).fetchone()
        if existing:
            conn.execute("UPDATE subdivision_aliases SET alias=?, canonical=? WHERE id=?",
                         (alias, canonical, existing["id"]))
            aid = existing["id"]
        else:
            aid = conn.execute(
                "INSERT INTO subdivision_aliases(alias,canonical,created_at) VALUES(?,?,?)",
                (alias, canonical, now),
            ).lastrowid
    return {"id": aid, "alias": alias, "canonical": canonical, "key": norm_alias, "created_at": now}


def delete_subdivision_alias(db, alias_id):
    aid = positive(alias_id, "subdivision alias")
    with db.connection(write=True) as conn:
        row = conn.execute("DELETE FROM subdivision_aliases WHERE id=? RETURNING id", (aid,)).fetchone()
        if not row:
            raise AppError("Subdivision alias not found.", 404)
    return {"id": aid, "deleted": True}


# --- Safe CSV exports ---

def export_documents_csv(db, params) -> bytes:
    all_rows = []
    page = 1
    while len(all_rows) < _MAX_EXPORT_ROWS:
        result = db.search_documents({**params, "page": str(page), "limit": "100"})
        items = result["items"]
        if not items:
            break
        all_rows.extend(items)
        if page * 100 >= result["total"]:
            break
        page += 1
    headers = ["ID", "Title", "Filename", "Type", "Format", "Project No.", "Revision",
               "Document Date", "Address", "Parcel ID", "Subdivision", "Lot", "Block",
               "Section", "Source", "Storage", "Missing", "Path / Tags"]
    rows = [[
        d["id"], d["title"], d["filename"], d["category"], d["format"],
        d["project_number"], d["revision"], d["doc_date"], d.get("address", ""),
        d.get("parcel_id", ""), d.get("subdivision", ""), d.get("lot", ""),
        d.get("block", ""), d.get("section", ""), d.get("source_name", ""),
        d["storage"], "Yes" if d.get("missing") else "No",
        d.get("source_path") or d.get("tags", ""),
    ] for d in all_rows[:_MAX_EXPORT_ROWS]]
    return _build_csv(headers, rows)


def export_properties_csv(db, params) -> bytes:
    all_rows = []
    page = 1
    while len(all_rows) < _MAX_EXPORT_ROWS:
        result = db.search_properties({**params, "page": str(page), "limit": "100"})
        items = result["items"]
        if not items:
            break
        all_rows.extend(items)
        if page * 100 >= result["total"]:
            break
        page += 1
    headers = ["ID", "Address", "City", "State", "ZIP", "County", "Parcel ID",
               "Owner / Client", "Subdivision", "Lot", "Block", "Section", "Files", "Updated"]
    rows = [[
        p["id"], p["address"], p["city"], p["state"], p["zip"], p["county"],
        p["parcel_id"], p["owner"], p.get("subdivision", ""), p.get("lot", ""),
        p.get("block", ""), p.get("section", ""), p.get("document_count", 0), p["updated_at"],
    ] for p in all_rows[:_MAX_EXPORT_ROWS]]
    return _build_csv(headers, rows)


def export_property_history_csv(db, property_id: int) -> bytes:
    import organization
    all_rows = []
    page = 1
    while len(all_rows) < _MAX_EXPORT_ROWS:
        res = organization.property_history(db, property_id, {"page": str(page), "limit": "100"})
        items = res["items"]
        if not items:
            break
        all_rows.extend(items)
        if page * 100 >= res["total"]:
            break
        page += 1
    headers = ["Document ID", "Filename", "Type", "Project No.", "Revision",
               "Storage", "Source", "Missing", "Added At"]
    rows = [[
        v["id"], v["filename"], v["category"], v["project_number"], v["revision"],
        v["storage"], v.get("source_name", ""), "Yes" if v.get("missing") else "No", v["added_at"],
    ] for v in all_rows[:_MAX_EXPORT_ROWS]]
    return _build_csv(headers, rows)
