"""Bounded read-only source measurements using a disposable SQLite catalog."""
from __future__ import annotations

import os
from pathlib import Path
import re
import sqlite3
from statistics import median
import tempfile
from time import monotonic

from catalog_folder import is_link
from indexer import BATCH_SIZE, Indexer, _Scan, _check_root
from library import AppError, CATEGORIES, Library, default_data_dir, file_format
from organization import inspect_path


MAX_ENTRIES = 100_000
MAX_FOLDERS = 5_000
MAX_DEPTH = 128
MAX_SECONDS = 120


class TrialCancelled(AppError):
    def __init__(self):
        super().__init__("Pilot cancelled.")


class _InputError(AppError):
    """Only locally generated messages without source data may reach the caller."""


def scratch_dir():
    """Keep the temporary catalog off UNC paths and mapped network drives."""
    if os.name == "nt":
        import ctypes
        # Reading the configured path directly avoids probing it with a test file.
        location = os.getenv("TMPDIR") or os.getenv("TEMP") or os.getenv("TMP")
        path = Path(location or tempfile.gettempdir()).resolve(strict=True)
        if path.drive.startswith("\\\\") or ctypes.windll.kernel32.GetDriveTypeW(path.anchor) not in (3, 6):
            raise _InputError("Choose a local fixed drive for Windows temporary storage.")
        return path
    return Path(tempfile.gettempdir()).resolve(strict=True)


class _Limit(Exception):
    pass


class _Pass:
    def __init__(self, scan, stage, limit, skip, progress, cancelled):
        self.scan, self.stage, self.limit = scan, stage, limit
        self.skip, self.progress, self.cancelled = skip, progress, cancelled
        self.names = set()
        self.versions = set()
        self.batch = []
        self.counts = dict(created=0, updated=0, unchanged=0, scanned=0, entries=0,
                           folders=0, skipped=0, errors=0, bytes=0, duplicate_names=0,
                           long_paths=0, formats={"CAD": 0, "PDF": 0, "Other": 0},
                           categories=dict.fromkeys(CATEGORIES, 0),
                           missing=None, truncated=False, reason="")

    def check(self, *, force=False):
        now = monotonic()
        if self.progress and (force or now - self.last >= 0.2):
            self.last = now
            self.progress(dict(stage=self.stage, limit=self.limit,
                               scanned=self.counts["scanned"], entries=self.counts["entries"],
                               errors=self.counts["errors"], elapsed_ms=round((now - self.start) * 1000, 2)))
        if self.cancelled and self.cancelled():
            raise TrialCancelled()

    def checkpoint(self):
        self.check()
        # A blocked OS call to an offline share cannot be interrupted by this timer.
        if monotonic() - self.start >= MAX_SECONDS:
            raise _Limit("time_limit")

    def run(self):
        self.start = self.last = monotonic()
        self.check(force=True)
        try:
            _check_root(self.scan.root)
            self.walk(self.scan.root, 0)
            _check_root(self.scan.root)
            self.checkpoint()
        except _Limit as limit:
            self.counts.update(truncated=True, reason=str(limit))
        except OSError:
            self.counts["errors"] += 1
        self.flush()
        elapsed = monotonic() - self.start
        self.counts.update(elapsed_ms=round(elapsed * 1000, 2),
                           files_per_second=round(self.counts["scanned"] / elapsed, 2) if elapsed else 0.0)
        self.check(force=True)
        return self.counts

    def walk(self, folder, depth):
        self.checkpoint()
        counts = self.counts
        if depth > MAX_DEPTH:
            raise _Limit("depth_limit")
        if counts["folders"] >= MAX_FOLDERS:
            raise _Limit("folder_limit")
        with os.scandir(folder) as entries:
            counts["folders"] += 1
            for entry in entries:
                self.checkpoint()
                if counts["entries"] >= MAX_ENTRIES:
                    raise _Limit("entry_limit")
                counts["entries"] += 1
                try:
                    item = self.scan.inspect_entry(entry, self.skip)
                    if item is None:
                        counts["skipped"] += 1
                        continue
                    path, info = item
                    if info is None:
                        self.walk(path, depth + 1)
                        continue
                except TrialCancelled:
                    raise
                except (AppError, OSError, UnicodeError):
                    counts["errors"] += 1
                    continue
                # Look for one additional eligible file so an exact fit is complete.
                if counts["scanned"] >= self.limit:
                    raise _Limit("file_limit")
                counts["scanned"] += 1
                counts["bytes"] += info.st_size
                name = entry.name.casefold()
                counts["duplicate_names"] += name in self.names
                self.names.add(name)
                counts["long_paths"] += len(str(path).encode("utf-16-le")) >= 520
                kind = file_format(entry.name)
                counts["formats"][kind if kind in ("CAD", "PDF") else "Other"] += 1
                facts = inspect_path(entry.name, path, path.relative_to(self.scan.root), self.scan.rules)
                counts["categories"][facts["category"]] += 1
                self.batch.append((path, info, facts))
                if len(self.batch) >= BATCH_SIZE:
                    self.flush()

    def flush(self):
        if not self.batch:
            return
        with self.scan.db.connection(write=True) as conn:
            for path, info, facts in self.batch:
                self.check()
                result, version, _ = self.scan.db.index_file(conn, path, info, facts=facts)
                self.counts[result] += 1
                self.versions.add(version)
        self.batch.clear()


def _search(db, sample):
    sample.stage = "search"
    sample.start = monotonic()
    sample.check(force=True)
    names = sorted(sample.names)
    timings = []
    if names:
        for position in range(5):
            sample.check()
            name = names[position * len(names) // 5]
            tokens = re.findall(r"[^\W_]+", Path(name).stem)
            query = " ".join(tokens[:1 + position % 3]) or name
            start = monotonic()
            db.search_documents({"q": query[:300]})
            timings.append((monotonic() - start) * 1000)
        sample.check()
    return round(median(timings), 3) if timings else None, len(timings)


def run_trial(root, *, limit=1000, settings=None, progress=None, cancelled=None, skip_dir=None):
    """Return aggregates only. Use the concrete SQLite class regardless of server DSN."""
    if type(limit) is not int or not 100 <= limit <= 10_000:
        raise AppError("Choose a pilot size between 100 and 10,000 files.")
    start = monotonic()
    try:
        if cancelled and cancelled():
            raise TrialCancelled()
        path = Path(root).expanduser()
        if is_link(path.lstat()):
            raise _InputError("Select a folder without shortcuts or junctions.")
        path = path.resolve(strict=True)
        _check_root(path)
        data = Path(skip_dir if skip_dir is not None else default_data_dir()).expanduser().resolve()
        if path.is_relative_to(data):
            raise _InputError("Select a source outside the FileMapMD data folder.")
        scratch = scratch_dir()
        if scratch.is_relative_to(path):
            raise _InputError("Select a narrower source that excludes the system temporary folder.")
        with tempfile.TemporaryDirectory(prefix="sitefile-pilot-", dir=scratch) as temp:
            db = Library(temp)
            indexer = Indexer(db)
            # Validate the production filters and run the same file eligibility rules.
            try:
                source = indexer.register(path, {} if settings is None else settings)
            except AppError:
                raise _InputError("Check source access, extensions and excluded folders.") from None
            scan = _Scan(indexer, source, "", 0)
            first = _Pass(scan, "first", limit, data, progress, cancelled)
            repeat = _Pass(scan, "repeat", limit, data, progress, cancelled)
            a, b = first.run(), repeat.run()
            complete = not any(p["errors"] or p["truncated"] for p in (a, b))
            if complete:
                b["missing"] = len(first.versions - repeat.versions)
            search_ms, search_runs = _search(db, repeat if repeat.names else first)
            size = db.database.stat().st_size
    except (_InputError, TrialCancelled):
        raise
    except (AppError, OSError, RuntimeError, sqlite3.Error, ValueError, TypeError, OverflowError):
        raise AppError("Check source access and temporary disk space, then retry the pilot.") from None
    return dict(limit=limit, first=a, repeat=b, catalog_bytes=size, search_ms=search_ms,
                search_runs=search_runs, complete=complete, elapsed_ms=round((monotonic() - start) * 1000, 2))
