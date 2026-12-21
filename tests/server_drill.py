"""Integration drill. Requires a disposable local PostgreSQL cluster and CREATEDB/CREATEROLE."""
import argparse
import contextlib
import io
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import time
import uuid
from unittest.mock import patch

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from library import AppError
from server_ops import backup, health, heartbeat, readiness, verify
from sitefile_postgres import PostgresLibrary


def check(condition):
    if not condition:
        raise RuntimeError("Restore drill invariant failed.")


@contextlib.contextmanager
def database(server, dsn):
    name = "test_" + uuid.uuid4().hex
    server.execute(f"CREATE DATABASE {name}")
    try:
        yield name, make_conninfo(dsn, dbname=name)
    finally:
        server.execute(f"DROP DATABASE {name}")


def exercise(root, server, dsn, portal, password, args):
    with database(server, dsn) as (name, source), database(server, dsn) as (restore_name, restore):
        folder = root / "library"
        target = root / "backups"
        target.mkdir()
        db = PostgresLibrary(folder, source)
        db.add_document(io.BytesIO(b"stored"), 6, "original.pdf", {})
        with psycopg.connect(source) as conn:
            conn.execute(Path("staff/search-view.sql").read_text(encoding="utf8"))
            conn.execute(Path("staff/grants.sql").read_text(encoding="utf8").replace("sitefile_portal", portal))
            conn.execute("""INSERT INTO sitefile.sources(name,root,extensions,exclude,state,total)
                         VALUES ('demo','synthetic','[]','[]','idle',1)""")
            conn.execute("""INSERT INTO sitefile.documents
                     (id,title,category,project_number,tags,notes,doc_date,created_at,updated_at)
                     VALUES (10,'Lot 17','Site plan','CE-107','','','','','')""")
            conn.execute(r"""INSERT INTO sitefile.versions
                     (id,document_id,filename,format,revision,storage,location,source_key,mtime_ns,size,added_at)
                     VALUES (10,10,'17.dwg','CAD','','link','\\example.invalid\test\17.dwg','test',1,12,'')""")
            conn.execute("INSERT INTO sitefile.source_files(version_id,source_id,seen) VALUES (10,1,1)")
            conn.execute("INSERT INTO sitefile.doc_search VALUES (10,'parcel10000001')")
        env = os.environ.copy()
        env["SITEFILE_DRILL_CONNECTION"] = (f"Host=127.0.0.1;Port={server.info.port};Database={name};"
                                             f"Username={portal};Password={password};Pooling=false")
        subprocess.run(["dotnet", str(args.checks)], env=env, check=True)
        service = root / "test service.conf"
        service.write_text(f"[sitefile]\nhost=127.0.0.1\nport={server.info.port}\n"
                           f"dbname={name}\nuser={server.info.user}\n", encoding="utf8")
        import sys
        subprocess.run(["pwsh.exe", "-NoProfile", "-NonInteractive", "-File", "deploy/Install-Tasks.ps1",
                        "-Account", r"EXAMPLE\Sitefile$", "-Python", sys.executable,
                        "-DataDir", str(folder), "-ServiceFile", str(service),
                        "-Destination", str(target), "-PgBin", str(args.pg_bin)], check=True)
        with patch.dict(os.environ, SITEFILE_POSTGRES_DSN="service=sitefile", PGSERVICEFILE=str(service)):
            # Start the same process used by Task Scheduler, confined to this temporary catalog.
            child = subprocess.Popen([sys.executable, "-B", "server_task.py", "worker",
                "--service-file", str(service), "--data-dir", str(folder),
                "--destination", str(target), "--pg-bin", str(args.pg_bin)],
                creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                for _ in range(50):
                    if child.poll() is not None:
                        raise RuntimeError("Scheduled worker failed to start.")
                    if readiness(db, False)["worker"]:
                        print("Scheduled worker heartbeat received.")
                        break
                    time.sleep(.2)
                else:
                    raise RuntimeError("No worker heartbeat.")
            finally:
                child.terminate()
                child.wait(timeout=10)
            heartbeat(db, "running", 1)
            check(health() == 2)
            archive = backup(folder, target, args.pg_bin)
            check(health() == 0 and verify(archive) == 1)
            report = readiness(db, False)
            check(all(report[k] for k in ("postgres", "views", "worker", "backup")))
            heartbeat(db, "stopped")
            check(health() == 2)
            try:
                backup(folder, folder, args.pg_bin)
            except AppError:
                pass
            else:
                raise RuntimeError("Backup inside library accepted.")
        with patch.dict(os.environ, SITEFILE_POSTGRES_DSN=restore):
            from server_ops import run_tool
            run_tool(args.pg_bin, "pg_restore", "--no-password", "--single-transaction",
                     "--no-owner", "--no-privileges", "--dbname", restore_name, archive / "catalog.dump")
        with psycopg.connect(restore) as conn:
            check(conn.execute("SELECT count(*) FROM sitefile.portal_audit").fetchone()[0] == 2)
            check(conn.execute("SELECT count(*) FROM sitefile.staff_search").fetchone()[0] == 1)
            name, = conn.execute("SELECT location FROM sitefile.versions WHERE storage='copy'").fetchone()
            check((archive / "files" / name).read_bytes() == b"stored")
            (archive / "files" / name).write_bytes(b"damaged")
            try:
                verify(archive)
            except AppError:
                print("Passed isolated restore and corruption detection.")
            else:
                raise RuntimeError("Damaged copy accepted.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, required=True)
    parser.add_argument("--checks", type=Path, default=Path("tests/StaffChecks/bin/Release/net10.0-windows/StaffChecks.dll"))
    parser.add_argument("--disposable", action="store_true", required=True)
    options = parser.parse_args()
    dsn = os.environ["SITEFILE_TEST_POSTGRES_DSN"]
    if os.environ.get("SITEFILE_POSTGRES_DSN"):
        raise SystemExit("Unset the production DSN first.")
    with psycopg.connect(dsn, autocommit=True) as server, tempfile.TemporaryDirectory() as tmp:
        check(server.info.host == "127.0.0.1")
        role = "portal_test_" + uuid.uuid4().hex
        password = secrets.token_hex(24)
        server.execute(sql.SQL(f"CREATE ROLE {role} LOGIN PASSWORD {{}}").format(sql.Literal(password)))
        try:
            exercise(Path(tmp), server, dsn, role, password, options)
        finally:
            server.execute(f"DROP ROLE {role}")
