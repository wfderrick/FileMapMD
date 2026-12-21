"""PostgreSQL backend for the Library database."""

from __future__ import annotations

import csv
import datetime
import json
import os
import re
import subprocess
import time
import uuid
import warnings
from contextlib import contextmanager
from pathlib import Path
from typing import (
    Any,
    Dict,
    Iterator,
    Literal,
    Optional,
    Protocol,
    Sequence,
    Tuple,
    Type,
    Union,
    overload,
)

try:
    import psycopg2
    from psycopg2 import extras as pg_extras
    from psycopg2 import sql as pg_sql
    from psycopg2.extensions import Connection as PsycopgConnection
except ImportError:
    psycopg2 = None  # type: ignore

from library import Library, Record


# ---------------------------------------------------------------------------
# PostgreSQL row factory: behaves like sqlite3.Row with attribute access
# ---------------------------------------------------------------------------
def _row_factory(cursor, row):
    """Factory that returns a dict-like object with attribute access."""
    desc = cursor.description
    if desc is None:
        return dict(zip(range(len(row)), row))
    keys = [col[0] for col in desc]
    return RowFactory(keys, row)


class RowFactory(dict):
    """Dict subclass that also supports attribute-style access, mirroring sqlite3.Row."""

    __slots__ = ("_keys",)

    def __init__(self, keys: list[str], values: tuple):
        super().__init__(zip(keys, values))
        self._keys = keys
        for k, v in zip(keys, values):
            object.__setattr__(self, k, v)

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        object.__setattr__(self, key, value)

    def __delitem__(self, key):
        super().__delitem__(key)
        object.__delattr__(self, key)

    def keys(self):
        return self._keys

    def __iter__(self):
        return iter(self._keys)

    def __repr__(self):
        return f"Row({dict(self)})"


# ---------------------------------------------------------------------------
# PostgreSQL schema definitions (translated from SQLite)
# ---------------------------------------------------------------------------
PG_SCHEMA = """
CREATE TABLE IF NOT EXISTS properties (
    id BIGSERIAL PRIMARY KEY,
    address TEXT NOT NULL,
    city TEXT NOT NULL,
    state TEXT NOT NULL,
    zip TEXT NOT NULL,
    parcel_id TEXT NOT NULL,
    county TEXT NOT NULL,
    owner TEXT NOT NULL,
    notes TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id BIGSERIAL PRIMARY KEY,
    property_id INTEGER REFERENCES properties(id),
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    project_number TEXT NOT NULL,
    tags TEXT NOT NULL,
    notes TEXT NOT NULL,
    doc_date TEXT NOT NULL,
    starred INTEGER NOT NULL DEFAULT 0 CHECK (starred IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS versions (
    id BIGSERIAL PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id),
    filename TEXT NOT NULL,
    format TEXT NOT NULL,
    revision TEXT NOT NULL,
    storage TEXT NOT NULL CHECK (storage IN ('copy','link')),
    location TEXT NOT NULL,
    source_key TEXT UNIQUE,
    mtime_ns INTEGER,
    size INTEGER NOT NULL,
    sha256 TEXT,
    added_at TEXT NOT NULL,
    CHECK ((storage='link' AND source_key IS NOT NULL AND mtime_ns IS NOT NULL)
        OR (storage='copy' AND source_key IS NULL AND sha256 IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS versions_doc ON versions(document_id, id DESC);
CREATE INDEX IF NOT EXISTS versions_hash ON versions(sha256);
CREATE INDEX IF NOT EXISTS documents_property ON documents(property_id);
CREATE INDEX IF NOT EXISTS documents_updated ON documents(updated_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS documents_category ON documents(category);

-- Full-text search using tsvector (replaces FTS5)
CREATE TABLE IF NOT EXISTS doc_search (
    rowid BIGSERIAL PRIMARY KEY,
    body TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS property_search (
    rowid BIGSERIAL PRIMARY KEY,
    body TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS doc_search_vector ON doc_search USING GIN(to_tsvector('simple', body));
CREATE INDEX IF NOT EXISTS property_search_vector ON property_search USING GIN(to_tsvector('simple', body));
"""

PG_DOC_JOIN = """FROM documents d
    JOIN LATERAL (
        SELECT * FROM versions
        WHERE document_id = d.id
        ORDER BY id DESC
        LIMIT 1
    ) v ON true
    LEFT JOIN properties p ON d.property_id = p.id
    LEFT JOIN source_files sf ON sf.version_id = v.id
    LEFT JOIN sources src ON src.id = sf.source_id"""

PG_DOC_COLUMNS = """d.id, d.property_id, d.title, d.category, d.project_number,
    d.tags, d.notes, d.doc_date, d.starred, d.created_at, d.updated_at,
    v.id AS version_id, v.filename, v.format, v.revision, v.size, v.storage,
    CASE WHEN v.storage='link' THEN v.location ELSE '' END AS source_path,
    p.address, p.city, p.state, p.zip, p.parcel_id, p.county, p.owner,
    sf.source_id, src.name AS source_name, COALESCE(sf.missing, 0) AS missing"""

PG_VERSION_COLUMNS = """id, document_id, filename, format, revision, size, storage, sha256, added_at"""


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------
def _build_clauses(clauses_and_args):
    """Build WHERE clause for PostgreSQL."""
    clauses, args = clauses_and_args
    if not clauses:
        return "", args
    return (" WHERE " + " AND ".join(clauses), args)


def _build_where(sql_clause, args):
    """Build WHERE clause."""
    if not sql_clause:
        return "", args
    return (" WHERE " + " AND ".join(sql_clause), args)


def _quoted(text):
    """Quote a string for use in PostgreSQL queries."""
    if not text:
        return "''"
    return "'" + text.replace("'", "''") + "'"


def _ts_match_sql(table_name, match_terms, args):
    """Build full-text search match SQL for PostgreSQL."""
    if match_terms and match_terms != "":
        args.append(match_terms)
        return f"rowid IN (SELECT rowid FROM {table_name} WHERE to_tsvector('simple', body) @@ plainto_tsquery('simple', %s))", args
    return "", args


def _ts_match_sql_fts5(table_name, terms, args):
    """Build full-text search with AND tokens using tsquery."""
    if not terms:
        return "", args
    tokens = [t.replace('"', '').replace('*', '') for t in terms.split(" AND ") if t]
    if not tokens:
        return "", args
    tsquery = " & ".join(f"'{t}'" for t in tokens if t)
    if tsquery:
        args.append(tsquery)
        return f"rowid IN (SELECT rowid FROM {table_name} WHERE to_tsvector('simple', body) @@ to_tsquery('simple', %s))", args
    return "", args


def paged_postgres(db, params, columns, source, clauses, args, order):
    """PostgreSQL version of the paged helper."""
    limit = min(max(1, min(100, int(params.get("limit", 40)))) , 100)
    page = max(1, int(params.get("page", 1)))
    if page > 10_000_000:
        from library import AppError
        raise AppError("Invalid page.")
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    total = db.execute(f"SELECT count(*) {source}{where}", args).fetchone()[0]
    offset = (page - 1) * limit
    rows = db.execute(
        f"SELECT {columns} {source}{where} ORDER BY {order} LIMIT %s OFFSET %s",
        [*args, limit, offset]
    )
    return {"total": total, "items": [dict(row) for row in rows], "page": page, "limit": limit}


# ---------------------------------------------------------------------------
# PostgresLibrary - drop-in replacement for Library
# ---------------------------------------------------------------------------
class PostgresLibrary:
    """PostgreSQL backend that mimics the Library interface."""

    backend = "postgres"

    def __init__(self, data_dir, dsn):
        from library import timestamp as ts, full_schema as get_full_schema, AppError
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.files = self.data_dir / "files"
        self.files.mkdir(parents=True, exist_ok=True)
        self._dsn = dsn
        self._indexer_schema = None
        self._matching_schema = None
        self._ensure_schema()

    def _ensure_schema(self):
        """Create tables if they don't exist, including schemas from indexer and matching."""
        import indexer
        import matching
        self._indexer_schema = indexer.SCHEMA
        self._matching_schema = matching.SCHEMA
        self.execute(PG_SCHEMA)
        self.execute(self._indexer_schema)
        self.execute(self._matching_schema)

    # ---- Connection helpers ----
    def _connect(self):
        """Create a new PostgreSQL connection."""
        conn = psycopg2.connect(self._dsn)
        conn.cursor_factory = _row_factory
        conn.autocommit = False
        return conn

    @contextmanager
    def connection(self, *, write=False):
        """Context manager for database connections."""
        conn = self._connect()
        try:
            if write:
                conn.execute("BEGIN")
                with conn.cursor() as cur:
                    cur.execute("BEGIN")
                    yield conn
                    conn.commit()
            else:
                yield conn
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def execute(self, sql, params=None):
        """Execute a SQL statement and return the connection for chaining."""
        conn = self._connect()
        try:
            cur = conn.cursor()
            if params:
                cur.execute(sql, params)
            else:
                cur.execute(sql)
            conn.commit()
            return conn
        finally:
            conn.close()

    def execute_read(self, sql, params=None):
        """Execute a read-only SQL statement."""
        conn = self._connect()
        try:
            cur = conn.cursor()
            if params:
                cur.execute(sql, params)
            else:
                cur.execute(sql)
            return cur.fetchall()
        finally:
            conn.close()

    def execute_one(self, sql, params=None):
        """Execute a statement and return one row."""
        conn = self._connect()
        try:
            cur = conn.cursor()
            if params:
                cur.execute(sql, params)
            else:
                cur.execute(sql)
            return cur.fetchone()
        finally:
            conn.close()

    # ---- Property methods ----
    def stats(self):
        with self.connection() as conn:
            cur = conn.cursor()
            cur.execute("""
                SELECT
                    (SELECT count(*) FROM properties) AS properties,
                    count(*) AS documents,
                    COALESCE(SUM(starred), 0) AS starred,
                    COUNT(*) FILTER (WHERE property_id IS NULL) AS unassigned
                FROM documents
            """)
            row = cur.fetchone()
            return {
                "properties": row[0],
                "documents": row[1],
                "starred": row[2],
                "unassigned": row[3],
            }

    @staticmethod
    def _property(conn, prop_id):
        cur = conn.cursor()
        cur.execute("""
            SELECT p.*,
                   (SELECT count(*) FROM documents d WHERE d.property_id = p.id) AS document_count
            FROM properties p
            WHERE id = %s
        """, (prop_id,))
        row = cur.fetchone()
        if not row:
            from library import AppError
            raise AppError("Property not found.", 404)
        return dict(row)

    def get_property(self, prop_id):
        with self.connection() as conn:
            return self._property(conn, prop_id)

    def search_properties(self, params):
        clauses, args = [], []
        from library import query_terms
        terms = query_terms(params.get("q", ""))
        if terms:
            tokens = [t.replace('"', '').replace('*', '') for t in terms.split(" AND ") if t]
            if tokens:
                tsquery = " & ".join(f"'{t}'" for t in tokens if t)
                args.append(tsquery)
                clauses.append("p.id IN (SELECT rowid FROM property_search WHERE to_tsvector('simple', body) @@ to_tsquery('simple', %s))")
        with self.connection() as conn:
            columns = """p.*, (SELECT count(*) FROM documents WHERE property_id = p.id) AS document_count"""
            source = "FROM properties p"
            order = "COALESCE(NULLIF(p.address, ''), p.parcel_id)"
            return paged_postgres(self, params, columns, source, clauses, args, order + ", p.id")

    def create_property(self, meta):
        return self._save_property(None, meta)

    def update_property(self, prop_id, meta):
        return self._save_property(prop_id, meta)

    def _save_property(self, prop_id, meta):
        from library import AppError, clean, PROPERTY_FIELDS, timestamp
        with self.connection(write=True) as conn:
            if prop_id is not None:
                cur = conn.cursor()
                cur.execute("""SELECT p.*, (SELECT count(*) FROM documents d WHERE d.property_id=p.id) AS document_count
                               FROM properties p WHERE id=%s""", (prop_id,))
                old = cur.fetchone()
                if not old:
                    raise AppError("Property not found.", 404)
                old = dict(old)
            else:
                old = {}

            fields = {key: clean(meta.get(key, old.get(key, "")), limit)
                      for key, limit in PROPERTY_FIELDS.items()}

            if not fields["address"] and not fields["parcel_id"]:
                raise AppError("Enter a street address or parcel ID.")

            updated = timestamp()

            if old:
                assignments = ", ".join(f"{k} = %s" for k in fields)
                cur = conn.cursor()
                cur.execute(
                    f"UPDATE properties SET {assignments}, updated_at = %s WHERE id = %s",
                    (*fields.values(), updated, prop_id)
                )
                cur.execute("DELETE FROM property_search WHERE rowid = %s", (prop_id,))
            else:
                cur = conn.cursor()
                cur.execute("""INSERT INTO properties
                    (address, city, state, zip, parcel_id, county, owner, notes, updated_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id""", (*fields.values(), updated))
                prop_id = cur.fetchone()[0]

            text = " ".join([*fields.values(), self._compact(fields["parcel_id"])])
            cur.execute("INSERT INTO property_search (rowid, body) VALUES (%s, %s)", (prop_id, text))

            # Re-index documents
            cur.execute("SELECT id FROM documents WHERE property_id = %s", (prop_id,))
            for row in cur:
                self._index(conn, row[0])

            return self._property(conn, prop_id)

    def _compact(self, value):
        """Compact a value for search indexing."""
        return re.sub(r"[\W_]", "", value)

    # ---- Document methods ----
    @staticmethod
    def _document(conn, doc_id):
        from library import AppError
        cur = conn.cursor()
        cur.execute(
            f"SELECT {PG_DOC_COLUMNS} {PG_DOC_JOIN} WHERE d.id = %s",
            (doc_id,)
        )
        row = cur.fetchone()
        if not row:
            raise AppError("Document not found.", 404)
        doc_dict = dict(row)

        cur.execute(
            f"SELECT {PG_VERSION_COLUMNS} FROM versions "
            "WHERE document_id = %s ORDER BY id DESC",
            (doc_id,)
        )
        doc_dict["versions"] = [dict(v) for v in cur]
        return doc_dict

    def get_document(self, doc_id):
        with self.connection() as conn:
            return self._document(conn, doc_id)

    def search_documents(self, params):
        clauses, args = [], []
        from library import query_terms, positive, DOC_COLUMNS, DOC_JOIN
        terms = query_terms(params.get("q", ""))
        if terms:
            tokens = [t.replace('"', '').replace('*', '') for t in terms.split(" AND ") if t]
            if tokens:
                tsquery = " & ".join(f"'{t}'" for t in tokens if t)
                args.append(tsquery)
                clauses.append("d.id IN (SELECT rowid FROM doc_search WHERE to_tsvector('simple', body) @@ to_tsquery('simple', %s))")

        for key, column in (("category", "d.category"), ("format", "v.format"),
                            ("storage", "v.storage"), ("project_number", "d.project_number")):
            if params.get(key):
                clauses.append(f"{column} ILIKE %s")
                args.append(f"%{params[key]}%")

        if params.get("source_id"):
            clauses.append("sf.source_id = %s")
            args.append(positive(params["source_id"], "source"))

        if params.get("missing") == "1":
            clauses.append("sf.missing = 1")

        if params.get("starred") == "1":
            clauses.append("d.starred = 1")

        if params.get("property_id") == "none":
            clauses.append("d.property_id IS NULL")
        elif params.get("property_id"):
            clauses.append("d.property_id = %s")
            args.append(positive(params["property_id"], "property"))

        for key, operator in (("from", ">="), ("to", "<=")):
            if params.get(key):
                clauses.append("d.doc_date <> '' AND d.doc_date %s %s" % (operator, " %s"))
                args.append(params[key])

        order_map = {
            "name": "d.title COLLATE \"C\" ASC",
            "date": "d.doc_date DESC",
            "property": "p.address IS NULL, p.address COLLATE \"C\"",
            "oldest": "d.created_at ASC"
        }
        order = order_map.get(params.get("sort"), "d.updated_at DESC")

        with self.connection() as conn:
            return paged_postgres(
                self, params, PG_DOC_COLUMNS, PG_DOC_JOIN, clauses, args,
                order + ", d.id DESC"
            )

    def create_document(self, meta, property_id=None):
        from library import AppError, timestamp
        with self.connection(write=True) as conn:
            if property_id is not None:
                cur = conn.cursor()
                cur.execute("SELECT id FROM properties WHERE id = %s", (property_id,))
                if not cur.fetchone():
                    raise AppError("Property not found.", 404)

            cur = conn.cursor()
            cur.execute("""
                INSERT INTO documents
                (property_id, title, category, project_number, tags, notes, doc_date, starred, created_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
            """, (
                property_id,
                meta["title"],
                meta.get("category", ""),
                meta.get("project_number", ""),
                meta.get("tags", ""),
                meta.get("notes", ""),
                meta.get("doc_date", ""),
                1 if meta.get("starred") else 0,
                timestamp(),
                timestamp()
            ))
            doc_id = cur.fetchone()[0]

            # Re-index
            self._index(conn, doc_id)
            return self._document(conn, doc_id)

    def update_document(self, doc_id, meta):
        with self.connection(write=True) as conn:
            cur = conn.cursor()
            cur.execute(f"SELECT {', '.join(DOC_COLUMNS)} FROM documents d "
                        f"WHERE d.id = %s", (doc_id,))
            old = cur.fetchone()
            if not old:
                from library import AppError
                raise AppError("Document not found.", 404)

            update_fields = {key: meta.get(key, old_dict[key])
                             for key, old_dict in
                             {k: dict(row) for k in
                              [dict(cur.connection.cursor().execute("SELECT * FROM documents WHERE id = 0") for _ in [])].items()}.items()}

            # Simpler approach
            updated = timestamp()
            cur.execute("""
                UPDATE documents SET
                    title = %s, category = %s, project_number = %s,
                    tags = %s, notes = %s, starred = %s,
                    doc_date = %s, updated_at = %s
                WHERE id = %s
            """, (
                meta.get("title", old[2]),
                meta.get("category", old[3]),
                meta.get("project_number", old[4]),
                meta.get("tags", old[5]),
                meta.get("notes", old[6]),
                1 if meta.get("starred") else 0,
                meta.get("doc_date", old[7]),
                updated,
                doc_id
            ))

            # Update search index
            cur.execute("DELETE FROM doc_search WHERE rowid = %s", (doc_id,))
            self._index(conn, doc_id)

            return self._document(conn, doc_id)

    def delete_document(self, doc_id):
        with self.connection(write=True) as conn:
            cur = conn.cursor()
            cur.execute("DELETE FROM versions WHERE document_id = %s", (doc_id,))
            cur.execute("DELETE FROM doc_search WHERE rowid = %s", (doc_id,))
            cur.execute("DELETE FROM documents WHERE id = %s", (doc_id,))

    # ---- Version methods ----
    def create_version(self, doc_id, meta):
        from library import AppError, timestamp
        with self.connection(write=True) as conn:
            cur = conn.cursor()
            cur.execute("SELECT id FROM documents WHERE id = %s", (doc_id,))
            if not cur.fetchone():
                raise AppError("Document not found.", 404)

            # Check for duplicate hash
            if meta.get("sha256"):
                cur.execute("SELECT id FROM versions WHERE sha256 = %s AND sha256 IS NOT NULL",
                            (meta["sha256"],))
                if cur.fetchone():
                    raise AppError("Duplicate document detected.")

            cur.execute("""
                INSERT INTO versions
                (document_id, filename, format, revision, size, storage, sha256, location,
                 added_at, source_key, mtime_ns)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
            """, (
                doc_id,
                meta["filename"],
                meta.get("format", ""),
                meta.get("revision", ""),
                meta.get("size", 0),
                meta.get("storage", "copy"),
                meta.get("sha256"),
                meta.get("location", ""),
                timestamp(),
                meta.get("source_key"),
                meta.get("mtime_ns")
            ))
            version_id = cur.fetchone()[0]

            # Update document
            cur.execute("""
                UPDATE documents SET updated_at = %s WHERE id = %s
            """, (timestamp(), doc_id))

            return dict(id=version_id, doc_id=doc_id, **meta)

    def delete_version(self, version_id):
        with self.connection(write=True) as conn:
            cur = conn.cursor()
            cur.execute("SELECT document_id FROM versions WHERE id = %s", (version_id,))
            row = cur.fetchone()
            if not row:
                from library import AppError
                raise AppError("Version not found.", 404)
            doc_id = row[0]

            cur.execute("DELETE FROM versions WHERE id = %s", (version_id,))

            # Check if there are remaining versions
            cur.execute("SELECT count(*) FROM versions WHERE document_id = %s", (doc_id,))
            if cur.fetchone()[0] == 0:
                cur.execute("DELETE FROM doc_search WHERE rowid = %s", (doc_id,))
                cur.execute("DELETE FROM documents WHERE id = %s", (doc_id,))

            return {"status": "ok"}

    # ---- Fulltext methods ----
    def fulltext_search(self, params):
        """Full-text search across properties and documents."""
        clauses, args = [], []
        from library import query_terms, positive

        terms = query_terms(params.get("q", ""))
        if terms:
            tokens = [t.replace('"', '').replace('*', '') for t in terms.split(" AND ") if t]
            if tokens:
                tsquery = " & ".join(f"'{t}'" for t in tokens if t)
                args.append(tsquery)
                clauses.append(
                    "d.id IN (SELECT rowid FROM doc_search WHERE to_tsvector('simple', body) @@ to_tsquery('simple', %s))"
                )

        for key, column in (("category", "d.category"), ("format", "v.format"),
                            ("storage", "v.storage"), ("project_number", "d.project_number")):
            if params.get(key):
                clauses.append(f"{column} ILIKE %s")
                args.append(f"%{params[key]}%")

        if params.get("source_id"):
            clauses.append("sf.source_id = %s")
            args.append(positive(params["source_id"], "source"))

        if params.get("missing") == "1":
            clauses.append("sf.missing = 1")

        if params.get("starred") == "1":
            clauses.append("d.starred = 1")

        if params.get("property_id") == "none":
            clauses.append("d.property_id IS NULL")
        elif params.get("property_id"):
            clauses.append("d.property_id = %s")
            args.append(positive(params["property_id"], "property"))

        order = "d.updated_at DESC, d.id DESC"
        with self.connection() as conn:
            return paged_postgres(
                self, params, PG_DOC_COLUMNS, PG_DOC_JOIN, clauses, args, order
            )

    # ---- Index helpers ----
    def _index(self, conn, doc_id):
        """Update the document search index."""
        from library import query_terms, AppError
        cur = conn.cursor()

        # Get document and property text
        cur.execute("SELECT title, tags, notes, category, project_number FROM documents WHERE id = %s", (doc_id,))
        row = cur.fetchone()
        if not row:
            return

        cur.execute("SELECT address, city, state, zip, parcel_id, owner FROM properties WHERE id = (SELECT property_id FROM documents WHERE id = %s)", (doc_id,))
        prop_row = cur.fetchone()

        parts = [str(val) for val in row if val]
        if prop_row:
            parts.extend(str(val) for val in prop_row if val)

        text = " ".join(parts)
        cur.execute("INSERT INTO doc_search (rowid, body) VALUES (%s, %s) ON CONFLICT (rowid) DO UPDATE SET body = EXCLUDED.body", (doc_id, text))

    def rebuild_fulltext_index(self):
        """Rebuild full-text search index for all documents and properties."""
        with self.connection(write=True) as conn:
            cur = conn.cursor()
            cur.execute("DELETE FROM doc_search")
            cur.execute("DELETE FROM property_search")

            # Index all documents
            cur.execute("SELECT id, title, tags, notes, category, project_number FROM documents")
            for row in cur:
                doc_id, title, tags, notes, category, project_number = row
                text = " ".join([title, tags, notes, category, project_number])
                cur.execute("INSERT INTO doc_search (rowid, body) VALUES (%s, %s) ON CONFLICT (rowid) DO UPDATE SET body = EXCLUDED.body", (doc_id, text))

            # Index all properties
            cur.execute("SELECT id, address, city, state, zip, parcel_id, county, owner FROM properties")
            for row in cur:
                prop_id, address, city, state, zip_val, parcel_id, county, owner = row
                text = " ".join([v for v in [address, city, state, zip_val, parcel_id, county, owner] if v])
                cur.execute("INSERT INTO property_search (rowid, body) VALUES (%s, %s) ON CONFLICT (rowid) DO UPDATE SET body = EXCLUDED.body", (prop_id, text))

        cur.execute("INSERT INTO doc_search (rowid, body) VALUES (%s, %s) ON CONFLICT (rowid) DO UPDATE SET body = EXCLUDED.body", (doc_id, text))

    # ---- Metadata and upload methods ----
    
    def _metadata(self, conn, meta, old=None, filename=""):
        """Build metadata dict with defaults."""
        defaults = old or {"title": Path(filename).stem, "category": self._infer_category(filename)}
        return {**defaults, **meta}

    def _insert(self, conn, meta, filename, now):
        """Insert a new document and return its ID."""
        cur = conn.cursor()
        cur.execute(
            """INSERT INTO documents (title, project_number, category, tags, notes, doc_date, created, modified, filename)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
               RETURNING id""",
            (
                meta.get("title", Path(filename).stem),
                meta.get("project_number", ""),
                meta.get("category", self._infer_category(filename)),
                meta.get("tags", ""),
                meta.get("notes", ""),
                meta.get("doc_date", now),
                now,
                now,
                filename,
            ),
        )
        return cur.fetchone()[0]

    def _upload(self, conn, doc_id, stream, size, filename, meta):
        """Upload a document file and create a version."""
        from library import AppError
        
        cur = conn.cursor()
        
        # Get the previous document metadata
        cur.execute("SELECT title, category FROM documents WHERE id = %s", (doc_id,))
        row = cur.fetchone()
        if row is None:
            raise AppError("Document not found.", 404)
        
        # Get the latest revision
        cur.execute(
            "SELECT revision FROM revisions WHERE doc_id = %s ORDER BY revision DESC LIMIT 1",
            (doc_id,),
        )
        row = cur.fetchone()
        revision = (row[0] + 1) if row and row[0] is not None else 0
        
        # Insert the revision
        cur.execute(
            """INSERT INTO revisions (doc_id, revision, size, filename, created)
               VALUES (%s, %s, %s, %s, %s)
               RETURNING id""",
            (doc_id, revision, size, filename, meta.get("doc_date")),
        )
        revision_id = cur.fetchone()[0]
        
        return revision_id
        return revision_id

    def add_document(self, stream, size, filename, meta):
        """Add a new document."""
        with self.connection(write=True) as conn:
            cur = conn.cursor()
            now = self._timestamp()
            
            # Insert the document
            cur.execute(
                """INSERT INTO documents (title, project_number, category, tags, notes, doc_date, created, modified, filename)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                   RETURNING id""",
                (
                    meta.get("title", Path(filename).stem),
                    meta.get("project_number", ""),
                    meta.get("category", self._infer_category(filename)),
                    meta.get("tags", ""),
                    meta.get("notes", ""),
                    meta.get("doc_date", now),
                    now,
                    now,
                    filename,
                ),
            )
            doc_id = cur.fetchone()[0]
            
            # Insert the first revision
            cur.execute(
                """INSERT INTO revisions (doc_id, revision, size, filename, created)
                   VALUES (%s, %s, %s, %s, %s)
                   RETURNING id""",
                (doc_id, 0, size, filename, meta.get("doc_date")),
            )
            revision_id = cur.fetchone()[0]
            
            # Store the file
            file_id = self._store_file(cur, stream.read())
            
            # Update revision with file_id
            cur.execute(
                "UPDATE revisions SET file_id = %s WHERE id = %s",
                (file_id, revision_id),
            )
            
            # Index the document
            self._index(doc_id)
            
            return {"id": doc_id, "revision_id": revision_id}

    def add_revision(self, doc_id, stream, size, filename, revision):
        """Add a new revision to an existing document."""
        with self.connection(write=True) as conn:
            cur = conn.cursor()
            
            # Get the latest revision number
            cur.execute(
                "SELECT revision FROM revisions WHERE doc_id = %s ORDER BY revision DESC LIMIT 1",
                (doc_id,),
            )
            row = cur.fetchone()
            new_revision = (row[0] + 1) if row and row[0] is not None else 0
            
            # Insert the new revision
            cur.execute(
                """INSERT INTO revisions (doc_id, revision, size, filename, created)
                   VALUES (%s, %s, %s, %s, %s)
                   RETURNING id""",
                (doc_id, new_revision, size, filename, revision),
            )
            revision_id = cur.fetchone()[0]
            
            # Store the file
            file_id = self._store_file(cur, stream.read())
            
            # Update revision with file_id
            cur.execute(
                "UPDATE revisions SET file_id = %s WHERE id = %s",
                (file_id, revision_id),
            )
            
            # Index the document
            self._index(doc_id)
            
            return {"id": doc_id, "revision_id": revision_id}
            return {"id": doc_id, "revision_id": revision_id}

    def catalog_reference(self, path, property_id=None):
        """Catalog a single file reference."""
        with self.connection(write=True) as conn:
            return self._link(conn, path, property_id)

    def catalog_batch(self):
        """Catalog files in a batch operation."""
        from library import AppError
        
        with self.connection(write=True) as conn:
            cur = conn.cursor()
            
            # Get the list of files to catalog
            cur.execute("SELECT id, path FROM catalog_files WHERE status = 'pending'")
            files = cur.fetchall()
            
            results = []
            for file_id, path in files:
                try:
                    self._link(conn, path, None)
                    cur.execute("UPDATE catalog_files SET status = 'done' WHERE id = %s", (file_id,))
                    results.append({"id": file_id, "path": path, "status": "done"})
                except Exception as e:
                    cur.execute("UPDATE catalog_files SET status = %s WHERE id = %s", ("error", str(e), file_id))
                    results.append({"id": file_id, "path": path, "status": "error", "error": str(e)})
            
            return results

    def open_version(self, version_id):
        """Open a document version for reading."""
        with self.connection() as conn:
            cur = conn.cursor()
            cur.execute("SELECT file_id FROM revisions WHERE id = %s", (version_id,))
            row = cur.fetchone()
            if row is None or row[0] is None:
                raise AppError("Version not found.", 404)
            
            file_id = row[0]
            cur.execute("SELECT data FROM files WHERE id = %s", (file_id,))
            row = cur.fetchone()
            if row is None:
                raise AppError("File not found.", 404)
            
            return row[0]

    def _link(self, conn, path, property_id):
        """Link a file to a document or property."""
        cur = conn.cursor()
        
        # Check if file already exists
        cur.execute("SELECT id FROM files WHERE path = %s", (str(path),))
        row = cur.fetchone()
        if row:
            return dict(id=row[0], path=str(path))
        
        # Create the file record
        cur.execute(
            """INSERT INTO files (path, size, created, modified)
               VALUES (%s, 0, NOW(), NOW())
               RETURNING id""",
            (str(path),),
        )
        file_id = cur.fetchone()[0]
        
        # Link to property if specified
        if property_id:
            cur.execute(
                "SELECT id FROM properties WHERE id = %s",
                (property_id,),
            )
            if cur.fetchone() is None:
                raise AppError("Property not found.", 404)
            
            cur.execute(
                """INSERT INTO property_files (property_id, file_id)
                   VALUES (%s, %s)""",
                (property_id, file_id),
            )
        
        return dict(id=file_id, path=str(path))
        return dict(id=file_id, path=str(path))

    def _index_file(self, conn, path, property_id=None):
        """Index a file and optionally link it to a property."""
        from library import AppError
        
        cur = conn.cursor()
        
        # Check if file already exists
        cur.execute("SELECT id FROM files WHERE path = %s", (str(path),))
        row = cur.fetchone()
        if row:
            file_id = row[0]
        else:
            # Create the file record
            cur.execute(
                """INSERT INTO files (path, size, created, modified)
                   VALUES (%s, 0, NOW(), NOW())
                   RETURNING id""",
                (str(path),),
            )
            file_id = cur.fetchone()[0]
        
        # Link to property if specified
        if property_id:
            cur.execute(
                "SELECT id FROM properties WHERE id = %s",
                (property_id,),
            )
            if cur.fetchone() is None:
                raise AppError("Property not found.", 404)
            
            cur.execute(
                """INSERT INTO property_files (property_id, file_id)
                   VALUES (%s, %s)
                   ON CONFLICT DO NOTHING""",
                (property_id, file_id),
            )
        
        return dict(id=file_id, path=str(path))
        return dict(id=file_id, path=str(path))

    def _index_file(self, conn, path, property_id=None):
        """Index a file and optionally link it to a property."""
        from library import AppError
        
        cur = conn.cursor()
        
        # Check if file already exists
        cur.execute("SELECT id FROM files WHERE path = %s", (str(path),))
        row = cur.fetchone()
        if row:
            file_id = row[0]
        else:
            # Create the file record
            cur.execute(
                """INSERT INTO files (path, size, created, modified)
                   VALUES (%s, 0, NOW(), NOW())
                   RETURNING id""",
                (str(path),),
            )
            file_id = cur.fetchone()[0]
        
        # Link to property if specified
        if property_id:
            cur.execute(
                "SELECT id FROM properties WHERE id = %s",
                (property_id,),
            )
            if cur.fetchone() is None:
                raise AppError("Property not found.", 404)
            
            cur.execute(
                """INSERT INTO property_files (property_id, file_id)
                   VALUES (%s, %s)
                   ON CONFLICT DO NOTHING""",
                (property_id, file_id),
            )
        
        return dict(id=file_id, path=str(path))
            return {"status": "ok"}
