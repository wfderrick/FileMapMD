"""Scheduled task entry point. Keep the service definition outside both application trees."""
import argparse
import os
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job", choices=["worker", "backup", "health", "check"])
    parser.add_argument("--service-file", required=True, type=Path)
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--destination", required=True, type=Path)
    parser.add_argument("--pg-bin", required=True, type=Path)
    args = parser.parse_args()
    paths = [] if args.job == "health" else [args.data_dir]
    if args.job in ("check", "backup"):
        paths.extend([args.destination, args.pg_bin])
    for location in paths:
        if not location.is_absolute() or not location.is_dir():
            parser.error("Use existing absolute directories.")
    if not args.service_file.is_absolute() or not args.service_file.is_file():
        parser.error("Use the absolute path to the protected libpq service file.")
    os.environ["PGSERVICEFILE"] = str(args.service_file)
    os.environ["FILEMAP_POSTGRES_DSN"] = "service=sitefile"
    os.environ["FILEMAP_DATA_DIR"] = str(args.data_dir)
    os.environ.setdefault("SITEFILE_POSTGRES_DSN", "service=sitefile")
    os.environ.setdefault("SITEFILE_DATA_DIR", str(args.data_dir))
    if args.job == "worker":
        import worker
        sys.argv = ["worker.py", "run", "--watch", "--require-postgres"]
        return worker.main()
    import server_ops
    if args.job == "check":
        import watchdog
        with server_ops.connect() as conn:
            conn.execute("SELECT * FROM sitefile.staff_health LIMIT 1")
            conn.execute("SELECT document_id, issued, lat, lon FROM sitefile.staff_search LIMIT 0")
            conn.execute("SELECT alias FROM sitefile.staff_aliases LIMIT 0")
            conn.execute("SELECT left_id FROM sitefile.staff_links LIMIT 0")
            conn.execute("SELECT id FROM sitefile.portal_preferences LIMIT 0")
            conn.execute("SELECT * FROM sitefile.staff_activity LIMIT 0")
            for tool in ("pg_dump", "pg_restore"):
                server_ops.run_tool(args.pg_bin, tool, "--version")
            roots = conn.execute("SELECT root FROM sitefile.sources WHERE interval_minutes>0 AND state <> 'disabled'")
            print("Scheduled sources:", len(roots.fetchall()))
            print("PostgreSQL, portal views, watcher and backup tools available.")
        return 0
    if args.job == "health":
        return server_ops.health()
    print("Verified", server_ops.backup(args.data_dir, args.destination, args.pg_bin))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        sys.exit(f"Task failed ({type(exc).__name__}). Check service configuration and server logs.")
