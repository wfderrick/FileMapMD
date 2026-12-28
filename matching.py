"""Suggest links from path metadata. Only an explicit review changes a property."""
from collections import defaultdict
import re
import hashlib
import json
import getpass
import uuid
import threading
from contextlib import nullcontext

SCHEMA = """
CREATE TABLE IF NOT EXISTS county_scan (
    singleton INTEGER PRIMARY KEY, upper_id INTEGER NOT NULL, cursor_id INTEGER NOT NULL,
    remaining INTEGER NOT NULL, signature TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS link_changes (
    id INTEGER PRIMARY KEY, batch TEXT NOT NULL, document_id INTEGER NOT NULL,
    old_property INTEGER, new_property INTEGER, old_project TEXT NOT NULL,
    reason TEXT NOT NULL, operator_name TEXT NOT NULL, changed_at TEXT NOT NULL, reversed_at TEXT
);
CREATE INDEX IF NOT EXISTS changes_by_batch ON link_changes(batch, id);
CREATE INDEX IF NOT EXISTS changes_by_doc ON link_changes(document_id, id);
CREATE TABLE IF NOT EXISTS link_reports (
    report_id TEXT PRIMARY KEY, document_id INTEGER NOT NULL, property_id INTEGER NOT NULL,
    reporter TEXT NOT NULL, note TEXT NOT NULL, reported_at TEXT NOT NULL, resolved_at TEXT
);
CREATE TABLE IF NOT EXISTS matcher_revision (
    singleton INTEGER PRIMARY KEY, revision INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS match_candidates (
    document_id INTEGER NOT NULL REFERENCES documents(id),
    property_id INTEGER NOT NULL REFERENCES properties(id),
    reason TEXT NOT NULL, confidence TEXT NOT NULL, property_updated TEXT NOT NULL,
    decision TEXT NOT NULL DEFAULT 'pending',
    PRIMARY KEY(document_id,property_id)
);
CREATE INDEX IF NOT EXISTS candidates_review
    ON match_candidates(decision,confidence,document_id,property_id);
CREATE TABLE IF NOT EXISTS county_match_candidates (
    document_id INTEGER NOT NULL REFERENCES documents(id),
    county_slug TEXT NOT NULL,
    parcel_id TEXT NOT NULL,
    address TEXT NOT NULL,
    city TEXT NOT NULL,
    subdivision TEXT NOT NULL,
    lot TEXT NOT NULL,
    block TEXT NOT NULL,
    section TEXT NOT NULL,
    reason TEXT NOT NULL,
    confidence TEXT NOT NULL,
    decision TEXT NOT NULL DEFAULT 'pending',
    PRIMARY KEY(document_id,county_slug,parcel_id)
);
CREATE INDEX IF NOT EXISTS county_candidates_review
    ON county_match_candidates(decision,confidence,document_id);
CREATE TABLE IF NOT EXISTS match_settings (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    auto_assign_exact INTEGER NOT NULL DEFAULT 0,
    auto_assign_project INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS background_jobs (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'idle',
    source_id INTEGER,
    progress INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS bg_jobs_state ON background_jobs(kind, state, id);
CREATE TABLE IF NOT EXISTS doc_groups (
    document_id INTEGER PRIMARY KEY,
    version_id INTEGER NOT NULL,
    source_id INTEGER,
    filename TEXT NOT NULL DEFAULT '',
    folder_norm TEXT NOT NULL DEFAULT '',
    folder_label TEXT NOT NULL DEFAULT '',
    project_norm TEXT NOT NULL DEFAULT '',
    project_label TEXT NOT NULL DEFAULT '',
    eligible INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS dg_folder ON doc_groups(eligible, folder_norm, source_id);
CREATE INDEX IF NOT EXISTS dg_project ON doc_groups(eligible, project_norm, source_id);
"""


def record_job_start(db, kind, source_id=None, total=0, message=""):
    from library import timestamp
    now = timestamp()
    maintain_jobs(db)
    with db.connection(write=True) as conn:
        cur = conn.execute(
            """INSERT INTO background_jobs(kind,state,source_id,progress,total,message,error,attempts,started_at,updated_at)
               VALUES(?, 'running', ?, 0, ?, ?, '', 1, ?, ?)""",
            (kind, source_id, int(total or 0), str(message)[:300], now, now),
        )
        return cur.lastrowid


STALE_JOB_SECONDS = 30 * 60
JOB_HISTORY_KEEP = 120
_TERMINAL_JOB_STATES = ("done", "failed", "cancelled", "dismissed")


def record_job_finish(db, job_id, *, progress=0, total=0, message=""):
    from library import timestamp
    now = timestamp()
    with db.connection(write=True) as conn:
        conn.execute(
            """UPDATE background_jobs SET state='done', progress=?, total=?, message=?, error='',
               finished_at=?, updated_at=? WHERE id=? AND state != 'cancelled'""",
            (int(progress or 0), int(total or 0), str(message)[:300], now, now, job_id),
        )


def record_job_failure(db, job_id, error):
    from library import timestamp
    now = timestamp()
    with db.connection(write=True) as conn:
        conn.execute(
            """UPDATE background_jobs SET state='failed', error=?, finished_at=?, updated_at=?
               WHERE id=? AND state != 'cancelled'""",
            (str(error)[:500], now, now, job_id),
        )


def maintain_jobs(db):
    """Recover crashed running jobs and prune old terminal history."""
    from datetime import datetime, timedelta, timezone
    from library import timestamp
    now = timestamp()
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=STALE_JOB_SECONDS)).isoformat(timespec="microseconds")
    with db.connection(write=True) as conn:
        conn.execute(
            """UPDATE background_jobs SET state='failed', error='Interrupted', finished_at=?, updated_at=?
               WHERE state='running' AND updated_at<>'' AND updated_at<?""",
            (now, now, cutoff),
        )
        keep = [row[0] for row in conn.execute(
            f"""SELECT id FROM background_jobs WHERE state IN ({",".join("?" for _ in _TERMINAL_JOB_STATES)})
                ORDER BY id DESC LIMIT ?""",
            (*_TERMINAL_JOB_STATES, JOB_HISTORY_KEEP),
        )]
        if keep:
            marks = ",".join("?" for _ in keep)
            conn.execute(
                f"""DELETE FROM background_jobs
                    WHERE state IN ({",".join("?" for _ in _TERMINAL_JOB_STATES)}) AND id NOT IN ({marks})""",
                (*_TERMINAL_JOB_STATES, *keep),
            )
        else:
            conn.execute(
                f"DELETE FROM background_jobs WHERE state IN ({','.join('?' for _ in _TERMINAL_JOB_STATES)})",
                _TERMINAL_JOB_STATES,
            )


def list_jobs(db, limit=30):
    maintain_jobs(db)
    with db.connection() as conn:
        rows = conn.execute(
            "SELECT * FROM background_jobs ORDER BY id DESC LIMIT ?", (max(1, min(200, int(limit))),)
        ).fetchall()
        failed = conn.execute("SELECT count(*) FROM background_jobs WHERE state='failed'").fetchone()[0]
        running = conn.execute("SELECT count(*) FROM background_jobs WHERE state='running'").fetchone()[0]
    return {"items": [dict(r) for r in rows], "failed": failed, "running": running}


def cancel_job(db, job_id):
    from library import AppError, positive, timestamp
    jid = positive(job_id, "job")
    with db.connection(write=True) as conn:
        cur = conn.execute(
            "UPDATE background_jobs SET state='cancelled', finished_at=?, updated_at=? WHERE id=? AND state IN ('running','queued') RETURNING id",
            (timestamp(), timestamp(), jid),
        )
        if not cur.fetchone():
            raise AppError("This job is not running.", 409)
    return {"id": jid, "state": "cancelled"}


def retry_job(db, hub, job_id):
    from library import AppError, positive
    jid = positive(job_id, "job")
    with db.connection() as conn:
        row = conn.execute("SELECT * FROM background_jobs WHERE id=?", (jid,)).fetchone()
    if not row:
        raise AppError("Job not found.", 404)
    kind = row["kind"]
    with db.connection(write=True) as conn:
        conn.execute("UPDATE background_jobs SET state='dismissed' WHERE id=?", (jid,))
    if kind == "county_scan":
        new_id = record_job_start(db, kind, source_id=row["source_id"], message="Retry county scan")
        try:
            res = suggest_from_counties(db, hub, limit=500)
            record_job_finish(db, new_id, progress=res["scanned"], total=res["scanned"] + res["remaining"],
                              message=f"Found {res['found']} suggestions")
            return {"job_id": new_id, "kind": kind, **res}
        except Exception as exc:
            record_job_failure(db, new_id, exc)
            raise
    if kind == "ajera_match":
        import ajera
        new_id = record_job_start(db, kind, source_id=row["source_id"], message="Retry Ajera folder match")
        try:
            res = ajera.match_folders(db)
            record_job_finish(db, new_id, progress=res["folders"], total=res["folders"],
                              message=f"Linked {res['auto_linked']} folders")
            return {"job_id": new_id, "kind": kind, **res}
        except Exception as exc:
            record_job_failure(db, new_id, exc)
            raise
    raise AppError(f"Unsupported job kind: {kind}")

_ABBREV = {
    "avenue": "ave", "boulevard": "blvd", "circle": "cir", "court": "ct",
    "drive": "dr", "highway": "hwy", "lane": "ln", "parkway": "pkwy",
    "place": "pl", "point": "pt", "road": "rd", "route": "rte", "street": "st",
    "terrace": "ter", "trail": "trl", "north": "n", "south": "s",
    "east": "e", "west": "w", "saint": "st",
}
_WORD = re.compile(r"[^\W_]+")


def _words(text):
    return _WORD.findall(text.casefold().replace("'", "").replace("’", ""))


def _street(words):
    return tuple(_ABBREV.get(w, w) for w in words)


def _qualifier(value, labels):
    """Compare 'Blk. 02A' with '2a' without turning '1-2' into '12'."""
    words = _words(value)
    if words and words[0] in labels:
        words.pop(0)
        if words and words[0] in ("no", "number"):
            words.pop(0)
    if len(words) == 2 and words[0].isdigit() and words[1].isalpha():
        words = ["".join(words)]
    return tuple(re.sub(r"^0+(?=\d)", "", w) for w in words)


def _plat(fields):
    name = _words(fields.get("subdivision", ""))
    if name and name[0] == "subdivision":
        name.pop(0)
    if name and name[-1] == "subdivision":
        name.pop()
    return (tuple(name), _qualifier(fields.get("lot", ""), ("lot",)),
            _qualifier(fields.get("block", ""), ("block", "blk")),
            _qualifier(fields.get("section", ""), ("section", "sec")))


def invalidate(conn):
    """Advance the cross-process cache key inside the catalog edit transaction."""
    conn.execute("""INSERT INTO matcher_revision(singleton,revision) VALUES(1,1)
        ON CONFLICT(singleton) DO UPDATE SET revision=matcher_revision.revision+1""")


def revision(conn):
    row = conn.execute("SELECT revision FROM matcher_revision WHERE singleton=1").fetchone()
    return row[0] if row else 0


def record_link(conn, doc_id, old, new, project, reason, now, batch=None):
    batch = batch or uuid.uuid4().hex
    conn.execute("""INSERT INTO link_changes
        (batch,document_id,old_property,new_property,old_project,reason,operator_name,changed_at)
        VALUES(?,?,?,?,?,?,?,?)""",
        (batch, doc_id, old, new, project, reason, getpass.getuser(), now))
    return batch


def sync_doc_group(conn, doc_id):
    """Incrementally maintain the indexed doc_groups row for one document."""
    row = conn.execute("""
        SELECT d.id, d.property_id, d.project_number, v.id AS version_id, v.filename,
               v.location, v.storage, sf.source_id, coalesce(sf.missing,0) AS missing,
               coalesce(src.state,'') AS src_state
        FROM documents d
        LEFT JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
        LEFT JOIN source_files sf ON sf.version_id=v.id
        LEFT JOIN sources src ON src.id=sf.source_id
        WHERE d.id=?""", (doc_id,)).fetchone()
    if not row or row["version_id"] is None:
        conn.execute("DELETE FROM doc_groups WHERE document_id=?", (doc_id,))
        return
    eligible = int(
        row["property_id"] is None
        and row["storage"] == "link"
        and row["missing"] == 0
        and row["src_state"] != "disabled"
    )
    folder_label = _parent_folder(row["location"] or "")
    folder_norm = folder_label.replace("\\", "/").casefold()
    project_label = (row["project_number"] or "").strip()
    project_norm = project_label.casefold()
    conn.execute("""
        INSERT INTO doc_groups(document_id,version_id,source_id,filename,folder_norm,folder_label,
                               project_norm,project_label,eligible)
        VALUES(?,?,?,?,?,?,?,?,?)
        ON CONFLICT(document_id) DO UPDATE SET
          version_id=excluded.version_id, source_id=excluded.source_id, filename=excluded.filename,
          folder_norm=excluded.folder_norm, folder_label=excluded.folder_label,
          project_norm=excluded.project_norm, project_label=excluded.project_label,
          eligible=excluded.eligible""",
        (row["id"], row["version_id"], row["source_id"], row["filename"] or "",
         folder_norm, folder_label, project_norm, project_label, eligible),
    )


def mark_versions_ineligible(conn, version_ids):
    if not version_ids:
        return
    from library import batches
    for batch in batches(list(version_ids)):
        marks = ",".join("?" for _ in batch)
        conn.execute(f"UPDATE doc_groups SET eligible=0 WHERE version_id IN ({marks})", batch)


def rebuild_doc_groups(conn):
    """Populate or rebuild doc_groups in bounded batches for legacy catalogs."""
    conn.execute("DELETE FROM doc_groups")
    last = 0
    while True:
        rows = conn.execute("""
            SELECT d.id, d.property_id, d.project_number, v.id AS version_id, v.filename,
                   v.location, v.storage, sf.source_id, coalesce(sf.missing,0) AS missing,
                   coalesce(src.state,'') AS src_state
            FROM documents d
            JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
            LEFT JOIN source_files sf ON sf.version_id=v.id
            LEFT JOIN sources src ON src.id=sf.source_id
            WHERE d.id>? ORDER BY d.id LIMIT 1000""", (last,)).fetchall()
        if not rows:
            break
        last = rows[-1]["id"]
        payload = []
        for row in rows:
            eligible = int(
                row["property_id"] is None
                and row["storage"] == "link"
                and row["missing"] == 0
                and row["src_state"] != "disabled"
            )
            folder_label = _parent_folder(row["location"] or "")
            folder_norm = folder_label.replace("\\", "/").casefold()
            project_label = (row["project_number"] or "").strip()
            project_norm = project_label.casefold()
            payload.append((row["id"], row["version_id"], row["source_id"], row["filename"] or "",
                            folder_norm, folder_label, project_norm, project_label, eligible))
        conn.executemany("""
            INSERT INTO doc_groups(document_id,version_id,source_id,filename,folder_norm,folder_label,
                                   project_norm,project_label,eligible)
            VALUES(?,?,?,?,?,?,?,?,?)""", payload)


def group_index_status(db):
    """Report indexed doc_groups coverage and drift against total documents."""
    with db.connection() as conn:
        total_docs = conn.execute("SELECT count(*) FROM documents").fetchone()[0]
        indexed_rows = conn.execute("SELECT count(*) FROM doc_groups").fetchone()[0]
        eligible_rows = conn.execute("SELECT count(*) FROM doc_groups WHERE eligible=1").fetchone()[0]
        folder_groups = conn.execute("SELECT count(DISTINCT folder_norm) FROM doc_groups WHERE eligible=1 AND folder_norm<>''").fetchone()[0]
        project_groups = conn.execute("SELECT count(DISTINCT project_norm) FROM doc_groups WHERE eligible=1 AND project_norm<>''").fetchone()[0]
    return {
        "total_docs": total_docs,
        "indexed_rows": indexed_rows,
        "eligible_rows": eligible_rows,
        "folder_groups": folder_groups,
        "project_groups": project_groups,
        "drift": abs(total_docs - indexed_rows),
    }


def rebuild_groups(db):
    with db.connection(write=True) as conn:
        rebuild_doc_groups(conn)
    return group_index_status(db)


def _ensure_doc_groups(conn):
    if conn.execute("SELECT 1 FROM doc_groups LIMIT 1").fetchone() is not None:
        return
    if conn.execute("SELECT 1 FROM documents LIMIT 1").fetchone() is not None:
        rebuild_doc_groups(conn)


def assignment_history(db, params=None):
    """Search and paginate assignment history beyond the recent 15-batch cap."""
    from library import clean, paged
    params = params or {}
    clauses = []
    args = []
    if params.get("include_reversed") != "1":
        clauses.append("c.reversed_at IS NULL")
    operator = clean(params.get("operator", ""), 120).strip()
    if operator:
        clauses.append("lower(c.operator_name)=lower(?)")
        args.append(operator)
    text = clean(params.get("q", ""), 160).lower()
    if text:
        like = f"%{text}%"
        clauses.append("(lower(c.reason) LIKE ? OR lower(c.operator_name) LIKE ? OR lower(c.batch) LIKE ? "
                       "OR EXISTS(SELECT 1 FROM documents d WHERE d.id=c.document_id AND lower(d.title) LIKE ?))")
        args.extend([like] * 4)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    try:
        page = max(1, int(params.get("page", 1) or 1))
    except (TypeError, ValueError):
        page = 1
    try:
        limit = max(1, min(100, int(params.get("limit", 25) or 25)))
    except (TypeError, ValueError):
        limit = 25
    with db.connection() as conn:
        total = conn.execute(f"SELECT count(DISTINCT c.batch) FROM link_changes c {where}", args).fetchone()[0]
        rows = conn.execute(f"""
            SELECT c.batch, count(*) AS files, max(c.id) AS latest, min(c.reason) AS reason,
                   max(c.operator_name) AS operator_name, max(c.changed_at) AS changed_at,
                   max(c.reversed_at) AS reversed_at
            FROM link_changes c {where}
            GROUP BY c.batch ORDER BY latest DESC LIMIT ? OFFSET ?""",
            [*args, limit, (page - 1) * limit]).fetchall()
        operators = [r[0] for r in conn.execute(
            "SELECT DISTINCT operator_name FROM link_changes WHERE operator_name<>'' ORDER BY operator_name"
        )]
    return {"page": page, "limit": limit, "total": total,
            "items": [dict(r) for r in rows], "operators": operators}


def link_review(db):
    with db.connection() as conn:
        reports = conn.execute("""SELECT r.report_id, r.document_id, r.note, r.reported_at,
            d.title, p.address, p.parcel_id, r.property_id, d.property_id AS current_property,
            (SELECT reason FROM link_changes c WHERE c.document_id=d.id AND c.new_property=r.property_id
             ORDER BY c.id DESC LIMIT 1) AS reason
            FROM link_reports r JOIN documents d ON d.id=r.document_id
            JOIN properties p ON p.id=r.property_id WHERE r.resolved_at IS NULL
            ORDER BY r.reported_at LIMIT 50""").fetchall()
        history = conn.execute("""SELECT batch, count(*) AS files, max(id) AS latest, min(reason) AS reason,
            max(operator_name) AS operator_name, max(changed_at) AS changed_at
            FROM link_changes WHERE reversed_at IS NULL GROUP BY batch ORDER BY latest DESC LIMIT 15""")
        page = conn.execute("SELECT remaining FROM county_scan WHERE singleton=1").fetchone()
        failed_jobs = conn.execute("SELECT count(*) FROM background_jobs WHERE state='failed'").fetchone()[0]
        running_jobs = conn.execute("SELECT count(*) FROM background_jobs WHERE state='running'").fetchone()[0]
        return {"reports": [dict(r) for r in reports], "history": [dict(r) for r in history],
                "remaining": page[0] if page else 0,
                "failed_jobs": failed_jobs, "running_jobs": running_jobs}


def resolve_report(db, report):
    from library import AppError, timestamp
    with db.connection(write=True) as conn:
        if not conn.execute("""UPDATE link_reports SET resolved_at=? WHERE report_id=?
                AND resolved_at IS NULL RETURNING report_id""",(timestamp(),report)).fetchone():
            raise AppError("This report has already been resolved.",409)
    return {"resolved": True}


def undo_batch(db, batch):
    """Restore only unchanged links. A later manual edit always wins."""
    from library import AppError, timestamp
    now = timestamp()
    with db.connection(write=True) as conn:
        rows = conn.execute("SELECT * FROM link_changes WHERE batch=? AND reversed_at IS NULL", (batch,)).fetchall()
        if not rows:
            raise AppError("This batch is no longer available.",409)
        for row in rows:
            doc = row["document_id"]
            restored = conn.execute("""UPDATE documents SET property_id=?,project_number=?,updated_at=?
                WHERE id=? AND coalesce(property_id,0)=coalesce(?,0) AND updated_at=? RETURNING id""",
                (row["old_property"],row["old_project"],now,doc,row["new_property"],row["changed_at"])).fetchone()
            if not restored:
                raise AppError("A document has changed since this batch. No links were reversed.",409)
            db._index(conn,doc)
        conn.execute("UPDATE link_changes SET reversed_at=? WHERE batch=?", (now,batch))
        invalidate(conn)
    return {"count":len(rows)}


def _protected(conn, doc_id, holds=None):
    last = conn.execute("""SELECT new_property,reversed_at FROM link_changes
        WHERE document_id=? ORDER BY id DESC LIMIT 1""", (doc_id,)).fetchone()
    if last and (last[0] is None or last[1] is not None):
        return True
    try:
        import ajera
        held = ajera.folder_hold_index(conn) if holds is None else holds
        if held:
            ver = conn.execute(
                "SELECT location FROM versions WHERE document_id=? ORDER BY id DESC LIMIT 1",
                (doc_id,),
            ).fetchone()
            if ver and ajera.is_location_held(conn, ver["location"], held):
                return True
    except Exception:
        pass
    return False


def _link(conn, db, doc_id, pid, reason, batch, project="", *, old=None, automatic=False):
    """Apply a checked assignment and its audit entry in the same write transaction."""
    from library import timestamp
    row = conn.execute("SELECT property_id,project_number FROM documents WHERE id=?", (doc_id,)).fetchone()
    if not row or row["property_id"] != old:
        return False
    if automatic and _protected(conn,doc_id):
        return False
    now = timestamp()
    updated = conn.execute("""UPDATE documents SET property_id=?,project_number=?,updated_at=?
        WHERE id=? AND coalesce(property_id,0)=coalesce(?,0) RETURNING id""",
        (pid,row["project_number"] or project,now,doc_id,old)).fetchone()
    if not updated:
        return False
    record_link(conn,doc_id,old,pid,row["project_number"],reason,now,batch)
    for table in ("match_candidates","county_match_candidates"):
        conn.execute(f"DELETE FROM {table} WHERE document_id=? AND decision='pending'",(doc_id,))
    db._index(conn,doc_id)
    return True


class Matcher:
    """Build property and project lookups once per scan."""
    def __init__(self, conn):
        self.updated = {}
        self.counties = {}
        self.streets = defaultdict(list)
        self.lengths = set()
        self.codes = defaultdict(dict)
        self.max_code = 0
        self.projects = defaultdict(dict)
        self.plats = {}
        self.lots = defaultdict(list)
        import workflows
        import maryland
        self.subdiv_aliases = workflows.load_alias_map(conn)
        self.alias_scopes = {workflows._alias_key(alias): scope for alias, scope in
                             conn.execute("SELECT alias,county_slug FROM subdivision_aliases WHERE county_slug<>''")}
        self.slugs = {}
        for row in conn.execute("""SELECT id,address,parcel_id,updated_at,county,state,
                                subdivision,lot,block,section FROM properties"""):
            pid = row["id"]
            self.updated[pid] = row["updated_at"]
            street = _street(_words(row["address"]))
            if len(street) >= 3 and street[0][0].isdigit():
                self.streets[street].append((pid, row["address"]))
                self.lengths.add(len(street))
            slug = maryland.county_slug_for_property(row)
            self.slugs[pid] = slug
            pan = maryland.normalize_county_account(slug, row["parcel_id"])
            if pan:
                county = maryland.COUNTIES[slug]
                self.counties[pid] = county["short"]
                self._add_code(pid, "Parcel", pan)
                self._add_code(pid, "County account", county["code"] + pan.replace("-", ""))
            else:
                self._add_code(pid, "Parcel", row["parcel_id"])
            plat = _plat(dict(row))
            if any(plat):
                self.plats[pid] = plat
                if all(plat[:2]):
                    self.lots[plat[:2]].append(pid)
        for row in conn.execute("""SELECT DISTINCT property_id, project_number FROM documents
                                WHERE property_id IS NOT NULL AND project_number<>''"""):
            self._add_code(row["property_id"], "Project", row["project_number"])

    def _add_code(self, pid, kind, value):
        code = "".join(_words(value))
        if pid not in self.updated or not any(c.isdigit() for c in code):
            return
        # An explicitly recognized job may be shorter than a safe bare path token.
        if kind == "Project":
            self.projects[code][pid] = value
        # Avoid years, lot numbers and generic words as stand-alone identifiers.
        if len(code) >= (6 if code.isdigit() else 5):
            self.codes[code][pid, kind] = value
            self.max_code = max(self.max_code, len(code))

    def _evidence(self, path):
        results = defaultdict(dict)
        # A number in one directory must never complete an address in another.
        parts = re.split(r"[\\/]", str(path))
        parts[-1] = parts[-1].rsplit(".", 1)[0]
        for part in parts:
            words = _words(part)
            street = _street(words)
            for start, word in enumerate(words):
                # A labeled lot is not a street number, parcel or project code.
                if (word == "lot" or re.fullmatch(r"lot\d+[a-z]?", word)
                        or start and words[start - 1] == "lot"
                        or words[start - 2:start] in (["lot", "no"], ["lot", "number"])):
                    continue
                if word[0].isdigit():
                    for length in self.lengths:
                        if start + length <= len(words):
                            for pid, address in self.streets.get(street[start:start + length], ()):
                                results[pid]["Address"] = address
                code = ""
                for token in words[start:start + 6]:
                    code += token
                    if len(code) > self.max_code:
                        break
                    if code in self.codes:
                        for (pid, kind), value in self.codes[code].items():
                            results[pid][kind] = value
        return results

    def suggest(self, conn, doc_id, relative_path, facts=None):
        """Refresh pending evidence in the scan transaction, preserving decisions."""
        facts = facts or {}
        evidence = self._evidence(relative_path)
        # A staff correction supersedes project numbers found anywhere in the path.
        manual = facts.get("manual_project")
        if manual is not None:
            for pid in list(evidence):
                evidence[pid].pop("Project", None)
                if not evidence[pid]:
                    del evidence[pid]
        project = "".join(_words(facts.get("project_number", "") if manual is None else manual))
        for pid, number in self.projects.get(project, {}).items():
            evidence[pid]["Project"] = number

        plat = _plat(facts)
        sub_norm = " ".join(plat[0])
        if sub_norm in self.subdiv_aliases:
            canonical_words = tuple(self.subdiv_aliases[sub_norm].split())
            plat = (canonical_words, plat[1], plat[2], plat[3])
        for pid in self.lots.get(plat[:2], ()):
            if self.alias_scopes.get(sub_norm) and self.slugs[pid] != self.alias_scopes[sub_norm]:
                continue
            known = self.plats[pid]
            if any(a and b and a != b for a, b in zip(plat[2:], known[2:])):
                continue
            # Count subdivision and lot together as one independent clue.
            label = f'{facts["subdivision"]} · Lot {facts["lot"]}'
            if plat[2] and known[2]:
                label += f' · Block {facts["block"]}'
            if plat[3] and known[3]:
                label += f' · Section {facts["section"]}'
            evidence[pid]["Subdivision"] = label

        # A prior suggestion can disappear even if no new match replaces it.
        pending = conn.execute("""SELECT m.property_id, d.property_id AS assigned
            FROM match_candidates m JOIN documents d ON d.id=m.document_id
            WHERE m.document_id=? AND m.decision='pending'""", (doc_id,))
        stale = [(doc_id, row["property_id"]) for row in pending
                 if row["assigned"] is not None or row["property_id"] not in evidence]
        if stale:
            conn.executemany("""DELETE FROM match_candidates
                WHERE document_id=? AND property_id=? AND decision='pending'""", stale)

        for pid, clues in evidence.items():
            reason = " · ".join(f"{kind} {value}" for kind, value in clues.items())
            confidence = "Review"
            conflict = any(a and b and a != b for a, b in zip(plat, self.plats.get(pid, ())))
            if conflict:
                reason += " · Conflicting subdivision or lot details"
            if pid in self.counties and ("Parcel" in clues or "County account" in clues):
                reason += " · " + self.counties[pid]
            if len(evidence) > 1:
                reason += " · Multiple properties match"
            elif pid in self.counties and set(clues) == {"Parcel"}:
                reason += " · Verify county"
            elif not conflict and ("County account" in clues or "Parcel" in clues or len(clues) > 1):
                confidence = "High"
            conn.execute("""INSERT INTO match_candidates
                    (document_id,property_id,reason,confidence,property_updated)
                SELECT id,?,?,?,? FROM documents WHERE id=? AND property_id IS NULL
                ON CONFLICT(document_id,property_id) DO UPDATE SET
                    reason=excluded.reason, confidence=excluded.confidence,
                    property_updated=excluded.property_updated
                WHERE match_candidates.decision='pending' AND
                    (match_candidates.reason<>excluded.reason OR
                     match_candidates.confidence<>excluded.confidence OR
                     match_candidates.property_updated<>excluded.property_updated)""",
                         (pid, reason, confidence, self.updated[pid], doc_id))


_FROM = """FROM match_candidates m
    JOIN documents d ON d.id=m.document_id
    JOIN properties p ON p.id=m.property_id
    JOIN versions v ON v.document_id=d.id
    LEFT JOIN source_files sf ON sf.version_id=v.id
    LEFT JOIN sources src ON src.id=sf.source_id"""
_PENDING = """m.decision='pending' AND d.property_id IS NULL AND v.storage='link'
    AND p.updated_at=m.property_updated AND coalesce(sf.missing,0)=0
    AND coalesce(src.state,'')<>'disabled'"""


def queue(db, params):
    from library import clean, paged, positive
    clauses = [_PENDING]
    args = []
    conf = clean(params.get("confidence", ""), 20)
    if conf in ("High", "Review"):
        clauses.append("m.confidence=?")
        args.append(conf)
    if params.get("source_id"):
        clauses.append("sf.source_id=?")
        args.append(positive(params["source_id"], "source"))
    text = clean(params.get("q", ""), 160).lower()
    if text:
        like = f"%{text}%"
        clauses.append("""(lower(d.title) LIKE ? OR lower(v.location) LIKE ? OR lower(p.address) LIKE ?
            OR lower(p.subdivision) LIKE ? OR lower(m.reason) LIKE ? OR lower(d.project_number) LIKE ?)""")
        args.extend([like] * 6)
    with db.connection() as conn:
        return paged(conn, params, """m.document_id,m.property_id,m.reason,m.confidence,m.property_updated,
            d.title,v.filename,v.location AS source_path,sf.source_id,p.address,p.city,p.state,
            p.county,p.parcel_id,p.subdivision,p.lot,p.block,p.section,d.project_number""", _FROM, clauses, args,
                     "m.confidence,m.document_id,m.property_id")


def decide(db, document_id, property_id, action):
    item = {"document_id": document_id, "property_id": property_id}
    return decide_many(db, [item], action)["items"][0]


def decide_many(db, items, action):
    """Validate each selection against the live queue, then commit the batch once."""
    from library import AppError, positive, timestamp
    if action not in ("accept", "dismiss"):
        raise AppError("Choose accept or dismiss.")
    if not isinstance(items, list) or not 1 <= len(items) <= 100:
        raise AppError("Select between 1 and 100 suggestions.")
    pairs = []
    for item in items:
        if not isinstance(item, dict):
            raise AppError("Invalid suggestion.")
        pairs.append((positive(item.get("document_id"), "document"),
                      positive(item.get("property_id"), "property")))
    if len(set(pairs)) != len(pairs):
        raise AppError("Select each suggestion only once.")
    if action == "accept" and len({doc for doc, _ in pairs}) != len(pairs):
        raise AppError("Select only one property per document.")
    decision = "accepted" if action == "accept" else "dismissed"
    with db.connection(write=True) as conn:
        # Both backends serialize writers. One join checks all pairs before any edits.
        placeholders = ",".join("(?,?)" for _ in pairs)
        rows = conn.execute(f"""WITH selected(document_id,property_id) AS (VALUES {placeholders})
            SELECT m.document_id,m.property_id,m.reason,m.confidence,m.property_updated {_FROM}
            JOIN selected s ON s.document_id=m.document_id AND s.property_id=m.property_id
            WHERE {_PENDING}""",
                            [value for pair in pairs for value in pair])
        current = {(r["document_id"], r["property_id"]): r for r in rows}
        # When the operator sends the exact evidence displayed, reject changes
        # even if a rescan left the same document/property pair pending.
        if any(pair not in current or any(k in item and item[k] != current[pair][k]
                for k in ("reason", "confidence", "property_updated")) for pair, item in zip(pairs, items)):
            raise AppError("This suggestion has changed. Refresh the review queue.", 409)
        now = timestamp()
        if action == "accept":
            invalidate(conn)
        batch = uuid.uuid4().hex
        for doc_id, pid in pairs:
            saved = conn.execute("""UPDATE match_candidates SET decision=?
                WHERE document_id=? AND property_id=? AND decision='pending' RETURNING document_id""",
                                 (decision, doc_id, pid))
            if not saved.fetchone():
                raise AppError("This suggestion has already been reviewed.", 409)
            if action == "accept":
                if not _link(conn,db,doc_id,pid,current[doc_id,pid]["reason"],batch):
                    raise AppError("This document already has a property.",409)
    results = [{"document_id": doc, "property_id": pid, "decision": decision} for doc, pid in pairs]
    return {"count": len(results), "decision": decision, "items": results}


_PAN_TOKEN = re.compile(r"(?<![0-9A-Z])(\d{2})[- ]([0-9A-Z]{4,18})(?![0-9A-Z])", re.I)
_MD_FULL_CODE = re.compile(r"(?<![0-9A-Z])(\d{2})[-\s]?(\d{2})[-\s]?([0-9A-Z]{4,18})(?![0-9A-Z])", re.I)
_MAP_PARCEL_TOKEN = re.compile(
    r"\b(?:tax\s+)?map\s*[:#.]?\s*(\d{1,4})"
    r"(?:\s*,?\s*(?:grid|grd)\s*[:#.]?\s*(\d{1,4}))?"
    r"\s*,?\s*(?:parcel|par|pcl)\s*[:#.]?\s*(\d{1,5}[A-Z]?)\b",
    re.I,
)
_LIBER_FOLIO_TOKEN = re.compile(
    r"\b(?:(plat|deed|pb|db)\s*(?:book|bk|ref|reference)?\s*)?(?:liber|lib|pb|bk)\s*[:#.]?\s*(\d{1,6})"
    r"\s*[,/\s-]*\s*(?:folio|fol|pg|page|f)\s*[:#.]?\s*(\d{1,6})\b",
    re.I,
)
_STREET_TOKEN = re.compile(
    r"\b(\d{1,6}\s+[A-Za-z0-9][A-Za-z0-9 '\-]{1,36}?\s+"
    r"(?:Rd|Road|St|Street|Ave|Avenue|Ln|Lane|Dr|Drive|Ct|Court|Way|Blvd|Pkwy|Pl|Cir|Trl))\b",
    re.I,
)


def _norm_num(value: str) -> str:
    s = re.sub(r"^0+(?=\d)", "", (value or "").strip().upper())
    return s


def get_settings(db):
    with db.connection() as conn:
        row = conn.execute(
            "SELECT auto_assign_exact, auto_assign_project FROM match_settings WHERE singleton=1"
        ).fetchone()
    if not row:
        return {"auto_assign_exact": False, "auto_assign_project": False}
    return {
        "auto_assign_exact": bool(row[0]),
        "auto_assign_project": bool(row[1]),
    }


def save_settings(db, meta):
    from library import AppError
    if not isinstance(meta, dict):
        raise AppError("Invalid settings.")
    current = get_settings(db)
    exact = current["auto_assign_exact"] if "auto_assign_exact" not in meta else bool(meta["auto_assign_exact"])
    project = current["auto_assign_project"] if "auto_assign_project" not in meta else bool(meta["auto_assign_project"])
    with db.connection(write=True) as conn:
        conn.execute(
            "INSERT INTO match_settings(singleton,auto_assign_exact,auto_assign_project) VALUES(1,?,?) "
            "ON CONFLICT(singleton) DO UPDATE SET auto_assign_exact=excluded.auto_assign_exact, "
            "auto_assign_project=excluded.auto_assign_project",
            (int(exact), int(project)),
        )
    return {"auto_assign_exact": exact, "auto_assign_project": project}


def _doc_extra_text(conn, doc_id):
    """Fetch PDF cover pages (1–3) and CAD title block/report text for matching."""
    return _doc_extra_texts(conn, [doc_id]).get(doc_id, [])


def _doc_extra_texts(conn, doc_ids):
    """Batch PDF/CAD snippets for county matching instead of querying each document."""
    extras = {doc_id: [] for doc_id in doc_ids}
    if not doc_ids:
        return extras
    from library import batches
    pdf_chunks = defaultdict(list)
    try:
        for batch in batches(doc_ids):
            placeholders = ",".join("?" for _ in batch)
            for doc_id, content in conn.execute(
                f"SELECT document_id, content FROM pdf_pages WHERE document_id IN ({placeholders}) "
                "AND page_number<=3 ORDER BY document_id, page_number",
                batch,
            ):
                if content:
                    pdf_chunks[doc_id].append(content)
    except Exception:
        pdf_chunks = {}
    for doc_id, parts in pdf_chunks.items():
        pdf_text = " ".join(parts)[:12000]
        if pdf_text:
            extras[doc_id].append(("PDF text", pdf_text))
    try:
        for batch in batches(doc_ids):
            placeholders = ",".join("?" for _ in batch)
            for doc_id, body in conn.execute(
                f"SELECT document_id, body FROM cad_reports WHERE document_id IN ({placeholders})",
                batch,
            ):
                if body:
                    extras[doc_id].append(("CAD drawing", str(body)[:8000]))
    except Exception:
        pass
    return extras


def _record_meta(row):
    import json
    rec = json.loads(row[7])
    return {
        "address": row[1], "city": row[2],
        "subdivision": row[3] or rec.get("subdivision_name", ""),
        "lot": row[4] or rec.get("lot", ""),
        "block": row[5] or rec.get("block", ""),
        "section": row[6] or rec.get("section", ""),
        "tax_map": rec.get("tax_map", ""),
        "grid": rec.get("grid", ""),
        "parcel_no": rec.get("parcel_no", ""),
        "plat_liber": rec.get("plat_liber", ""),
        "plat_folio": rec.get("plat_folio", ""),
        "deed_liber": rec.get("deed_liber", ""),
        "deed_folio": rec.get("deed_folio", ""),
    }


def assign_document_to_parcel(db, hub, document_id, county_slug, account, extra=None, *,
                              connection=None, batch=None, reason="Map assignment", automatic=False):
    from library import AppError, positive
    import maryland
    doc_id = positive(document_id, "document")
    if county_slug not in maryland.COUNTIES:
        raise AppError("Unknown Maryland county.")
    with (nullcontext(connection) if connection is not None else db.connection(write=True)) as conn:
        prop = hub.get(county_slug).ensure_property(account, extra=extra, connection=conn)
        old = (extra or {}).get("previous_property")
        if not _link(conn, db, doc_id, prop["id"], reason, batch, old=old, automatic=automatic):
            raise AppError("This file has changed. Refresh before assigning.", 409)
        invalidate(conn)
    return {"document_id": doc_id, "property": prop}


def _conflicting_plat(doc, meta):
    observed, known = _plat(dict(doc)), _plat(meta)
    return any(a and b and a != b for a,b in zip(observed,known))


_SCAN_LOCK = threading.Lock()
_ELIGIBLE = """ FROM documents d
    JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
    LEFT JOIN source_files sf ON sf.version_id=v.id
    LEFT JOIN sources src ON src.id=sf.source_id
    LEFT JOIN document_facts df ON df.document_id=d.id
    WHERE d.property_id IS NULL AND v.storage='link' AND coalesce(sf.missing,0)=0
      AND coalesce(src.state,'')<>'disabled' """


def suggest_from_counties(db, hub, *, limit=500):
    """Process one durable page. New files enter the next sweep."""
    from library import AppError
    if not _SCAN_LOCK.acquire(blocking=False):
        raise AppError("A county scan is already in progress.",409)
    try:
        return _county_page(db,hub,max(1,min(2000,int(limit))))
    finally:
        _SCAN_LOCK.release()


def _county_page(db,hub,limit):
    import sqlite3
    import maryland
    from library import AppError

    settings = get_settings(db)
    auto_exact = settings["auto_assign_exact"]
    auto_project = settings["auto_assign_project"]

    available = []
    for slug, info in maryland.COUNTIES.items():
        d = hub.get(slug)
        if d.path.exists():
            try:
                conn = maryland._connect(d.path, readonly=True)
                has = conn.execute("SELECT 1 FROM sqlite_master WHERE name='directory_search'").fetchone()
                cnt = conn.execute("SELECT total FROM info LIMIT 1").fetchone() if conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='info'"
                ).fetchone() else None
                if has and cnt and cnt[0]:
                    available.append((slug, info, conn))
                else:
                    conn.close()
            except (OSError, sqlite3.Error):
                continue

    try:
        with db.connection() as conn:
            signature = json.dumps([settings,[(slug, c.execute("SELECT refreshed FROM info").fetchone()[0])
                                              for slug,_,c in available]],sort_keys=True)
            progress = conn.execute("SELECT * FROM county_scan WHERE singleton=1").fetchone()
            if progress and progress["signature"] == signature and progress["remaining"]:
                upper, cursor, remaining = (progress[k] for k in ("upper_id","cursor_id","remaining"))
            else:
                upper, remaining = conn.execute("SELECT coalesce(max(d.id),0),count(*)"+_ELIGIBLE).fetchone()
                cursor = upper + 1
            docs = conn.execute("""SELECT d.id,d.title,d.project_number,v.filename,v.location,
                v.id AS version_id,d.updated_at,coalesce(df.subdivision,'') AS subdivision,
                coalesce(df.lot,'') AS lot,coalesce(df.block,'') AS block,coalesce(df.section,'') AS section
                """+_ELIGIBLE+" AND d.id<? ORDER BY d.id DESC LIMIT ?",(cursor,limit+1)).fetchall()
            remaining = max(1,remaining-limit) if len(docs)>limit else 0
            docs = docs[:limit]
            extra_texts = _doc_extra_texts(conn, [doc["id"] for doc in docs])

        batch = uuid.uuid4().hex
        project_queue = []
        auto_assigned_project = auto_assigned_exact = skipped = 0
        new_rows = []
        exact_queue = []

        for doc in docs:
            doc_id = doc["id"]
            proj_key = (doc["project_number"] or "").strip().lower()
            # Collect site evidence before considering any automatic assignment.
            sources = [("Path", f"{doc['location']} {doc['filename']} {doc['title']}")]
            sources.extend(extra_texts.get(doc_id) or ())
            candidates = {}  # (slug, pan) -> (meta_dict, clues_set, has_exact_full_code)

            def add_hit(slug, row, clue, exact_full=False):
                key = (slug, row[0])
                entry = candidates.get(key)
                if entry is None:
                    entry = (_record_meta(row), set(), exact_full)
                    candidates[key] = entry
                entry[1].add(clue)
                if exact_full:
                    candidates[key] = (entry[0], entry[1], True)

            for src_label, text in sources:
                tag = "" if src_label == "Path" else f" ({src_label})"
                # 1. Full MD county-prefixed tax accounts (highest precision)
                for m in _MD_FULL_CODE.finditer(text):
                    code, dist, num = m.group(1), m.group(2), m.group(3)
                    slug_info = maryland.COUNTY_BY_CODE.get(code)
                    if not slug_info:
                        continue
                    target_slug = slug_info[0]
                    pan = maryland.normalize_county_account(target_slug,f"{dist}-{num}")
                    for slug, info, cconn in available:
                        if slug != target_slug:
                            continue
                        row = cconn.execute(
                            "SELECT account,address,city,subdivision_name,parsed_lot,parsed_block,parsed_section,record "
                            "FROM accounts WHERE account=? LIMIT 1", (pan,)
                        ).fetchone()
                        if row:
                            add_hit(slug, row, f"County account {code}-{pan}{tag}", exact_full=True)

                # 2. Explicit district-account patterns (e.g. 01-100001)
                for m in _PAN_TOKEN.finditer(text):
                    pan = f"{m.group(1)}-{m.group(2).upper()}"
                    for slug, info, cconn in available:
                        row = cconn.execute(
                            "SELECT account,address,city,subdivision_name,parsed_lot,parsed_block,parsed_section,record "
                            "FROM accounts WHERE account=? LIMIT 1", (pan,)
                        ).fetchone()
                        if row:
                            add_hit(slug, row, f"Tax account {pan}{tag}")

                # 3. Tax Map / Grid / Parcel references (e.g. Map 25 Grid 10 Parcel 101)
                if not candidates:
                    for m in _MAP_PARCEL_TOKEN.finditer(text):
                        mp, grd, pcl = _norm_num(m.group(1)), _norm_num(m.group(2) or ""), _norm_num(m.group(3))
                        if not mp or not pcl:
                            continue
                        mp_terms = f'("map {mp}" OR "map {mp.zfill(4)}")'
                        pcl_terms = f'("parcel {pcl}" OR "parcel {pcl.zfill(4)}")'
                        terms = f"{mp_terms} AND {pcl_terms}"
                        for slug, info, cconn in available:
                            rows = cconn.execute(
                                "SELECT a.account,a.address,a.city,a.subdivision_name,a.parsed_lot,"
                                "a.parsed_block,a.parsed_section,a.record "
                                "FROM directory_search s JOIN accounts a ON a.rowid=s.rowid "
                                "WHERE directory_search MATCH ? LIMIT 8", (terms,)
                            ).fetchall()
                            for row in rows:
                                meta = _record_meta(row)
                                if _norm_num(meta["tax_map"]) != mp or _norm_num(meta["parcel_no"]) != pcl:
                                    continue
                                if grd and meta["grid"] and _norm_num(meta["grid"]) != grd:
                                    continue
                                clue = f"Map {mp}" + (f" Grid {grd}" if grd else "") + f" Parcel {pcl}{tag}"
                                add_hit(slug, row, clue)

                # 4. Plat / Deed Liber & Folio references
                if not candidates:
                    for m in _LIBER_FOLIO_TOKEN.finditer(text):
                        kind_hint = (m.group(1) or "").lower()
                        lib, fol = _norm_num(m.group(2)), _norm_num(m.group(3))
                        if not lib or not fol:
                            continue
                        terms = f'("liber {lib}" OR "liber {lib.zfill(4)}" OR "liber {lib.zfill(5)}") AND ("folio {fol}" OR "folio {fol.zfill(4)}")'
                        for slug, info, cconn in available:
                            rows = cconn.execute(
                                "SELECT a.account,a.address,a.city,a.subdivision_name,a.parsed_lot,"
                                "a.parsed_block,a.parsed_section,a.record "
                                "FROM directory_search s JOIN accounts a ON a.rowid=s.rowid "
                                "WHERE directory_search MATCH ? LIMIT 8", (terms,)
                            ).fetchall()
                            for row in rows:
                                meta = _record_meta(row)
                                plat_ok = _norm_num(meta["plat_liber"]) == lib and _norm_num(meta["plat_folio"]) == fol
                                deed_ok = _norm_num(meta["deed_liber"]) == lib and _norm_num(meta["deed_folio"]) == fol
                                if kind_hint in ("plat", "pb") and plat_ok:
                                    add_hit(slug, row, f"Plat Liber {lib} / Folio {fol}{tag}")
                                elif kind_hint in ("deed", "db") and deed_ok:
                                    add_hit(slug, row, f"Deed Liber {lib} / Folio {fol}{tag}")
                                elif not kind_hint and (plat_ok or deed_ok):
                                    which = "Plat" if plat_ok else "Deed"
                                    add_hit(slug, row, f"{which} Liber {lib} / Folio {fol}{tag}")

            # 5. Subdivision + Lot (+ optional Block/Section) from parsed path facts
            sub = (doc["subdivision"] or "").strip()
            lot = (doc["lot"] or "").strip()
            blk = (doc["block"] or "").strip()
            sec = (doc["section"] or "").strip()
            if sub and lot:
                terms = maryland._terms(f"{sub} lot {lot}")
                if terms:
                    doc_plat = _plat({"subdivision": sub, "lot": lot, "block": blk, "section": sec})
                    for slug, info, cconn in available:
                        rows = cconn.execute(
                            "SELECT a.account,a.address,a.city,a.subdivision_name,a.parsed_lot,"
                            "a.parsed_block,a.parsed_section,a.record "
                            "FROM directory_search s JOIN accounts a ON a.rowid=s.rowid "
                            "WHERE directory_search MATCH ? LIMIT 8", (terms,)
                        ).fetchall()
                        for row in rows:
                            meta = _record_meta(row)
                            rplat = _plat({
                                "subdivision": meta["subdivision"], "lot": meta["lot"],
                                "block": meta["block"], "section": meta["section"],
                            })
                            if rplat[0] != doc_plat[0] or rplat[1] != doc_plat[1]:
                                continue
                            if any(a and b and a != b for a, b in zip(doc_plat[2:], rplat[2:])):
                                continue
                            clue = f"{sub} · Lot {lot}"
                            if doc_plat[2] and rplat[2]:
                                clue += f" · Block {blk}"
                            if doc_plat[3] and rplat[3]:
                                clue += f" · Section {sec}"
                            add_hit(slug, row, clue)

            # 6. Street address match across path, PDF text, and CAD drawing
            if not candidates:
                for src_label, text in sources:
                    tag = "" if src_label == "Path" else f" ({src_label})"
                    for m in _STREET_TOKEN.finditer(text):
                        phrase = m.group(1)
                        target_street = _street(_words(phrase))
                        if len(target_street) < 3 or not target_street[0][0].isdigit():
                            continue
                        terms = maryland._terms(" ".join(target_street[:2]))
                        if not terms:
                            continue
                        for slug, info, cconn in available:
                            rows = cconn.execute(
                                "SELECT a.account,a.address,a.city,a.subdivision_name,a.parsed_lot,"
                                "a.parsed_block,a.parsed_section,a.record "
                                "FROM directory_search s JOIN accounts a ON a.rowid=s.rowid "
                                "WHERE directory_search MATCH ? LIMIT 6", (terms,)
                            ).fetchall()
                            for row in rows:
                                if _street(_words(row[1])) != target_street:
                                    continue
                                add_hit(slug, row, f"Address {row[1]}{tag}")

            if not candidates and auto_project and proj_key:
                project_queue.append((doc,proj_key))
            if not candidates or len(candidates) > 4:
                continue

            if len(candidates) == 1 and auto_exact:
                (only_slug, only_pan), (_, _, has_exact) = next(iter(candidates.items()))
                if has_exact and not _conflicting_plat(doc,next(iter(candidates.values()))[0]):
                    exact_queue.append((doc_id, only_slug, only_pan))
                    continue

            for (slug, pan), (meta, clues, has_exact) in candidates.items():
                reason = " · ".join(sorted(clues)) + f" · {maryland.COUNTIES[slug]['short']} public record"
                if _conflicting_plat(doc,meta):
                    confidence = "Review"
                    reason += " · Site details conflict with the file"
                elif len(candidates) > 1:
                    confidence = "Review"
                    reason += " · Multiple counties/lots match"
                elif has_exact or any(
                    c.startswith(("Address ", "Map ", "Plat Liber ", "Deed Liber "))
                    or ("Block " in c or "Section " in c)
                    for c in clues
                ):
                    confidence = "High"
                else:
                    confidence = "Review"
                new_rows.append((
                    doc_id, slug, pan, meta["address"], meta["city"],
                    meta["subdivision"], meta["lot"], meta["block"], meta["section"],
                    reason, confidence,
                ))

        found = 0
        with db.connection(write=True) as conn:
            latest = conn.execute("SELECT * FROM county_scan WHERE singleton=1").fetchone()
            if (tuple(latest) if latest else None) != (tuple(progress) if progress else None):
                raise AppError("Another operator advanced this scan. Resume from the latest page.",409)
            current = {}
            if docs:
                ids = [d["id"] for d in docs]
                rows = conn.execute("SELECT d.id,v.id,d.updated_at"+_ELIGIBLE+
                    " AND d.id IN ("+",".join("?" for _ in ids)+")",ids)
                versions = {i:(v,t) for i,v,t in rows}
                current = {d["id"]:d for d in docs if versions.get(d["id"])==(d["version_id"],d["updated_at"])}
                skipped = len(docs)-len(current)
                conn.executemany("DELETE FROM county_match_candidates WHERE document_id=? AND decision='pending'",
                                 [(i,) for i in current])
            for row in new_rows:
                if row[0] in current:
                    found += conn.execute("""INSERT INTO county_match_candidates
                        (document_id,county_slug,parcel_id,address,city,subdivision,lot,block,section,reason,confidence)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(document_id,county_slug,parcel_id) DO NOTHING
                        RETURNING document_id""",row).fetchone() is not None
            import ajera
            holds = ajera.folder_hold_index(conn)
            for doc_id, slug, pan in exact_queue:
                if doc_id not in current or _protected(conn, doc_id, holds) or conn.execute("""SELECT 1 FROM county_match_candidates
                        WHERE document_id=? AND county_slug=? AND parcel_id=? AND decision='dismissed'""",
                        (doc_id, slug, pan)).fetchone():
                    continue
                try:
                    assign_document_to_parcel(db, hub, doc_id, slug, pan, connection=conn, batch=batch,
                                              reason=f"Exact account {slug} {pan}", automatic=True)
                    auto_assigned_exact += 1
                except AppError:
                    continue
            for doc, key in project_queue:
                if doc["id"] not in current or _protected(conn, doc["id"], holds):
                    continue
                props = conn.execute("""SELECT DISTINCT p.id,p.subdivision,p.lot,p.block,p.section
                    FROM documents d JOIN properties p ON p.id=d.property_id
                    WHERE lower(trim(d.project_number))=? LIMIT 2""", (key,)).fetchall()
                if len(props) == 1 and not _conflicting_plat(doc, dict(props[0])):
                    auto_assigned_project += int(_link(conn, db, doc["id"], props[0]["id"], "Project " + key, batch, automatic=True))
            if auto_assigned_project:
                invalidate(conn)
            conn.execute("""INSERT INTO county_scan(singleton,upper_id,cursor_id,remaining,signature)
                VALUES(1,?,?,?,?) ON CONFLICT(singleton) DO UPDATE SET upper_id=excluded.upper_id,
                cursor_id=excluded.cursor_id,remaining=excluded.remaining,signature=excluded.signature""",
                (upper,docs[-1]["id"] if docs else 0,remaining,signature))
        return {
            "scanned": len(docs), "remaining": remaining, "skipped":skipped,
            "found": found,
            "auto_assigned": auto_assigned_exact + auto_assigned_project,
            "auto_assigned_exact": auto_assigned_exact,
            "auto_assigned_project": auto_assigned_project,
            "counties": len(available),
        }
    finally:
        for _, _, cconn in available:
            cconn.close()


def county_queue(db, params, *, eligible_high=False, connection=None):
    from library import clean, paged, positive
    import maryland
    clauses = [
        "cm.decision='pending'",
        "d.property_id IS NULL",
        "v.storage='link'",
        "coalesce(sf.missing,0)=0",
        "coalesce(src.state,'')<>'disabled'",
    ]
    args = []
    if eligible_high:
        clauses.extend(["cm.confidence='High'", """(SELECT count(*) FROM county_match_candidates x
            WHERE x.document_id=cm.document_id AND x.decision='pending')=1"""])
    conf = clean(params.get("confidence", ""), 20)
    if conf in ("High", "Review"):
        clauses.append("cm.confidence=?")
        args.append(conf)
    if params.get("source_id"):
        clauses.append("sf.source_id=?")
        args.append(positive(params["source_id"], "source"))
    text = clean(params.get("q", ""), 160).lower()
    if text:
        like = f"%{text}%"
        clauses.append("""(lower(d.title) LIKE ? OR lower(v.location) LIKE ? OR lower(cm.address) LIKE ?
            OR lower(cm.subdivision) LIKE ? OR lower(cm.reason) LIKE ? OR lower(cm.parcel_id) LIKE ?)""")
        args.extend([like] * 6)
    src = """FROM county_match_candidates cm
        JOIN documents d ON d.id=cm.document_id
        JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
        LEFT JOIN source_files sf ON sf.version_id=v.id
        LEFT JOIN sources src ON src.id=sf.source_id"""
    with (nullcontext(connection) if connection is not None else db.connection()) as conn:
        result = paged(
            conn, params,
            "cm.document_id,cm.county_slug,cm.parcel_id,cm.address,cm.city,cm.subdivision,"
            "cm.lot,cm.block,cm.section,cm.reason,cm.confidence,"
            "d.title,v.filename,v.location AS source_path,sf.source_id,d.project_number,v.id AS version_id",
            src, clauses, args, "cm.confidence,cm.document_id,cm.county_slug,cm.parcel_id",
        )
    for item in result["items"]:
        item["county"] = maryland.COUNTIES.get(item["county_slug"], {}).get("short", item["county_slug"])
        item["state"] = "MD"
    return result


def decide_county(db, hub, document_id, county_slug, parcel_id, action):
    from library import AppError, positive
    import maryland
    if action not in ("accept", "dismiss"):
        raise AppError("Choose accept or dismiss.")
    doc_id = positive(document_id, "document")
    if county_slug not in maryland.COUNTIES:
        raise AppError("Unknown Maryland county.")
    pan = maryland.normalize_county_account(county_slug, parcel_id)
    if not pan:
        raise AppError("Invalid Maryland tax account.")
    if action == "dismiss":
        with db.connection(write=True) as conn:
            cur = conn.execute("""UPDATE county_match_candidates SET decision='dismissed'
                WHERE document_id=? AND county_slug=? AND parcel_id=? AND decision='pending'
                RETURNING document_id""", (doc_id, county_slug, pan))
            if not cur.fetchone():
                raise AppError("This suggestion has already been reviewed.", 409)
        return {"document_id": doc_id, "county_slug": county_slug, "parcel_id": pan, "decision": "dismissed"}
    with db.connection(write=True) as conn:
        prop = _accept_county(db,hub,conn,doc_id,county_slug,pan,uuid.uuid4().hex)
    return {"document_id":doc_id,"county_slug":county_slug,"parcel_id":pan,"decision":"accepted","property":prop}


def _accept_county(db,hub,conn,doc_id,slug,pan,batch):
    from library import AppError
    if not conn.execute("SELECT 1"+_ELIGIBLE+" AND d.id=?",(doc_id,)).fetchone():
        raise AppError("File is no longer eligible. Refresh Match review.",409)
    row = conn.execute("""UPDATE county_match_candidates SET decision='accepted'
        WHERE document_id=? AND county_slug=? AND parcel_id=? AND decision='pending' RETURNING reason""",
        (doc_id,slug,pan)).fetchone()
    if not row:
        raise AppError("This suggestion has changed. Refresh Match review.",409)
    return assign_document_to_parcel(db,hub,doc_id,slug,pan,connection=conn,batch=batch,reason=row[0])["property"]


def decide_county_many(db, hub, items, action):
    from library import AppError, positive
    if action not in ("accept","dismiss") or not isinstance(items,list) or not 1<=len(items)<=200:
        raise AppError("Choose up to 200 suggestions and a valid action.")
    batch = uuid.uuid4().hex
    with db.connection(write=True) as conn:
        for it in items:
            if not isinstance(it,dict):
                raise AppError("Invalid county suggestion.")
            key = (positive(it.get("document_id"),"document"), it.get("county_slug"), it.get("parcel_id"))
            if action == "accept":
                _accept_county(db,hub,conn,*key,batch)
            elif not conn.execute("""UPDATE county_match_candidates SET decision='dismissed'
                      WHERE document_id=? AND county_slug=? AND parcel_id=? AND decision='pending'
                      RETURNING document_id""",key).fetchone():
                raise AppError("Refresh the review queue.",409)
    return {"count":len(items),"decision":"accepted" if action=="accept" else "dismissed"}


def high_preview(db,params,connection=None):
    page = county_queue(db,{**params,"limit":100,"page":1},eligible_high=True,connection=connection)
    items = page["items"]
    token = hashlib.sha256(json.dumps(items,sort_keys=True).encode()).hexdigest()
    return {"count":len(items),"total":page["total"],"preview":token,"items":items}


def accept_high_county(db,hub,params=None,*,preview=None):
    from library import AppError
    batch = uuid.uuid4().hex
    with db.connection(write=True) as conn:
        page = high_preview(db,params or {},conn)
        if preview is not None and page["preview"]!=preview:
            raise AppError("The matching files changed. Review them again.",409)
        for item in page["items"]:
            _accept_county(db,hub,conn,item["document_id"],item["county_slug"],item["parcel_id"],batch)
    return {"count":page["count"],"batch":batch}


def _parent_folder(location: str) -> str:
    text = (location or "").strip()
    if not text:
        return ""
    sep = "\\" if "\\" in text and "/" not in text else "/"
    parts = re.split(r"[\\/]", text)
    if len(parts) <= 1:
        return ""
    return sep.join(parts[:-1])


def _group_detail(conn, mode, norm_key, params, *, need_ids=False):
    from library import AppError, clean, positive
    if mode not in ("folder", "project"):
        raise AppError("Choose folder or project.")
    col = "project_norm" if mode == "project" else "folder_norm"
    label_col = "project_label" if mode == "project" else "folder_label"
    q = clean(params.get("q", ""), 160).casefold()
    source = positive(params["source_id"], "source") if params.get("source_id") else None
    rows = conn.execute(
        f"SELECT document_id, version_id, source_id, filename, {label_col} AS label "
        f"FROM doc_groups WHERE eligible=1 AND {col}=? ORDER BY document_id",
        (norm_key,),
    ).fetchall()
    if not rows:
        return None
    count = total_count = 0
    sample_files = []
    preview = hashlib.sha256()
    all_preview = hashlib.sha256()
    ids = []
    all_ids = []
    label = rows[0]["label"]
    for row in rows:
        identity = f"{row['document_id']}/{row['version_id']};".encode()
        total_count += 1
        all_preview.update(identity)
        if need_ids:
            all_ids.append(row["document_id"])
        if source and row["source_id"] != source:
            continue
        if q and q not in norm_key and q not in row["filename"].casefold():
            continue
        count += 1
        preview.update(identity)
        if need_ids:
            ids.append(row["document_id"])
        if len(sample_files) < 3:
            sample_files.append(row["filename"])
    if not count:
        return None
    return dict(
        group_key=label, label=label, count=count, total_count=total_count,
        sample_files=sample_files, preview=preview.hexdigest(),
        all_preview=all_preview.hexdigest(), ids=ids, all_ids=all_ids,
    )


def _groups(conn, mode, params, *, target=None):
    """Indexed group lookup used by assign_group() and compatibility callers."""
    _ensure_doc_groups(conn)
    if target is not None:
        norm = target.replace("\\", "/") if mode == "folder" else target
        if mode == "folder":
            pending = {r[0].replace("\\", "/").casefold() for r in conn.execute(
                "SELECT folder_path FROM folder_match_candidates WHERE decision='pending'")}
            if norm in pending:
                return
        g = _group_detail(conn, mode, norm, params, need_ids=True)
        if g:
            yield g
        return
    res = _unassigned_groups_query(conn, mode, params, limit=100, page=1)
    for item in res["items"]:
        yield item


def _unassigned_groups_query(conn, mode, params, *, limit, page):
    from library import AppError, clean, positive
    if mode not in ("folder", "project"):
        raise AppError("Choose folder or project.")
    _ensure_doc_groups(conn)
    col = "project_norm" if mode == "project" else "folder_norm"
    clauses = ["eligible=1", f"{col}<>''"]
    args = []
    source = positive(params["source_id"], "source") if params.get("source_id") else None
    if source:
        clauses.append("source_id=?")
        args.append(source)
    q = clean(params.get("q", ""), 160).casefold()
    if q:
        like = f"%{q}%"
        clauses.append(f"({col} LIKE ? OR lower(filename) LIKE ?)")
        args.extend([like, like])
    if mode == "folder":
        pending = [r[0].replace("\\", "/").casefold() for r in conn.execute(
            "SELECT folder_path FROM folder_match_candidates WHERE decision='pending'")]
        if pending:
            marks = ",".join("?" for _ in pending)
            clauses.append(f"folder_norm NOT IN ({marks})")
            args.extend(pending)
    where = " AND ".join(clauses)
    total = conn.execute(f"SELECT count(DISTINCT {col}) FROM doc_groups WHERE {where}", args).fetchone()[0]
    offset = (page - 1) * limit
    keys = conn.execute(
        f"SELECT {col} AS k, count(*) AS c FROM doc_groups WHERE {where} "
        f"GROUP BY {col} ORDER BY c DESC, k ASC LIMIT ? OFFSET ?",
        [*args, limit, offset],
    ).fetchall()
    items = []
    for row in keys:
        g = _group_detail(conn, mode, row["k"], params, need_ids=False)
        if g:
            items.append(g)
    return {"mode": mode, "page": page, "limit": limit, "total": total, "items": items}


def unassigned_groups(db, params):
    from library import positive
    mode = "project" if params.get("mode") == "project" else "folder"
    limit = min(100, positive(params.get("limit", 25), "limit"))
    page = max(1, positive(params.get("page", 1), "page"))
    with db.connection() as conn:
        return _unassigned_groups_query(conn, mode, params, limit=limit, page=page)


def assign_group(db, hub, mode, group_key, *, property_id=None, county_slug="", account="",
                 scope="matching",params=None,preview=None):
    from library import AppError, positive
    import maryland
    key = (group_key or "").strip()
    if mode not in ("folder","project") or scope not in ("all","matching") or not key:
        raise AppError("Choose a valid folder or project group.")
    batch = uuid.uuid4().hex
    with db.connection(write=True) as conn:
        group = next(_groups(conn,mode,params or {},target=key.casefold()),None)
        prefix = "all_" if scope=="all" else ""
        if not group or (preview is not None and preview!=group[prefix+"preview"]):
            raise AppError("The list of files changed. Refresh before assigning.",409)
        ids = group[prefix+"ids"]
        if property_id:
            prop = db._property(conn,positive(property_id,"property"))
        else:
            slug = (county_slug or "calvert").strip().lower()
            if slug not in maryland.COUNTIES:
                raise AppError("Unknown Maryland county.")
            prop = hub.get(slug).ensure_property(account,connection=conn)
        for doc_id in ids:
            if not _link(conn,db,doc_id,prop["id"],mode.title()+" assignment",batch):
                raise AppError("File membership changed. Nothing assigned.",409)
        invalidate(conn)
    return {"count":len(ids),"property":prop,"batch":batch}
