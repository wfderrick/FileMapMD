"""Run isolated, bounded metadata pilots for the local operator console or CLI."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import secrets
import tempfile
import threading

from indexer import _settings
from library import AppError, default_data_dir, timestamp
from pilot_engine import TrialCancelled, run_trial, scratch_dir
from pilot_sample import create_sample


PILOT_FILTERS = {"extensions", "exclude", "layout", "project_prefix", "aliases"}


def validate_options(limit, settings):
    if type(limit) is not int or not 100 <= limit <= 10_000:
        raise AppError("Choose a pilot size between 100 and 10,000 files.")
    if set(settings) - PILOT_FILTERS or any(
            not isinstance(value, str) or len(value) > 4096 for value in settings.values()):
        raise AppError("Use comma-separated file extensions and folder names.")
    _settings(settings, {"name": "Pilot"})


def measure(root, limit, settings, skip_dir, progress=None, cancelled=None):
    """Only a missing root selects the generated sample. Never open a live database."""
    validate_options(limit, settings)
    started = timestamp()
    options = dict(limit=limit, progress=progress, cancelled=cancelled, skip_dir=skip_dir)
    if root is None:
        if settings:
            raise AppError("Filters apply only to selected project folders.")
        with tempfile.TemporaryDirectory(prefix="sitefile-fixture-", dir=scratch_dir()) as tmp:
            def preparing(count):
                if progress:
                    progress(dict(stage="prepare", scanned=count, limit=limit))
            sample = Path(tmp) / "Projects"
            create_sample(sample, limit, progress=preparing, cancelled=cancelled)
            report = run_trial(sample, **options)
    else:
        report = run_trial(root, settings=settings, **options)
    return dict(mode="sample" if root is None else "folder", backend="temporary-sqlite",
                started_at=started, finished_at=timestamp(), filtered=any(settings.values()), **report)


class PilotJobs:
    """One active pilot per console library. Keep five aggregate reports in memory."""
    def __init__(self, data_dir):
        self.data_dir = data_dir
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread = None
        self._job = {"state": "idle"}
        self._reports = []

    def status(self):
        with self._lock:
            return {**self._job, "reports": self._reports}

    def start(self, root, limit, settings):
        validate_options(limit, settings)
        with self._lock:
            if self._job["state"] in ("running", "stopping"):
                raise AppError("A pilot is already running.", 409)
            self._cancel.clear()
            self._job = dict(id=secrets.token_hex(12), state="running",
                             mode="sample" if root is None else "folder",
                             progress=dict(stage="prepare", scanned=0, limit=limit))
            self._thread = threading.Thread(target=self._run, args=(root, limit, settings),
                                            name="sitefile-pilot", daemon=False)
            try:
                self._thread.start()
            except RuntimeError:
                self._job = {"state": "idle"}
                self._thread = None
                raise AppError("Could not start the pilot. Try again.", 503) from None
            return dict(self._job)

    def cancel(self, job_id):
        with self._lock:
            if self._job["state"] not in ("running", "stopping") or job_id != self._job["id"]:
                raise AppError("This pilot has ended. Refresh the results.", 409)
            self._job["state"] = "stopping"
            self._cancel.set()
            return dict(self._job)

    def close(self):
        self._cancel.set()
        if self._thread:
            self._thread.join()

    def _progress(self, progress):
        with self._lock:
            self._job["progress"] = progress

    def _run(self, root, limit, settings):
        try:
            report = measure(root, limit, settings, self.data_dir,
                             self._progress, self._cancel.is_set)
        except (TrialCancelled, InterruptedError):
            final = {"state": "cancelled"}
        except AppError as exc:
            final = {"state": "failed", "error": str(exc)}
        except Exception:
            # Exception text and tracebacks may include private file paths.
            final = {"state": "failed", "error": "Pilot failed. Check folder access and temporary disk space."}
        else:
            final = {"state": "finished"}
        with self._lock:
            if self._cancel.is_set():
                final = {"state": "cancelled"}
            if final["state"] == "finished":
                self._reports = [report, *self._reports[:4]]
            self._job = final


def main(argv=None):
    parser = argparse.ArgumentParser(description="Measure two bounded scans in a temporary SQLite catalog.")
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--sample", action="store_true", help="generate fictional project files")
    choice.add_argument("--folder", help="approved project directory or UNC path")
    parser.add_argument("--limit", type=int, default=1000, help="eligible files per pass, 100 to 10000")
    parser.add_argument("--extensions", help="comma-separated extensions for a project folder")
    parser.add_argument("--layout", help="folder recognition template")
    parser.add_argument("--aliases", help="custom file type abbreviations")
    parser.add_argument("--project-prefix", help="project number prefix")
    parser.add_argument("--exclude", help="comma-separated folder names to skip")
    parser.add_argument("--data-dir", type=Path, default=default_data_dir(),
                        help="active library folder to exclude")
    parser.add_argument("--output", type=Path, help="write a new JSON file outside the scanned tree")
    args = parser.parse_args(argv)
    if args.folder is not None:
        if not args.folder.strip():
            parser.error("Supply a project folder path.")
        args.folder = Path(args.folder)
    settings = {k: v for k, v in vars(args).items() if k in PILOT_FILTERS and v}
    try:
        if args.output and args.folder and args.output.expanduser().resolve().is_relative_to(
                args.folder.expanduser().resolve()):
            raise AppError("Keep the report outside the project folder.")
        report = measure(args.folder, args.limit, settings, args.data_dir)
        data = json.dumps(report, indent=2)
        if args.output:
            with args.output.expanduser().open("x", encoding="utf-8") as stream:
                print(data, file=stream)
        else:
            print(data)
        return 0 if report["complete"] and report["repeat"]["scanned"] else 2
    except KeyboardInterrupt:
        parser.exit(130, "Pilot stopped.\n")
    except AppError as exc:
        parser.exit(1, f"{exc}\n")
    except FileExistsError:
        parser.exit(1, "Choose a new report filename. No file was overwritten.\n")
    except (OSError, RuntimeError):
        parser.exit(1, "Check temporary storage, folder access and the report destination.\n")


if __name__ == "__main__":
    raise SystemExit(main())
