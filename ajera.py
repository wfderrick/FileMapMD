"""Import Deltek Ajera job sheets and match them to indexed project folders.

Billing addresses are stored as metadata only. Property matching uses a dedicated
site/project address, parcel/tax ID, or subdivision and lot.
"""
from __future__ import annotations

from collections import defaultdict
import csv
import io
import os
from pathlib import Path, PureWindowsPath
import re
import secrets
import threading
import time
import zipfile
from xml.etree import ElementTree as ET

from library import AppError, clean, compact, positive, timestamp
from matching import _link, _plat, _street, _words, invalidate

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
CREATE TABLE IF NOT EXISTS ajera_holds (
    folder_path TEXT PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES ajera_jobs(id),
    previous_property INTEGER NOT NULL REFERENCES properties(id), previous_origin TEXT NOT NULL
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
_CHILD_PROJECT_TOKEN = re.compile(
    r"(?<![^\W_])(?:[A-Za-z]{2,6}-\d{2,6}|\d{2,4}-\d{2,6}[A-Za-z]?|(?:job|project|proj)[\s._#-]*\d{3,8})(?![^\W_]|-\d)",
    re.I,
)
_DATE_LIKE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_YEAR_LIKE = re.compile(r"^(?:19|20)\d{2}$")
_MONTH_DAY = re.compile(r"^\d{1,2}-\d{1,2}$")
_NON_PROJECT_PREFIX = {"rev", "lot", "sec", "blk", "block", "sheet", "phase", "vol", "part", "div", "fig", "page", "pg", "no"}
_UNRESOLVED_MATCH = {"ambiguous", "County needed", "Incomplete account", "billing_clue"}


def _child_project_keys(name):
    """Return normalized project-shaped tokens in a subfolder name, ignoring years/labels/dates."""
    keys = set()
    text = name or ""
    date_spans = [m.span() for m in re.finditer(r"\d{4}-\d{2}-\d{2}", text)]
    for match in _CHILD_PROJECT_TOKEN.finditer(text):
        raw = match.group(0)
        if _DATE_LIKE.match(raw) or _YEAR_LIKE.match(raw) or _MONTH_DAY.match(raw):
            continue
        if any(start <= match.start() and match.end() <= end for start, end in date_spans):
            continue
        prefix = raw.split("-", 1)[0].casefold()
        if prefix in _NON_PROJECT_PREFIX:
            continue
        key = job_key(raw)
        if key and not _YEAR_LIKE.match(key):
            keys.add(key)
    return keys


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


class _PropertyIndex:
    """Look up normalized site evidence once for an import, including newly created sites."""
    def __init__(self, conn):
        self.by_key = defaultdict(dict)
        for p in conn.execute("SELECT id,parcel_id,address,county,state,city,subdivision,lot,block,section FROM properties"):
            self.add(dict(p))

    @staticmethod
    def keys(p):
        import maryland
        slug = maryland.county_slug_for_property(p)
        raw = p.get("parcel_id") or ""
        pan = maryland.normalize_county_account(slug,raw)
        if raw:
            yield "parcel",compact(pan or raw)
        if p.get("address"):
            street = _street(_words(p["address"]))
            if len(street)>=3 and street[0][:1].isdigit():
                yield "site_address",street
        if p.get("lot") and p.get("subdivision"):
            yield "plat",_plat(p)[:2]

    def add(self, prop):
        for key in self.keys(prop):
            self.by_key[key][prop["id"]] = prop

    def match(self, job):
        import maryland
        site = dict(job,address=job["site_address"],city=job["site_city"],state=job["site_state"])
        slug = maryland.county_slug_for_property(site)
        if (job["site_state"].strip().lower() in ("","md","maryland") and not slug):
            return None, "County needed" if _site_ready(job) else ""
        if slug and job["parcel_id"] and not maryland.normalize_county_account(slug,job["parcel_id"]):
            return None, "Incomplete account"
        hits, conflicts = {}, []
        for key in self.keys(site):
            for pid,p in self.by_key.get(key,{}).items():
                known = maryland.county_slug_for_property(p)
                other_county = (slug != known if slug or known else
                                compact(site["county"])!=compact(p.get("county","")))
                other_state = (site["state"] and p.get("state") and not (slug and known)
                               and compact(site["state"])!=compact(p["state"]))
                other_site = (site["address"] and p.get("address") and
                              _street(_words(site["address"]))!=_street(_words(p["address"])))
                other_plat = any(a and b and a!=b for a,b in zip(_plat(site),_plat(p)))
                other_parcel = False
                if site["parcel_id"] and p.get("parcel_id"):
                    other_parcel = next(self.keys(site)) != next(self.keys(p))
                other_city = (site["city"] and p.get("city") and compact(site["city"])!=compact(p["city"]))
                if other_county or other_state or other_site or other_plat or other_parcel or other_city:
                    conflicts.append(p)
                else:
                    hits.setdefault(pid,key[0])
        if len(hits)==1:
            pid,basis = next(iter(hits.items()))
            if basis=="parcel" or not conflicts:
                return pid,basis
        if hits:
            return None,"ambiguous"
        if conflicts:
            prior = conflicts[0]
            return None,"Conflict with " + " ".join(str(prior.get(k) or "") for k in ("county","parcel_id","address"))
        return None,""


def _ensure_property(db, conn, job, index):
    pid, basis = index.match(job)
    if pid:
        return pid, basis
    if basis or not _site_ready(job):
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
    index.add(created)
    return created["id"], "created"


def _unresolved_basis(basis):
    text = basis or ""
    return text in _UNRESOLVED_MATCH or text.startswith("Conflict")


def resolve_jobs(db, conn, changed):
    if not changed:
        return
    index = _PropertyIndex(conn)
    for key in changed:
        job = dict(conn.execute("SELECT * FROM ajera_jobs WHERE job_key=?", (key,)).fetchone())
        pid, basis = _ensure_property(db, conn, job, index)
        unresolved = _unresolved_basis(basis)
        if job["property_id"] != pid or unresolved:
            # Pause inheritance immediately, even if the subsequent folder scan is interrupted.
            conn.execute("""INSERT INTO ajera_holds(folder_path,job_id,previous_property,previous_origin)
                SELECT folder_path,job_id,property_id,origin FROM ajera_folder_links WHERE job_id=?
                ON CONFLICT(folder_path) DO NOTHING""",(job["id"],))
            # Ambiguous or conflicting rematches keep the prior folder links for review.
            # A confirmed move to a different property still drops automatic inheritance.
            if not unresolved:
                conn.execute("DELETE FROM ajera_folder_links WHERE job_id=?", (job["id"],))
                conn.execute("DELETE FROM folder_match_candidates WHERE job_id=? AND decision='accepted'",(job["id"],))
        conn.execute("UPDATE ajera_jobs SET property_id=?,match_basis=?,updated_at=? WHERE id=?",
                     (pid,basis,timestamp(),job["id"]))


def import_rows(db, headers, rows, mapping):
    resolved, jobs, skipped = apply_mapping(headers, rows, mapping)
    now = timestamp()
    created = updated = 0
    changed = []
    with db.connection(write=True) as conn:
        for job in jobs:
            existing = conn.execute("SELECT * FROM ajera_jobs WHERE job_key=?", (job["job_key"],)).fetchone()
            values = [job[field] for field in FIELDS]
            if existing and all(existing[field]==job[field] for field in FIELDS):
                updated += 1
                continue
            changed.append(job["job_key"])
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
        resolve_jobs(db, conn, changed)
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


def _fs_path(value):
    """Parse both POSIX paths and Windows UNC/backslash paths on any host OS."""
    text = str(value or "")
    if "\\" in text:
        return PureWindowsPath(text)
    return Path(text)


def _norm_path(value):
    return os.path.normcase(str(value or "")).replace("/", os.sep).rstrip("\\/")


def _under(path, folder):
    path_n, folder_n = _norm_path(path), _norm_path(folder)
    return path_n == folder_n or path_n.startswith(folder_n + os.sep)


def _folder_prefixes(location, root=""):
    path = _fs_path(location)
    parts = path.parts
    start = 0
    if root:
        try:
            relative = path.relative_to(_fs_path(root))
            start = len(path.parts) - len(relative.parts)
        except ValueError:
            start = 0
    prefixes = []
    for index in range(start, len(parts) - 1):
        prefixes.append(str(path.__class__(*parts[: index + 1])))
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
    sql = """
        SELECT d.id, d.property_id, v.id AS version_id, v.filename, v.location, sf.source_id, src.root
        FROM documents d
        JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
        LEFT JOIN source_files sf ON sf.version_id=v.id
        LEFT JOIN sources src ON src.id=sf.source_id
        WHERE v.storage='link' AND coalesce(sf.missing,0)=0 AND coalesce(src.state,'')<>'disabled'
    """
    return conn.stream(sql,()) if hasattr(conn,"stream") else conn.execute(sql)


def _scan_files(db):
    with db.connection() as reader:
        yield from _linked_files(reader)


def folder_hold_index(conn):
    """Normalized folder paths whose Ajera inheritance is suspended."""
    return {_norm_path(r[0]) for r in conn.execute("SELECT folder_path FROM ajera_holds")}


def is_location_held(conn, location, holds=None):
    """Return True when any ancestor folder of location has a suspended Ajera hold."""
    if not location:
        return False
    held = folder_hold_index(conn) if holds is None else holds
    if not held:
        return False
    return any(_norm_path(folder) in held for folder in _fs_path(location).parents)


def folder_index(conn):
    """Nearest folder wins. A suspended, unresolved, dismissed, or child-project folder blocks its parent."""
    links = {_norm_path(r["folder_path"]): dict(r) for r in conn.execute("""
        SELECT l.folder_path,l.job_id,l.property_id,j.job_number,j.job_key
        FROM ajera_folder_links l JOIN ajera_jobs j ON j.id=l.job_id""")}
    for row in conn.execute("""SELECT folder_path FROM ajera_holds UNION
            SELECT folder_path FROM folder_match_candidates WHERE decision IN ('pending','dismissed')"""):
        links.setdefault(_norm_path(row[0]), None)
    return links


def _nearest(location, links):
    child_keys = set()
    for folder in _fs_path(location).parents:
        key = _norm_path(folder)
        if key in links:
            entry = links[key]
            if not entry:
                return None
            parent_key = entry.get("job_key") or job_key(entry.get("job_number", ""))
            if any(ck != parent_key for ck in child_keys):
                return None
            return entry
        child_keys.update(_child_project_keys(folder.name))
    return None


def inherit_document(conn, db, document_id, location, links=None):
    links = folder_index(conn) if links is None else links
    if is_location_held(conn, location):
        return False
    match = _nearest(location, links) if links else None
    if not match:
        return False
    return _link(conn, db, document_id, match["property_id"], "Inherited Ajera job " + match["job_number"],
                 None, match["job_number"], automatic=True)


def _assign_folder_files(conn, db, folder_path, property_id, job_number, rows=None):
    """Assign unassigned files in one folder. Rolls back the folder batch if a link fails."""
    batch = secrets.token_hex(16)
    holds = folder_hold_index(conn)
    if _norm_path(folder_path) in holds:
        return 0
    if rows is None:
        links = folder_index(conn)
        rows = [(r["id"], r["version_id"]) for r in _linked_files(conn) if r["property_id"] is None
                and (_nearest(r["location"], links) or {}).get("folder_path") == folder_path]
    conn.execute("SAVEPOINT ajera_assign_folder")
    assigned = 0
    try:
        for doc, version in rows:
            ver_row = conn.execute("""SELECT v.location FROM versions v LEFT JOIN source_files sf ON sf.version_id=v.id
                    LEFT JOIN sources src ON src.id=sf.source_id WHERE v.id=? AND v.storage='link'
                    AND v.id=(SELECT max(id) FROM versions WHERE document_id=?)
                    AND coalesce(sf.missing,0)=0 AND coalesce(src.state,'')<>'disabled'""", (version, doc)).fetchone()
            if not ver_row or is_location_held(conn, ver_row["location"], holds):
                continue
            assigned += _link(conn, db, doc, property_id, "Ajera job " + job_number, batch, job_number, automatic=True)
        conn.execute("RELEASE SAVEPOINT ajera_assign_folder")
    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT ajera_assign_folder")
        conn.execute("RELEASE SAVEPOINT ajera_assign_folder")
        raise
    return assigned


def _jobs_signature(conn):
    row = conn.execute(
        "SELECT count(*), coalesce(max(updated_at),''), coalesce(max(id),0) FROM ajera_jobs"
    ).fetchone()
    return (row[0], row[1], row[2])


def _links_signature(conn):
    row = conn.execute(
        "SELECT count(*), coalesce(max(linked_at),''), coalesce(max(job_id),0) FROM ajera_folder_links"
    ).fetchone()
    return (row[0], row[1], row[2])


def match_folders(db, *, auto_link=True):
    """Match Ajera jobs to indexed project folders and inherit confident links."""
    with db.connection() as conn:
        jobs = [dict(row) for row in conn.execute("SELECT * FROM ajera_jobs")]
        if not jobs:
            return {"folders":0,"auto_linked":0,"suggested":0,"inherited":0}
        holds = {r["folder_path"]:dict(r) for r in conn.execute("SELECT * FROM ajera_holds")}
        existing_links = {row["folder_path"]: dict(row) for row in conn.execute("SELECT * FROM ajera_folder_links")}
        dismissed = {(row["folder_path"], row["job_id"]) for row in conn.execute(
            "SELECT folder_path, job_id FROM folder_match_candidates WHERE decision='dismissed'"
        )}
        jobs_sig = _jobs_signature(conn)
        links_sig = _links_signature(conn)

    by_key = {job["job_key"]: job for job in jobs}
    path_norm = {}
    prefix_cache = {}

    def norm_path(value):
        cached = path_norm.get(value)
        if cached is None:
            cached = _norm_path(value)
            path_norm[value] = cached
        return cached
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
    dismissed_folders = {norm_path(fp) for fp, _jid in dismissed}
    hold_norms = {norm_path(fp) for fp in holds}
    folder_hits = {}
    jobs_by_id = {j["id"]: j for j in jobs}
    for row in _scan_files(db):
        cache_key = (row["location"], row["root"] or "")
        prefixes = prefix_cache.get(cache_key)
        if prefixes is None:
            prefixes = _folder_prefixes(row["location"], row["root"] or "")
            prefix_cache[cache_key] = prefixes
        chosen = None
        chosen_idx = -1
        for idx, folder in enumerate(prefixes):
            prior = holds.get(folder) or existing_links.get(folder)
            if prior:
                chosen = (folder, [jobs_by_id[prior["job_id"]]], [])
                chosen_idx = idx
                continue
            name = _fs_path(folder).name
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
                chosen_idx = idx
        if not chosen:
            continue
        # Never inherit a parent folder across a child folder that represents its own project or hold.
        if chosen_idx < len(prefixes) - 1:
            parent_keys = {j["job_key"] for j in chosen[1]}
            blocked = False
            for child in prefixes[chosen_idx + 1:]:
                child_norm = norm_path(child)
                if child_norm in hold_norms or child_norm in dismissed_folders:
                    blocked = True
                    break
                child_proj_keys = _child_project_keys(_fs_path(child).name)
                if child_proj_keys and any(ck not in parent_keys for ck in child_proj_keys):
                    blocked = True
                    break
            if blocked:
                continue
        folder, matched_jobs, name_hits = chosen
        entry = folder_hits.setdefault(folder, {
            "source_id": row["source_id"],
            "jobs": {},
            "files": [],
            "unassigned": 0,
            "rows": [],
        })
        entry["count"] = entry.get("count",0)+1
        if len(entry["files"])<3:
            entry["files"].append(row["filename"])
        if row["property_id"] is None:
            entry["unassigned"] += 1
            entry["rows"].append((row["id"],row["version_id"]))
        for job in matched_jobs:
            entry["jobs"][job["id"]] = (job, "job number")
        if not matched_jobs:
            for job, signal in name_hits:
                entry["jobs"].setdefault(job["id"], (job, signal))

    auto_linked = suggested = inherited = 0
    now = timestamp()
    with db.connection(write=True) as conn:
        if _jobs_signature(conn) != jobs_sig or _links_signature(conn) != links_sig:
            raise AppError("Ajera jobs or links changed. Run folder matching again.",409)
        conn.execute("DELETE FROM folder_match_candidates WHERE decision='pending'")
        for folder, entry in folder_hits.items():
            jobs_here = list(entry["jobs"].values())
            if folder in existing_links:
                link = existing_links[folder]
                job = jobs_by_id[link["job_id"]]
                inherited += _assign_folder_files(
                    conn, db, folder, link["property_id"], job["job_number"], entry["rows"]
                )
                continue
            unique_number = [pair for pair in jobs_here if pair[1] == "job number"]
            confident = (
                auto_link and folder not in holds and (folder,jobs_here[0][0]["id"]) not in dismissed
                and len(jobs_here) == 1 and len(unique_number) == 1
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
                inherited += _assign_folder_files(conn, db, folder, job["property_id"], job["job_number"],entry["rows"])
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
                if folder in holds:
                    hold = holds[folder]
                    reasons.append(f"Site changed. Inheritance paused for {entry['count']} files. "
                                   f"Previous property #{hold['previous_property']} ({hold['previous_origin']}). "
                                   "Existing assignments will be preserved.")
                elif job["match_basis"].startswith("Conflict"):
                    reasons.extend([job["match_basis"],"Imported site " + " ".join(
                        job[k] for k in ("county","parcel_id","site_address"))])
                elif job["match_basis"] in ("County needed","Incomplete account","ambiguous"):
                    reasons.append(job["match_basis"]+" · "+job["county"]+" "+job["parcel_id"])
                elif job["match_basis"] == "billing_clue" or not job["property_id"]:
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
                     " · ".join(reasons), confidence, entry["unassigned"] or entry["count"],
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


def list_holds(db):
    """List suspended Ajera folder holds with old vs current job property context."""
    with db.connection() as conn:
        from matching import _ensure_doc_groups
        _ensure_doc_groups(conn)
        rows = conn.execute("""
            SELECT h.folder_path, h.job_id, h.previous_property, h.previous_origin,
                   j.job_number, j.project_name, j.property_id AS current_property,
                   j.match_basis, j.site_address, j.county, j.parcel_id,
                   op.address AS previous_address, op.parcel_id AS previous_parcel,
                   np.address AS current_address, np.parcel_id AS current_parcel
            FROM ajera_holds h
            JOIN ajera_jobs j ON j.id=h.job_id
            LEFT JOIN properties op ON op.id=h.previous_property
            LEFT JOIN properties np ON np.id=j.property_id
            ORDER BY h.folder_path""").fetchall()
        items = []
        for row in rows:
            item = dict(row)
            norm = _norm_path(item["folder_path"]).replace("\\", "/").casefold()
            item["file_count"] = conn.execute(
                "SELECT count(*) FROM doc_groups WHERE eligible=1 AND (folder_norm=? OR folder_norm LIKE ?)",
                (norm, norm + "/%"),
            ).fetchone()[0]
            items.append(item)
    return {"total": len(items), "items": items}


def resolve_hold(db, meta):
    """Explicitly resolve a suspended Ajera folder hold: relink, release, or dismiss."""
    if not isinstance(meta, dict):
        raise AppError("Invalid hold action.")
    folder_path = (meta.get("folder_path") or "").strip()
    action = (meta.get("action") or "").strip()
    if not folder_path or action not in ("relink", "release", "dismiss"):
        raise AppError("Choose a valid hold folder and action (relink, release, or dismiss).")
    now = timestamp()
    with db.connection(write=True) as conn:
        hold = conn.execute("SELECT * FROM ajera_holds WHERE folder_path=?", (folder_path,)).fetchone()
        if not hold:
            raise AppError("This hold is no longer active.", 409)
        job = conn.execute("SELECT * FROM ajera_jobs WHERE id=?", (hold["job_id"],)).fetchone()
        assigned = 0
        if action == "relink":
            if not job or not job["property_id"]:
                raise AppError("This Ajera job does not have a confirmed property to link.", 409)
            conn.execute("DELETE FROM ajera_holds WHERE folder_path=?", (folder_path,))
            conn.execute("""
                INSERT INTO ajera_folder_links(folder_path,job_id,property_id,source_id,origin,linked_at)
                VALUES(?,?,?,?, 'manual', ?)
                ON CONFLICT(folder_path) DO UPDATE SET job_id=excluded.job_id,
                  property_id=excluded.property_id, origin='manual', linked_at=excluded.linked_at""",
                (folder_path, job["id"], job["property_id"], None, now),
            )
            assigned = _assign_folder_files(conn, db, folder_path, job["property_id"], job["job_number"])
        elif action == "release":
            conn.execute("DELETE FROM ajera_holds WHERE folder_path=?", (folder_path,))
        else:
            conn.execute("DELETE FROM ajera_holds WHERE folder_path=?", (folder_path,))
            conn.execute(
                "UPDATE folder_match_candidates SET decision='dismissed' WHERE folder_path=? AND job_id=?",
                (folder_path, hold["job_id"]),
            )
        invalidate(conn)
    return {"folder_path": folder_path, "action": action, "assigned": assigned}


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
        conn.execute("DELETE FROM ajera_holds WHERE folder_path=?",(row["folder_path"],))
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


def ensure_holds_fk(conn, *, postgres=False):
    """Add REFERENCES properties(id) on ajera_holds.previous_property for existing catalogs."""
    if postgres:
        exists = conn.execute("""
            SELECT 1 FROM information_schema.key_column_usage
            WHERE table_schema=current_schema() AND table_name='ajera_holds'
              AND column_name='previous_property'
        """).fetchone()
        if exists:
            return
        conn.execute("DELETE FROM ajera_holds WHERE previous_property NOT IN (SELECT id FROM properties)")
        conn.execute("""
            ALTER TABLE ajera_holds
            ADD CONSTRAINT ajera_holds_previous_property_fkey
            FOREIGN KEY (previous_property) REFERENCES properties(id)
        """)
        return
    rows = conn.execute("PRAGMA foreign_key_list(ajera_holds)").fetchall()
    if any((row[2] if not isinstance(row, dict) else row["table"]) == "properties"
           and (row[3] if not isinstance(row, dict) else row["from"]) == "previous_property"
           for row in rows):
        return
    conn.execute("DELETE FROM ajera_holds WHERE previous_property NOT IN (SELECT id FROM properties)")
    conn.execute("""
        CREATE TABLE ajera_holds_new (
            folder_path TEXT PRIMARY KEY,
            job_id INTEGER NOT NULL REFERENCES ajera_jobs(id),
            previous_property INTEGER NOT NULL REFERENCES properties(id),
            previous_origin TEXT NOT NULL
        )
    """)
    conn.execute("""
        INSERT INTO ajera_holds_new(folder_path,job_id,previous_property,previous_origin)
        SELECT folder_path,job_id,previous_property,previous_origin FROM ajera_holds
    """)
    conn.execute("DROP TABLE ajera_holds")
    conn.execute("ALTER TABLE ajera_holds_new RENAME TO ajera_holds")
