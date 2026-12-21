"""Optional native file notifications. Scheduled scans remain authoritative for deletions."""
from collections import defaultdict
import logging
import os
from pathlib import Path
import threading
import time

from catalog_folder import IGNORED_NAMES, is_link
from indexer import BATCH_SIZE, _Cancelled, _Scan, _check_root, _public
from library import AppError
from matching import Matcher, revision


class Delta(_Scan):
    """Re-use classification, matching, CAD invalidation and PDF hooks from a full scan."""
    def guard(self, conn):
        if revision(conn) != self.matcher_key or self.indexer._stop.is_set() or not conn.execute(
            "SELECT 1 FROM sources WHERE id=? AND state='idle' AND generation=? AND interval_minutes>0",
            (self.sid, self.generation)
        ).fetchone():
            raise _Cancelled

    def record_progress(self, conn, ids, counts, added, restored):
        # Preserve the last full walk's counters and reconciliation deadline.
        conn.execute("UPDATE sources SET total=total+?, missing=missing-? WHERE id=?",
                     (added, restored, self.sid))

    def apply(self, paths):
        _check_root(self.root)
        for path in paths:
            if not self.eligible(path) or not path.is_relative_to(self.root):
                continue
            relative = path.relative_to(self.root)
            if (any(part.startswith((".", "~$")) or part.casefold() in IGNORED_NAMES
                    or ":" in part for part in relative.parts)
                    or any(part.casefold() in self.exclude for part in relative.parts[:-1])
                    or path.is_relative_to(self.db.data_dir)):
                continue
            try:
                parent = self.root
                for part in relative.parts[:-1]:
                    parent /= part
                    if is_link(parent.lstat()):
                        break
                else:
                    if path.resolve(strict=True) != path:
                        continue
                    item = self.inspect_file(path, path.lstat())
                    if item:
                        self.batch.append((*item, str(relative)))
            except (FileNotFoundError, NotADirectoryError, AppError):
                continue
        if self.batch:
            with self.db.connection() as conn:
                key = self.matcher_key = revision(conn)
                cached = getattr(self.indexer, "_change_matcher", None)
                if not cached or cached[0] != key:
                    cached = self.indexer._change_matcher = (key, Matcher(conn))
                self.matcher = cached[1]
            self.flush()


def observe(root, send):
    from watchdog.events import FileSystemEventHandler
    from watchdog.observers import Observer

    class Handler(FileSystemEventHandler):
        def on_any_event(self, event):
            if event.event_type == "events_lost":
                send(None)
            elif event.event_type in ("created", "modified", "moved") and not event.is_directory:
                send(Path(event.dest_path or event.src_path))
            # Deletions and old paths of renames need a complete, successful walk.

    _check_root(root)
    if os.name == "nt":
        from watchdog.observers import winapi
        observer = Observer(notify_filter=winapi.FILE_NOTIFY_CHANGE_FILE_NAME |
                            winapi.FILE_NOTIFY_CHANGE_DIR_NAME | winapi.FILE_NOTIFY_CHANGE_SIZE |
                            winapi.FILE_NOTIFY_CHANGE_LAST_WRITE)
    else:
        observer = Observer()
    observer.schedule(Handler(), str(root), recursive=True)
    observer.start()
    return observer


class Monitor:
    def __init__(self, worker):
        self.worker = worker
        self.lock = threading.Lock()
        self.observers = {}
        self.pending = defaultdict(dict)
        self.rescan = set()
        self.next_sync = 0
        self.degraded = False

    def submit(self, sid, path):
        with self.lock:
            if sid in self.rescan:
                return
            if path is None or len(self.pending[sid]) >= 5000:
                self.pending.pop(sid, None)
                self.rescan.add(sid)
            else:
                self.pending[sid][path] = time.monotonic() + 2

    def remove(self, sid):
        observer = self.observers.pop(sid)
        observer.stop()
        observer.join(timeout=3)
        with self.lock:
            self.pending.pop(sid, None)
            self.rescan.discard(sid)

    def close(self):
        for sid in list(self.observers):
            self.remove(sid)

    def sync(self):
        with self.worker.db.connection() as conn:
            sources = dict(conn.execute("""SELECT id,root FROM sources
                WHERE interval_minutes>0 AND state IN ('idle','queued','running')"""))
        for sid, observer in list(self.observers.items()):
            if (sid not in sources or not observer.is_alive() or not observer.emitters
                    or not all(e.is_alive() for e in observer.emitters)):
                self.remove(sid)
        for sid, root in sources.items():
            if sid not in self.observers:
                try:
                    self.observers[sid] = observe(Path(root), lambda path, key=sid: self.submit(key, path))
                except (OSError, RuntimeError):
                    logging.warning("Source %s notifications unavailable. Scheduled scan remains enabled.", sid)
        self.degraded = len(self.observers) != len(sources)
        self.next_sync = time.monotonic() + 30

    def tick(self):
        if time.monotonic() >= self.next_sync:
            self.sync()
        with self.lock:
            dirty = set(self.pending) | self.rescan
        for sid in dirty:
            with self.worker.db.connection() as conn:
                row = conn.execute("SELECT * FROM sources WHERE id=?", (sid,)).fetchone()
            if not row or row["state"] != "idle" or not row["interval_minutes"]:
                continue
            with self.lock:
                full = sid in self.rescan
                self.rescan.discard(sid)
                now = time.monotonic()
                paths = [p for p, due in self.pending[sid].items() if due <= now][:BATCH_SIZE]
                for path in paths:
                    del self.pending[sid][path]
                if not self.pending[sid]:
                    del self.pending[sid]
            if full:
                with self.worker.db.connection(write=True) as conn:
                    conn.execute("""UPDATE sources SET state='queued' WHERE id=? AND state='idle'
                                 AND interval_minutes>0""", (sid,))
            elif paths:
                try:
                    Delta(self.worker, _public(row), "", row["generation"]).apply(paths)
                except _Cancelled:
                    for path in paths:
                        self.submit(sid, path)
                except (OSError, AppError):
                    logging.warning("Source %s changes deferred to scheduled reconciliation.", sid)
        with self.lock:
            return ("degraded" if self.degraded else "running", len(self.observers),
                    sum(map(len, self.pending.values())) + len(self.rescan))
