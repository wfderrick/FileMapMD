"""Persistent, read-only folder indexing. Source paths come only from an operator."""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
from pathlib import Path
import re
import stat
import threading
import time
import uuid

from ajera import folder_index, inherit_document
from cad_tools import invalidate_missing as invalidate_missing_cad
from catalog_folder import EXTENSIONS, IGNORED_NAMES, is_link
from library import AppError, clean, positive, timestamp, validate_filename
from matching import Matcher
from organization import ADDITIONS, inspect_path
from pdf_index import enqueue_changes, invalidate_missing
from recognition import validate_rules


SCHEMA = """
CREATE TABLE IF NOT EXISTS service_health (
    component TEXT PRIMARY KEY, observed_at TEXT NOT NULL, state TEXT NOT NULL,
    watched INTEGER NOT NULL DEFAULT 0, pending INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, root TEXT NOT NULL UNIQUE,
    extensions TEXT NOT NULL, exclude TEXT NOT NULL,
    interval_minutes INTEGER NOT NULL DEFAULT 0, throttle_ms INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'queued', started_at TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL DEFAULT '', next_scan_at TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '', current_path TEXT NOT NULL DEFAULT '',
    scanned INTEGER NOT NULL DEFAULT 0, created INTEGER NOT NULL DEFAULT 0,
    updated INTEGER NOT NULL DEFAULT 0, unchanged INTEGER NOT NULL DEFAULT 0,
    skipped INTEGER NOT NULL DEFAULT 0, errors INTEGER NOT NULL DEFAULT 0,
    missing INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0,
    generation INTEGER NOT NULL DEFAULT 0, owner TEXT NOT NULL DEFAULT '',
    lease_until TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS source_files (
    version_id INTEGER PRIMARY KEY REFERENCES versions(id),
    source_id INTEGER NOT NULL REFERENCES sources(id),
    missing INTEGER NOT NULL DEFAULT 0, seen INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS source_files_status ON source_files(source_id,missing,version_id);
CREATE INDEX IF NOT EXISTS source_files_generation ON source_files(source_id,seen,missing,version_id);
"""

BATCH_SIZE = 100
LEASE_SECONDS = 120
RETRY_SECONDS = 60

def _after(seconds):
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=seconds)).isoformat(timespec="microseconds")


def _settings(meta, old):
    if not isinstance(meta, dict) or meta.keys() - {"name", "extensions", "exclude", "interval_minutes", "throttle_ms", *ADDITIONS["sources"]}:
        raise AppError("Invalid source settings. Register paths from the server only.")
    values = {**old, **meta}
    name = clean(values["name"], 160)
    if not name:
        raise AppError("Give this source a name.")
    result = {"name": name}
    for key, maximum in (("interval_minutes", 10080), ("throttle_ms", 10000)):
        raw = str(values.get(key, 0))
        if not re.fullmatch(r"[0-9]{1,5}", raw) or int(raw) > maximum:
            raise AppError(f"Enter a number from 0 to {maximum} for {key}.")
        result[key] = int(raw)
    for key in ("extensions", "exclude"):
        raw = values.get(key, [])
        if isinstance(raw, str):
            raw = re.split(r"[,;\n]", raw)
        if not isinstance(raw, list) or len(raw) > 500:
            raise AppError("Use a list of up to 500 entries.")
        items = set()
        for item in raw:
            item = clean(item, 255).casefold()
            if not item:
                continue
            if key == "extensions":
                item = item.removeprefix(".")
                if not re.fullmatch("[a-z0-9_-]{1,30}", item):
                    raise AppError("Use filename extensions such as dwg, dxf, pdf.")
            elif "/" in item or "\\" in item or item in {".", ".."}:
                raise AppError("Exclude folder names only.")
            items.add(item)
        result[key] = json.dumps(sorted(items))
    rules = validate_rules({key: values.get(key, "") for key in ADDITIONS["sources"]})
    result.update({key: rules[key] for key in ADDITIONS["sources"]})
    return result


def _public(row):
    if not row:
        raise AppError("Source not found.", 404)
    source = dict(row)
    for field in ("owner", "generation", "lease_until"):
        del source[field]
    for field in ("extensions", "exclude"):
        source[field] = json.loads(source[field])
    source["enabled"] = source["state"] != "disabled"
    return source


def _get(conn, sid):
    return _public(conn.execute("SELECT * FROM sources WHERE id=?", (positive(sid, "source"),)).fetchone())


def _check_root(root):
    if root.resolve(strict=True) != root or not stat.S_ISDIR(root.lstat().st_mode):
        raise OSError("Source must be an accessible folder without any symlinks or junctions.")


class _Cancelled(Exception):
    pass


class Indexer:
    def __init__(self, db):
        self.db = db
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._worker = None

    def status(self):
        with self.db.connection() as conn:
            return {"items": [_public(row) for row in conn.execute("SELECT * FROM sources ORDER BY id")]}

    def register(self, path, meta):
        root = Path(os.path.abspath(Path(path).expanduser()))
        try:
            if is_link(root.lstat()):
                raise AppError("Select the actual folder instead of a shortcut or junction.")
            root = root.resolve(strict=True)
            _check_root(root)
        except (OSError, RuntimeError) as exc:
            raise AppError(f"Cannot register folder. {exc}") from exc
        if root == self.db.data_dir or self.db.data_dir in root.parents:
            raise AppError("Source must be outside the library data folder.")
        values = _settings(meta, {"name": root.name or str(root)})
        with self.db.connection(write=True) as conn:
            for row in conn.execute("SELECT root FROM sources"):
                other = Path(row["root"])
                if other.is_relative_to(root) or root.is_relative_to(other):
                    raise AppError("This folder overlaps another registered source.", 409)
            sid = conn.execute("""INSERT INTO sources(root,name,interval_minutes,throttle_ms,extensions,exclude,
                                  layout,project_prefix,aliases) VALUES (?,?,?,?,?,?,?,?,?)""", (str(root), *values.values())).lastrowid
            result = _get(conn, sid)
        self._wake.set()
        return result

    def configure(self, source_id, meta):
        with self.db.connection(write=True) as conn:
            old = _get(conn, source_id)
            values = _settings(meta, old)
            state = old["state"] if old["state"] in ("paused", "disabled") else "queued"
            conn.execute("""UPDATE sources SET name=?,interval_minutes=?,throttle_ms=?,extensions=?,exclude=?,
                layout=?,project_prefix=?,aliases=?,state=?,owner='',lease_until='',next_scan_at='' WHERE id=?""", (*values.values(), state, source_id))
            result = _get(conn, source_id)
        self._wake.set()
        return result

    def command(self, source_id, action):
        states = {"scan": "queued", "pause": "paused", "resume": "queued", "disable": "disabled", "enable": "queued"}
        if action not in states:
            raise AppError("Unknown scan action.")
        with self.db.connection(write=True) as conn:
            old = _get(conn, source_id)
            if not old["enabled"] and action not in ("enable", "disable"):
                raise AppError("Enable this source before scanning.", 409)
            conn.execute("""UPDATE sources SET state=?,owner='',lease_until='',next_scan_at='' WHERE id=?""",
                         (states[action], source_id))
            result = _get(conn, source_id)
        self._wake.set()
        return result

    def start(self):
        if self._worker and self._worker.is_alive():
            return
        self._stop.clear()
        self._worker = threading.Thread(target=self._loop, name="source-indexer", daemon=True)
        self._worker.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._worker:
            self._worker.join(timeout=3)

    def _loop(self):
        while not self._stop.is_set():
            self._wake.clear()
            try:
                if self.run_once():
                    continue
            except Exception:
                logging.exception("Index worker unavailable")
            self._wake.wait(2)

    def run_once(self):
        """A short write transaction fences competing processes, even after a crash."""
        token = uuid.uuid4().hex
        now = timestamp()
        with self.db.connection(write=True) as conn:
            row = conn.execute("""SELECT * FROM sources WHERE state='queued'
                OR (state='running' AND lease_until<=?)
                OR (state IN ('idle','offline','error') AND next_scan_at<>'' AND next_scan_at<=?)
                ORDER BY started_at,id LIMIT 1""", (now, now)).fetchone()
            if not row:
                return False
            source = _public(row)
            sid = source["id"]
            generation = row["generation"] + 1
            conn.execute("""UPDATE sources SET owner=?,lease_until=?,state='running',started_at=?,finished_at='',
                next_scan_at='',error='',current_path='',scanned=0,created=0,updated=0,unchanged=0,
                skipped=0,errors=0,generation=? WHERE id=?""", (token, _after(LEASE_SECONDS), now, generation, sid))

        scan = _Scan(self, source, token, generation)
        try:
            scan.run()
            scan.finish("error" if scan.errors else "idle")
        except _Cancelled:
            scan.finish("queued")
        except OSError as exc:
            scan.issue(exc)
            scan.finish("offline")
        except Exception as exc:
            logging.exception("Source %s scan failed", sid)
            scan.issue(exc if isinstance(exc, AppError) else "Scan failed. Check the worker log.")
            scan.finish("error")
        return True


class _Scan:
    def __init__(self, indexer, source, token, generation):
        self.indexer, self.db = indexer, indexer.db
        self.source, self.sid, self.token = source, source["id"], token
        self.root, self.generation = Path(source["root"]), generation
        self.exclude = set(source["exclude"]) | IGNORED_NAMES
        self.extensions = set(source["extensions"]) or EXTENSIONS
        self.rules = {key: source[key] for key in ADDITIONS["sources"]}
        self.delay = source["throttle_ms"] / 1000
        self.batch = []
        self.errors = self.skipped = 0
        self.error = self.current = ""
        self.last = time.monotonic()

    def issue(self, exc):
        self.errors += 1
        self.error = str(exc)[:500]

    def run(self):
        _check_root(self.root)
        with self.db.connection() as conn:
            self.matcher = Matcher(conn)
        self.walk(self.root)
        self.flush()
        _check_root(self.root)
        if not self.errors:
            self.mark_missing()

    def eligible(self, path):
        return (path.suffix[1:].casefold() in self.extensions
                and not path.name.casefold().endswith((".tmp", ".dwl", ".dwl2", ".sv$", ".part", ".crdownload")))

    def inspect_entry(self, entry, skip_dir=None):
        """Share filtering and metadata validation with the bounded pilot."""
        name = entry.name.casefold()
        if name.startswith((".", "~$")) or name in IGNORED_NAMES:
            return None
        path = Path(entry.path)
        if entry.is_dir(follow_symlinks=False):
            if (name in self.exclude or path == self.db.data_dir or path == skip_dir
                    or is_link(entry.stat(follow_symlinks=False))):
                return None
            return path, None
        if not self.eligible(path):
            return None
        return self.inspect_file(path, entry.stat(follow_symlinks=False))

    def inspect_file(self, path, info):
        if is_link(info) or not stat.S_ISREG(info.st_mode):
            return None
        validate_filename(path.name)
        # Bad filenames or historical Windows timestamps must not poison a whole batch.
        try:
            str(path).encode("utf-8")
        except UnicodeError:
            raise AppError("Cannot index this path's text encoding.") from None
        if not -(2**63) <= info.st_mtime_ns < 2**63 or not 0 <= info.st_size < 2**63:
            raise AppError("File timestamp or size is outside the catalog range.")
        return path, info

    def walk(self, folder):
        # A single scandir stream per depth. No list of the share's files in memory.
        with os.scandir(folder) as entries:
            for entry in entries:
                if self.indexer._stop.is_set():
                    raise _Cancelled
                if len(self.batch) >= BATCH_SIZE or time.monotonic() - self.last > 0.5:
                    self.flush()
                try:
                    item = self.inspect_entry(entry)
                    if item is None:
                        self.skipped += 1
                        continue
                    path, info = item
                    if info is None:
                        self.walk(path)
                    else:
                        self.current = str(path.relative_to(self.root))
                        self.batch.append((path, info, self.current))
                        until = time.monotonic() + self.delay
                        while self.delay and (remaining := until - time.monotonic()) > 0:
                            if self.indexer._stop.wait(min(remaining, 0.5)):
                                raise _Cancelled
                            if time.monotonic() - self.last > 0.5:
                                self.flush()
                except (OSError, AppError) as exc:
                    self.issue(exc)

    def guard(self, conn):
        if self.indexer._stop.is_set() or not conn.execute(
            "UPDATE sources SET lease_until=? WHERE id=? AND owner=?",
            (_after(LEASE_SECONDS), self.sid, self.token)
        ).rowcount:
            raise _Cancelled

    def flush(self):
        counts = {"created": 0, "updated": 0, "unchanged": 0}
        with self.db.connection(write=True) as conn:
            self.guard(conn)
            ids, pdfs = [], {}
            links = folder_index(conn)
            for path, info, relative in self.batch:
                facts = inspect_path(path.name, path, relative, self.rules)
                result, version, document = self.db.index_file(conn, path, info, facts=facts)
                counts[result] += 1
                self.matcher.suggest(conn, document, relative, facts)
                if result == "created":
                    inherit_document(conn, self.db, document, path, links=links)
                ids.append(version)
                if path.suffix.lower() == ".pdf":
                    pdfs[version] = (document, result)
            added = restored = 0
            if ids:
                placeholders = ",".join("?" for _ in ids)
                existing = conn.execute(f"""SELECT count(*),coalesce(sum(missing),0) FROM source_files
                    WHERE version_id IN ({placeholders})""", ids).fetchone()
                added, restored = len(ids) - existing[0], existing[1]
                if pdfs:
                    returned = set()
                    if restored:
                        returned = {r[0] for r in conn.execute(f"""SELECT version_id FROM source_files
                            WHERE missing=1 AND version_id IN ({placeholders})""", ids)}
                    enqueue_changes(conn, self.sid, [(doc, vid) for vid, (doc, kind) in pdfs.items()
                                                     if kind != "unchanged" or vid in returned])
                conn.executemany("""INSERT INTO source_files(version_id,source_id,seen) VALUES(?,?,?)
                    ON CONFLICT(version_id) DO UPDATE SET seen=excluded.seen,missing=0""",
                    [(vid, self.sid, self.generation) for vid in ids])
            self.record_progress(conn, ids, counts, added, restored)
        self.batch.clear()
        self.last = time.monotonic()

    def record_progress(self, conn, ids, counts, added, restored):
        conn.execute("""UPDATE sources SET scanned=scanned+?,created=created+?,updated=updated+?,
                unchanged=unchanged+?,total=total+?,missing=missing-?,skipped=?,errors=?,error=?,current_path=?
                WHERE id=?""", (len(ids), *counts.values(), added, restored, self.skipped, self.errors,
                               self.error, self.current, self.sid))

    def mark_missing(self):
        # Compare generations only after a complete walk. Narrowed filters do not
        # imply that a previously cataloged file was deleted.
        last = 0
        while True:
            with self.db.connection() as conn:
                rows = list(conn.execute("""SELECT sf.version_id,v.location FROM source_files sf
                    JOIN versions v ON v.id=sf.version_id WHERE sf.source_id=? AND sf.missing=0
                    AND sf.seen<>? AND sf.version_id>? ORDER BY sf.version_id LIMIT 500""",
                    (self.sid, self.generation, last)))
            if not rows:
                return
            last = rows[-1]["version_id"]
            missing = []
            for row in rows:
                relative = Path(row["location"]).relative_to(self.root)
                if self.eligible(relative) and not any(p.casefold() in self.exclude for p in relative.parts[:-1]):
                    missing.append((row["version_id"],))
            with self.db.connection(write=True) as conn:
                self.guard(conn)
                if missing:
                    conn.executemany("UPDATE source_files SET missing=1 WHERE version_id=?", missing)
                    from matching import mark_versions_ineligible
                    mark_versions_ineligible(conn, [m[0] for m in missing])
                    invalidate_missing(self.db, conn, missing)
                    invalidate_missing_cad(self.db, conn, missing)
                    conn.execute("UPDATE sources SET missing=missing+? WHERE id=?", (len(missing), self.sid))

    def finish(self, state):
        seconds = self.source["interval_minutes"] * 60
        if state == "offline":
            seconds = RETRY_SECONDS
        due = _after(seconds) if seconds and state != "queued" else ""
        with self.db.connection(write=True) as conn:
            conn.execute("""UPDATE sources SET owner='',lease_until='',state=?,finished_at=?,next_scan_at=?,
                errors=?,error=?,current_path='' WHERE id=? AND owner=?""",
                (state, timestamp(), due, self.errors, self.error, self.sid, self.token))
        if state == "idle":
            import logging
            log = logging.getLogger("filemapmd.indexer")
            try:
                import maryland
                import matching
                hub = maryland.CountyHub(self.db)
                try:
                    if any(d.path.exists() for d in hub.directories.values()) or matching.get_settings(self.db)["auto_assign_project"]:
                        jid = matching.record_job_start(self.db, "county_scan", source_id=self.sid, message="Post-scan county match")
                        try:
                            res = matching.suggest_from_counties(self.db, hub, limit=500)
                            matching.record_job_finish(
                                self.db, jid, progress=res["scanned"],
                                total=res["scanned"] + res["remaining"],
                                message=f"Found {res['found']} suggestions; auto-assigned {res['auto_assigned']}",
                            )
                        except Exception as exc:
                            matching.record_job_failure(self.db, jid, exc)
                            log.warning("Post-scan county matching failed for source %s: %s", self.sid, exc)
                finally:
                    hub.close()
            except Exception as exc:
                log.warning("Post-scan county matching setup failed for source %s: %s", self.sid, exc)
            try:
                import ajera
                import matching
                if ajera.status(self.db)["jobs"]:
                    jid = matching.record_job_start(self.db, "ajera_match", source_id=self.sid, message="Post-scan Ajera folder match")
                    try:
                        res = ajera.match_folders(self.db)
                        matching.record_job_finish(
                            self.db, jid, progress=res["folders"], total=res["folders"],
                            message=f"Linked {res['auto_linked']} folders; inherited {res['inherited']} files",
                        )
                    except Exception as exc:
                        matching.record_job_failure(self.db, jid, exc)
                        log.warning("Post-scan Ajera matching failed for source %s: %s", self.sid, exc)
            except Exception as exc:
                log.warning("Post-scan Ajera matching setup failed for source %s: %s", self.sid, exc)
