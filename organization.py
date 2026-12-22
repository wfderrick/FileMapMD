"""Keep inferred filing information separate from operator corrections."""
from pathlib import Path, PureWindowsPath
import os

from library import paged, positive
from recognition import recognize

# Applied to old and new catalogs in the schema transaction.
ADDITIONS = {
    "subdivision_aliases": ("county_slug",),
    "properties": ("subdivision", "lot", "block", "section", "tax_map", "grid", "parcel_no"),
    "sources": ("layout", "project_prefix", "aliases"),
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS document_facts (
    document_id INTEGER PRIMARY KEY REFERENCES documents(id),
    subdivision TEXT NOT NULL DEFAULT '', lot TEXT NOT NULL DEFAULT '',
    block TEXT NOT NULL DEFAULT '', section TEXT NOT NULL DEFAULT '',
    project_number TEXT NOT NULL DEFAULT '', category TEXT NOT NULL DEFAULT '',
    revision TEXT NOT NULL DEFAULT '', family TEXT NOT NULL DEFAULT '',
    basename TEXT NOT NULL DEFAULT '', extension TEXT NOT NULL DEFAULT '',
    parent TEXT NOT NULL DEFAULT '', manual INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS documents_project ON documents(project_number,property_id);
"""
FIELDS = ("subdivision", "lot", "block", "section", "project_number", "category",
          "revision", "family", "basename", "extension", "parent")
MANUAL = {"project_number": 1, "category": 2, "revision": 4}


def location_text(fields):
    return " ".join(key.capitalize() + " " + fields[key]
                    for key in ("subdivision", "lot", "block", "section") if fields[key])


def inspect_path(filename, path=None, relative=None, rules=None):
    facts = recognize(str(relative or filename), rules)
    parent = ""
    if path is not None:
        parent = str(path.parent)
        if os.name == "nt" or isinstance(path, PureWindowsPath):
            parent = parent.casefold()
    facts.update(basename=filename.casefold(), extension=Path(filename).suffix[1:].casefold(), parent=parent)
    return facts


def save_facts(conn, doc_id, facts, manual=0):
    names = ", ".join(FIELDS)
    values = ", ".join("?" for key in FIELDS)
    changes = ", ".join(f"{key}=excluded.{key}" for key in FIELDS)
    conn.execute(f"""INSERT INTO document_facts(document_id, {names}, manual) VALUES(?, {values}, ?)
        ON CONFLICT(document_id) DO UPDATE SET {changes}, manual=excluded.manual""",
                 (doc_id, *(facts[key] for key in FIELDS), manual))


def refresh_facts(db, conn, doc_id, version_id, facts):
    """Apply new rules even on unchanged files, without rewriting an unchanged index."""
    old = conn.execute("SELECT * FROM document_facts WHERE document_id=?", (doc_id,)).fetchone()
    if old and all(old[key] == facts[key] for key in FIELDS):
        return old["manual"]
    row = conn.execute("""SELECT d.project_number,d.category,v.revision,d.property_id FROM documents d
                         JOIN versions v ON v.document_id=d.id WHERE d.id=? AND v.id=?""",
                       (doc_id, version_id)).fetchone()
    manual = old["manual"] if old else 0
    changes = {}
    for key, bit in MANUAL.items():
        # A legacy library lacks provenance. Keep populated fields conservatively.
        if not old and row[key] and not (key == "category" and row[key] == "Other"):
            manual |= bit
        if not (manual & bit) and row[key] != facts[key]:
            changes[key] = facts[key]
    if "revision" in changes:
        conn.execute("UPDATE versions SET revision=? WHERE id=?", (changes.pop("revision"), version_id))
    if changes:
        assignments = ", ".join(f"{key}=?" for key in changes)
        conn.execute(f"UPDATE documents SET {assignments} WHERE id=?", (*changes.values(), doc_id))
        if "project_number" in changes and row["property_id"]:
            from matching import invalidate
            invalidate(conn)
        if "project_number" in changes and row["property_id"] and row["project_number"]:
            conn.execute("""DELETE FROM match_candidates WHERE property_id=? AND decision='pending'
                            AND reason LIKE ?""", (row["property_id"], "%Project " + row["project_number"] + "%"))
    save_facts(conn, doc_id, facts, manual)
    db._index(conn, doc_id)
    return manual


def enrich(db, *, batch_size=100):
    """Fill legacy rows in restartable transactions. Never open original files."""
    last = count = 0
    while True:
        with db.connection(write=True) as conn:
            rows = list(conn.execute("""SELECT d.id, v.id AS vid,v.filename,v.storage,v.location,
                src.root,src.layout,src.project_prefix,src.aliases FROM documents d
                JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
                LEFT JOIN document_facts f ON f.document_id=d.id
                LEFT JOIN source_files sf ON sf.version_id=v.id
                LEFT JOIN sources src ON src.id=sf.source_id
                WHERE d.id>? AND f.document_id IS NULL ORDER BY d.id LIMIT ?""", (last, batch_size)))
            if not rows:
                return count
            for row in rows:
                last = row["id"]
                path = Path(row["location"]) if row["storage"] == "link" else None
                relative = rules = None
                if path and row["root"] and path.is_relative_to(row["root"]):
                    relative = path.relative_to(row["root"])
                    rules = {key: row[key] for key in ADDITIONS["sources"]}
                facts = inspect_path(row["filename"], path, relative, rules)
                refresh_facts(db, conn, last, row["vid"], facts)
                count += 1


def property_history(db, prop_id, params, *, export=None):
    prop_id = positive(prop_id, "property")
    with db.connection() as conn:
        db._property(conn, prop_id)
        stats = dict(conn.execute("""SELECT count(*) AS documents,
            count(DISTINCT nullif(d.project_number,'')) AS projects,
            count(*) FILTER (WHERE v.storage='link') AS linked,
            count(*) FILTER (WHERE v.format='CAD') AS cad
            FROM documents d JOIN versions v ON v.id=(
            SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
            WHERE d.property_id=?""", (prop_id,)).fetchone())
        history = paged(conn, params, """d.id, d.title, d.category, d.project_number, d.doc_date,
            v.id AS version_id, v.filename, v.format, v.storage, v.revision, v.added_at,
            src.name AS source_name, coalesce(sf.missing,0) AS missing""",
            """FROM documents d JOIN versions v ON v.document_id=d.id
            LEFT JOIN source_files sf ON sf.version_id=v.id LEFT JOIN sources src ON src.id=sf.source_id""",
            ["d.property_id=?"], [prop_id], "v.added_at DESC, v.id DESC", export=export)
        if export is not None:
            return history
        return {**history, "stats": stats}
