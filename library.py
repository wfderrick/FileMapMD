"""FileMapMD's local catalog. Stored copies are immutable, linked files stay in place."""
from __future__ import annotations

import datetime as dt
import hashlib
import os
import re
import sqlite3
import stat
import uuid
from contextlib import contextmanager
from pathlib import Path

from functools import lru_cache

from filemap_env import setting

CATEGORIES = (
    "Site plan", "House location", "Boundary survey", "Subdivision plat", "Grading plan",
    "Utility plan", "Stormwater", "As-built", "Permit", "Report", "Field data", "Other",
)
FORMATS = {
    "CAD": {"dwg", "dxf", "dgn", "dwf", "dwfx", "dwt", "rvt", "ifc", "skp", "rfa", "3dm", "step", "stp",
            "dws", "dgnlib", "nwd", "nwc", "nwf", "plt", "ctb", "stb", "pat", "lin", "pcp",
            "pc3", "dst", "sat", "iges", "igs", "obj", "stl"},
    "PDF": {"pdf"},
    "Image": {"png", "jpg", "jpeg", "tif", "tiff", "bmp", "webp", "heic", "gif", "svg", "jp2", "sid", "ecw"},
    "Office": {"doc", "docx", "xls", "xlsx", "xlsm", "ppt", "pptx", "rtf", "odt", "ods", "docm", "msg", "eml"},
    "Data": {"csv", "txt", "xml", "shp", "shx", "dbf", "prj", "geojson", "kml", "kmz",
             "gpx", "las", "laz", "xyz", "gdb", "gpkg", "pts", "rw5", "fbk", "json",
             "cpg", "sbn", "sbx", "qix", "mxd", "aprx", "lyr", "lyrx", "e57", "rcp", "rcs",
             "dem", "tfw", "jgw", "pgw", "crd", "job", "sdr", "raw", "dat", "landxml", "tsv"},
    "Archive": {"zip", "7z", "rar", "tar", "gz"},
    "Other": set(),
}
MAX_UPLOAD = 4 * 1024**3
SQLITE_CACHE_KIB = -16000
SQLITE_MMAP_BYTES = 256 * 1024 * 1024
PROPERTY_FIELDS = {"address": 300, "city": 120, "state": 80, "zip": 24, "parcel_id": 120,
                   "county": 120, "owner": 200, "notes": 4000, "subdivision": 200,
                   "lot": 40, "block": 40, "section": 40, "tax_map": 40, "grid": 40, "parcel_no": 40}
DOC_FIELDS = {"title": 300, "project_number": 120, "category": 80, "tags": 600,
              "notes": 4000, "doc_date": 10}

SCHEMA = """
CREATE TABLE IF NOT EXISTS properties (
    id INTEGER PRIMARY KEY, address TEXT NOT NULL, city TEXT NOT NULL, state TEXT NOT NULL,
    zip TEXT NOT NULL, parcel_id TEXT NOT NULL, county TEXT NOT NULL, owner TEXT NOT NULL,
    notes TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS properties_account ON properties(
    replace(replace(replace(trim(parcel_id),'-',''),'.',''),' ','')
);
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY, property_id INTEGER REFERENCES properties(id),
    title TEXT NOT NULL, category TEXT NOT NULL, project_number TEXT NOT NULL,
    tags TEXT NOT NULL, notes TEXT NOT NULL, doc_date TEXT NOT NULL,
    starred INTEGER NOT NULL DEFAULT 0 CHECK(starred IN (0, 1)),
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS versions (
    id INTEGER PRIMARY KEY, document_id INTEGER NOT NULL REFERENCES documents(id),
    filename TEXT NOT NULL, format TEXT NOT NULL, revision TEXT NOT NULL,
    storage TEXT NOT NULL CHECK(storage IN ('copy','link')), location TEXT NOT NULL,
    source_key TEXT UNIQUE, mtime_ns INTEGER, size INTEGER NOT NULL, sha256 TEXT,
    added_at TEXT NOT NULL,
    CHECK ((storage='link' AND source_key IS NOT NULL AND mtime_ns IS NOT NULL)
        OR (storage='copy' AND source_key IS NULL AND sha256 IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS versions_doc ON versions(document_id, id DESC);
CREATE INDEX IF NOT EXISTS versions_hash ON versions(sha256);
CREATE INDEX IF NOT EXISTS documents_property ON documents(property_id);
CREATE INDEX IF NOT EXISTS documents_updated ON documents(updated_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS documents_category ON documents(category);
CREATE INDEX IF NOT EXISTS documents_unassigned ON documents(id) WHERE property_id IS NULL;
CREATE VIRTUAL TABLE IF NOT EXISTS doc_search USING fts5(body, tokenize='unicode61 remove_diacritics 2');
CREATE VIRTUAL TABLE IF NOT EXISTS property_search USING fts5(body, tokenize='unicode61 remove_diacritics 2');

"""
DOC_JOIN = """FROM documents d
    JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
    LEFT JOIN properties p ON d.property_id=p.id
    LEFT JOIN source_files sf ON sf.version_id=v.id
    LEFT JOIN sources src ON src.id=sf.source_id"""
DOC_COLUMNS = """d.*, v.id AS version_id, v.filename, v.format, v.revision, v.size, v.storage,
    CASE WHEN v.storage='link' THEN v.location ELSE '' END AS source_path,
    p.address, p.city, p.state, p.zip, p.parcel_id, p.county, p.owner,
    p.subdivision, p.lot, p.block, p.section, p.tax_map, p.grid, p.parcel_no,
    sf.source_id, src.name AS source_name, coalesce(sf.missing,0) AS missing"""
VERSION_COLUMNS = "id, document_id, filename, format, revision, size, storage, sha256, added_at"


class AppError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def default_data_dir():
    return Path(setting("DATA_DIR") or Path(__file__).resolve().parent / "data")


def timestamp():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds")


def clean(value, limit):
    if not isinstance(value, str) or "\x00" in value or len(value) > limit:
        raise AppError(f"Enter text up to {limit} characters.")
    return value.strip()


def validate_filename(filename):
    if (not isinstance(filename, str) or not filename.strip() or len(filename) > 255
            or filename in (".", "..") or re.search(r'[\\/:*?"<>|\x00-\x1f\x7f]', filename)):
        raise AppError("Use a valid file name without folders or special characters.")
    return filename


def file_format(filename):
    ext = Path(filename).suffix.lower().lstrip(".")
    return next((name for name, extensions in FORMATS.items() if ext in extensions), "Other")


_CATEGORY_PATTERNS = tuple(re.compile(pattern) for pattern in (
    r"site ?plan|site layout", r"house ?loc|house ?plat|\bhlp\b|location survey",
    r"boundary|survey", r"subdivision|plat", r"grad(e|ing)", r"utilit|sewer|water line",
    r"storm|drainage|swm", r"as ?built", r"permit", r"report|study", r"field|points",
))
_CATEGORY_NAME = re.compile(r"[^a-z0-9]+")


def infer_category(filename):
    name = _CATEGORY_NAME.sub(" ", Path(filename).stem.lower())
    for category, pattern in zip(CATEGORIES, _CATEGORY_PATTERNS):
        if pattern.search(name):
            return category
    return "Field data" if file_format(filename) == "Data" else "Other"


def tune_sqlite(conn, *, readonly=False, wal=False):
    """Apply per-connection SQLite settings that are safe on local catalog disks."""
    if wal:
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute(f"PRAGMA cache_size={SQLITE_CACHE_KIB}")
    conn.execute(f"PRAGMA mmap_size={SQLITE_MMAP_BYTES}")
    if readonly:
        conn.execute("PRAGMA query_only=ON")


def compact(value):
    return re.sub(r"[\W_]", "", value)


def query_terms(value):
    # Quote every token. User punctuation and FTS operators always mean plain text.
    tokens = re.findall(r"[^\W_]+", clean(value, 300))
    return " AND ".join(f'"{token}"*' for token in tokens)


@lru_cache(maxsize=256)
def _alias_pattern(source):
    return re.compile(r"(?<!\w)" + re.escape(source) + r"(?!\w)", re.I)


def search_filter(conn, query, *, documents=False):
    """Keep literal results and expand whole subdivision aliases, preserving other words."""
    groups = {"": [query_terms(query)]}
    import maryland
    for alias, canonical, slug in conn.execute("SELECT alias,canonical,county_slug FROM subdivision_aliases ORDER BY id"):
        for source, target in ((alias, canonical), (canonical, alias)):
            expanded = _alias_pattern(source).sub(lambda _: target, query)
            if expanded == query:
                continue
            if len(expanded) <= 300:
                term = query_terms(expanded)
                if term and term not in groups.setdefault(slug, []):
                    groups[slug].append(term)
    table, column, prop = (("doc_search", "d.id", "d.property_id") if documents
                           else ("property_search", "p.id", "p.id"))
    # Limit only the expanded branch. A county name in OCR text is not a jurisdiction.
    conditions, args = [], []
    for slug, terms in groups.items():
        condition = f"{column} IN (SELECT rowid FROM {table} WHERE {table} MATCH ?)"
        args.append(" OR ".join(terms))
        if slug:
            names = maryland._COUNTY_MATCHERS[slug]
            placeholders = ",".join("?" for _ in names)
            condition += (f" AND {prop} IN (SELECT id FROM properties WHERE "
                          f"lower(trim(county)) IN ({placeholders}) AND lower(trim(state)) IN ('','md','maryland'))")
            args.extend(names)
        conditions.append("(" + condition + ")")
    return "(" + " OR ".join(conditions) + ")", args


def batches(values, size=400):
    """Yield fixed-size slices for bounded SQL IN clauses."""
    items = list(values)
    for offset in range(0, len(items), size):
        yield items[offset:offset + size]


def positive(value, name):
    if not re.fullmatch(r"[1-9]\d{0,17}", str(value)):
        raise AppError(f"Invalid {name}.")
    return int(value)


def paged(conn, params, columns, source, clauses, args, order, *, count_source=None, export=None):
    limit = min(positive(params.get("limit", 40), "page size"), 100)
    page = positive(params.get("page", 1), "page")
    if page > 10_000_000:
        raise AppError("Invalid page.")
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    if export is not None:
        sql = f"SELECT {columns} {source}{where} ORDER BY {order}"
        rows = conn.stream(sql, args) if hasattr(conn, "stream") else conn.execute(sql, args)
        return export(dict(row) for row in rows)
    total = conn.execute(f"SELECT count(*) {count_source or source}{where}", args).fetchone()[0]
    rows = conn.execute(f"SELECT {columns} {source}{where} ORDER BY {order} LIMIT ? OFFSET ?",
                        [*args, limit, (page - 1) * limit])
    return {"total": total, "items": [dict(row) for row in rows], "page": page, "limit": limit}


def full_schema():
    import indexer
    import matching
    import organization
    import health
    import pdf_index
    import cad_tools
    import workflows
    import prior_work
    import property_coordinates
    import ajera
    return SCHEMA + indexer.SCHEMA + matching.SCHEMA + organization.SCHEMA + health.SCHEMA + pdf_index.SCHEMA + cad_tools.SCHEMA + workflows.SCHEMA + property_coordinates.SCHEMA + prior_work.SCHEMA + ajera.SCHEMA


def open_library(data_dir):
    """An explicit PostgreSQL setting must never silently open another catalog."""
    dsn = setting("POSTGRES_DSN")
    if dsn:
        try:
            from sitefile_postgres import PostgresLibrary
        except ImportError as exc:
            raise AppError("Install the optional PostgreSQL requirements first.") from exc
        return PostgresLibrary(data_dir, dsn)
    return Library(data_dir)


class Library:
    def __init__(self, data_dir):
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.files = self.data_dir / "files"
        self.files.mkdir(parents=True, exist_ok=True)
        self.database = self.data_dir / "library.sqlite3"
        with self.connection() as conn:
            if conn.execute("PRAGMA user_version").fetchone()[0] > 5:
                raise AppError("This library requires a newer version of FileMapMD.")
            tune_sqlite(conn, wal=True)
            from organization import ADDITIONS
            conn.executescript("BEGIN IMMEDIATE;\n" + full_schema())
            for table, additions in ADDITIONS.items():
                existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
                for key in additions:
                    if key not in existing:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {key} TEXT NOT NULL DEFAULT ''")
            import ajera
            ajera.ensure_holds_fk(conn)
            conn.execute("PRAGMA user_version=5")

    @contextmanager
    def connection(self, *, write=False):
        conn = sqlite3.connect(self.database, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            tune_sqlite(conn)
            with conn:
                if write:
                    conn.execute("BEGIN IMMEDIATE")
                yield conn
        finally:
            conn.close()

    def stats(self):
        with self.connection() as conn:
            return dict(conn.execute("""SELECT
                (SELECT count(*) FROM properties) AS properties, count(*) AS documents,
                coalesce(sum(starred),0) AS starred,
                count(*) FILTER (WHERE property_id IS NULL) AS unassigned FROM documents""").fetchone())

    @staticmethod
    def _property(conn, prop_id):
        row = conn.execute("""SELECT p.*, (SELECT count(*) FROM documents d WHERE d.property_id=p.id)
                           AS document_count FROM properties p WHERE id=?""", (prop_id,)).fetchone()
        if not row:
            raise AppError("Property not found.", 404)
        return dict(row)

    def get_property(self, prop_id):
        with self.connection() as conn:
            return self._property(conn, prop_id)

    def search_properties(self, params, *, export=None):
        clauses, args = [], []
        terms = query_terms(params.get("q", ""))
        with self.connection() as conn:
            if terms:
                clause, args = search_filter(conn, params["q"])
                clauses.append(clause)
            return paged(conn, params, """p.*, (SELECT count(*) FROM documents WHERE property_id=p.id)
                         AS document_count""", "FROM properties p", clauses, args,
                         "coalesce(nullif(p.address,''), p.parcel_id) COLLATE NOCASE, p.id", export=export)

    def create_property(self, meta):
        return self._save_property(None, meta)

    def update_property(self, prop_id, meta):
        return self._save_property(prop_id, meta)

    def _save_property(self, prop_id, meta):
        with self.connection(write=True) as conn:
            return self.save_property_in(conn, prop_id, meta)

    def save_property_in(self, conn, prop_id, meta):
        from matching import invalidate
        invalidate(conn)
        # Imports use the same transaction for duplicate checks and creation.
        old = self._property(conn, prop_id) if prop_id is not None else {}
        fields = {key: clean(meta.get(key, old.get(key, "")), limit)
                  for key, limit in PROPERTY_FIELDS.items()}
        if not (fields["address"] or fields["parcel_id"] or (fields["subdivision"] and fields["lot"])):
            raise AppError("Enter an address, parcel ID, or subdivision and lot.")
        updated = timestamp()
        if old:
            assignments = ", ".join(f"{k}=?" for k in fields)
            conn.execute(f"UPDATE properties SET {assignments}, updated_at=? WHERE id=?",
                         (*fields.values(), updated, prop_id))
            conn.execute("DELETE FROM property_search WHERE rowid=?", (prop_id,))
        else:
            cols = ", ".join(fields)
            marks = ", ".join("?" for _ in fields)
            prop_id = conn.execute(f"""INSERT INTO properties ({cols}, updated_at)
                VALUES ({marks}, ?)""", (*fields.values(), updated)).lastrowid
        if not old or any(fields[key] != old[key] for key in ("state", "county", "parcel_id")):
            from property_coordinates import update_one
            update_one(self, conn, prop_id, fields)
        from organization import location_text
        extra_labels = " ".join(
            f"{label} {fields[key]}"
            for key, label in (("tax_map", "tax map"), ("grid", "grid"), ("parcel_no", "parcel"))
            if fields[key]
        )
        text = " ".join([*fields.values(), compact(fields["parcel_id"]), location_text(fields), extra_labels])
        conn.execute("INSERT INTO property_search(rowid,body) VALUES (?,?)", (prop_id, text))
        # The document index includes the property's fields for mixed queries.
        for row in conn.execute("SELECT id FROM documents WHERE property_id=?", (prop_id,)):
            self._index(conn, row["id"])
        return self._property(conn, prop_id)

    @staticmethod
    def _index(conn, doc_id, *, include_pdf=True):
        doc = conn.execute("""SELECT d.title,d.project_number,d.category,d.tags,d.notes,d.doc_date,
            coalesce(p.body,'') AS property_text FROM documents d
            LEFT JOIN property_search p ON p.rowid=d.property_id WHERE d.id=?""", (doc_id,)).fetchone()
        from organization import location_text
        text = [*doc, compact(doc["project_number"])]
        facts = conn.execute("SELECT subdivision,lot,block,section FROM document_facts WHERE document_id=?",
                             (doc_id,)).fetchone()
        if facts:
            text.append(location_text(facts))
        has_cad = False
        for version in conn.execute("""SELECT filename, revision, format,
                CASE WHEN storage='link' THEN location ELSE '' END FROM versions WHERE document_id=?""",
                (doc_id,)):
            text.extend(version)
            has_cad |= version["format"] == "CAD"
        if has_cad:
            cad = conn.execute("SELECT body FROM cad_reports WHERE document_id=?", (doc_id,)).fetchone()
            if cad:
                text.append(cad[0])
        if include_pdf:
            from pdf_index import indexed_text
            text.extend(indexed_text(conn, doc_id))
        conn.execute("DELETE FROM doc_search WHERE rowid=?", (doc_id,))
        conn.execute("INSERT INTO doc_search(rowid,body) VALUES (?,?)", (doc_id, " ".join(text)))
        from matching import sync_doc_group
        sync_doc_group(conn, doc_id)

    @staticmethod
    def _document(conn, doc_id):
        row = conn.execute(f"SELECT {DOC_COLUMNS} {DOC_JOIN} WHERE d.id=?", (doc_id,)).fetchone()
        if not row:
            raise AppError("Document not found.", 404)
        versions = conn.execute(f"""SELECT {VERSION_COLUMNS} FROM versions
                                WHERE document_id=? ORDER BY id DESC""", (doc_id,))
        facts = conn.execute("""SELECT subdivision,lot,block,section,project_number,category,revision
                             FROM document_facts WHERE document_id=?""", (doc_id,)).fetchone()
        return {**row, "versions": [dict(version) for version in versions],
                "detected": dict(facts) if facts else {}}

    def get_document(self, doc_id):
        with self.connection() as conn:
            return self._document(conn, doc_id)

    def search_documents(self, params, *, export=None):
        clauses, args = [], []
        terms = query_terms(params.get("q", ""))
        for key, column in (("category", "d.category"), ("format", "v.format"),
                            ("storage", "v.storage"), ("project_number", "d.project_number")):
            if params.get(key):
                clauses.append(f"{column}=? COLLATE NOCASE")
                args.append(params[key])
        if params.get("project") and not params.get("project_number"):
            clauses.append("lower(d.project_number) LIKE ?")
            args.append(f"%{params['project'].strip().lower()}%")
        if params.get("subdivision"):
            sub_like = f"%{params['subdivision'].strip().lower()}%"
            clauses.append("(lower(coalesce(p.subdivision,'')) LIKE ? OR "
                           "EXISTS(SELECT 1 FROM document_facts df WHERE df.document_id=d.id AND lower(df.subdivision) LIKE ?))")
            args.extend([sub_like, sub_like])
        if params.get("lot"):
            lot_val = params["lot"].strip().lower()
            clauses.append("(lower(coalesce(p.lot,''))=? OR "
                           "EXISTS(SELECT 1 FROM document_facts df WHERE df.document_id=d.id AND lower(df.lot)=?))")
            args.extend([lot_val, lot_val])
        has_text = params.get("has_text")
        if has_text == "pdf":
            clauses.append("EXISTS(SELECT 1 FROM pdf_pages pp WHERE pp.document_id=d.id)")
        elif has_text == "cad":
            clauses.append("EXISTS(SELECT 1 FROM cad_reports cr WHERE cr.document_id=d.id)")
        elif has_text == "1":
            clauses.append("(EXISTS(SELECT 1 FROM pdf_pages pp WHERE pp.document_id=d.id) "
                           "OR EXISTS(SELECT 1 FROM cad_reports cr WHERE cr.document_id=d.id))")
        if params.get("source_id"):
            clauses.append("sf.source_id=?")
            args.append(positive(params["source_id"], "source"))
        drawings = params.get("drawings") == "1"
        if drawings:
            clauses.append("v.format='CAD' AND lower(substr(v.filename,length(v.filename)-3,4)) IN ('.dwg','.dxf')")
            clauses.append("coalesce(sf.missing,0)=0 AND coalesce(src.state,'') NOT IN ('disabled','error','offline')")
        pdf_state = params.get("pdf_state")
        if pdf_state:
            if pdf_state == "unprocessed":
                clauses.append("v.format='PDF' AND NOT EXISTS(SELECT 1 FROM pdf_jobs j WHERE j.document_id=d.id)")
            elif pdf_state in ("queued", "running", "partial", "ready", "failed", "empty"):
                clauses.append("d.id IN (SELECT document_id FROM pdf_jobs WHERE state=?)")
                args.append(pdf_state)
            else:
                raise AppError("Unknown PDF status.")
        coverage = params.get("coverage")
        if coverage in ("unassigned", "unclassified", "missing"):
            clauses.append("coalesce(src.state,'')<>'disabled'")
            clauses.append("sf.missing=1" if coverage == "missing" else "coalesce(sf.missing,0)=0")
            if coverage == "unassigned":
                clauses.append("d.property_id IS NULL")
            if coverage == "unclassified":
                clauses.append("d.category='Other'")
        if params.get("missing") == "1":
            clauses.append("sf.missing=1")
        if params.get("starred") == "1":
            clauses.append("d.starred=1")
        if params.get("property_id") == "none":
            clauses.append("d.property_id IS NULL")
        elif params.get("property_id"):
            clauses.append("d.property_id=?")
            args.append(positive(params["property_id"], "property"))
        for key, operator in (("from", ">="), ("to", "<="), ("date_from", ">="), ("date_to", "<=")):
            if params.get(key):
                clauses.append(f"d.doc_date<>'' AND d.doc_date{operator}?")
                args.append(params[key])
        order = {"name": "d.title COLLATE NOCASE ASC", "date": "d.doc_date DESC",
                 "property": "p.address IS NULL, p.address COLLATE NOCASE",
                 "oldest": "d.created_at ASC"}.get(params.get("sort"), "d.updated_at DESC")
        with self.connection() as conn:
            # Skip the per-document current-version and property joins for counts
            # whenever filters only touch document metadata or the full-text index.
            need_files = drawings or pdf_state == "unprocessed" or any(params.get(key) for key in ("format", "storage", "source_id", "missing", "coverage", "subdivision", "lot", "has_text"))
            if terms:
                clause, search_args = search_filter(conn, params["q"], documents=True)
                clauses.append(clause)
                args.extend(search_args)
            result = paged(conn, params, DOC_COLUMNS, DOC_JOIN, clauses, args, order + ", d.id DESC",
                           count_source=None if need_files else "FROM documents d", export=export)
            if terms and export is None:
                from pdf_index import attach_hits
                attach_hits(conn, result["items"], params["q"])
            return result

    def _metadata(self, conn, meta, old=None, filename=""):
        defaults = old or {"title": Path(filename).stem, "category": infer_category(filename)}
        values = {k: clean(meta.get(k, defaults.get(k, "")), limit) for k, limit in DOC_FIELDS.items()}
        values["title"] = values["title"] or defaults["title"]
        values["category"] = values["category"] or infer_category(filename)
        if values["category"] not in CATEGORIES:
            raise AppError("Choose a document type from the list.")
        if values["doc_date"]:
            try:
                values["doc_date"] = dt.date.fromisoformat(values["doc_date"]).isoformat()
            except ValueError as exc:
                raise AppError("Enter a valid document date.") from exc
        prop_id = meta.get("property_id", defaults.get("property_id"))
        if prop_id not in (None, ""):
            prop_id = positive(prop_id, "property")
            if not conn.execute("SELECT 1 FROM properties WHERE id=?", (prop_id,)).fetchone():
                raise AppError("Property not found.", 404)
        values["property_id"] = prop_id or None
        return values

    def _insert(self, conn, meta, filename, now):
        fields = self._metadata(conn, meta, filename=filename)
        if fields["property_id"] and fields["project_number"]:
            from matching import invalidate
            invalidate(conn)
        return conn.execute("""INSERT INTO documents
              (title,project_number,category,tags,notes,doc_date,property_id,created_at,updated_at)
              VALUES (?,?,?,?,?,?,?,?,?)""", (*fields.values(), now, now)).lastrowid

    def update_document(self, doc_id, meta):
        with self.connection(write=True) as conn:
            old = self._document(conn, doc_id)
            if "starred" in meta:
                if not isinstance(meta["starred"], bool):
                    raise AppError("Invalid star setting.")
                conn.execute("UPDATE documents SET starred=? WHERE id=?", (meta["starred"], doc_id))
            if meta.keys() - {"starred"}:
                from organization import MANUAL
                fields = self._metadata(conn, meta, old, old["filename"])
                explicit = sum(bit for key, bit in MANUAL.items()
                               if key in meta and meta[key] != old[key])
                if explicit:
                    if not old["detected"]:
                        from organization import inspect_path, save_facts
                        path = Path(old["source_path"]) if old["source_path"] else None
                        save_facts(conn, doc_id, inspect_path(old["filename"], path), sum(MANUAL.values()))
                    conn.execute("UPDATE document_facts SET manual=manual | ? WHERE document_id=?",
                                 (explicit, doc_id))
                assignments = ", ".join(f"{k}=?" for k in fields)
                edited = timestamp()
                conn.execute(f"UPDATE documents SET {assignments}, updated_at=? WHERE id=?",
                             (*fields.values(), edited, doc_id))
                if old["property_id"] != fields["property_id"]:
                    from matching import record_link
                    record_link(conn, doc_id, old["property_id"], fields["property_id"],
                                fields["project_number"], "Document edit", edited)
                if old["project_number"] != fields["project_number"] or old["property_id"] != fields["property_id"]:
                    from matching import invalidate
                    invalidate(conn)
                    conn.execute("DELETE FROM match_candidates WHERE document_id=? AND decision='pending'", (doc_id,))
                if old["property_id"] and old["project_number"] and (
                        old["project_number"] != fields["project_number"] or
                        old["property_id"] != fields["property_id"]):
                    # Remove pending suggestions that relied on a moved or corrected job code.
                    conn.execute("""DELETE FROM match_candidates WHERE property_id=? AND decision='pending'
                                  AND reason LIKE ?""", (old["property_id"], "%Project " + old["project_number"] + "%"))
                if "revision" in meta:
                    conn.execute("UPDATE versions SET revision=? WHERE id=?",
                                 (clean(meta["revision"], 80), old["version_id"]))
                self._index(conn, doc_id)
            return self._document(conn, doc_id)

    def add_document(self, stream, size, filename, meta):
        return self._upload(None, stream, size, filename, meta)

    def add_revision(self, doc_id, stream, size, filename, revision):
        return self._upload(doc_id, stream, size, filename, {"revision": revision})

    def _upload(self, doc_id, stream, size, filename, meta):
        filename = validate_filename(filename)
        from organization import inspect_path, save_facts, MANUAL
        facts = inspect_path(filename)
        revision = clean(meta.get("revision", ""), 80) or facts["revision"]
        if not 0 < size <= MAX_UPLOAD:
            raise AppError("Choose a nonempty file up to 4 GiB.", 413)
        # Write to an unguessable, extensionless location before taking a database lock.
        target = self.files / uuid.uuid4().hex
        digest = hashlib.sha256()
        remaining = size
        created = False
        try:
            with target.open("xb") as output:
                created = True
                while remaining > 0:
                    chunk = stream.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        raise AppError("The upload ended early. Please retry.")
                    output.write(chunk)
                    digest.update(chunk)
                    remaining -= len(chunk)
                output.flush()
                os.fsync(output.fileno())

            with self.connection(write=True) as conn:
                now = timestamp()
                if doc_id is None:
                    meta = dict(meta)
                    for key in ("category", "project_number"):
                        if not meta.get(key):
                            meta[key] = facts[key]
                    doc_id = self._insert(conn, meta, filename, now)
                else:
                    if self._document(conn, doc_id)["storage"] == "link":
                        raise AppError("Linked files are read-only. Rescan their source folder instead.")
                    conn.execute("UPDATE documents SET updated_at=? WHERE id=?", (now, doc_id))
                duplicate = conn.execute("""SELECT d.title FROM versions v JOIN documents d ON d.id=v.document_id
                    WHERE v.sha256=? AND d.property_id IS (SELECT property_id FROM documents WHERE id=?)""",
                    (digest.hexdigest(), doc_id)).fetchone()
                if duplicate:
                    raise AppError(f'Identical file already stored under “{duplicate["title"]}”.', 409)
                from pdf_index import discard, enqueue_changes
                discard(conn, doc_id)
                conn.execute("DELETE FROM cad_reports WHERE document_id=?", (doc_id,))
                version = conn.execute("""INSERT INTO versions
                    (document_id,filename,format,revision,storage,location,size,sha256,added_at)
                    VALUES (?,?,?,?,'copy',?,?,?,?)""",
                    (doc_id, filename, file_format(filename), revision, target.name, size, digest.hexdigest(), now))
                if file_format(filename) == "PDF":
                    enqueue_changes(conn, 0, [(doc_id, version.lastrowid)])
                save_facts(conn, doc_id, facts, sum(MANUAL.values()))
                self._index(conn, doc_id)
                result = self._document(conn, doc_id)
        except BaseException:
            if created:
                target.unlink(missing_ok=True)
            raise
        return result

    def catalog_reference(self, path, property_id=None):
        """Keep a single live reference for each canonical source path."""
        with self.connection(write=True) as conn:
            return self._link(conn, path, property_id)

    @contextmanager
    def catalog_batch(self):
        """Amortize database setup and commits over bounded groups during folder imports."""
        with self.connection(write=True) as conn:
            def link(path, property_id=None):
                return self._link(conn, path, property_id)
            yield link

    def _link(self, conn, path, property_id):
        original = Path(path).absolute()
        path = original.resolve(strict=True)
        if path != original:
            raise AppError("Source paths with symlinks or junctions cannot be indexed.")
        info = path.stat()
        return self.index_file(conn, path, info, property_id)[0]

    def index_file(self, conn, path, info, property_id=None, *, facts=None):
        """Apply scanner metadata from a checked directory. Never read the file payload."""
        if self.data_dir in path.parents or not stat.S_ISREG(info.st_mode):
            raise AppError("Select a regular file outside the library's data directory.")
        from organization import inspect_path, save_facts, refresh_facts, MANUAL
        registered = facts is not None
        if facts is None:
            facts = inspect_path(path.name, path)
        key = os.path.normcase(str(path))
        row = conn.execute("SELECT * FROM versions WHERE source_key=?", (key,)).fetchone()
        now = timestamp()
        if row:
            # A one-time import must not undo the registered source's folder rules.
            if registered:
                manual = refresh_facts(self, conn, row["document_id"], row["id"], facts)
                if manual & MANUAL["project_number"]:
                    facts["manual_project"] = conn.execute("SELECT project_number FROM documents WHERE id=?",
                                                            (row["document_id"],)).fetchone()[0]
            if (row["size"], row["mtime_ns"]) == (info.st_size, info.st_mtime_ns):
                return "unchanged", row["id"], row["document_id"]
            conn.execute("UPDATE versions SET size=?,mtime_ns=? WHERE id=?",
                         (info.st_size, info.st_mtime_ns, row["id"]))
            conn.execute("UPDATE documents SET updated_at=? WHERE id=?", (now, row["document_id"]))
            if row["format"] == "CAD":
                if conn.execute("DELETE FROM cad_reports WHERE document_id=?", (row["document_id"],)).rowcount:
                    self._index(conn, row["document_id"], include_pdf=False)
            if row["format"] == "PDF":
                from pdf_index import discard
                if discard(conn, row["document_id"]):
                    self._index(conn, row["document_id"], include_pdf=False)
            return "updated", row["id"], row["document_id"]
        filename = validate_filename(path.name)
        doc_id = self._insert(conn, {"property_id": property_id, "category": facts["category"],
                                     "project_number": facts["project_number"]}, filename, now)
        version = conn.execute("""INSERT INTO versions
             (document_id,filename,format,revision,storage,location,source_key,mtime_ns,size,added_at)
             VALUES (?,?,?,?,'link',?,?,?,?,?)""",
             (doc_id, filename, file_format(filename), facts["revision"], str(path), key,
              info.st_mtime_ns, info.st_size, now))
        save_facts(conn, doc_id, facts)
        self._index(conn, doc_id, include_pdf=False)
        return "created", version.lastrowid, doc_id

    def open_version(self, version_id):
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM versions WHERE id=?", (version_id,)).fetchone()
        if not row:
            raise AppError("File not found.", 404)
        linked = row["storage"] == "link"
        path = Path(row["location"]) if linked else self.files / row["location"]
        try:
            if path.resolve(strict=True) != path or (not linked and path.parent != self.files):
                raise AppError("The file location has changed.", 409)
            file = path.open("rb")
            try:
                info = os.fstat(file.fileno())
                if info.st_size != row["size"] or (linked and info.st_mtime_ns != row["mtime_ns"]):
                    raise AppError("The file has changed. " + ("Rescan its folder." if linked else
                                   "Check the library backup."), 409)
            except BaseException:
                file.close()
                raise
        except OSError as exc:
            raise AppError("The original file is unavailable. Check the source drive and path."
                           if linked else "Stored copy unavailable. Check the library backup.", 404) from exc
        return file, dict(row)
