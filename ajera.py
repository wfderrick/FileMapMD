"""Import Deltek Ajera job sheets and match them to indexed project folders.

Billing addresses are stored as metadata only. Property matching uses a dedicated
site/project address, parcel/tax ID, or subdivision and lot.
"""
from __future__ import annotations

import csv
import io
import os
from pathlib import Path
import re
import secrets
import threading
import time
import zipfile
from xml.etree import ElementTree as ET

from library import AppError, clean, compact, positive, timestamp
from matching import _plat, _street, _words, invalidate

MAX_BYTES = 8 * 1024 * 1024
MAX_ROWS = 20000
MAX_COLS = 80
PREVIEW_TTL = 30 * 60
SAMPLE_ROWS = 8

SCHEMA = """
CREATE TABLE IF NOT EXISTS ajera_jobs (
    id INTEGER PRIMARY KEY,
    job_number TEXT NOT NULL,
    job_key TEXT NOT NULL UNIQUE,
    project_name TEXT NOT NULL DEFAULT '',
    client TEXT NOT NULL DEFAULT '',
    project_manager TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    site_address TEXT NOT NULL DEFAULT '',
    site_city TEXT NOT NULL DEFAULT '',
    site_state TEXT NOT NULL DEFAULT '',
    site_zip TEXT NOT NULL DEFAULT '',
    county TEXT NOT NULL DEFAULT '',
    billing_address TEXT NOT NULL DEFAULT '',
    billing_city TEXT NOT NULL DEFAULT '',
    billing_state TEXT NOT NULL DEFAULT '',
    billing_zip TEXT NOT NULL DEFAULT '',
    parcel_id TEXT NOT NULL DEFAULT '',
    tax_map TEXT NOT NULL DEFAULT '',
    subdivision TEXT NOT NULL DEFAULT '',
    lot TEXT NOT NULL DEFAULT '',
    block TEXT NOT NULL DEFAULT '',
    section TEXT NOT NULL DEFAULT '',
    property_id INTEGER REFERENCES properties(id),
    match_basis TEXT NOT NULL DEFAULT '',
    imported_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ajera_jobs_property ON ajera_jobs(property_id);
CREATE TABLE IF NOT EXISTS ajera_folder_links (
    folder_path TEXT PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES ajera_jobs(id),
    property_id INTEGER NOT NULL REFERENCES properties(id),
    source_id INTEGER,
    origin TEXT NOT NULL DEFAULT 'auto',
    linked_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS folder_match_candidates (
    id INTEGER PRIMARY KEY,
    source_id INTEGER,
    folder_path TEXT NOT NULL,
    job_id INTEGER NOT NULL REFERENCES ajera_jobs(id),
    property_id INTEGER REFERENCES properties(id),
    reason TEXT NOT NULL,
    confidence TEXT NOT NULL,
    file_count INTEGER NOT NULL DEFAULT 0,
    sample_files TEXT NOT NULL DEFAULT '',
    decision TEXT NOT NULL DEFAULT 'pending',
    UNIQUE(folder_path, job_id)
);
CREATE INDEX IF NOT EXISTS folder_candidates_review
    ON folder_match_candidates(decision, confidence, folder_path);
"""

FIELDS = (
    "job_number", "project_name", "client", "project_manager", "status",
    "site_address", "site_city", "site_state", "site_zip", "county",
    "billing_address", "billing_city", "billing_state", "billing_zip",
    "parcel_id", "tax_map", "subdivision", "lot", "block", "section",
)
FIELD_LABELS = {
    "job_number": "Job / project number",
    "project_name": "Project name",
    "client": "Client",
    "project_manager": "Project manager",
    "status": "Status",
    "site_address": "Site / project address",
    "site_city": "Site city",
    "site_state": "Site state",
    "site_zip": "Site ZIP",
    "county": "County",
    "billing_address": "Billing address (not used for matching)",
    "billing_city": "Billing city",
    "billing_state": "Billing state",
    "billing_zip": "Billing ZIP",
    "parcel_id": "Tax account / parcel",
    "tax_map": "Tax map",
    "subdivision": "Subdivision",
    "lot": "Lot",
    "block": "Block",
    "section": "Section",
}

# Longer phrases first so "project address" wins over "address".
_DETECT = (
    ("job_number", (
        "project number", "project no", "project id", "projectid", "job number",
        "job no", "job id", "jobid", "wbs1", "wbs 1", "project", "job",
    )),
    ("project_name", (
        "project name", "project description", "job name", "long name",
        "description", "name",
    )),
    ("client", ("client name", "client - name", "customer name", "client", "customer")),
    ("project_manager", (
        "project manager name", "project manager", "projmgr", "proj mgr", "pm name", "pm",
    )),
    ("status", ("project status", "job status", "status")),
    ("site_address", (
        "project address 1", "project address1", "project address", "site address",
        "job address", "job site address", "project location", "site location",
        "location address",
    )),
    ("site_city", ("project city", "site city", "job city")),
    ("site_state", ("project state", "site state", "job state")),
    ("site_zip", ("project zip", "project zip code", "site zip", "job zip")),
    ("county", ("project county", "site county", "job county", "county")),
    ("billing_address", (
        "billing address", "client address concatenated", "client address (concatenated)",
        "client - address1", "client address 1", "client address", "invoice address",
        "mailing address",
    )),
    ("billing_city", ("billing city", "client city", "client - city")),
    ("billing_state", ("billing state", "client state", "client - state")),
    ("billing_zip", ("billing zip", "client zip", "client - zip")),
    ("parcel_id", (
        "tax account", "tax id", "taxid", "parcel id", "parcel number", "parcel no",
        "account number", "parcel", "account",
    )),
    ("tax_map", ("tax map", "map number", "map")),
    ("subdivision", ("subdivision", "subdivision name", "plat")),
    ("lot", ("lot number", "lot no", "lot")),
    ("block", ("block number", "block", "blk")),
    ("section", ("section number", "section", "sec")),
)
_AMBIGUOUS_ADDRESS = {"address", "address 1", "address1", "street", "street address"}
_BILLING_HINTS = ("bill", "client", "invoice", "mailing", "customer")
_SITE_HINTS = ("site", "project", "job", "location")
_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
_PREVIEWS = {}
_LOCK = threading.Lock()
_JOB_TOKEN = re.compile(
    r"(?<![^\W_])(?:[A-Za-z]{1,16}-?)?\d{1,8}(?:-\d{1,6})?[A-Za-z]?(?![^\W_]|-\d)"
)


def job_key(value):
    text = (value or "").strip()
    text = re.sub(r"^(?:job|project|proj)[\s._#-]*", "", text, flags=re.I)
    return re.sub(r"[^a-z0-9]", "", text.casefold())


def _norm_header(value):
    text = re.sub(r"[^a-z0-9]+", " ", (value or "").casefold()).strip()
    return re.sub(r"\s+", " ", text)


def detect_mapping(headers):
    """Return field -> column index using common Ajera export labels."""
    normalized = [_norm_header(h) for h in headers]
    mapping = {field: None for field in FIELDS}
    used = set()
    billing_present = any(
        any(hint in name for hint in _BILLING_HINTS) and "address" in name
        for name in normalized
    )
    for field, aliases in _DETECT:
        for alias in aliases:
            for index, name in enumerate(normalized):
                if index in used or name != alias:
                    continue
                mapping[field] = index
                used.add(index)
                break
            if mapping[field] is not None:
                break
    # Bare Address/City/State/ZIP: treat as site only when a billing column exists
    # or no client-style address is present. Never treat a client column as site.
    for index, name in enumerate(normalized):
        if index in used:
            continue
        if name in _AMBIGUOUS_ADDRESS and mapping["site_address"] is None and not billing_present:
            # Unlabeled Address is treated as a site field only when the sheet has
            # no client or billing address column. Otherwise the operator maps it.
            mapping["site_address"] = index
            used.add(index)
        elif name in {"city"} and mapping["site_city"] is None and mapping["billing_city"] is None:
            mapping["site_city" if mapping["site_address"] is not None else "billing_city"] = index
            used.add(index)
        elif name in {"state"} and mapping["site_state"] is None and mapping["billing_state"] is None:
            mapping["site_state" if mapping["site_address"] is not None else "billing_state"] = index
            used.add(index)
        elif name in {"zip", "zip code", "postal code"} and mapping["site_zip"] is None and mapping["billing_zip"] is None:
            mapping["site_zip" if mapping["site_address"] is not None else "billing_zip"] = index
            used.add(index)
    return mapping


def mapping_warnings(headers, mapping):
    warnings = []
    if mapping.get("job_number") is None:
        warnings.append("Choose the Job / Project Number column before importing.")
    if mapping.get("site_address") is None and mapping.get("parcel_id") is None and not (
            mapping.get("subdivision") is not None and mapping.get("lot") is not None):
        if mapping.get("billing_address") is not None:
            warnings.append(
                "This sheet has a billing address but no site address or parcel. "
                "Billing addresses are stored as clues only and are never used to auto-assign properties."
            )
        else:
            warnings.append(
                "No site address, parcel, or subdivision and lot column is mapped. "
                "Jobs can still match folders by number, but properties will not be auto-assigned."
            )
    site = mapping.get("site_address")
    bill = mapping.get("billing_address")
    if site is not None and bill is not None and site == bill:
        warnings.append("Site address and billing address cannot use the same column.")
    unlabeled = [headers[i] for i, header in enumerate(headers)
                 if _norm_header(header) in _AMBIGUOUS_ADDRESS and i not in mapping.values()]
    if unlabeled:
        warnings.append(
            "Unlabeled address columns were left unmapped. Confirm whether each one is a site or billing address."
        )
    return warnings


def _decode_csv(data):
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise AppError("Could not read that CSV text encoding.")


def _csv_rows(data):
    text = _decode_csv(data)
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    return [list(row) for row in reader]


def _col_index(cell_ref):
    letters = "".join(ch for ch in cell_ref if ch.isalpha())
    value = 0
    for ch in letters:
        value = value * 26 + (ord(ch.upper()) - 64)
    return value - 1


def _xlsx_rows(data):
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise AppError("That Excel file could not be read.") from exc
    with archive:
        names = set(archive.namelist())
        shared = []
        if "xl/sharedStrings.xml" in names:
            root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
            for item in root.findall("m:si", _NS):
                shared.append("".join(node.text or "" for node in item.findall(".//m:t", _NS)))
        sheet = next((name for name in (
            "xl/worksheets/sheet1.xml",
            *sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")),
        ) if name in names), None)
        if not sheet:
            raise AppError("That workbook has no worksheet.")
        root = ET.fromstring(archive.read(sheet))
        rows = []
        for row in root.findall("m:sheetData/m:row", _NS):
            values = {}
            for cell in row.findall("m:c", _NS):
                ref = cell.get("r") or ""
                index = _col_index(ref) if ref else len(values)
                kind = cell.get("t")
                if kind == "s":
                    raw = cell.findtext("m:v", default="", namespaces=_NS)
                    text = shared[int(raw)] if raw.isdigit() and int(raw) < len(shared) else ""
                elif kind == "inlineStr":
                    text = "".join(node.text or "" for node in cell.findall(".//m:t", _NS))
                else:
                    text = cell.findtext("m:v", default="", namespaces=_NS) or ""
                values[index] = text
            if values:
                width = max(values) + 1
                rows.append([values.get(i, "") for i in range(width)])
            if len(rows) > MAX_ROWS + 10:
                raise AppError(f"Import at most {MAX_ROWS} job rows.")
        return rows


def parse_table(data, filename):
    if not isinstance(data, (bytes, bytearray)):
        raise AppError("Upload a CSV or Excel job sheet.")
    if len(data) > MAX_BYTES:
        raise AppError("Job sheets must be 8 MB or smaller.")
    if not data:
        raise AppError("The job sheet is empty.")
    name = (filename or "").strip() or "jobs.csv"
    suffix = Path(name).suffix.lower()
    if suffix in {".xlsx", ".xlsm"}:
        rows = _xlsx_rows(data)
    elif suffix in {".csv", ".txt", ".tsv", ""}:
        rows = _csv_rows(data)
    else:
        raise AppError("Upload a CSV or Excel .xlsx job sheet.")
    rows = [[(cell or "").strip() for cell in row] for row in rows if any((cell or "").strip() for cell in row)]
    if not rows:
        raise AppError("The job sheet has no rows.")
    header_index = 0
    for i, row in enumerate(rows[:12]):
        detected = detect_mapping(row)
        if detected["job_number"] is not None:
            header_index = i
            break
    headers = rows[header_index]
    if len(headers) > MAX_COLS:
        raise AppError(f"Use a sheet with at most {MAX_COLS} columns.")
    body = rows[header_index + 1:]
    if len(body) > MAX_ROWS:
        raise AppError(f"Import at most {MAX_ROWS} job rows.")
    width = len(headers)
    normalized = [row + [""] * (width - len(row)) for row in body]
    return headers, [row[:width] for row in normalized]


def _cell(row, index):
    if index is None or index < 0 or index >= len(row):
        return ""
    return clean(str(row[index]), 300)


def apply_mapping(headers, rows, mapping):
    if not isinstance(mapping, dict):
        raise AppError("Provide a column mapping.")
    resolved = {}
    used = {}
    for field in FIELDS:
        value = mapping.get(field)
        if value in (None, "", -1, "-1"):
            resolved[field] = None
            continue
        if isinstance(value, str) and not value.isdigit() and value in headers:
            index = headers.index(value)
        else:
            try:
                index = int(value)
            except (TypeError, ValueError) as exc:
                raise AppError("Each mapping value must be a column number.") from exc
        if not 0 <= index < len(headers):
            raise AppError("A mapped column is outside the sheet.")
        if index in used and used[index] != field:
            raise AppError("Map each column to only one field.")
        used[index] = field
        resolved[field] = index
    if resolved["job_number"] is None:
        raise AppError("Map the Job / Project Number column.")
    if (resolved["site_address"] is not None and resolved["billing_address"] is not None
            and resolved["site_address"] == resolved["billing_address"]):
        raise AppError("Site address and billing address must be different columns.")
    jobs = []
    seen = {}
    skipped = 0
    for row in rows:
        number = _cell(row, resolved["job_number"])
        key = job_key(number)
        if not key:
            skipped += 1
            continue
        record = {field: _cell(row, resolved[field]) for field in FIELDS}
        record["job_number"] = number
        record["job_key"] = key
        if key in seen:
            jobs[seen[key]] = record
        else:
            seen[key] = len(jobs)
            jobs.append(record)
    return resolved, jobs, skipped


def _purge_previews():
    now = time.monotonic()
    stale = [token for token, item in _PREVIEWS.items() if now - item["created"] > PREVIEW_TTL]
    for token in stale:
        _PREVIEWS.pop(token, None)


def preview_upload(db, data, filename, meta=None):
    meta = meta or {}
    headers, rows = parse_table(data, filename)
    mapping = detect_mapping(headers)
    if isinstance(meta.get("mapping"), dict):
        mapping, _, _ = apply_mapping(headers, rows, {**{f: mapping[f] for f in FIELDS}, **meta["mapping"]})
    warnings = mapping_warnings(headers, mapping)
    sample = []
    for row in rows[:SAMPLE_ROWS]:
        sample.append({field: _cell(row, mapping[field]) for field in FIELDS})
    token = secrets.token_urlsafe(24)
    with _LOCK:
        _purge_previews()
        _PREVIEWS[token] = {
            "created": time.monotonic(),
            "db": id(db),
            "filename": Path(filename or "jobs.csv").name,
            "headers": headers,
            "rows": rows,
        }
    return {
        "token": token,
        "filename": Path(filename or "jobs.csv").name,
        "headers": headers,
        "fields": [{"id": field, "label": FIELD_LABELS[field]} for field in FIELDS],
        "mapping": mapping,
        "warnings": warnings,
        "row_count": len(rows),
        "sample": sample,
        "preview_rows": rows[:SAMPLE_ROWS],
    }


def _preview(db, token):
    if not isinstance(token, str) or not token:
        raise AppError("Preview the job sheet before importing.", 409)
    with _LOCK:
        _purge_previews()
        item = _PREVIEWS.get(token)
    if not item or item["db"] != id(db):
        raise AppError("Preview the job sheet again before importing.", 409)
    return item


def _site_ready(job):
    return bool(job.get("site_address") or job.get("parcel_id")
                or (job.get("subdivision") and job.get("lot")))


def _match_existing_property(conn, job):
    """Match a job to one existing property using site/parcel/plat only."""
    hits = {}
    parcel = compact(job.get("parcel_id") or "")
    if parcel:
        for row in conn.execute("SELECT id, parcel_id, address FROM properties"):
            if compact(row["parcel_id"]) == parcel or compact(row["parcel_id"]).endswith(parcel):
                hits[row["id"]] = "parcel"
    site = (job.get("site_address") or "").strip()
    if site:
        target = _street(_words(site))
        if len(target) >= 3 and target[0][:1].isdigit():
            for row in conn.execute("SELECT id, address FROM properties WHERE address<>''"):
                street = _street(_words(row["address"]))
                if street == target:
                    hits.setdefault(row["id"], "site_address")
    if job.get("subdivision") and job.get("lot"):
        plat = _plat(job)
        for row in conn.execute(
            "SELECT id, subdivision, lot, block, section FROM properties WHERE subdivision<>'' AND lot<>''"
        ):
            known = _plat(dict(row))
            if known[0] == plat[0] and known[1] == plat[1] and not any(
                    a and b and a != b for a, b in zip(plat[2:], known[2:])):
                hits.setdefault(row["id"], "plat")
    if len(hits) == 1:
        pid, basis = next(iter(hits.items()))
        return pid, basis
    if len(hits) > 1:
        # Prefer parcel, then site address, then plat when they agree on one property.
        for basis in ("parcel", "site_address", "plat"):
            chosen = [pid for pid, kind in hits.items() if kind == basis]
            if len(chosen) == 1 and all(kind == basis or pid == chosen[0] for pid, kind in hits.items()):
                return chosen[0], basis
        return None, "ambiguous"
    return None, ""


def _ensure_property(db, conn, job):
    pid, basis = _match_existing_property(conn, job)
    if pid:
        return pid, basis
    if basis == "ambiguous" or not _site_ready(job):
        if job.get("billing_address") and not _site_ready(job):
            return None, "billing_clue"
        return None, basis or ""
    created = db.save_property_in(conn, None, {
        "address": job.get("site_address") or "",
        "city": job.get("site_city") or "",
        "state": job.get("site_state") or "",
        "zip": job.get("site_zip") or "",
        "parcel_id": job.get("parcel_id") or "",
        "county": job.get("county") or "",
        "owner": job.get("client") or "",
        "subdivision": job.get("subdivision") or "",
        "lot": job.get("lot") or "",
        "block": job.get("block") or "",
        "section": job.get("section") or "",
        "tax_map": job.get("tax_map") or "",
        "notes": f"Created from Ajera job {job['job_number']}.",
    })
    return created["id"], "created"


def resolve_jobs(db, conn):
    rows = conn.execute("SELECT * FROM ajera_jobs").fetchall()
    for row in rows:
        job = dict(row)
        pid, basis = _ensure_property(db, conn, job)
        conn.execute(
            "UPDATE ajera_jobs SET property_id=?, match_basis=?, updated_at=? WHERE id=?",
            (pid, basis, timestamp(), job["id"]),
        )


def import_rows(db, headers, rows, mapping):
    resolved, jobs, skipped = apply_mapping(headers, rows, mapping)
    now = timestamp()
    created = updated = 0
    with db.connection(write=True) as conn:
        for job in jobs:
            existing = conn.execute("SELECT id FROM ajera_jobs WHERE job_key=?", (job["job_key"],)).fetchone()
            values = [job[field] for field in FIELDS]
            if existing:
                assignments = ", ".join(f"{field}=?" for field in FIELDS)
                conn.execute(
                    f"UPDATE ajera_jobs SET {assignments}, job_key=?, updated_at=? WHERE id=?",
                    (*values, job["job_key"], now, existing["id"]),
                )
                updated += 1
            else:
                cols = ", ".join(FIELDS)
                marks = ", ".join("?" for _ in FIELDS)
                conn.execute(
                    f"""INSERT INTO ajera_jobs ({cols}, job_key, imported_at, updated_at)
                        VALUES ({marks}, ?, ?, ?)""",
                    (*values, job["job_key"], now, now),
                )
                created += 1
        resolve_jobs(db, conn)
        invalidate(conn)
    matched = match_folders(db)
    return {
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "jobs": created + updated,
        "mapping": resolved,
        **matched,
    }


def import_preview(db, meta):
    if not isinstance(meta, dict):
        raise AppError("Invalid import request.")
    item = _preview(db, meta.get("token"))
    mapping = meta.get("mapping") or detect_mapping(item["headers"])
    result = import_rows(db, item["headers"], item["rows"], mapping)
    with _LOCK:
        _PREVIEWS.pop(meta.get("token"), None)
    result["filename"] = item["filename"]
    return result


def list_jobs(db, params=None):
    from library import paged
    params = params or {}
    clauses, args = [], []
    text = clean(params.get("q", ""), 160).lower()
    if text:
        like = f"%{text}%"
        clauses.append("""(lower(job_number) LIKE ? OR lower(project_name) LIKE ?
            OR lower(client) LIKE ? OR lower(site_address) LIKE ? OR lower(parcel_id) LIKE ?)""")
        args.extend([like] * 5)
    with db.connection() as conn:
        result = paged(
            conn, params,
            """j.*, p.address AS property_address, p.parcel_id AS property_parcel""",
            "FROM ajera_jobs j LEFT JOIN properties p ON p.id=j.property_id",
            clauses, args, "j.job_number COLLATE NOCASE, j.id",
        )
        counts = conn.execute(
            """SELECT count(*) AS jobs,
                      coalesce(sum(property_id IS NOT NULL),0) AS linked,
                      coalesce(sum(match_basis='billing_clue'),0) AS billing_only
               FROM ajera_jobs"""
        ).fetchone()
    result.update(dict(counts))
    return result


def _norm_path(value):
    return os.path.normcase(str(value or "")).replace("/", os.sep).rstrip("\\/")


def _under(path, folder):
    path_n, folder_n = _norm_path(path), _norm_path(folder)
    return path_n == folder_n or path_n.startswith(folder_n + os.sep)


def _folder_prefixes(location, root=""):
    path = Path(location)
    parts = path.parts
    start = 0
    if root:
        try:
            relative = path.relative_to(root)
            start = len(path.parts) - len(relative.parts)
        except ValueError:
            start = 0
    prefixes = []
    for index in range(start, len(parts) - 1):
        prefixes.append(str(Path(*parts[: index + 1])))
    return prefixes


def _job_keys_in_text(text):
    keys = set()
    compact_text = job_key(text)
    if compact_text:
        keys.add(compact_text)
    for match in _JOB_TOKEN.finditer(text or ""):
        key = job_key(match.group(0))
        if len(key) >= 4 and any(ch.isdigit() for ch in key):
            keys.add(key)
    return keys


def _name_tokens(value):
    return {word for word in _words(value) if len(word) >= 4}


def _linked_files(conn):
    return conn.execute("""
        SELECT d.id, d.property_id, d.project_number, v.filename, v.location, sf.source_id, src.root
        FROM documents d
        JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
        LEFT JOIN source_files sf ON sf.version_id=v.id
        LEFT JOIN sources src ON src.id=sf.source_id
        WHERE v.storage='link' AND coalesce(sf.missing,0)=0 AND coalesce(src.state,'')<>'disabled'
    """).fetchall()


def inherit_document(conn, db, document_id, location, links=None):
    """Assign a newly indexed file when its project folder is already linked."""
    if links is None:
        links = conn.execute("SELECT folder_path, job_id, property_id FROM ajera_folder_links").fetchall()
    if not links:
        return False
    row = conn.execute("SELECT property_id, project_number FROM documents WHERE id=?", (document_id,)).fetchone()
    if not row or row["property_id"] is not None:
        return False
    match = None
    for link in links:
        if _under(location, link["folder_path"]):
            if match is None or len(link["folder_path"]) > len(match["folder_path"]):
                match = link
    if not match:
        return False
    job = conn.execute("SELECT job_number FROM ajera_jobs WHERE id=?", (match["job_id"],)).fetchone()
    now = timestamp()
    project = row["project_number"] or (job["job_number"] if job else "")
    conn.execute(
        "UPDATE documents SET property_id=?, project_number=?, updated_at=? WHERE id=? AND property_id IS NULL",
        (match["property_id"], project, now, document_id),
    )
    conn.execute("DELETE FROM match_candidates WHERE document_id=? AND decision='pending'", (document_id,))
    conn.execute("DELETE FROM county_match_candidates WHERE document_id=? AND decision='pending'", (document_id,))
    db._index(conn, document_id)
    return True


def _assign_folder_files(conn, db, folder_path, property_id, job_number):
    now = timestamp()
    assigned = 0
    for row in _linked_files(conn):
        if row["property_id"] is not None or not _under(row["location"], folder_path):
            continue
        project = row["project_number"] or job_number
        conn.execute(
            "UPDATE documents SET property_id=?, project_number=?, updated_at=? WHERE id=? AND property_id IS NULL",
            (property_id, project, now, row["id"]),
        )
        conn.execute("DELETE FROM match_candidates WHERE document_id=? AND decision='pending'", (row["id"],))
        conn.execute("DELETE FROM county_match_candidates WHERE document_id=? AND decision='pending'", (row["id"],))
        db._index(conn, row["id"])
        assigned += 1
    return assigned


def match_folders(db, *, auto_link=True):
    """Match Ajera jobs to indexed project folders and inherit confident links."""
    with db.connection() as conn:
        jobs = [dict(row) for row in conn.execute("SELECT * FROM ajera_jobs")]
        files = _linked_files(conn)
        existing_links = {row["folder_path"]: dict(row) for row in conn.execute("SELECT * FROM ajera_folder_links")}
        dismissed = {(row["folder_path"], row["job_id"]) for row in conn.execute(
            "SELECT folder_path, job_id FROM folder_match_candidates WHERE decision='dismissed'"
        )}
    if not jobs:
        return {"folders": 0, "auto_linked": 0, "suggested": 0, "inherited": 0}

    by_key = {job["job_key"]: job for job in jobs}
    # Pre-index job name/client tokens by word so folder matching avoids O(files * jobs).
    proj_index = {}
    client_index = {}
    for job in jobs:
        p_words = _name_tokens(job["project_name"])
        if p_words:
            anchor = min(p_words)
            proj_index.setdefault(anchor, []).append((job, p_words))
        c_words = _name_tokens(job["client"])
        if c_words:
            anchor = min(c_words)
            client_index.setdefault(anchor, []).append((job, c_words))
    folder_hits = {}
    for row in files:
        prefixes = _folder_prefixes(row["location"], row["root"] or "")
        chosen = None
        for folder in prefixes:
            name = Path(folder).name
            keys = _job_keys_in_text(name)
            matched_jobs = [by_key[key] for key in keys if key in by_key]
            name_hits = []
            folder_words = _name_tokens(name)
            if not matched_jobs and folder_words:
                seen_jobs = set()
                for token in folder_words:
                    for job, p_words in proj_index.get(token, ()):
                        if p_words <= folder_words and job["id"] not in seen_jobs:
                            name_hits.append((job, "project name"))
                            seen_jobs.add(job["id"])
                for token in folder_words:
                    for job, c_words in client_index.get(token, ()):
                        if c_words <= folder_words and job["id"] not in seen_jobs:
                            name_hits.append((job, "client"))
                            seen_jobs.add(job["id"])
            if matched_jobs or name_hits:
                chosen = (folder, matched_jobs, name_hits)
        if not chosen:
            continue
        folder, matched_jobs, name_hits = chosen
        entry = folder_hits.setdefault(folder, {
            "source_id": row["source_id"],
            "jobs": {},
            "files": [],
            "unassigned": 0,
        })
        entry["files"].append(row["filename"])
        if row["property_id"] is None:
            entry["unassigned"] += 1
        for job in matched_jobs:
            entry["jobs"][job["id"]] = (job, "job number")
        if not matched_jobs:
            for job, signal in name_hits:
                entry["jobs"].setdefault(job["id"], (job, signal))

    auto_linked = suggested = inherited = 0
    now = timestamp()
    with db.connection(write=True) as conn:
        conn.execute("DELETE FROM folder_match_candidates WHERE decision='pending'")
        for folder, entry in folder_hits.items():
            jobs_here = list(entry["jobs"].values())
            if folder in existing_links:
                link = existing_links[folder]
                job = next((item for item in jobs if item["id"] == link["job_id"]), None)
                inherited += _assign_folder_files(
                    conn, db, folder, link["property_id"], job["job_number"] if job else ""
                )
                continue
            unique_number = [pair for pair in jobs_here if pair[1] == "job number"]
            confident = (
                auto_link and len(jobs_here) == 1 and len(unique_number) == 1
                and unique_number[0][0]["property_id"]
                and unique_number[0][0]["match_basis"] not in {"billing_clue", "ambiguous"}
            )
            if confident:
                job = unique_number[0][0]
                conn.execute(
                    """INSERT INTO ajera_folder_links(folder_path,job_id,property_id,source_id,origin,linked_at)
                       VALUES(?,?,?,?,?,?)
                       ON CONFLICT(folder_path) DO UPDATE SET job_id=excluded.job_id,
                         property_id=excluded.property_id, origin=excluded.origin, linked_at=excluded.linked_at""",
                    (folder, job["id"], job["property_id"], entry["source_id"], "auto", now),
                )
                inherited += _assign_folder_files(conn, db, folder, job["property_id"], job["job_number"])
                auto_linked += 1
                continue
            for job, signal in jobs_here:
                if (folder, job["id"]) in dismissed:
                    continue
                reasons = [f"Ajera job {job['job_number']}"]
                if job["project_name"]:
                    reasons.append(job["project_name"])
                reasons.append(f"Matched by {signal}")
                confidence = "Review"
                if job["match_basis"] == "billing_clue" or not job["property_id"]:
                    reasons.append("Billing address is not used to assign a property")
                    if job.get("billing_address"):
                        reasons.append("Billing clue: " + job["billing_address"])
                elif len(jobs_here) > 1:
                    reasons.append("Multiple Ajera jobs match this folder")
                elif signal != "job number":
                    reasons.append("Partial folder match")
                else:
                    confidence = "High" if job["property_id"] else "Review"
                if job["property_id"] and job.get("site_address"):
                    reasons.append("Site " + job["site_address"])
                conn.execute(
                    """INSERT INTO folder_match_candidates
                        (source_id,folder_path,job_id,property_id,reason,confidence,file_count,sample_files,decision)
                       VALUES(?,?,?,?,?,?,?,?, 'pending')
                       ON CONFLICT(folder_path, job_id) DO UPDATE SET
                         property_id=excluded.property_id, reason=excluded.reason,
                         confidence=excluded.confidence, file_count=excluded.file_count,
                         sample_files=excluded.sample_files
                       WHERE folder_match_candidates.decision='pending'""",
                    (entry["source_id"], folder, job["id"], job["property_id"],
                     " · ".join(reasons), confidence, entry["unassigned"] or len(entry["files"]),
                     " · ".join(entry["files"][:3])),
                )
                suggested += 1
        invalidate(conn)
    return {
        "folders": len(folder_hits),
        "auto_linked": auto_linked,
        "suggested": suggested,
        "inherited": inherited,
    }


def folder_queue(db, params=None):
    from library import paged
    params = params or {}
    clauses = ["c.decision='pending'"]
    args = []
    conf = clean(params.get("confidence", ""), 20)
    if conf in ("High", "Review"):
        clauses.append("c.confidence=?")
        args.append(conf)
    if params.get("source_id"):
        clauses.append("c.source_id=?")
        args.append(positive(params["source_id"], "source"))
    text = clean(params.get("q", ""), 160).lower()
    if text:
        like = f"%{text}%"
        clauses.append("""(lower(c.folder_path) LIKE ? OR lower(c.reason) LIKE ?
            OR lower(j.job_number) LIKE ? OR lower(j.project_name) LIKE ?
            OR lower(j.client) LIKE ?)""")
        args.extend([like] * 5)
    with db.connection() as conn:
        result = paged(
            conn, params,
            """c.id, c.source_id, c.folder_path, c.job_id, c.property_id, c.reason, c.confidence,
               c.file_count, c.sample_files, j.job_number, j.project_name, j.client,
               j.site_address, j.billing_address, j.match_basis,
               p.address AS property_address, p.parcel_id AS property_parcel""",
            """FROM folder_match_candidates c
               JOIN ajera_jobs j ON j.id=c.job_id
               LEFT JOIN properties p ON p.id=c.property_id""",
            clauses, args, "c.confidence, c.folder_path, c.id",
        )
    return result


def decide_folder(db, meta):
    if not isinstance(meta, dict):
        raise AppError("Invalid folder suggestion.")
    action = meta.get("action")
    if action not in ("accept", "dismiss"):
        raise AppError("Choose accept or dismiss.")
    candidate_id = positive(meta.get("id"), "suggestion")
    property_id = meta.get("property_id")
    with db.connection(write=True) as conn:
        row = conn.execute(
            """SELECT c.*, j.job_number, j.property_id AS job_property
               FROM folder_match_candidates c JOIN ajera_jobs j ON j.id=c.job_id
               WHERE c.id=?""",
            (candidate_id,),
        ).fetchone()
        if not row or row["decision"] != "pending":
            raise AppError("This folder suggestion has already been reviewed.", 409)
        if action == "dismiss":
            conn.execute("UPDATE folder_match_candidates SET decision='dismissed' WHERE id=?", (candidate_id,))
            return {"id": candidate_id, "decision": "dismissed", "count": 0}
        pid = row["property_id"] or row["job_property"]
        if property_id not in (None, ""):
            pid = positive(property_id, "property")
            if not conn.execute("SELECT 1 FROM properties WHERE id=?", (pid,)).fetchone():
                raise AppError("Property not found.", 404)
        if not pid:
            raise AppError("Choose a property for this folder. Billing addresses are not used to assign one.")
        now = timestamp()
        conn.execute(
            """INSERT INTO ajera_folder_links(folder_path,job_id,property_id,source_id,origin,linked_at)
               VALUES(?,?,?,?,?,?)
               ON CONFLICT(folder_path) DO UPDATE SET job_id=excluded.job_id,
                 property_id=excluded.property_id, origin=excluded.origin, linked_at=excluded.linked_at""",
            (row["folder_path"], row["job_id"], pid, row["source_id"], "review", now),
        )
        assigned = _assign_folder_files(conn, db, row["folder_path"], pid, row["job_number"])
        conn.execute("UPDATE folder_match_candidates SET decision='accepted' WHERE id=?", (candidate_id,))
        conn.execute(
            "UPDATE folder_match_candidates SET decision='dismissed' WHERE folder_path=? AND decision='pending'",
            (row["folder_path"],),
        )
        invalidate(conn)
    return {"id": candidate_id, "decision": "accepted", "count": assigned, "property_id": pid}


def status(db):
    with db.connection() as conn:
        jobs = conn.execute("SELECT count(*) FROM ajera_jobs").fetchone()[0]
        linked = conn.execute("SELECT count(*) FROM ajera_folder_links").fetchone()[0]
        pending = conn.execute(
            "SELECT count(*) FROM folder_match_candidates WHERE decision='pending'"
        ).fetchone()[0]
    return {"jobs": jobs, "linked_folders": linked, "pending_folders": pending}
