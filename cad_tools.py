"""Read-only, on-demand inspection of the current DWG/DXF and local Civil 3D handoff."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import subprocess
import threading

import health
from filemap_env import is_app_env, setting
from library import AppError, positive, timestamp

ROOT = Path(__file__).resolve().parent
READER = ROOT / "cad/bin/Reader/Sitefile.Reader.exe"
PALETTE = ROOT / "cad/bin/Palette/Sitefile.Palette.dll"
MAX_SIZE = 128 * 1024 * 1024
BUSY = threading.BoundedSemaphore(1)
SCHEMA = """
CREATE TABLE IF NOT EXISTS cad_reports (
    document_id INTEGER PRIMARY KEY REFERENCES documents(id),
    version_id INTEGER NOT NULL UNIQUE REFERENCES versions(id),
    checked_at TEXT NOT NULL, report TEXT NOT NULL, body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS cad_family ON document_facts(family,extension,document_id);
"""


def civil_exe():
    if os.name != "nt":
        return None
    configured = setting("ACAD_EXE")
    if configured:
        exe = Path(configured)
        if exe.is_absolute() and exe.name.lower() == "acad.exe" and exe.is_file():
            return exe
        return None
    base = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Autodesk"
    for exe in sorted(base.glob("AutoCAD 20[0-9][0-9]/acad.exe"), reverse=True):
        if (exe.parent / "C3D/AeccDbMgd.dll").is_file():
            return exe
    return None


def status():
    exe = civil_exe()
    return {"reader": READER.is_file(), "civil": exe.parent.name if exe else "",
            "palette": str(PALETTE) if PALETTE.is_file() else ""}


def _drawing(conn, doc, version):
    row = conn.execute("""SELECT v.id,v.document_id,v.filename,v.storage,v.location,v.size,v.mtime_ns,
        coalesce(sf.missing,0) AS missing,coalesce(s.state,'') AS state
        FROM versions v LEFT JOIN source_files sf ON sf.version_id=v.id
        LEFT JOIN sources s ON s.id=sf.source_id
        WHERE v.document_id=? ORDER BY v.id DESC LIMIT 1""", (doc,)).fetchone()
    if not row or Path(row["filename"]).suffix.lower() not in (".dwg", ".dxf"):
        raise AppError("Choose a current DWG or DXF drawing.", 404)
    if version is not None and version != row["id"]:
        raise AppError("Drawing revision changed. Reopen the document.", 409)
    return dict(row)


def _allowed(row):
    if row["missing"] or row["state"] in ("disabled", "offline", "error"):
        raise AppError("Drawing unavailable. Check the source and rescan.", 409)


def _selected(db, meta):
    doc = positive(meta.get("document_id"), "document")
    version = positive(meta.get("version_id"), "version")
    with db.connection() as conn:
        return _drawing(conn, doc, version)


def original(db, meta):
    row = _selected(db, meta)
    _allowed(row)
    if row["storage"] != "link":
        raise AppError("A stored copy has no original project path.", 409)
    handle, checked = db.open_version(row["id"])
    handle.close()
    if row["location"] != checked["location"]:
        raise AppError("Drawing path changed. Reopen the document.", 409)
    return checked["location"]


def launch(db, meta):
    path = original(db, meta)
    exe = civil_exe()
    if not exe:
        raise AppError("Civil 3D is not configured on this workstation.", 409)
    args = [str(exe), "/product", "C3D"]
    loader = exe.parent / "AecBase.dbx"
    if loader.is_file():
        args.extend(["/ld", str(loader)])
    try:
        subprocess.Popen([*args, path], shell=False, cwd=exe.parent, close_fds=True)
    except OSError:
        raise AppError("Windows could not start Civil 3D. Check the installation.") from None
    return {"started": True}


@contextmanager
def _slot():
    if not BUSY.acquire(blocking=False):
        raise AppError("Another drawing is being read. Try again shortly.", 409)
    try:
        yield
    finally:
        BUSY.release()


def _run(ext, handle=None):
    if not READER.is_file():
        raise AppError("Run Setup CAD tools.cmd on the operator computer.", 503)
    env = {k: v for k, v in os.environ.items() if not is_app_env(k) and not k.upper().startswith("PG")}
    try:
        result = subprocess.run([str(READER), ext], stdin=handle or subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=READER.parent,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                env=env, timeout=75, check=True)
    except subprocess.TimeoutExpired:
        raise AppError("The drawing reader exceeded 75 seconds.") from None
    except (OSError, subprocess.SubprocessError):
        raise AppError("Could not read this drawing. Check the file format and .NET 8 Desktop Runtime.") from None
    return result.stdout


def _index_text(report):
    words = [report["version"], report["units"], *report["layers"], *report["text"]]
    for key, value in report["properties"].items():
        if value:
            words.extend([key, value])
    for a in report["attributes"]:
        words.extend([a["block"], a["tag"], a["value"], re.sub(r"[\W_]", "", a["value"])])
    for x in report["references"]:
        words.extend([x["name"], x["path"]])
    return " ".join(words).replace("\0", " ")[:120000]


def inspect(db, meta):
    row = _selected(db, meta)
    _allowed(row)
    if not 0 < row["size"] <= MAX_SIZE:
        raise AppError("Choose a nonempty drawing up to 128 MiB.")
    doc, version = row["document_id"], row["id"]
    with _slot():
        handle, _ = db.open_version(version)
        with handle:
            data = _run(Path(row["filename"]).suffix[1:].lower(), handle)
        if len(data) > 6 * 1024**2:
            raise AppError("The drawing report exceeds the storage limit.")
        report = json.loads(data)
        body = _index_text(report)
        check, _ = db.open_version(version)
        check.close()
        with db.connection(write=True) as conn:
            latest = _drawing(conn, doc, version)
            _allowed(latest)
            if latest["mtime_ns"] != row["mtime_ns"] or latest["size"] != row["size"]:
                raise AppError("Drawing changed during inspection. Rescan the source.", 409)
            conn.execute("""INSERT INTO cad_reports(document_id,version_id,checked_at,report,body)
                VALUES(?,?,?,?,?) ON CONFLICT(document_id) DO UPDATE SET
                version_id=excluded.version_id,checked_at=excluded.checked_at,report=excluded.report,
                body=excluded.body""", (doc, version, timestamp(), data.decode("utf-8"), body))
            db._index(conn, doc)
    return detail(db, doc)


def forget(db, meta):
    doc = positive(meta.get("document_id"), "document")
    version = positive(meta.get("version_id"), "version")
    with db.connection(write=True) as conn:
        _drawing(conn, doc, version)
        conn.execute("DELETE FROM cad_reports WHERE document_id=?", (doc,))
        db._index(conn, doc)
    return {"ok": True}


def invalidate_missing(db, conn, missing):
    ids = [r[0] for r in missing]
    rows = list(conn.execute(f"""SELECT document_id FROM cad_reports
        WHERE version_id IN ({','.join('?' for _ in ids)})""", ids))
    for row in rows:
        conn.execute("DELETE FROM cad_reports WHERE document_id=?", (row[0],))
        db._index(conn, row[0])


def resolve(conn, row, refs):
    # Compare strings against approved catalog paths. Never stat or open a path from a drawing.
    keys = {}
    for ref in refs:
        path = ref["path"].replace("\\", os.sep)
        ref["state"] = "unverified"
        if not path or ":" in os.path.splitdrive(path)[1] or "\0" in path:
            continue
        if not os.path.isabs(path):
            if row["storage"] != "link":
                continue
            path = os.path.join(os.path.dirname(row["location"]), path)
        key = os.path.normcase(os.path.normpath(path))
        keys.setdefault(key, []).append(ref)
    if keys:
        rows = conn.execute(f"""SELECT v.source_key,v.document_id,sf.missing,s.state FROM versions v
            LEFT JOIN source_files sf ON sf.version_id=v.id LEFT JOIN sources s ON s.id=sf.source_id
            WHERE v.source_key IN ({','.join('?' for _ in keys)})""", list(keys))
        for link in rows:
            for ref in keys[link["source_key"]]:
                if link["state"] in ("disabled", "error", "offline"):
                    ref["state"] = "unavailable"
                elif link["missing"]:
                    ref["state"] = "missing"
                else:
                    ref["state"] = "cataloged"
                    ref["document_id"] = link["document_id"]


def _later(old, new):
    a, b = old.strip().upper(), new.strip().upper()
    if a.isascii() and b.isascii() and a.isdigit() and b.isdigit():
        return int(b) > int(a)
    return bool(re.fullmatch("[A-Z]", a) and re.fullmatch("[A-Z]", b) and b > a)


def detail(db, doc):
    with db.connection() as conn:
        row = _drawing(conn, doc, None)
        found = conn.execute("SELECT report,checked_at FROM cad_reports WHERE document_id=? AND version_id=?",
                             (doc, row["id"])).fetchone()
        report = json.loads(found["report"]) if found else None
        if report:
            resolve(conn, row, report["references"])
            report["checked_at"] = found["checked_at"]
    related = []
    groups = health.relationships(db, {"kind": "revision", "document_id": doc})["items"]
    for group in groups:
        current = next((r for r in group["documents"] if r["id"] == doc), None)
        if current:
            for item in group["documents"]:
                if item["id"] != doc and item["revision"] != current["revision"]:
                    related.append(dict(id=item["id"], filename=item["filename"], revision=item["revision"],
                                        later=_later(current["revision"], item["revision"])))
    return dict(report=report, related=related, version_id=row["id"], tools=status(),
                available=not row["missing"] and row["state"] not in ("disabled", "offline", "error"))


def dependencies(db, params=None):
    """Report Xref and resource dependency warnings across inspected drawings (catalog only)."""
    params = params or {}
    only_warnings = params.get("warnings_only") == "1"
    with db.connection() as conn:
        rows = conn.execute("""
            SELECT cr.document_id, cr.version_id, cr.checked_at, cr.report,
                   d.title, d.project_number, d.property_id,
                   v.filename, v.storage, v.location
            FROM cad_reports cr
            JOIN documents d ON d.id=cr.document_id
            JOIN versions v ON v.id=cr.version_id
            LEFT JOIN source_files sf ON sf.version_id=v.id
            LEFT JOIN sources src ON src.id=sf.source_id
            WHERE coalesce(sf.missing,0)=0 AND coalesce(src.state,'')<>'disabled'
            ORDER BY cr.checked_at DESC, cr.document_id DESC
        """).fetchall()
        items = []
        inspected = len(rows)
        warnings = 0
        missing_total = 0
        for row in rows:
            report = json.loads(row["report"])
            refs = report.get("references") or []
            resolve(conn, dict(row), refs)
            bad = [r for r in refs if r.get("state") in ("missing", "unavailable", "unverified")]
            missing_refs = [r for r in refs if r.get("state") == "missing"]
            shortcuts = report.get("shortcuts") or []
            has_warning = bool(bad)
            if has_warning:
                warnings += 1
            missing_total += len(missing_refs)
            if only_warnings and not has_warning:
                continue
            items.append({
                "document_id": row["document_id"],
                "title": row["title"],
                "filename": row["filename"],
                "project_number": row["project_number"],
                "property_id": row["property_id"],
                "checked_at": row["checked_at"],
                "total_refs": len(refs),
                "missing_refs": len(missing_refs),
                "warning_refs": len(bad),
                "shortcut_count": len(shortcuts),
                "references": bad if only_warnings else refs,
            })
    return {
        "inspected": inspected,
        "healthy": inspected - warnings,
        "warnings": warnings,
        "missing_references": missing_total,
        "items": items[:200],
    }


def sample(db):
    with _slot():
        folder = db.data_dir.parent / "Sample drawing"
        folder.mkdir(exist_ok=True)
        path = folder / "26-0182 Grading Exhibit Rev B.dwg"
        if not path.exists():
            payload = _run("sample")
            with path.open("xb") as handle:
                handle.write(payload)
        db.catalog_reference(path, 1)
        with db.connection() as conn:
            version, doc = conn.execute("SELECT id,document_id FROM versions WHERE source_key=?",
                                        (os.path.normcase(str(path.resolve())),)).fetchone()
    inspect(db, dict(document_id=doc, version_id=version))
    return {"document_id": doc}
