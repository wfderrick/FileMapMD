"""Read-only reports on current catalog entries. No source file access."""
from library import AppError, positive

SCHEMA = """
CREATE INDEX IF NOT EXISTS facts_basename ON document_facts(basename,document_id);
CREATE INDEX IF NOT EXISTS facts_family ON document_facts(family,extension,document_id);
"""

_SOURCE = """
    LEFT JOIN source_files sf ON sf.version_id=v.id
    LEFT JOIN sources src ON src.id=sf.source_id"""
_CURRENT = """
    JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
    """ + _SOURCE
_ENABLED = "coalesce(src.state,'')<>'disabled'"
_ACTIVE = _ENABLED + " AND coalesce(sf.missing,0)=0"
_COUNTS = ("total", "assigned", "unassigned", "classified", "other", "pending", "missing", "unprocessed")


def summary(db):
    """Count documents once. Missing files sit outside both coverage denominators."""
    zero = dict.fromkeys(_COUNTS, 0)
    with db.connection() as conn:
        sources = {r["id"]: dict(zero, source_id=r["id"], source_name=r["name"])
                   for r in conn.execute("SELECT id,name FROM sources WHERE state<>'disabled' ORDER BY id")}
        rows = conn.execute(f"""
            WITH pending AS (
                SELECT DISTINCT m.document_id FROM match_candidates m
                JOIN properties p ON p.id=m.property_id AND p.updated_at=m.property_updated
                WHERE m.decision='pending'
            ), current_files AS (
                SELECT sf.source_id, d.property_id, d.category, v.storage, f.document_id AS processed,
                       coalesce(sf.missing,0) AS missing, pending.document_id AS suggestion
                FROM documents d {_CURRENT}
                LEFT JOIN document_facts f ON f.document_id=d.id
                LEFT JOIN pending ON pending.document_id=d.id
                WHERE {_ENABLED}
            )
            SELECT source_id, count(*) FILTER (WHERE missing=0) AS total,
                   count(*) FILTER (WHERE missing=0 AND property_id IS NOT NULL) AS assigned,
                   count(*) FILTER (WHERE missing=0 AND category='Other') AS other,
                   count(*) FILTER (WHERE missing=0 AND property_id IS NULL
                                    AND storage='link' AND suggestion IS NOT NULL) AS pending,
                   count(*) FILTER (WHERE missing=0 AND processed IS NULL) AS unprocessed,
                   count(*) FILTER (WHERE missing=1) AS missing
            FROM current_files GROUP BY source_id""")
        for row in rows:
            source = sources.setdefault(row["source_id"], {"source_name": "Outside registered sources"})
            source.update(dict(row))
            source["unassigned"] = row["total"] - row["assigned"]
            source["classified"] = row["total"] - row["other"]
    totals = {key: sum(s[key] for s in sources.values()) for key in _COUNTS}
    return dict(totals, sources=list(sources.values()))


# Do not infer a revision relationship between unrelated uploads or two different
# projects at the same property. An unlabelled file can anchor a revision series.
_CONTEXT = """CASE
    WHEN d.property_id IS NOT NULL THEN 'Property ' || CAST(d.property_id AS TEXT) ||
        CASE WHEN d.project_number='' THEN '' ELSE ' / Project ' || lower(d.project_number) END
    WHEN d.project_number<>'' THEN 'Project ' || lower(d.project_number)
    WHEN v.storage='link' AND f.parent<>'' THEN 'Folder ' || f.parent
    ELSE '' END"""
_FACTS = "document_facts f JOIN documents d ON d.id=f.document_id" + _CURRENT
_COPIES = """versions v JOIN documents d ON d.id=v.document_id
    AND v.id=(SELECT id FROM versions WHERE document_id=v.document_id ORDER BY id DESC LIMIT 1)
    """ + _SOURCE
_MEMBER_LIMIT = 25


def _report_sql(kind, anchored):
    # Each branch uses its own ordered key (versions_hash, facts_basename or
    # facts_family). Rejoin only the page of matching keys, never pairs of files.
    if kind == "revision":
        rules = [("revision", "f.family", "f.extension", _CONTEXT, _FACTS,
                  f"f.family<>'' AND ({_CONTEXT})<>''")]
    else:
        rules = [
            ("hash", "v.sha256", "0", "''", _COPIES, "v.storage='copy' AND v.sha256>''"),
            ("link", "f.basename", "v.size", "''", _FACTS, "v.storage='link' AND f.basename<>''"),
        ]
    groups, members = [], []
    for method, key, extra, scope, tables, eligible in rules:
        # A document detail request narrows the index scan to its own key.
        narrow = check = ""
        if anchored:
            narrow = f" AND {key}=(SELECT {key} FROM {tables} WHERE d.id=?)"
            check = " AND count(*) FILTER (WHERE d.id=?)>0"
        elif method != "hash":
            # Skip unique names before joining to current versions and sources.
            column = "basename" if method == "link" else "family"
            narrow = f" AND {key} IN (SELECT {column} FROM document_facts GROUP BY {column} HAVING count(*)>1)"
        if method == "revision":
            check += " AND min(lower(v.revision))<>max(lower(v.revision))"
        groups.append(f"""
            SELECT '{method}' AS method, {key} AS ref, {extra} AS qualifier, {scope} AS context,
                   count(*) AS n, min(d.id) AS first_id
            FROM {tables}
            WHERE {_ACTIVE} AND {eligible} {narrow}
            GROUP BY ref, qualifier, context
            HAVING count(*)>1 {check}""")
        members.append(f"""
            SELECT g.*, d.id AS doc_id, v.id AS version_id, v.revision AS rev,
                   sf.source_id, src.name AS source_name
            FROM selected g CROSS JOIN {tables}
            WHERE g.method='{method}' AND {key}=g.ref AND {extra}=g.qualifier
              AND ({scope})=g.context AND {_ACTIVE} AND {eligible}""")
    prioritize = "CASE WHEN doc_id=? THEN 0 ELSE 1 END," if anchored else ""
    return f"""
        WITH grouped AS ({" UNION ALL ".join(groups)}),
        selected AS (SELECT * FROM grouped ORDER BY n DESC, first_id LIMIT ? OFFSET ?),
        members AS ({" UNION ALL ".join(members)}),
        ranked AS (
            SELECT members.*, row_number() OVER (
                PARTITION BY first_id ORDER BY {prioritize} lower(rev), doc_id
            ) AS position_in_group FROM members
        )
        SELECT t.total, r.method, r.ref, r.qualifier, r.context, r.n, r.first_id,
               d.id, d.title, v.filename, v.revision, v.storage, v.size,
               r.source_id, r.source_name, d.property_id, d.project_number,
               CASE WHEN v.storage='link' THEN v.location ELSE '' END AS source_path
        FROM (SELECT count(*) AS total FROM grouped) t
        LEFT JOIN ranked r ON r.position_in_group<={_MEMBER_LIMIT}
        LEFT JOIN documents d ON d.id=r.doc_id
        LEFT JOIN versions v ON v.id=r.version_id
        ORDER BY r.n DESC,r.first_id,r.position_in_group"""


def _group(kind, row):
    method = row["method"]
    if method == "hash":
        label, evidence = row["filename"], "Identical SHA-256 digest on stored copies"
    elif method == "link":
        label, evidence = row["filename"], f"Same filename and size ({row['size']:,} bytes). Contents unverified."
    else:
        label = row["ref"] + ("." + row["qualifier"] if row["qualifier"] else "")
        evidence = f"Different revision labels in the same file family · {row['context']}"
    return {"kind": kind, "label": label, "evidence": evidence, "verified": method == "hash",
            "count": row["n"], "truncated": row["n"] > _MEMBER_LIMIT, "documents": []}


def relationships(db, params):
    """Paginate groups, bounding the number of members returned even for common names."""
    kind = params.get("kind", "duplicate")
    if kind not in ("duplicate", "revision"):
        raise AppError("Choose duplicate or revision.")
    limit = min(positive(params.get("limit", 20), "page size"), 100)
    page = positive(params.get("page", 1), "page")
    if page > 10_000_000:
        raise AppError("Invalid page.")
    doc_id = positive(params["document_id"], "document") if "document_id" in params else None
    args = [limit, (page - 1) * limit]
    if doc_id:
        args = [doc_id] * (4 if kind == "duplicate" else 2) + args + [doc_id]
    items = {}
    with db.connection() as conn:
        for row in conn.execute(_report_sql(kind, bool(doc_id)), args):
            total = row["total"]  # The count survives even an empty page.
            first = row["first_id"]
            if first is None:
                continue
            if first not in items:
                items[first] = _group(kind, row)
            items[first]["documents"].append({key: row[key] for key in (
                "id", "title", "filename", "revision", "storage", "size", "source_id",
                "source_name", "property_id", "project_number", "source_path")})
    return {"kind": kind, "page": page, "limit": limit, "total": total, "items": list(items.values())}
