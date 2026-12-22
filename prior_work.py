"""Confirmed project history, deliverable checks and operator-reviewed file relationships."""
from collections import Counter, defaultdict
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path

import cad_tools
import maryland
import parcel_map
from library import AppError, DOC_JOIN, batches, clean, positive, timestamp
from property_coordinates import identity

SCHEMA = """
CREATE TABLE IF NOT EXISTS document_issues (
    document_id INTEGER PRIMARY KEY REFERENCES documents(id),
    version_id INTEGER NOT NULL REFERENCES versions(id),
    property_id INTEGER NOT NULL REFERENCES properties(id),
    project_key TEXT NOT NULL, revision TEXT NOT NULL, category TEXT NOT NULL,
    doc_date TEXT NOT NULL, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, confirmed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_deliverables (
    property_id INTEGER NOT NULL REFERENCES properties(id), project_key TEXT NOT NULL,
    expected TEXT NOT NULL, PRIMARY KEY(property_id,project_key)
);
CREATE TABLE IF NOT EXISTS document_links (
    left_id INTEGER NOT NULL REFERENCES documents(id), right_id INTEGER NOT NULL REFERENCES documents(id),
    property_id INTEGER NOT NULL REFERENCES properties(id), project_key TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('drawing_pdf','revision','related')), confirmed_at TEXT NOT NULL,
    PRIMARY KEY(left_id,right_id), CHECK(left_id<right_id)
);
CREATE INDEX IF NOT EXISTS document_links_right ON document_links(right_id);
CREATE INDEX IF NOT EXISTS documents_lot_project ON documents(property_id,lower(trim(project_number)),id);
"""

DELIVERABLES = {
    "survey": "Boundary survey or subdivision plat", "house": "House location",
    "site": "Site plan", "permit": "Permit PDF", "drawing": "DWG or DXF drawing"
}
GROUP_LIMIT = 6
FILE_LIMIT = 20
_PROJECT = "lower(trim(d.project_number))"
_ENABLED = "coalesce(src.state,'')<>'disabled'"
_AVAILABLE = "coalesce(sf.missing,0)=0 AND coalesce(src.state,'') NOT IN ('disabled','offline','error')"
_ISSUED = f"""i.version_id=v.id AND i.property_id=d.property_id AND i.project_key={_PROJECT}
    AND i.revision=v.revision AND i.category=d.category AND i.doc_date=d.doc_date
    AND i.size=v.size AND i.mtime_ns=coalesce(v.mtime_ns,0)"""
_DRAWING = "lower(substr(v.filename,length(v.filename)-3,4)) IN ('.dwg','.dxf')"
_FROM = DOC_JOIN + """
    LEFT JOIN document_issues i ON i.document_id=d.id
    LEFT JOIN document_facts f ON f.document_id=d.id"""
_COLUMNS = f"""d.id, d.property_id, d.title, d.project_number, {_PROJECT} AS project_key,
    d.category,d.doc_date,v.filename,v.id AS version_id,v.revision,v.format,v.storage,
    v.location,v.size,coalesce(v.mtime_ns,0) AS mtime_ns,coalesce(src.name,'') AS source_name,
    coalesce(i.confirmed_at,'') AS confirmed_at,coalesce(f.family,'') AS family,
    CASE WHEN {_AVAILABLE} THEN 1 ELSE 0 END AS available,
    CASE WHEN {_ISSUED} THEN 1 ELSE 0 END AS issued"""


def _page(params):
    page = positive(params.get("page", 1), "page")
    if page > 10_000_000:
        raise AppError("Invalid page.")
    return page


def _project(params):
    if "project_number" not in params:
        # Browsers may omit a blank query string value for the unnumbered section.
        return ""
    return clean(params["project_number"], 120).lower()


def _token(row):
    # A linked version can change in place. Include both its fingerprint and the
    # previous decision so two tabs cannot silently confirm different revisions.
    values = [row[k] for k in ("id","version_id","property_id","project_key","revision",
                                "category","doc_date","size","mtime_ns","confirmed_at")]
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


def _current(conn, doc_id):
    row = conn.execute(f"SELECT {_COLUMNS} {_FROM} WHERE d.id=? AND {_ENABLED}", (doc_id,)).fetchone()
    if not row or not row["property_id"]:
        raise AppError("Choose a file assigned to a property.", 404)
    return row


def issue(db, meta):
    doc_id = positive(meta.get("document_id"), "document")
    version = positive(meta.get("version_id"), "version")
    issued = meta.get("issued")
    if not isinstance(issued, bool):
        raise AppError("Choose whether this revision was issued.")
    token = clean(meta.get("issue_token"), 64)
    if issued:
        # Check the actual file without holding the catalog writer lock during SMB I/O.
        with db.connection() as conn:
            row = _current(conn, doc_id)
            if version != row["version_id"] or token != _token(row) or not row["available"]:
                raise AppError("File changed or unavailable. Refresh the project.", 409)
        handle, _ = db.open_version(version)
        handle.close()
    with db.connection(write=True) as conn:
        row = _current(conn, doc_id)
        if version != row["version_id"] or token != _token(row) or (issued and not row["available"]):
            raise AppError("File or approval changed. Refresh the project.", 409)
        conn.execute("DELETE FROM document_issues WHERE document_id=?", (doc_id,))
        now = timestamp()
        if issued:
            conn.execute("""INSERT INTO document_issues(document_id,version_id,property_id,project_key,
                revision,category,doc_date,size,mtime_ns,confirmed_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (doc_id, version, row["property_id"], row["project_key"], row["revision"], row["category"],
                 row["doc_date"], row["size"], row["mtime_ns"], now))
        conn.execute("UPDATE documents SET updated_at=? WHERE id=?", (now, doc_id))
    return {"saved": True}


def _drawing(filename):
    return Path(filename).suffix.lower() in (".dwg", ".dxf")


def _pair(a, b):
    return ((_drawing(a["filename"]) and b["format"] == "PDF")
            or (_drawing(b["filename"]) and a["format"] == "PDF"))


def link(db, meta):
    ids = sorted(positive(meta.get(k), "document") for k in ("document_id","other_id"))
    kind = meta.get("kind")
    remove = meta.get("remove", False)
    if ids[0] == ids[1] or kind not in ("drawing_pdf","revision","related") or not isinstance(remove, bool):
        raise AppError("Choose two different files and a valid relationship.")
    with db.connection(write=True) as conn:
        a, b = (_current(conn, i) for i in ids)
        pid, project = a["property_id"], a["project_key"]
        if (pid != b["property_id"] or project != b["project_key"]
                or ("property_id" in meta and positive(meta["property_id"], "property") != pid)
                or ("project_number" in meta and _project(meta) != project)):
            raise AppError("Choose files at the same property and in the same project.", 409)
        if remove:
            conn.execute("DELETE FROM document_links WHERE left_id=? AND right_id=? AND kind=?", (*ids, kind))
        else:
            if kind == "drawing_pdf" and not _pair(a, b):
                raise AppError("Select a DWG or DXF and a PDF.")
            if kind == "revision" and a["format"] != b["format"]:
                raise AppError("Revision links must use the same file format.")
            conn.execute("""INSERT INTO document_links(left_id,right_id,property_id,project_key,kind,confirmed_at)
                VALUES(?,?,?,?,?,?) ON CONFLICT(left_id,right_id) DO UPDATE SET kind=excluded.kind,
                confirmed_at=excluded.confirmed_at,property_id=excluded.property_id,project_key=excluded.project_key""",
                (*ids, pid, project, kind, timestamp()))
    return {"saved": True}


def set_expected(db, meta):
    pid = positive(meta.get("property_id"), "property")
    project = _project(meta)
    expected = meta.get("expected")
    if "expected" not in meta or "project_number" not in meta or (expected is not None and (
            not isinstance(expected, list) or len(expected) > len(DELIVERABLES) or
            any(not isinstance(k, str) or k not in DELIVERABLES for k in expected) or
            len(set(expected)) != len(expected))):
        raise AppError("Choose a project and valid deliverables.")
    with db.connection(write=True) as conn:
        if not conn.execute(f"SELECT 1 FROM documents d WHERE d.property_id=? AND {_PROJECT}=? LIMIT 1",
                            (pid, project)).fetchone():
            raise AppError("Project no longer found at this property.", 404)
        if expected is None:
            conn.execute("DELETE FROM project_deliverables WHERE property_id=? AND project_key=?", (pid, project))
        else:
            conn.execute("""INSERT INTO project_deliverables(property_id,project_key,expected)
                VALUES(?,?,?) ON CONFLICT(property_id,project_key) DO UPDATE SET expected=excluded.expected""",
                (pid, project, json.dumps(expected)))
    return {"saved": True}

def _xref(conn, row):
    if not _drawing(row["filename"]):
        return ""
    report = conn.execute("SELECT report FROM cad_reports WHERE document_id=? AND version_id=?",
                          (row["id"], row["version_id"])).fetchone()
    if not report:
        return "Not inspected"
    try:
        refs = json.loads(report["report"])["references"]
        if not refs:
            return "No external references reported"
        # As in the Civil 3D inspector, compare against indexed paths only.
        for batch in batches(refs):
            cad_tools.resolve(conn, row, batch)
        counts = Counter(r["state"] for r in refs)
    except (KeyError, TypeError, ValueError, AttributeError):
        return "Inspection needs review"
    return " · ".join(f"{n} {key}" for key, n in sorted(counts.items()))


def _relationships(conn, rows, pid, project):
    page = {row["id"]: row for row in rows}
    ids = list(page)
    if not ids:
        return
    marks = ",".join("?" for _ in ids)
    sql = f"""SELECT l.left_id,l.right_id,l.kind,d.id,d.title,v.filename,v.format
        FROM document_links l JOIN documents d ON (d.id=l.left_id OR d.id=l.right_id)
        JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
        LEFT JOIN source_files sf ON sf.version_id=v.id LEFT JOIN sources src ON src.id=sf.source_id
        WHERE l.property_id=? AND l.project_key=? AND d.property_id=l.property_id
          AND {_PROJECT}=l.project_key AND {_ENABLED}
          AND (l.left_id IN ({marks}) OR l.right_id IN ({marks})) ORDER BY d.id"""
    for other in conn.execute(sql, (pid, project, *ids, *ids)):
        key = other["left_id"] if other["id"] == other["right_id"] else other["right_id"]
        if key in page:
            row = page[key]
            if other["kind"] == "drawing_pdf" and not _pair(row, other):
                row["issues"].append("Linked file type changed")
            row["links"].append(dict(id=other["id"], title=other["title"], kind=other["kind"]))
    if not project:
        return  # Unnumbered work on the same lot may be from unrelated jobs.
    families = {row["family"] for row in rows if row["family"]}
    if not families:
        return
    match = ",".join("?" for _ in families)
    candidates = defaultdict(list)
    for other in conn.execute(f"""SELECT * FROM (
        SELECT d.id,d.title,v.filename,v.format,v.revision,f.family,
          row_number() OVER (PARTITION BY f.family ORDER BY d.id DESC) AS position_in_family
        {_FROM} WHERE d.property_id=? AND {_PROJECT}=? AND {_ENABLED}
          AND f.family IN ({match})) AS ranked WHERE position_in_family<=40
        ORDER BY position_in_family""", (pid, project, *families)):
        candidates[other["family"]].append(other)
    for row in rows:
        linked = {r["id"] for r in row["links"]}
        for other in candidates[row["family"]]:
            if other["id"] == row["id"] or other["id"] in linked:
                continue
            if _pair(row, other):
                kind = "drawing_pdf"
                reason = "Same project and base filename"
            elif (row["format"] == other["format"] and row["revision"] != other["revision"]
                  and Path(row["filename"]).suffix.lower() == Path(other["filename"]).suffix.lower()):
                kind = "revision"
                reason = "Same base filename with a different revision"
            else:
                continue
            row["suggestions"].append(dict(id=other["id"], title=other["title"], kind=kind, reason=reason))
            if len(row["suggestions"]) == 4:
                break


def _documents(conn, pid, project, page):
    query = f"""SELECT {_COLUMNS}, m.reason AS evidence {_FROM}
        LEFT JOIN match_candidates m ON m.document_id=d.id AND m.property_id=d.property_id
                                     AND m.decision='accepted'
        WHERE d.property_id=? AND {_PROJECT}=? AND {_ENABLED}
        ORDER BY issued DESC, available DESC, d.doc_date DESC, d.id DESC LIMIT ? OFFSET ?"""
    rows = [dict(r) for r in conn.execute(query, (pid, project, FILE_LIMIT, (page - 1)*FILE_LIMIT))]
    for row in rows:
        row["available"] = bool(row["available"])
        row["issued"] = bool(row["issued"])
        row["stale_issue"] = bool(row["confirmed_at"] and not row["issued"])
        row["issue_token"] = _token(row)
        row["evidence"] = ("Reviewed match · " + row["evidence"] if row["evidence"]
                           else "Assigned to this property in the catalog")
        row["xref"] = _xref(conn, row)
        row["source_path"] = row["location"] if row["storage"] == "link" else ""
        row["links"], row["suggestions"], row["issues"] = [], [], []
        if not row["available"]:
            row["issues"].append("File or drive unavailable")
        if row["stale_issue"]:
            row["issues"].append("File or issue details changed since confirmation")
        if not row["revision"] and (_drawing(row["filename"]) or row["format"] == "PDF"):
            row["issues"].append("Revision unknown")
        if row["issued"] and not row["doc_date"]:
            row["issues"].append("Issue date missing")
        if any(state in row["xref"] for state in ("missing", "unavailable", "unverified")):
            row["issues"].append("Check external references")
    _relationships(conn, rows, pid, project)
    for row in rows:
        for key in ("location", "mtime_ns", "family", "project_key"):
            del row[key]
    return rows


def files(db, params):
    pid = positive(params.get("property_id"), "property")
    project, page = _project(params), _page(params)
    with db.connection() as conn:
        total = conn.execute(f"""SELECT count(*) {DOC_JOIN} WHERE d.property_id=?
            AND {_PROJECT}=? AND {_ENABLED}""", (pid, project)).fetchone()[0]
        return dict(items=_documents(conn, pid, project, page), total=total, page=page, limit=FILE_LIMIT)


_CHECKS = {
    "survey": "d.category IN ('Boundary survey','Subdivision plat')",
    "house": "d.category='House location'",
    "site": "d.category='Site plan'",
    "permit": "d.category='Permit' AND v.format='PDF'",
    "drawing": _DRAWING,
}


def _describe(conn, group):
    pid = group["property_id"]
    project = group.pop("project_key")
    config = conn.execute("SELECT expected FROM project_deliverables WHERE property_id=? AND project_key=?",
                          (pid, project)).fetchone()
    expected = json.loads(config[0]) if config else list(DELIVERABLES)
    checks = ", ".join(
        f"count(*) FILTER (WHERE {_AVAILABLE} AND {test}) AS {key}, "
        f"count(*) FILTER (WHERE {_AVAILABLE} AND {_ISSUED} AND {test}) AS {key}_issued, "
        f"min(d.id) FILTER (WHERE {_AVAILABLE} AND {_ISSUED} AND {test}) AS {key}_id"
        for key, test in _CHECKS.items())
    counts = conn.execute(f"""SELECT {checks},
        count(*) FILTER (WHERE {_ISSUED}) AS issued,
        count(*) FILTER (WHERE i.document_id IS NOT NULL) AS decisions,
        count(*) FILTER (WHERE NOT ({_AVAILABLE})) AS unavailable,
        count(*) FILTER (WHERE v.revision='' AND (v.format='PDF' OR {_DRAWING})) AS unknown_revision
        {_FROM} WHERE d.property_id=? AND {_PROJECT}=? AND {_ENABLED}""", (pid, project)).fetchone()
    missing = [k for k in expected if not counts[k]]
    stale = counts["decisions"] - counts["issued"]
    issues = []
    if not project:
        issues.append("Unnumbered files may belong to different jobs")
    if not counts["issued"]:
        issues.append("No issue confirmed")
    # Never break ties between confirmed sheets based on file modification time.
    deliverable_issues = {}
    for key in expected:
        n = counts[key + "_issued"]
        deliverable_issues[key] = {"count": n, "id": counts[key + "_id"] if n == 1 else None}
        if n > 1:
            issues.append(f"{DELIVERABLES[key]} · {n} issued files. Verify the current set.")
    if stale:
        issues.append(f"{stale} prior confirmations need review")
    if counts["unknown_revision"]:
        issues.append(f"Unknown revisions on {counts['unknown_revision']} files")
    if counts["unavailable"]:
        issues.append(f"Unavailable files · {counts['unavailable']}")
    group.update(expected=expected, missing=missing, issues=issues, deliverable_issues=deliverable_issues,
                 issued_count=counts["issued"],
                 stale_count=stale, documents=_documents(conn, pid, project, 1))


def _groups(conn, distances):
    result = []
    for batch in batches(distances):
        marks = ",".join("?" for _ in batch)
        rows = conn.execute(f"""SELECT d.property_id,p.address,p.county,p.parcel_id,
            {_PROJECT} AS project_key,min(trim(d.project_number)) AS project_number,
            count(*) AS total,max(d.doc_date) AS last_document_date
            {DOC_JOIN} WHERE d.property_id IN ({marks}) AND {_ENABLED}
            GROUP BY d.property_id,p.address,p.county,p.parcel_id,{_PROJECT}""", batch)
        for row in rows:
            result.append(dict(dict(row), distance_ft=distances[row["property_id"]]))
    result.sort(key=lambda g: g["project_key"])
    result.sort(key=lambda g: g["last_document_date"], reverse=True)
    result.sort(key=lambda g: (g["distance_ft"], g["property_id"], not g["project_key"]))
    return result

def _locations(service, params, radius):
    """Start from exact parcel identity. An address alone never anchors a radius."""
    db = service.db
    pid = positive(params["property_id"], "property") if params.get("property_id") else None
    demo = service.directory.demo
    links = parcel_map._demo_links(db, service._get_snapshot().records) if demo else {}
    if pid:
        prop = db.get_property(pid)
        slug, account = identity(prop)
        if demo:
            for pan, ids in links.items():
                if pid in ids:
                    slug, account = "calvert", pan
                    break
        center = {k: prop[k] for k in ("county","address","parcel_id")}
        center["county_slug"] = slug
        selected = {pid: 0}
        if not account:
            return center, selected, {}, False
    else:
        slug = clean(params.get("county", ""), 30)
        account = maryland.normalize_county_account(slug, clean(params.get("account", ""), 30))
        if not account:
            raise AppError("Choose a valid county and tax account.")
        selected = {}
    slugs = service._parse_counties(params) if params.get("counties") else list(maryland.COUNTIES)
    if slug not in slugs:
        slugs.append(slug)
    with ExitStack() as stack:
        views = service.read_views(slugs, stack)
        snap = views[slug]
        origin = snap.get(account) if snap.total else None
        if not origin:
            if pid:
                return center, selected, {}, False
            raise AppError("The parcel has no coordinates in the local directory.", 404)
        if not pid:
            center = {k: origin[k] for k in ("county","county_slug","address","parcel_id")}
        # Restrict work to the radius before reading company documents.
        nearby = {}
        allowed = {key: set() for key in slugs}
        allowed[slug].add(account)
        for key, view in views.items():
            if not view.total:
                continue
            for dist, rec in view.find_neighbors(origin["lat"], origin["lon"],
                                                 account if key == slug else "", radius):
                allowed[key].add(rec["parcel_id"])
                nearby[key, rec["parcel_id"]] = round(dist)
    neighbors = {}
    with db.connection() as conn:
        for prop in parcel_map.property_rows(conn, allowed):
            key = identity(prop)
            if key == (slug, account) and not pid:
                selected[prop["id"]] = 0
            elif key in nearby:
                neighbors[prop["id"]] = nearby[key]
    for pan, ids in links.items():
        if pan == account and not pid:
            selected.update(dict.fromkeys(ids, 0))
        elif ("calvert", pan) in nearby:
            neighbors.update(dict.fromkeys(ids, nearby["calvert", pan]))
    for prop_id in selected:
        neighbors.pop(prop_id, None)
    return center, selected, neighbors, True


def report(service, params):
    scope = params.get("scope", "selected")
    if scope not in ("selected","nearby"):
        raise AppError("Choose selected or nearby work.")
    page = _page(params)
    radius = parcel_map._float_param(params, "radius_ft", 50, 26400, 1000)
    center, selected, neighbors, spatial = _locations(service, params, radius)
    with service.db.connection() as conn:
        here, nearby = _groups(conn, selected), _groups(conn, neighbors)
        groups = here if scope == "selected" else nearby
        items = groups[(page - 1)*GROUP_LIMIT:page*GROUP_LIMIT]
        for group in items:
            _describe(conn, group)
    return dict(center=center, radius_ft=radius, spatial=spatial, scope=scope, selected_total=len(here),
                nearby_total=len(nearby), page=page, limit=GROUP_LIMIT, total=len(groups), items=items,
                deliverables=[dict(key=k, label=v) for k, v in DELIVERABLES.items()])
