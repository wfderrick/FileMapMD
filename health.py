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


def _county_group_key(item):
    import maryland
    slug = maryland.county_slug_for_property(item)
    if slug:
        return slug
    return (item.get("county") or "").strip().lower()


def duplicate_properties(db, params=None):
    """Find potential duplicate properties by normalized tax account or street address."""
    import re
    import maryland
    params = params or {}
    groups = {}
    with db.connection() as conn:
        rows = conn.execute("""
            SELECT p.id, p.address, p.city, p.state, p.zip, p.county, p.parcel_id, p.owner,
                   p.subdivision, p.lot, p.updated_at,
                   (SELECT count(*) FROM documents d WHERE d.property_id=p.id) AS documents,
                   (SELECT count(*) FROM ajera_jobs j WHERE j.property_id=p.id) AS jobs
            FROM properties p ORDER BY p.id""").fetchall()
    by_id = {}
    for row in rows:
        item = dict(row)
        by_id[item["id"]] = item
        county_norm = _county_group_key(item)
        slug = maryland.county_slug_for_property(item)
        parcel_norm = maryland.normalize_county_account(slug, item["parcel_id"]) if slug else ""
        if not parcel_norm:
            parcel_norm = re.sub(r"[\s.-]", "", (item["parcel_id"] or "")).upper()
        if len(re.sub(r"[\s.-]", "", parcel_norm)) >= 6:
            key = ("parcel", f"{county_norm}|{parcel_norm}")
            groups.setdefault(key, []).append(item)
        addr_norm = re.sub(r"[^a-z0-9]+", " ", (item["address"] or "").lower()).strip()
        city_norm = re.sub(r"[^a-z0-9]+", " ", (item["city"] or "").lower()).strip()
        if addr_norm and len(addr_norm) >= 5 and any(ch.isdigit() for ch in addr_norm):
            key = ("address", f"{county_norm}|{city_norm}|{addr_norm}")
            groups.setdefault(key, []).append(item)

    parent = {pid: pid for pid in by_id}

    def find(pid):
        while parent[pid] != pid:
            parent[pid] = parent[parent[pid]]
            pid = parent[pid]
        return pid

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    evidence = {}
    for (kind, ref), members in groups.items():
        if len(members) < 2:
            continue
        ids = [m["id"] for m in members]
        for other in ids[1:]:
            union(ids[0], other)
        for pid in ids:
            evidence.setdefault(pid, []).append((kind, ref))

    clusters = {}
    for pid in by_id:
        clusters.setdefault(find(pid), []).append(by_id[pid])
    items = []
    for members in clusters.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda m: m["id"])
        kinds = []
        keys = []
        for member in members:
            for kind, ref in evidence.get(member["id"], ()):
                if kind not in kinds:
                    kinds.append(kind)
                if ref not in keys:
                    keys.append(ref)
        kind = kinds[0] if len(kinds) == 1 else "mixed"
        items.append({"kind": kind, "key": " · ".join(keys), "count": len(members), "properties": members})
    items.sort(key=lambda g: (-g["count"], g["kind"], g["properties"][0]["id"]))
    return {"total": len(items), "items": items[:100]}


def merge_properties(db, keep_id, drop_id):
    """Merge duplicate property drop_id into keep_id atomically without touching source files."""
    keep = positive(keep_id, "keep property")
    drop = positive(drop_id, "duplicate property")
    if keep == drop:
        raise AppError("Choose two different properties to merge.")
    from library import timestamp
    from matching import invalidate
    now = timestamp()
    with db.connection(write=True) as conn:
        kp = conn.execute("SELECT * FROM properties WHERE id=?", (keep,)).fetchone()
        dp = conn.execute("SELECT * FROM properties WHERE id=?", (drop,)).fetchone()
        if not kp or not dp:
            raise AppError("Property not found.", 404)
        moved_docs = [r[0] for r in conn.execute("SELECT id FROM documents WHERE property_id=?", (drop,))]
        conn.execute("UPDATE documents SET property_id=?, updated_at=? WHERE property_id=?", (keep, now, drop))
        conn.execute("UPDATE ajera_jobs SET property_id=?, updated_at=? WHERE property_id=?", (keep, now, drop))
        conn.execute("UPDATE ajera_folder_links SET property_id=? WHERE property_id=?", (keep, drop))
        conn.execute("UPDATE folder_match_candidates SET property_id=? WHERE property_id=?", (keep, drop))
        conn.execute("UPDATE link_changes SET old_property=? WHERE old_property=?", (keep, drop))
        conn.execute("UPDATE link_changes SET new_property=? WHERE new_property=?", (keep, drop))
        conn.execute("UPDATE link_reports SET property_id=? WHERE property_id=?", (keep, drop))
        conn.execute("UPDATE document_issues SET property_id=? WHERE property_id=?", (keep, drop))
        conn.execute("UPDATE document_links SET property_id=? WHERE property_id=?", (keep, drop))
        conn.execute("""DELETE FROM project_deliverables WHERE property_id=? AND project_key IN
            (SELECT project_key FROM project_deliverables WHERE property_id=?)""", (drop, keep))
        conn.execute("UPDATE project_deliverables SET property_id=? WHERE property_id=?", (keep, drop))
        conn.execute("UPDATE ajera_holds SET previous_property=? WHERE previous_property=?", (keep, drop))
        # Preserve pending match candidates without violating (document_id, property_id) PK.
        conn.execute("""DELETE FROM match_candidates WHERE property_id=? AND document_id IN
            (SELECT document_id FROM match_candidates WHERE property_id=?)""", (drop, keep))
        conn.execute("UPDATE match_candidates SET property_id=? WHERE property_id=?", (keep, drop))
        conn.execute("DELETE FROM property_coordinates WHERE property_id=?", (drop,))
        if dp["notes"] and dp["notes"] not in (kp["notes"] or ""):
            merged_notes = ((kp["notes"] or "").rstrip() + "\n" + f"[Merged #{drop}] {dp['notes']}").strip()[:4000]
            conn.execute("UPDATE properties SET notes=?, updated_at=? WHERE id=?", (merged_notes, now, keep))
        conn.execute("DELETE FROM property_search WHERE rowid=?", (drop,))
        conn.execute("DELETE FROM properties WHERE id=?", (drop,))
        kept = conn.execute("SELECT * FROM properties WHERE id=?", (keep,)).fetchone()
        from library import compact
        from organization import location_text
        from property_coordinates import update_one
        prop_dict = dict(kept)
        update_one(db, conn, keep, prop_dict)
        conn.execute("DELETE FROM property_search WHERE rowid=?", (keep,))
        search_text = " ".join([
            str(prop_dict.get(k) or "") for k in (
                "address", "city", "state", "zip", "parcel_id", "county", "owner",
                "subdivision", "lot", "block", "section", "tax_map", "grid", "parcel_no", "notes",
            )
        ] + [compact(prop_dict.get("parcel_id") or ""), location_text(prop_dict)])
        conn.execute("INSERT INTO property_search(rowid,body) VALUES (?,?)", (keep, search_text))
        for doc_id in moved_docs:
            db._index(conn, doc_id)
        invalidate(conn)
    return {"keep_id": keep, "dropped_id": drop, "moved_documents": len(moved_docs)}


def property_timeline(db, property_id, params=None):
    """Chronological timeline of documents, revisions, Ajera jobs, and assignment events."""
    pid = positive(property_id, "property")
    with db.connection() as conn:
        if not conn.execute("SELECT 1 FROM properties WHERE id=?", (pid,)).fetchone():
            raise AppError("Property not found.", 404)
        events = []
        for row in conn.execute("""
            SELECT d.id AS document_id, d.title, d.category, d.project_number, d.doc_date,
                   d.created_at, v.id AS version_id, v.filename, v.format, v.revision,
                   (SELECT count(*) FROM versions vv WHERE vv.document_id=d.id) AS version_count
            FROM documents d
            JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
            WHERE d.property_id=? ORDER BY coalesce(nullif(d.doc_date,''), d.created_at) DESC, d.id DESC LIMIT 200
        """, (pid,)):
            when = row["doc_date"] or row["created_at"][:10]
            events.append({
                "kind": "document", "date": when, "title": row["title"],
                "detail": " · ".join(x for x in (
                    row["category"], row["format"],
                    f"Rev {row['revision']}" if row["revision"] else "",
                    row["project_number"],
                    f"{row['version_count']} versions" if row["version_count"] > 1 else "",
                ) if x),
                "document_id": row["document_id"], "category": row["category"],
                "project_number": row["project_number"], "filename": row["filename"],
            })
        for row in conn.execute("""
            SELECT id, job_number, project_name, client, status, imported_at
            FROM ajera_jobs WHERE property_id=? ORDER BY imported_at DESC LIMIT 50""", (pid,)):
            events.append({
                "kind": "job", "date": (row["imported_at"] or "")[:10],
                "title": f"Job {row['job_number']}" + (f" · {row['project_name']}" if row["project_name"] else ""),
                "detail": " · ".join(x for x in (row["client"], row["status"]) if x),
                "job_id": row["id"], "project_number": row["job_number"],
            })
        for row in conn.execute("""
            SELECT c.id, c.document_id, c.reason, c.operator_name, c.changed_at, c.reversed_at, d.title
            FROM link_changes c LEFT JOIN documents d ON d.id=c.document_id
            WHERE c.new_property=? ORDER BY c.id DESC LIMIT 50""", (pid,)):
            events.append({
                "kind": "assignment", "date": (row["changed_at"] or "")[:10],
                "title": f"Linked: {row['title'] or ('#' + str(row['document_id']))}",
                "detail": row["reason"] + (" (undone)" if row["reversed_at"] else "") + f" · {row['operator_name']}",
                "document_id": row["document_id"], "reversed": bool(row["reversed_at"]),
            })
    events.sort(key=lambda e: (e["date"] or "", e["kind"] == "document"), reverse=True)
    return {"property_id": pid, "total": len(events), "items": events[:200]}


_OPS_TTL = 6.0


def _ops_cache_key(db):
    import matching
    import time
    with db.connection() as conn:
        rev = matching.revision(conn)
        jobs = conn.execute(
            "SELECT coalesce(max(id),0), coalesce(max(updated_at),''), count(*) FROM background_jobs"
        ).fetchone()
        cad = conn.execute(
            "SELECT count(*), coalesce(max(checked_at),'') FROM cad_reports"
        ).fetchone()
        props = conn.execute("SELECT count(*), coalesce(max(updated_at),'') FROM properties").fetchone()
    return (rev, tuple(jobs), tuple(cad), tuple(props), round(time.monotonic() / _OPS_TTL))


def operations_dashboard(db):
    """Consolidated operations snapshot for indexing, matching jobs, coverage, and reviews."""
    import matching
    import cad_tools
    import time
    matching.maintain_jobs(db)
    key = _ops_cache_key(db)
    cached = getattr(db, "_ops_dashboard_cache", None)
    now = time.monotonic()
    if cached and cached[0] == key and cached[1] > now:
        return cached[2]
    cov = summary(db)
    jobs = matching.list_jobs(db, limit=15)
    cad_deps = cad_tools.dependencies(db, {"warnings_only": "1"})
    dupes = duplicate_properties(db)
    with db.connection() as conn:
        sources = [dict(r) for r in conn.execute("""
            SELECT id, name, state, scanned, total, missing, errors, error, started_at, finished_at
            FROM sources ORDER BY id""")]
        props_total = conn.execute("SELECT count(*) FROM properties").fetchone()[0]
        geocoded = conn.execute("SELECT count(*) FROM property_coordinates WHERE lat IS NOT NULL AND lon IS NOT NULL").fetchone()[0]
        county_pending = conn.execute("SELECT count(*) FROM county_match_candidates WHERE decision='pending'").fetchone()[0]
        folder_pending = conn.execute("SELECT count(*) FROM folder_match_candidates WHERE decision='pending'").fetchone()[0]
        ajera_links = conn.execute("SELECT count(*) FROM ajera_folder_links").fetchone()[0]
        ajera_holds = conn.execute("SELECT count(*) FROM ajera_holds").fetchone()[0]
        open_reports = conn.execute("SELECT count(*) FROM link_reports WHERE resolved_at IS NULL").fetchone()[0]
        prop_pending = conn.execute("SELECT count(*) FROM match_candidates WHERE decision='pending'").fetchone()[0]
    result = {
        "coverage": {k: cov[k] for k in _COUNTS},
        "sources": sources,
        "jobs": jobs,
        "mapping": {
            "properties": props_total,
            "geocoded": geocoded,
            "county_pending": county_pending,
            "ajera_links": ajera_links,
            "ajera_holds": ajera_holds,
        },
        "reviews": {
            "open_reports": open_reports,
            "property_matches": prop_pending,
            "county_matches": county_pending,
            "folder_matches": folder_pending,
            "duplicate_properties": dupes["total"],
            "cad_warnings": cad_deps["warnings"],
            "missing_xrefs": cad_deps["missing_references"],
        },
    }
    db._ops_dashboard_cache = (key, now + _OPS_TTL, result)
    return result
