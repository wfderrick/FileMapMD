"""Manage approved roots and run FileMapMD without a browser or desktop session."""
import argparse
import json
import logging
from pathlib import Path
import sys

from indexer import Indexer
from pdf_index import PDFWorker
from library import AppError, default_data_dir, open_library


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=default_data_dir())
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("enrich", help="classify existing catalog rows from stored paths without opening files")
    commands.add_parser("list", help="report current source states and counters")
    run = commands.add_parser("run", help="run the continuous background worker")
    run.add_argument("--watch", action="store_true", help="accelerate updates on scheduled sources")
    run.add_argument("--require-postgres", action="store_true", help="refuse accidental local SQLite fallback")
    commands.add_parser("pdf-status", help="report PDF queue and local tools")
    commands.add_parser("pdf-once", help="process one eligible queued PDF")
    commands.add_parser("once", help="process one queued or due source, then exit")
    for name in ("scan", "pause", "resume", "disable", "enable", "settings", "add"):
        cmd = commands.add_parser(name)
        if name == "add":
            cmd.add_argument("root", type=Path, help="approved local project directory or UNC path")
        else:
            cmd.add_argument("id", type=int, help="source number shown by list")
        if name in ("add", "settings"):
            cmd.add_argument("--name")
            cmd.add_argument("--extensions", help="comma-separated extensions, empty for all supported")
            cmd.add_argument("--exclude", help="comma-separated directory names")
            cmd.add_argument("--layout", help="folder prefix such as {subdivision}/{lot}")
            cmd.add_argument("--project-prefix", help="project number prefix such as CE")
            cmd.add_argument("--aliases", help="type codes such as SP=Site plan,HLP=House location")
            cmd.add_argument("--interval-minutes", type=int, help="0 for manual scans")
            cmd.add_argument("--throttle-ms", type=int, help="delay per file")
    opts = parser.parse_args()
    logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
    if getattr(opts, "require_postgres", False):
        from filemap_env import setting
        if not setting("POSTGRES_DSN"):
            raise AppError("The server worker requires FILEMAP_POSTGRES_DSN.")
    worker = Indexer(open_library(opts.data_dir))
    pdf = PDFWorker(worker.db)
    settings = {k: v for k, v in vars(opts).items()
                if v is not None and k in ("name", "extensions", "exclude", "interval_minutes", "throttle_ms",
                                          "layout", "project_prefix", "aliases")}
    if opts.action == "run":
        import threading
        import signal
        done = threading.Event()
        def finish(*_):
            done.set()
        signal.signal(signal.SIGTERM, finish)
        signal.signal(signal.SIGINT, finish)
        from server_ops import heartbeat
        import time
        monitor = None
        if opts.watch:
            import watchdog
            from changes import Monitor
            monitor = Monitor(worker)
        worker.start()
        pdf.start()
        print("FileMapMD indexer running. Press Ctrl+C to stop.", flush=True)
        try:
            next_report = 0
            while not done.is_set():
                if not worker._worker.is_alive() or not pdf._thread.is_alive():
                    raise AppError("Indexing thread stopped unexpectedly.")
                report = monitor.tick() if monitor else ("scheduled", 0, 0)
                if time.monotonic() >= next_report:
                    heartbeat(worker.db, *report)
                    next_report = time.monotonic() + 20
                done.wait(1)
        finally:
            if monitor:
                monitor.close()
            worker.stop()
            pdf.stop()
            heartbeat(worker.db, "stopped")
        return
    if opts.action in ("pdf-status", "pdf-once"):
        if opts.action == "pdf-once":
            pdf.run_once()
        result = pdf.status()
    elif opts.action == "enrich":
        from organization import enrich
        result = {"processed": enrich(worker.db)}
    elif opts.action == "add":
        settings.setdefault("name", opts.root.name or "Network share")
        result = worker.register(opts.root, settings)
    elif opts.action == "settings":
        result = worker.configure(opts.id, settings)
    elif opts.action in ("once", "list"):
        if opts.action == "once":
            worker.run_once()
        result = worker.status()
    else:
        result = worker.command(opts.id, opts.action)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (AppError, OSError) as exc:
        sys.exit(f"Indexer stopped. {exc}")
