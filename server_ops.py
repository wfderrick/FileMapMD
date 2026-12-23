"""PostgreSQL deployment checks and snapshot backups. Never follows a linked project file."""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import uuid

from filemap_env import pop_setting, setting
from library import AppError, timestamp


def heartbeat(db, state, watched=0, pending=0):
    with db.connection(write=True) as conn:
        conn.execute("""INSERT INTO service_health(component,observed_at,state,watched,pending)
            VALUES('worker',?,?,?,?) ON CONFLICT(component) DO UPDATE SET
            observed_at=excluded.observed_at,state=excluded.state,
            watched=excluded.watched,pending=excluded.pending""", (timestamp(), state, watched, pending))


def connect():
    import psycopg
    dsn = setting("POSTGRES_DSN")
    if not dsn:
        raise AppError("Configure FILEMAP_POSTGRES_DSN for the dedicated server.")
    return psycopg.connect(dsn, connect_timeout=10)


def readiness(db, embedded):
    """Only report evidence available in the connected catalog. No share or IIS probes."""
    postgres = getattr(db, "backend", "sqlite") == "postgresql"
    with db.connection() as conn:
        roots = list(conn.execute("SELECT root,interval_minutes,state FROM sources WHERE state<>'disabled'"))
        records = {row["component"]: row for row in conn.execute("SELECT * FROM service_health")}
        views = False
        if postgres:
            views = all(conn.raw.execute(
                "SELECT to_regclass(%s) IS NOT NULL", (db.schema + "." + name,)).fetchone()[0]
                for name in ("staff_search", "staff_activity", "staff_health", "portal_audit",
                             "staff_aliases", "staff_links", "portal_preferences"))
    def recent(name, seconds, states):
        row = records.get(name)
        if not row or row["state"] not in states:
            return False
        age = dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(row["observed_at"])
        return 0 <= age.total_seconds() <= seconds
    return dict(postgres=postgres, embedded=bool(embedded), views=views, sources=len(roots),
                scheduled=sum(path.startswith("\\\\") and minutes > 0 and state in ("idle","running","queued")
                              for path, minutes, state in roots),
                worker=recent("worker", 120, ("running", "scheduled")),
                backup=recent("backup", 26*3600, ("verified",)),
                worker_at=records["worker"]["observed_at"] if "worker" in records else "",
                backup_at=records["backup"]["observed_at"] if "backup" in records else "")


def health():
    with connect() as conn:
        report, = conn.execute("""SELECT row_to_json(h) FROM sitefile.staff_health h""").fetchone()
        worker_ok, backup_ok = conn.execute("""SELECT
            coalesce(heartbeat > now()-interval '2 minutes' AND worker IN ('running','scheduled'),false),
            coalesce(backup_at > now()-interval '26 hours' AND backup='verified',false)
            FROM sitefile.staff_health""").fetchone()
    report.update(worker_ok=worker_ok, backup_ok=backup_ok)
    print(json.dumps(report))
    return 0 if (worker_ok and backup_ok and report["active"] and not report["issues"]
                 and not report["failed_pdf"]) else 2


def digest(path):
    if path.resolve(strict=True) != path or not path.is_file():
        raise AppError("Unexpected file location.")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def file_name(name):
    if not re.fullmatch(r"[0-9a-f]{32}", name):
        raise AppError("Invalid managed file locator.")
    return name


def verify(folder):
    folder = folder.resolve(strict=True)
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf8"))
    if manifest["version"] != 1 or digest(folder / "catalog.dump") != manifest["catalog"]:
        raise AppError("Catalog archive verification failed.")
    if digest(folder / "copies.jsonl") != manifest["inventory"]:
        raise AppError("Inventory verification failed.")
    count = 0
    with (folder / "copies.jsonl").open(encoding="utf8") as stream:
        for line in stream:
            name, expected = json.loads(line)
            if digest(folder / "files" / file_name(name)) != expected:
                raise AppError("Stored file verification failed.")
            count += 1
    if count != manifest["copies"]:
        raise AppError("Incomplete inventory.")
    return count


def pg_environment():
    # Use the same libpq connection settings in the child. Keep passwords off command lines.
    from psycopg.conninfo import conninfo_to_dict
    env = os.environ.copy()
    settings = conninfo_to_dict(pop_setting(env, "POSTGRES_DSN"))
    supported = {"host", "port", "hostaddr", "user", "password", "database", "service", "passfile",
                 "sslmode", "sslrootcert", "sslcert", "sslkey", "connect_timeout", "gssencmode",
                 "channel_binding", "target_session_attrs"}
    for key, value in settings.items():
        name = "database" if key == "dbname" else key
        if name not in supported:
            raise AppError("Use a libpq service definition for advanced backup connection parameters.")
        env["PG" + name.replace("_", "").upper()] = value
    return env


def run_tool(bin_dir, tool, *args):
    exe = bin_dir.resolve(strict=True) / (tool + (".exe" if os.name == "nt" else ""))
    result = subprocess.run([str(exe), *map(str, args)], env=pg_environment(), stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=12*3600)
    if result.returncode:
        raise AppError(f"{tool} failed with status {result.returncode}. Check PostgreSQL logs.")


def backup_status(state):
    with connect() as conn:
        conn.execute("""INSERT INTO sitefile.service_health(component,state,observed_at)
            VALUES('backup',%s,%s) ON CONFLICT(component) DO UPDATE SET
            state=excluded.state, observed_at=excluded.observed_at""", (state, timestamp()))


def snapshot(conn, data, dest, bin_dir):
    data, dest = data.resolve(strict=True), dest.resolve(strict=True)
    protected = [data, *(Path(row[0]) for row in conn.execute("SELECT root FROM sitefile.sources"))]
    if any(dest.is_relative_to(root) or root.is_relative_to(dest) for root in protected):
        raise AppError("Use a backup volume separate from the data directory and indexed sources.")
    name = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:12]
    folder = dest / (name + ".partial")
    folder.mkdir()
    (folder / "files").mkdir()
    snapshot_id, = conn.execute("SELECT pg_export_snapshot()").fetchone()
    run_tool(bin_dir, "pg_dump", "--no-password", "--format=custom", "--schema=sitefile",
             "--snapshot=" + snapshot_id, "--file", folder / "catalog.dump")
    count = 0
    with (folder / "copies.jsonl").open("x", encoding="utf8") as inventory, conn.cursor("copies") as rows:
        rows.execute("SELECT location,sha256 FROM sitefile.versions WHERE storage='copy'")
        for locator, expected in rows:
            src = data / "files" / file_name(locator)
            if src.resolve(strict=True) != src or not src.is_file():
                raise AppError("Unexpected managed file location.")
            shutil.copyfile(src, folder / "files" / locator)
            inventory.write(json.dumps([locator, expected]) + "\n")
            count += 1
    conn.commit()
    # Read every archived section without executing SQL or connecting to a restore target.
    run_tool(bin_dir, "pg_restore", "--file", os.devnull, folder / "catalog.dump")
    manifest = dict(version=1, catalog=digest(folder / "catalog.dump"), copies=count,
                    inventory=digest(folder / "copies.jsonl"), created=timestamp())
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf8")
    verify(folder)
    folder.rename(dest / name)
    return dest / name


def backup(data, dest, bin_dir):
    with connect() as conn:
        if not conn.execute("SELECT pg_try_advisory_lock(308615, 809)").fetchone()[0]:
            raise AppError("A backup is already running.")
        conn.commit()
        try:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            result = snapshot(conn, data, dest, bin_dir)
        except Exception:
            backup_status("failed")
            raise
        backup_status("verified")
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    cmd = commands.add_parser("backup")
    for option in ("data-dir", "destination", "pg-bin"):
        cmd.add_argument("--" + option, type=Path, required=True)
    commands.add_parser("health")
    commands.add_parser("verify").add_argument("folder", type=Path)
    args = parser.parse_args()
    if args.action == "verify":
        print("Verified catalog and", verify(args.folder), "managed files.")
    elif args.action == "health":
        return health()
    else:
        print("Verified backup", backup(args.data_dir, args.destination, args.pg_bin))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except AppError as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit(f"Server operation failed ({type(exc).__name__}). Check configuration, storage and database logs.")
