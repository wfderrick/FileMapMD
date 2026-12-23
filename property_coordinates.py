"""Project the local county directories onto company property IDs for the staff site.

Only confirmed county/account pairs with coordinates enter this table. Reads never
contact Maryland, a network drive or the operator HTTP server.
"""
from collections import defaultdict
from contextlib import closing
import logging
import sqlite3
import threading

import maryland
from library import tune_sqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS property_coordinates (
    property_id INTEGER PRIMARY KEY REFERENCES properties(id),
    county_slug TEXT NOT NULL, account TEXT NOT NULL, lat DOUBLE PRECISION NOT NULL,
    lon DOUBLE PRECISION NOT NULL, refreshed TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS property_coordinates_area ON property_coordinates(lat,lon);
CREATE INDEX IF NOT EXISTS property_coordinates_account ON property_coordinates(county_slug,account);
CREATE TABLE IF NOT EXISTS coordinate_snapshots (
    county_slug TEXT PRIMARY KEY, refreshed TEXT NOT NULL
);
"""


def identity(prop):
    slug = maryland.county_slug_for_property(prop)
    return slug, maryland.normalize_county_account(slug, prop["parcel_id"])


def _insert(conn, directory, slug, stamp, by_account):
    keys = list(by_account)
    for start in range(0, len(keys), 400):
        batch = keys[start:start + 400]
        placeholders = ",".join("?" for _ in batch)
        rows = directory.execute(f"""SELECT account,lat,lon FROM accounts
            WHERE account IN ({placeholders}) AND lat BETWEEN 37 AND 41 AND lon BETWEEN -80 AND -74""", batch)
        values = [(pid, slug, account, lat, lon, stamp)
                  for account, lat, lon in rows for pid in by_account[account]]
        if values:
            conn.executemany("""INSERT INTO property_coordinates
                (property_id,county_slug,account,lat,lon,refreshed) VALUES(?,?,?,?,?,?)
                ON CONFLICT(property_id) DO UPDATE SET county_slug=excluded.county_slug,
                account=excluded.account,lat=excluded.lat,lon=excluded.lon,refreshed=excluded.refreshed""",
                values)


def _read(path):
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    tune_sqlite(conn, readonly=True)
    conn.execute("BEGIN")
    return conn


def update_one(db, conn, pid, fields):
    """Property corrections invalidate the old position in the same transaction."""
    conn.execute("DELETE FROM property_coordinates WHERE property_id=?", (pid,))
    slug, account = identity(fields)
    if not account:
        return
    path = db.data_dir / maryland.COUNTIES[slug]["file"]
    try:
        if path.is_file():
            with closing(_read(path)) as directory:
                stamp = directory.execute("SELECT refreshed FROM info").fetchone()
                if stamp:
                    _insert(conn, directory, slug, stamp[0], {account: [pid]})
        else:
            conn.execute("DELETE FROM coordinate_snapshots WHERE county_slug=?", (slug,))
    except (OSError, sqlite3.Error):
        # A damaged local reference file should not block a property correction.
        conn.execute("DELETE FROM coordinate_snapshots WHERE county_slug=?", (slug,))
        logging.warning("Could not locate property %s in %s. Refresh the county directory.", pid, slug)


def refresh(db, slug):
    """Publish the entire county atomically, once per snapshot, using indexed lookups."""
    path = db.data_dir / maryland.COUNTIES[slug]["file"]
    if not path.is_file():
        return
    maryland.ensure_spatial_index(path)
    with db.connection(write=True) as conn, closing(_read(path)) as directory:
        row = directory.execute("SELECT refreshed FROM info").fetchone()
        if not row or not row[0]:
            return
        stamp = row[0]
        if conn.execute("SELECT 1 FROM coordinate_snapshots WHERE county_slug=? AND refreshed=?",
                        (slug, stamp)).fetchone():
            return
        by_account = defaultdict(list)
        for prop in conn.execute("SELECT id,county,state,parcel_id FROM properties WHERE parcel_id<>''"):
            county, pan = identity(prop)
            if county == slug and pan:
                by_account[pan].append(prop["id"])
        conn.execute("DELETE FROM property_coordinates WHERE county_slug=?", (slug,))
        _insert(conn, directory, slug, stamp, by_account)
        conn.execute("""INSERT INTO coordinate_snapshots(county_slug,refreshed) VALUES(?,?)
            ON CONFLICT(county_slug) DO UPDATE SET refreshed=excluded.refreshed""", (slug, stamp))


def initialize(db, stop=None):
    for slug in maryland.COUNTIES:
        if stop is not None and stop.is_set():
            break
        try:
            refresh(db, slug)
        except (sqlite3.Error, OSError, ValueError):
            logging.warning("Unable to initialize %s coordinates. Refresh the county directory.", slug)


def initialize_async(db, stop=None):
    """Run county coordinate refresh in a daemon thread so startup never blocks."""
    thread = threading.Thread(
        target=initialize, args=(db, stop),
        name="Property coordinate sync", daemon=True,
    )
    thread.start()
    return thread
