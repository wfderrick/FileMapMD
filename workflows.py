"""Phase 10: Saved searches, watchlists/change alerts, subdivision aliases, and safe CSV exports."""
from __future__ import annotations

import csv
import io
import json
import re

from library import AppError, clean, positive, timestamp

SCHEMA = """
CREATE TABLE IF NOT EXISTS project_states (
    project_key TEXT PRIMARY KEY, state TEXT NOT NULL CHECK(state IN ('active','closed'))
);
CREATE INDEX IF NOT EXISTS documents_project_watch ON documents(lower(trim(project_number)),updated_at);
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
                    "from", "to", "project_number", "sort", "unassigned", "drawings", "starred", "property_id", "status"}



def _csv_cell(value) -> str:
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def _write_csv(output, headers, rows):
    # Encode each row separately, writing a single UTF-8 BOM for Excel.
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    output.write(b"\xef\xbb\xbf")
    count = 0
    def write(row):
        buffer.seek(0)
        buffer.truncate()
        writer.writerow([_csv_cell(v) for v in row])
        output.write(buffer.getvalue().encode("utf8"))
    write(headers)
    for row in rows:
        write(row)
        count += 1
    return count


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


def set_project_state(db, meta):
    key = clean(meta.get("project", ""), 120).lower()
    state = meta.get("state")
    if not key or state not in ("active", "closed", "auto"):
        raise AppError("Choose a project number and a valid status.")
    with db.connection(write=True) as conn:
        if state == "auto":
            conn.execute("DELETE FROM project_states WHERE project_key=?", (key,))
        else:
            conn.execute("""INSERT INTO project_states(project_key,state) VALUES(?,?)
                ON CONFLICT(project_key) DO UPDATE SET state=excluded.state""", (key, state))
    return {"project": key, "state": state}


# --- Watchlists & live change alerts ---

def _watch_query(watch):
    from matching import _FROM, _PENDING
    kind, key = watch["kind"], watch["target_key"]
    field = {"property": "d.property_id=?", "source": "sf.source_id=?",
             "project": "lower(trim(d.project_number))=lower(?)"}[kind]
    value = key if kind == "project" else int(key)
    args = [watch["last_seen_at"], value]
    sql = f"""SELECT d.id,d.title,d.updated_at, v.filename,
                CASE WHEN d.updated_at>? THEN 1 ELSE 0 END AS changed,
                coalesce(sf.missing,0) AS missing,
                CASE WHEN pj.state='failed' THEN 1 ELSE 0 END AS failed, 0 AS pending
             FROM documents d
             JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
             LEFT JOIN source_files sf ON sf.version_id=v.id
             LEFT JOIN sources src ON src.id=sf.source_id
             LEFT JOIN pdf_jobs pj ON pj.version_id=v.id
             WHERE {field} AND coalesce(src.state,'')<>'disabled'"""
    if kind == "property":
        sql += f""" UNION ALL SELECT d.id,d.title,d.updated_at,v.filename,0,0,0,1
                    {_FROM} WHERE m.property_id=? AND {_PENDING}"""
        args.append(value)
    return sql, args


def list_watchlists(db):
    items = []
    with db.connection() as conn:
        rows = conn.execute("""SELECT w.*,coalesce(p.state,'auto') AS project_state
            FROM watchlists w LEFT JOIN project_states p
            ON w.kind='project' AND p.project_key=lower(w.target_key) ORDER BY w.id DESC""")
        for row in list(rows):
            query, args = _watch_query(row)
            counts = conn.execute(f"""SELECT count(*) FILTER (WHERE changed=1),
                count(*) FILTER (WHERE missing=1), count(*) FILTER (WHERE failed=1),
                count(*) FILTER (WHERE pending=1) FROM ({query}) AS issues""", args).fetchone()
            changed, missing, failed, pending = counts
            items.append(dict(dict(row), new_docs=changed, alerts=changed, missing=missing,
                              failed_pdf=failed, pending=pending, unresolved=missing+failed+pending))
    return dict(items=items, total_alerts=sum(w["alerts"] for w in items),
                total_unresolved=sum(w["unresolved"] for w in items))


def watch_details(db, watch_id, params):
    from library import paged
    with db.connection() as conn:
        row = conn.execute("SELECT * FROM watchlists WHERE id=?", (watch_id,)).fetchone()
        if not row:
            raise AppError("Watch not found.", 404)
        sql, args = _watch_query(row)
        return paged(conn, params, "*", f"FROM ({sql}) AS watched",
                     ["(changed=1 OR missing=1 OR failed=1 OR pending=1)"],
                     args, "updated_at DESC,id DESC")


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
    from matching import _words
    return " ".join(_words(text))


def load_alias_map(conn) -> dict[str, str]:
    return {_alias_key(alias): _alias_key(canonical)
            for alias, canonical in conn.execute("SELECT alias,canonical FROM subdivision_aliases")}


def list_subdivision_aliases(db):
    with db.connection() as conn:
        rows = conn.execute("SELECT id,alias,canonical,county_slug,created_at FROM subdivision_aliases ORDER BY lower(alias)")
        return {"items": [dict(r) for r in rows]}


def add_subdivision_alias(db, meta, *, preview=False):
    import maryland
    scope = clean(meta.get("county_slug", ""), 30)
    if scope and scope not in maryland.COUNTIES:
        raise AppError("Choose a supported Maryland county.")
    alias = clean(meta.get("alias", ""), 120)
    canonical = clean(meta.get("canonical", ""), 200)
    if not alias or not canonical:
        raise AppError("Enter both an abbreviation/nickname and the full subdivision name.")
    if not _alias_key(alias) or not _alias_key(canonical):
        raise AppError("Use letters or digits in each name.")
    if _alias_key(alias) == _alias_key(canonical):
        raise AppError("Alias and full subdivision name must be different.")
    now = timestamp()
    norm_alias = _alias_key(alias)
    if preview:
        samples = []
        count = 0
        with db.connection() as conn:
            prior = conn.execute("SELECT canonical,county_slug FROM subdivision_aliases WHERE lower(alias)=lower(?)",
                                 (alias,)).fetchone()
            for prop in conn.execute("""SELECT id,county,state,subdivision,lot,address
                                      FROM properties WHERE subdivision<>'' ORDER BY id"""):
                if scope and maryland.county_slug_for_property(prop) != scope:
                    continue
                if _alias_key(prop["subdivision"]) == _alias_key(canonical):
                    count += 1
                    if len(samples) < 6:
                        samples.append(dict(prop))
        return {"total": count, "samples": samples, "prior": dict(prior) if prior else None}
    with db.connection(write=True) as conn:
        from matching import invalidate
        invalidate(conn)
        existing = conn.execute("SELECT id FROM subdivision_aliases WHERE lower(alias)=lower(?)", (alias,)).fetchone()
        if existing:
            conn.execute("UPDATE subdivision_aliases SET alias=?, canonical=?,county_slug=? WHERE id=?",
                         (alias, canonical, scope, existing["id"]))
            aid = existing["id"]
        else:
            aid = conn.execute(
                "INSERT INTO subdivision_aliases(alias,canonical,created_at,county_slug) VALUES(?,?,?,?)",
                (alias, canonical, now, scope),
            ).lastrowid
    return {"id": aid, "alias": alias, "canonical": canonical, "key": norm_alias, "county_slug": scope, "created_at": now}


def delete_subdivision_alias(db, alias_id):
    aid = positive(alias_id, "subdivision alias")
    with db.connection(write=True) as conn:
        from matching import invalidate
        invalidate(conn)
        row = conn.execute("DELETE FROM subdivision_aliases WHERE id=? RETURNING id", (aid,)).fetchone()
        if not row:
            raise AppError("Subdivision alias not found.", 404)
    return {"id": aid, "deleted": True}


# --- Safe CSV exports ---

def export_documents_csv(db, params, *, output=None):
    headers = ["ID", "Title", "Filename", "Type", "Format", "Project No.", "Revision",
               "Document Date", "Address", "Parcel ID", "Subdivision", "Lot", "Block",
               "Section", "Source", "Storage", "Missing", "Path / Tags"]
    stream = output if output is not None else io.BytesIO()

    def write(records):
        rows = ([
            d["id"], d["title"], d["filename"], d["category"], d["format"],
            d["project_number"], d["revision"], d["doc_date"], d.get("address", ""),
            d.get("parcel_id", ""), d.get("subdivision", ""), d.get("lot", ""),
            d.get("block", ""), d.get("section", ""), d.get("source_name", ""),
            d["storage"], "Yes" if d.get("missing") else "No",
            d.get("source_path") or d.get("tags", ""),
        ] for d in records)
        return _write_csv(stream, headers, rows)

    count = db.search_documents(params, export=write)
    return stream.getvalue() if output is None else count


def export_properties_csv(db, params, *, output=None):
    headers = ["ID", "Address", "City", "State", "ZIP", "County", "Parcel ID",
               "Owner / Client", "Subdivision", "Lot", "Block", "Section", "Files", "Updated"]
    stream = output if output is not None else io.BytesIO()

    def write(records):
        rows = ([
            p["id"], p["address"], p["city"], p["state"], p["zip"], p["county"],
            p["parcel_id"], p["owner"], p.get("subdivision", ""), p.get("lot", ""),
            p.get("block", ""), p.get("section", ""), p.get("document_count", 0), p["updated_at"],
        ] for p in records)
        return _write_csv(stream, headers, rows)

    count = db.search_properties(params, export=write)
    return stream.getvalue() if output is None else count


def export_property_history_csv(db, property_id: int, *, output=None):
    import organization
    headers = ["Document ID", "Filename", "Type", "Project No.", "Revision",
               "Storage", "Source", "Missing", "Added At"]
    stream = output if output is not None else io.BytesIO()

    def write(records):
        rows = ([
            v["id"], v["filename"], v["category"], v["project_number"], v["revision"],
            v["storage"], v.get("source_name", ""), "Yes" if v.get("missing") else "No", v["added_at"],
        ] for v in records)
        return _write_csv(stream, headers, rows)

    count = organization.property_history(db, property_id, {}, export=write)
    return stream.getvalue() if output is None else count
