"""Opt-in synthetic workload in a random schema on a disposable PostgreSQL server."""
import argparse
import json
import math
import os
from pathlib import Path
import random
import statistics
import tempfile
import time
import uuid

from sitefile_postgres import PostgresLibrary


def benchmark(rows, repeats):
    import psycopg
    dsn = os.environ.get("SITEFILE_TEST_POSTGRES_DSN")
    if not dsn or os.environ.get("SITEFILE_POSTGRES_DSN"):
        raise SystemExit("Set only SITEFILE_TEST_POSTGRES_DSN for a disposable PostgreSQL instance.")
    schema = "sitefile_bench_" + uuid.uuid4().hex
    view = (Path(__file__).parent / "staff/search-view.sql").read_text(encoding="utf8")
    with tempfile.TemporaryDirectory() as tmp, psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(f'CREATE SCHEMA "{schema}"')
        try:
            start = time.perf_counter()
            PostgresLibrary(tmp, dsn, schema=schema)
            conn.execute(f'SET search_path TO "{schema}"')
            conn.execute("SET statement_timeout = '20min'")
            conn.execute("""INSERT INTO sources(name,root,extensions,exclude,state,total)
                VALUES ('Test','synthetic','[]','[]','idle',%s)""", (rows,))
            conn.execute("DROP INDEX doc_search_gin")
            conn.execute("""INSERT INTO documents
                (id,title,category,project_number,tags,notes,doc_date,created_at,updated_at)
                SELECT i,'Site plan '||i,'Site plan','CE-'||((i-1)/20),'','','','',''
                FROM generate_series(1,%s) AS i""", (rows,))
            conn.execute(r"""INSERT INTO versions
                (id,document_id,filename,format,revision,storage,location,source_key,mtime_ns,size,added_at)
                SELECT id,id,id||'.dwg','CAD','','link','\\example.invalid\test\'||id||'.dwg',id,1,128,''
                FROM documents""")
            conn.execute("INSERT INTO source_files(version_id,source_id,seen) SELECT id,1,1 FROM versions")
            conn.execute("""INSERT INTO doc_search
                SELECT id, 'site plan calvert dwg lot '||(id%20)||' parcel' || (10000000+id)
                FROM documents""")
            conn.execute("CREATE INDEX doc_search_gin ON doc_search USING GIN (to_tsvector('simple',body))")
            conn.execute(view.replace('sitefile.', schema + '.'))
            for table in ('documents', 'source_files', 'versions', 'sources', 'doc_search', 'properties'):
                conn.execute("ANALYZE " + table)
            report = dict(rows=rows, repeats=repeats, postgres=conn.info.server_version,
                          setup_seconds=round(time.perf_counter()-start, 2))
            conn.execute("SET statement_timeout = '30s'")
            for key, condition, expected in (
                ('parcel', "to_tsvector('simple',body) @@ to_tsquery('simple',%s)", 1),
                ('project', "lower(project_number)=lower(%s)", 20),
                ('common', "to_tsvector('simple',body) @@ to_tsquery('simple',%s)", 60),
            ):
                times = []
                rng = random.Random(42)
                for iteration in range(repeats+1):
                    target = rng.randrange(rows)
                    term = dict(parcel=f"'parcel{10000001+target}':*", project=f"CE-{target//20}",
                                common="'site':* & 'plan':*")[key]
                    order = "(document_id + 0)" if key == "parcel" else "document_id"
                    start = time.perf_counter()
                    result = conn.execute("""SELECT title,location,category,project_number,address,parcel_id
                        FROM staff_search WHERE """ + condition + f" ORDER BY {order} DESC LIMIT 60 OFFSET %s",
                        (term, 0), prepare=False).fetchall()
                    elapsed = 1000*(time.perf_counter()-start)
                    if len(result) != expected:
                        raise RuntimeError(f"Unexpected {key} result count {len(result)}")
                    if iteration:
                        times.append(elapsed)
                report[key] = dict(p50_ms=round(statistics.median(times), 2),
                                   p95_ms=round(sorted(times)[math.ceil(.95*len(times))-1], 2))
                print(key, report[key], flush=True)
            print(json.dumps(report))
        finally:
            conn.execute(f'DROP SCHEMA "{schema}" CASCADE')


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=2_000_000)
    parser.add_argument("--repeats", type=int, default=20)
    parser.add_argument("--disposable", required=True, action="store_true")
    args = parser.parse_args()
    if not (100 <= args.rows <= 10_000_000 and args.rows % 20 == 0 and 1 <= args.repeats <= 500):
        parser.error("Use a multiple of 20 between 100 and 10 million rows, and 1 to 500 repeats.")
    benchmark(args.rows, args.repeats)
