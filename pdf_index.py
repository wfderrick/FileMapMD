"""Opt-in content indexing. Scanners enqueue IDs only. One worker reads a PDF at a time."""
import datetime as dt
from functools import lru_cache
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import unicodedata
import uuid

from library import AppError, positive, timestamp
from pdf_task import MAX_BYTES

SCHEMA = """
CREATE TABLE IF NOT EXISTS pdf_controls (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    paused INTEGER NOT NULL DEFAULT 0, start_hour INTEGER NOT NULL DEFAULT 0,
    end_hour INTEGER NOT NULL DEFAULT 0, delay_seconds INTEGER NOT NULL DEFAULT 0,
    next_after TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS pdf_watches (
    scope INTEGER PRIMARY KEY, mode TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pdf_jobs (
    document_id INTEGER PRIMARY KEY REFERENCES documents(id),
    version_id INTEGER NOT NULL UNIQUE REFERENCES versions(id),
    mode TEXT NOT NULL, state TEXT NOT NULL, updated_at TEXT NOT NULL,
    owner TEXT NOT NULL DEFAULT '', lease_until TEXT NOT NULL DEFAULT '',
    total_pages INTEGER NOT NULL DEFAULT 0, pages_read INTEGER NOT NULL DEFAULT 0,
    ocr_pages INTEGER NOT NULL DEFAULT 0, chars INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS pdf_queue ON pdf_jobs(state,updated_at,document_id);
CREATE INDEX IF NOT EXISTS pdf_recent ON pdf_jobs(updated_at DESC,document_id DESC);
CREATE TABLE IF NOT EXISTS pdf_pages (
    document_id INTEGER NOT NULL REFERENCES pdf_jobs(document_id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL, method TEXT NOT NULL, content TEXT NOT NULL,
    PRIMARY KEY(document_id,page_number)
);
CREATE INDEX IF NOT EXISTS pdf_copies ON versions(id) WHERE format='PDF' AND storage='copy';
"""
ROOT = Path(__file__).resolve().parent
DEFAULTS = dict(paused=0, start_hour=0, end_hour=0, delay_seconds=0, next_after="")
MODES = ("auto", "text", "ocr")
INSERT_JOB = """INSERT INTO pdf_jobs(document_id,version_id,mode,state,updated_at)
    VALUES(?,?,?,'queued',?) ON CONFLICT(document_id) DO NOTHING"""
ACTIVE = """LEFT JOIN source_files sf ON sf.version_id=v.id
    LEFT JOIN sources src ON src.id=sf.source_id"""
ELIGIBLE = """v.format='PDF' AND coalesce(sf.missing,0)=0
    AND coalesce(src.state,'')<>'disabled'
    AND NOT EXISTS(SELECT 1 FROM versions newer
                   WHERE newer.document_id=v.document_id AND newer.id>v.id)"""
JOB_FIELDS = """j.document_id,j.version_id,j.state,j.mode,j.updated_at,j.total_pages,
                j.pages_read,j.ocr_pages,j.chars,j.note"""
# Support both printed and compact tax accounts and dashed job numbers.
IDENTIFIER = re.compile(r"\b(?:[a-zA-Z]{1,6}[-/])?\d{1,12}(?:[-/]\d{1,12}){1,4}\b")


def indexed_text(conn, document_id):
    for row in conn.execute("SELECT content FROM pdf_pages WHERE document_id=? ORDER BY page_number",
                            (document_id,)):
        yield row[0]
        yield " ".join(re.sub("[-/]", "", m[0]) for m in IDENTIFIER.finditer(row[0]))


def _fold(value):
    if value.isascii():
        return value.lower()
    return "".join(c for c in unicodedata.normalize("NFD", value.casefold())
                   if unicodedata.category(c) != "Mn")


def attach_hits(conn, documents, query):
    """Only read page text for PDFs on this result page. Prefer the most matching terms."""
    targets = {d["id"]: d for d in documents if d["format"] == "PDF"}
    if not targets:
        return
    terms = set(re.findall(r"[^\W_]+", _fold(query)))
    if not terms:
        return
    # Compile the literal prefixes once per query, avoiding Python work for every word.
    prefix = re.compile(r"(?<![^\W_])(?:" + "|".join(sorted(terms, key=len, reverse=True)) + ")")
    scores = {}
    rows = conn.execute(f"""SELECT document_id,page_number,method,content FROM pdf_pages
        WHERE document_id IN ({','.join('?' for _ in targets)}) ORDER BY document_id,page_number""",
        list(targets))
    for doc, page, method, content in rows:
        if not content or scores.get(doc) == len(terms):
            continue
        folded = _fold(content)
        found = set()
        pos = None
        for token in prefix.finditer(folded):
            if pos is None:
                pos = token.start()
            found.add(token[0])
            if len(found) == len(terms):
                break
        if len(found) < len(terms) and any(t[-1].isdigit() for t in terms):
            for match in IDENTIFIER.finditer(folded):
                compact = prefix.match(re.sub("[-/]", "", match[0]))
                if compact:
                    found.add(compact[0])
                    if pos is None:
                        pos = match.start()
        if len(found) > scores.get(doc, 0):
            start = max(0, pos - 55)
            snippet = ("…" if start else "") + " ".join(content[start:start + 180].split())
            if start + 180 < len(content):
                snippet += "…"
            targets[doc]["pdf_hit"] = dict(number=page, method=method, snippet=snippet)
            scores[doc] = len(found)


def discard(conn, document_id):
    """The caller refreshes doc_search in the same transaction."""
    return conn.execute("DELETE FROM pdf_jobs WHERE document_id=?", (document_id,)).rowcount


def invalidate_missing(db, conn, missing):
    ids = [item[0] for item in missing]
    rows = list(conn.execute(f"""SELECT document_id FROM pdf_jobs
        WHERE version_id IN ({','.join('?' for _ in ids)})""", ids))
    for row in rows:
        discard(conn, row[0])
        db._index(conn, row[0], include_pdf=False)


def enqueue_changes(conn, scope, pairs):
    if not pairs:
        return
    watch = conn.execute("SELECT mode FROM pdf_watches WHERE scope=?", (scope,)).fetchone()
    if watch:
        now = timestamp()
        conn.executemany(INSERT_JOB, [(doc, version, watch[0], now) for doc, version in pairs])


def _invoke(mode, file=None):
    venv = ROOT / ".pdf-venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    python = str(venv) if venv.is_file() else sys.executable
    environment = {k: v for k, v in os.environ.items()
                   if not k.upper().startswith(("PG", "SITEFILE_POSTGRES", "FILEMAP_POSTGRES", "PYTHONPATH", "PYTHONHOME"))}
    try:
        task = subprocess.run([python, "-B", "-s", str(ROOT / "pdf_task.py"), mode],
                              stdin=file if file else subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, cwd=ROOT, env=environment,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                              timeout=240 if file else 20, check=True)
        if mode == "sample":
            return task.stdout
        result = json.loads(task.stdout)
    except subprocess.TimeoutExpired:
        raise AppError("Local PDF processing timed out.") from None
    except (OSError, subprocess.SubprocessError, ValueError):
        raise AppError("PDF tools could not finish. Check Setup PDF tools.cmd and the file.") from None
    if result.get("error"):
        raise AppError(result["error"])
    return result


def process(file, mode):
    return _invoke(mode, file)


def sample_bytes():
    return _invoke("sample")


@lru_cache(maxsize=1)
def capabilities():
    try:
        return _invoke("probe")
    except AppError:
        return {"pdf": False, "ocr": ""}


def _controls(conn):
    row = conn.execute("SELECT * FROM pdf_controls WHERE singleton=1").fetchone()
    return {k: row[k] for k in DEFAULTS} if row else DEFAULTS.copy()


def within_hours(start, end, hour):
    if start == end:
        return True
    return start <= hour < end if start < end else hour >= start or hour < end


def _allowed(settings):
    return (not settings["paused"] and settings["next_after"] <= timestamp()
            and within_hours(settings["start_hour"], settings["end_hour"], dt.datetime.now().hour))


def _bounded(value, maximum, label, minimum=0):
    if not re.fullmatch(r"\d{1,4}", str(value)) or not minimum <= int(value) <= maximum:
        raise AppError(f"Enter {label} between {minimum} and {maximum}.")
    return int(value)


def _scope(conn, meta, allow_disabled=False):
    scope = meta.get("scope")
    if str(scope) == "0":
        return 0
    sid = positive(scope, "source")
    row = conn.execute("SELECT state FROM sources WHERE id=?", (sid,)).fetchone()
    if not row or (row[0] == "disabled" and not allow_disabled):
        raise AppError("Choose an enabled source.", 409)
    return sid


def _queue(conn, meta, mode):
    now = timestamp()
    if "document_id" in meta:
        doc = positive(meta["document_id"], "document")
        version = conn.execute(f"""SELECT v.id FROM versions v {ACTIVE}
            WHERE v.document_id=? AND {ELIGIBLE}""", (doc,)).fetchone()
        if not version:
            raise AppError("Choose an available PDF from an enabled source.", 409)
        if "version_id" in meta and positive(meta["version_id"], "version") != version[0]:
            raise AppError("The document changed. Reopen it before indexing.", 409)
        result = conn.execute("""INSERT INTO pdf_jobs(document_id,version_id,mode,state,updated_at)
            VALUES(?,?,?,'queued',?) ON CONFLICT(document_id) DO UPDATE SET
            state='queued',mode=excluded.mode,updated_at=excluded.updated_at,note='',owner='',lease_until=''
            WHERE pdf_jobs.state NOT IN ('queued','running')""", (doc, version[0], mode, now))
        return result.rowcount

    scope = _scope(conn, meta)
    limit = _bounded(meta.get("limit", 25), 500, "a batch size", 1)
    if scope:
        source = "source_files sf JOIN versions v ON v.id=sf.version_id"
        clause = "sf.source_id=? AND sf.missing=0 AND v.format='PDF'"
        args, order = [scope], "sf.version_id"
    else:
        source = "versions v"
        clause = """v.storage='copy' AND v.format='PDF' AND NOT EXISTS
            (SELECT 1 FROM versions newer WHERE newer.document_id=v.document_id AND newer.id>v.id)"""
        args, order = [], "v.id"
    rows = list(conn.execute(f"""SELECT v.document_id,v.id FROM {source} WHERE {clause}
        AND NOT EXISTS(SELECT 1 FROM pdf_jobs j WHERE j.document_id=v.document_id)
        ORDER BY {order} LIMIT ?""", [*args, limit]))
    if rows:
        conn.executemany(INSERT_JOB, [(doc, version, mode, now) for doc, version in rows])
    return len(rows)


def _after(seconds):
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=seconds)).isoformat(
        timespec="microseconds")


class PDFWorker:
    def __init__(self, db):
        self.db = db
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None

    def start(self):
        if not self._thread or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="PDF indexer", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _loop(self):
        while not self._stop.is_set():
            self._wake.clear()
            try:
                if self.run_once():
                    continue
            except Exception:
                logging.error("PDF indexing paused briefly after a worker error. Check the catalog.")
            self._wake.wait(3)

    def status(self, *, recent_only=False):
        with self.db.connection() as conn:
            settings = _controls(conn)
            # Short polls only check the pending queue and last 20 jobs, even on a large archive.
            pending = bool(conn.execute(
                "SELECT 1 FROM pdf_jobs WHERE state IN ('queued','running') LIMIT 1").fetchone())
            counts = None if recent_only else {
                k: n for k, n in conn.execute("SELECT state,count(*) FROM pdf_jobs GROUP BY state")}
            sources = [dict(s) for s in conn.execute("SELECT id,name,state FROM sources ORDER BY name,id")]
            watches = dict((s, m) for s, m in conn.execute("SELECT scope,mode FROM pdf_watches"))
            recent = [dict(r) for r in conn.execute(f"""SELECT {JOB_FIELDS},d.title,v.filename FROM pdf_jobs j
                JOIN documents d ON d.id=j.document_id JOIN versions v ON v.id=j.version_id
                ORDER BY j.updated_at DESC,j.document_id DESC LIMIT 20""")]
        return dict(controls=settings, counts=counts, pending=pending, sources=sources, watches=watches,
                    recent=recent, tools=capabilities(), allowed=_allowed(settings))

    def detail(self, doc):
        doc = positive(doc, "document")
        with self.db.connection() as conn:
            version = conn.execute(f"""SELECT v.id,v.format,coalesce(sf.missing,0) AS missing,
                coalesce(src.state,'') AS state FROM versions v {ACTIVE}
                WHERE v.document_id=? ORDER BY v.id DESC LIMIT 1""", (doc,)).fetchone()
            if not version or version["format"] != "PDF":
                raise AppError("Current PDF not found.", 404)
            job = conn.execute(f"""SELECT {JOB_FIELDS} FROM pdf_jobs j
                WHERE j.document_id=? AND j.version_id=?""", (doc, version["id"])).fetchone()
            pages = [dict(row) for row in conn.execute("""SELECT p.page_number AS number,p.method,
                p.content AS text FROM pdf_pages p JOIN pdf_jobs j ON j.document_id=p.document_id
                WHERE j.document_id=? AND j.version_id=? ORDER BY page_number""", (doc, version["id"]))]
        return dict(job=dict(job) if job else None, pages=pages, version_id=version["id"],
                    available=not version["missing"] and version["state"] != "disabled")

    def command(self, meta):
        action = meta.get("action")
        mode = meta.get("mode", "auto")
        if mode not in MODES and not (action == "watch" and mode == "off"):
            raise AppError("Choose a PDF reading mode.")
        result = {"ok": True}
        with self.db.connection(write=True) as conn:
            if action == "queue":
                result["queued"] = _queue(conn, meta, mode)
            elif action == "watch":
                sid = _scope(conn, meta, allow_disabled=mode == "off")
                if mode == "off":
                    conn.execute("DELETE FROM pdf_watches WHERE scope=?", (sid,))
                else:
                    conn.execute("""INSERT INTO pdf_watches(scope,mode) VALUES(?,?)
                        ON CONFLICT(scope) DO UPDATE SET mode=excluded.mode""", (sid, mode))
            elif action == "forget":
                doc = positive(meta.get("document_id"), "document")
                if "version_id" in meta:
                    version = positive(meta["version_id"], "version")
                    if not conn.execute("SELECT 1 FROM pdf_jobs WHERE document_id=? AND version_id=?",
                                        (doc, version)).fetchone():
                        raise AppError("The PDF changed. Reopen the document.", 409)
                if discard(conn, doc):
                    self.db._index(conn, doc, include_pdf=False)
            elif action in ("settings", "pause", "resume"):
                conn.execute("INSERT INTO pdf_controls(singleton) VALUES(1) ON CONFLICT(singleton) DO NOTHING")
                if action == "settings":
                    start = _bounded(meta.get("start_hour"), 23, "a start hour")
                    end = _bounded(meta.get("end_hour"), 23, "an end hour")
                    delay = _bounded(meta.get("delay_seconds"), 600, "a delay")
                    conn.execute("""UPDATE pdf_controls SET start_hour=?,end_hour=?,delay_seconds=?,
                        next_after='' WHERE singleton=1""", (start, end, delay))
                else:
                    conn.execute("UPDATE pdf_controls SET paused=? WHERE singleton=1", (int(action == "pause"),))
            else:
                raise AppError("Unknown PDF action.")
        self._wake.set()
        return result

    def _claim(self):
        # The read-only fast path keeps idle workers out of the catalog write lock.
        with self.db.connection() as conn:
            if not _allowed(_controls(conn)) or not conn.execute(
                    "SELECT 1 FROM pdf_jobs WHERE state IN ('queued','running') LIMIT 1").fetchone():
                return None
        # A worker without PDF tools must leave the backlog for one that can read it.
        if not capabilities()["pdf"]:
            return None
        with self.db.connection(write=True) as conn:
            now = timestamp()
            if not _allowed(_controls(conn)) or conn.execute(
                    "SELECT 1 FROM pdf_jobs WHERE state='running' AND lease_until>?", (now,)).fetchone():
                return None
            # Recover unfinished jobs after a worker restart. Disabled sources stay queued.
            conn.execute("""UPDATE pdf_jobs SET state='queued',owner='',lease_until=''
                WHERE state='running' AND lease_until<=?""", (now,))
            row = conn.execute(f"""SELECT j.document_id,j.version_id,j.mode,v.size FROM pdf_jobs j
                JOIN versions v ON v.id=j.version_id {ACTIVE}
                WHERE j.state='queued' AND {ELIGIBLE}
                ORDER BY j.updated_at,j.document_id LIMIT 1""").fetchone()
            if not row:
                return None
            token = uuid.uuid4().hex
            conn.execute("""UPDATE pdf_jobs SET state='running',owner=?,lease_until=?,updated_at=?
                WHERE document_id=?""", (token, _after(360), now, row["document_id"]))
            return dict(row, owner=token)

    def run_once(self):
        job = self._claim()
        if not job:
            return False
        try:
            if job["size"] > MAX_BYTES:
                raise AppError("PDF exceeds the 128 MiB limit.")
            handle, version = self.db.open_version(job["version_id"])
            with handle:
                result = process(handle, job["mode"])
            # Network files can be replaced while the PDF is being read.
            if version["storage"] == "link":
                check, _ = self.db.open_version(job["version_id"])
                check.close()
        except AppError as exc:
            self._finish(job, error=str(exc))
        except Exception:
            self._finish(job, error="Could not read this PDF. Check the file and PDF tools.")
        else:
            self._finish(job, result)
        return True

    def _finish(self, job, result=None, error=""):
        doc = job["document_id"]
        with self.db.connection(write=True) as conn:
            # Revisions, rescans, forgetting and expired leases invalidate the token.
            current = conn.execute(f"""SELECT j.chars,src.state AS source_state FROM pdf_jobs j
                JOIN versions v ON v.id=j.version_id {ACTIVE}
                WHERE j.document_id=? AND j.version_id=? AND j.owner=? AND j.state='running'""",
                (doc, job["version_id"], job["owner"])).fetchone()
            if not current:
                return
            if current["source_state"] == "disabled":
                conn.execute("UPDATE pdf_jobs SET state='queued',owner='',lease_until='' WHERE document_id=?",
                             (doc,))
                return
            settings = _controls(conn)
            if settings["delay_seconds"]:
                conn.execute("UPDATE pdf_controls SET next_after=? WHERE singleton=1",
                             (_after(settings["delay_seconds"]),))
            if error:
                if current["chars"]:
                    error += " Previous text retained."
                conn.execute("""UPDATE pdf_jobs SET state='failed',owner='',lease_until='',updated_at=?,
                    note=? WHERE document_id=?""", (timestamp(), error, doc))
                return
            pages = result["pages"]
            warnings = list(result["warnings"])
            if result["truncated"]:
                warnings.append("Stopped at the page or character limit.")
            count = sum(len(page["text"]) for page in pages)
            state = "partial" if warnings else ("ready" if count else "empty")
            conn.execute("DELETE FROM pdf_pages WHERE document_id=?", (doc,))
            if pages:
                conn.executemany("""INSERT INTO pdf_pages(document_id,page_number,method,content)
                    VALUES(?,?,?,?)""", [(doc, page["number"], page["method"], page["text"]) for page in pages])
            conn.execute("""UPDATE pdf_jobs SET state=?,owner='',lease_until='',updated_at=?,note=?,
                total_pages=?,pages_read=?,ocr_pages=?,chars=? WHERE document_id=?""",
                (state, timestamp(), " ".join(warnings), result["total_pages"], len(pages),
                 sum(p["method"] == "ocr" for p in pages), count, doc))
            self.db._index(conn, doc)
