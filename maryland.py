"""Local Calvert reference directory. Refreshes never edit the company catalog."""
import argparse
from contextlib import closing
from decimal import Decimal, InvalidOperation
import json
import re
import sqlite3
import threading
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request

from calvert import URL, KEYS, ADDRESS, open_portal, account_id
from library import AppError, clean, default_data_dir, paged, query_terms, timestamp

ACCOUNT = "account_id_mdp_field_acctid"
FIELDS = (ACCOUNT, *KEYS, *ADDRESS,
          "mdp_street_address_units_mdp_field_strtunt",
          "subdivision_code_mdp_field_subdivsn_sdat_field_37",
          "plat_number_mdp_field_plat_sdat_field_38",
          "section_mdp_field_section_sdat_field_39",
          "block_mdp_field_block_sdat_field_40", "lot_mdp_field_lot_sdat_field_41",
          "c_a_m_a_system_data_land_area_mdp_field_landarea_sdat_field_242",
          "c_a_m_a_system_data_land_unit_of_measure_mdp_field_luom_sdat_field_243",
          "mdp_latitude_mdp_field_digycord_converted_to_wgs84",
          "mdp_longitude_mdp_field_digxcord_converted_to_wgs84",
          *(f"legal_description_line_{i}_mdp_field_legal{i}_sdat_field_{16+i}" for i in (1, 2, 3)))
META_URL = "https://opendata.maryland.gov/api/views/ed4q-f8tm.json"
COUNTY = KEYS[0] + "='05'"
BATCH = 2500
SCHEMA = """
CREATE TABLE IF NOT EXISTS info (total INTEGER, refreshed TEXT, source_stamp INTEGER);
CREATE TABLE IF NOT EXISTS accounts (
    account TEXT PRIMARY KEY, address TEXT NOT NULL, city TEXT NOT NULL, record TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS by_street ON accounts(address,city,account);
CREATE VIRTUAL TABLE IF NOT EXISTS directory_search USING fts5(body, tokenize='unicode61 remove_diacritics 2');
"""


def _read(params=None):
    url = META_URL if params is None else URL + "?" + urlencode(params)
    req = Request(url, headers={"User-Agent": "Sitefile/0.6", "Accept": "application/json"})
    try:
        with open_portal(req, timeout=60) as response:
            return json.loads(response.read(16 * 1024**2))
    except (ValueError, OSError) as exc:
        raise AppError("Maryland Open Data was unavailable or returned an invalid response. Retry later.") from exc


def _source():
    metadata = _read()
    counts = _read({"$select": "count(*) as total", "$where": COUNTY})
    try:
        stamp = int(metadata["rowsUpdatedAt"])
        total = int(counts[0]["total"])
        names = {c["fieldName"] for c in metadata["columns"]}
        if not 0 < total <= 250000 or not stamp or not set(FIELDS).issubset(names):
            raise ValueError
    except (KeyError, IndexError, TypeError, ValueError):
        raise AppError("The Maryland dataset structure or account count could not be verified.") from None
    return total, stamp


def _value(row, key):
    value = row.get(key)
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > 1000 or "\0" in value:
        raise AppError("The portal returned an invalid property field.")
    return " ".join(value.split())


def _acreage(area, unit):
    if unit not in ("S", "A") or not re.fullmatch(r"\d{1,12}(?:\.\d{1,10})?", area):
        return ""
    value = Decimal(area)
    if not value:
        return ""
    if unit == "S":
        value /= 43560
    return format(value, ".5f").rstrip("0").rstrip(".") or ""


def normalize(row):
    if not isinstance(row, dict):
        raise AppError("Invalid Maryland record.")
    (key, county, district, number, address, city, postal, unit, subdivision, plat, section, block,
     lot, area, measure, lat, lon, *legal) = [_value(row, f) for f in FIELDS]
    if (county != "05" or key != county + district + number or not re.fullmatch(r"05[0-9]{8}", key)
            or len(district) != 2):
        raise AppError("Encountered a mismatched Calvert County tax account.")
    try:
        if not (37 < Decimal(lat) < 41 and -80 < Decimal(lon) < -74):
            lat = lon = ""
    except InvalidOperation:
        lat = lon = ""
    return dict(parcel_id=district + "-" + number, county="Calvert", state="MD",
                address=address, city=city, zip=postal, unit=unit,
                subdivision_code="" if subdivision == "0000" else subdivision,
                plat=plat, section=section, block=block, lot=lot,
                area=area, measure=measure, acres=_acreage(area, measure),
                latitude=lat, longitude=lon, legal=" · ".join(filter(None, legal)))


def _body(record):
    account = record["parcel_id"].replace("-", "")
    terms = [record[k] for k in ("address", "unit", "city", "zip", "parcel_id", "county", "state", "legal")]
    terms.extend([account, "05" + account, "05 " + record["parcel_id"]])
    for field in ("subdivision_code", "plat", "lot", "block", "section"):
        if record[field]:
            terms.extend([field.replace("_", " "), record[field]])
    # Expand explicit labels for search only. Never infer a confirmed lot or subdivision.
    for name, pattern in (("lot", "LT|LOT"), ("block", "BLK|BLOCK"), ("section", "SEC|SECTION")):
        for value in re.findall(r"\b(?:" + pattern + r")\.?\s+([A-Z0-9]+)\b", record["legal"], re.I):
            terms.extend([name, value])
    return " ".join(terms)


def _terms(query):
    # A lot number must match the label as a phrase, not an unrelated street or section number.
    tokens = re.findall(r"[^\W_]+", clean(query, 300))
    labels = {"lot": "lot", "lt": "lot", "section": "section", "sec": "section",
              "block": "block", "blk": "block", "plat": "plat"}
    clauses = []
    i = 0
    while i < len(tokens):
        label = labels.get(tokens[i].lower())
        if (label and i + 1 < len(tokens) and
                re.fullmatch(r"(?:[A-Za-z]{0,2}\d+[A-Za-z]{0,3}|[A-Za-z])", tokens[i+1])):
            clauses.append(f'"{label} {tokens[i+1]}"')
            i += 2
        else:
            clauses.append(query_terms(tokens[i]))
            i += 1
    return " AND ".join(clauses)


def _connect(path):
    conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _snapshot(conn):
    row = conn.execute("SELECT * FROM info").fetchone()
    return dict(row) if row else {"total": 0, "refreshed": "", "source_stamp": 0}


def sync(path, progress=lambda n, total: None, cancelled=lambda: False, sample=None):
    """Publish the complete new snapshot in one transaction. Readers see the previous commit."""
    with closing(_connect(path)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            raise AppError("Another directory refresh is in progress.") from None
        total, stamp = _source() if sample is None else (len(sample), 0)
        progress(0, total)
        conn.execute("DELETE FROM accounts")
        conn.execute("DELETE FROM directory_search")
        previous, count = "", 0
        while count < total:
            if cancelled():
                raise AppError("Refresh cancelled.")
            where = COUNTY + (f" AND {ACCOUNT}>'{previous}'" if previous else "")
            rows = _read({"$select": ",".join(FIELDS), "$where": where, "$order": ACCOUNT,
                          "$limit": min(BATCH, total - count)}) if sample is None else sample
            if not isinstance(rows, list) or not rows or len(rows) > total - count:
                raise AppError("Incomplete county response. Refresh stopped.")
            for row in rows:
                record = normalize(row)
                key = "05" + record["parcel_id"].replace("-", "")
                if key <= previous:
                    raise AppError("Duplicate or out-of-order tax account. Refresh stopped.")
                previous = key
                count += 1
                conn.execute("INSERT INTO accounts(rowid,account,address,city,record) VALUES(?,?,?,?,?)",
                             (count, record["parcel_id"], record["address"], record["city"],
                              json.dumps(record, ensure_ascii=False)))
                conn.execute("INSERT INTO directory_search(rowid,body) VALUES(?,?)", (count, _body(record)))
            progress(count, total)
        if sample is None and (total, stamp) != _source():
            raise AppError("Maryland updated the source during refresh. Please retry.")
        if cancelled():
            raise AppError("Refresh cancelled.")
        conn.execute("DELETE FROM info")
        conn.execute("INSERT INTO info VALUES(?,?,?)", (total, timestamp(), stamp))
        conn.commit()
        return _snapshot(conn)


def _company(conn, accounts):
    """Only exact Maryland/Calvert identifiers can establish a catalog relationship."""
    if not accounts:
        return {}
    codes = [prefix + pan.replace("-", "") for pan in accounts for prefix in ("", "05")]
    normalized = "replace(replace(replace(trim(parcel_id),'-',''),'.',''),' ','')"
    rows = conn.execute(f"""SELECT p.id,p.address,p.parcel_id,
        (SELECT count(*) FROM documents d WHERE d.property_id=p.id) AS documents,
        (SELECT count(DISTINCT lower(trim(d.project_number))) FROM documents d
            WHERE d.property_id=p.id AND trim(d.project_number)<>'') AS projects
        FROM properties p WHERE {normalized} IN ({','.join('?' for _ in codes)})
        AND lower(trim(county)) IN ('calvert','calvert county')
        AND lower(trim(state)) IN ('md','maryland','') ORDER BY p.id""", codes)
    linked = {}
    for row in rows:
        pan = account_id(re.sub(r"[\s.-]", "", row["parcel_id"]))
        linked.setdefault(pan, []).append(dict(row))
    return linked


def account_for(prop):
    if (prop["county"].strip().lower() in ("calvert", "calvert county")
            and prop["state"].strip().lower() in ("md", "maryland", "")):
        try:
            return account_id(re.sub(r"[\s.-]", "", prop["parcel_id"]))
        except ValueError:
            pass
    return ""


def _fictional():
    rows = []
    for n, street, lot, block, section in (
            (1, "10 Heron Reach Way", "14", "B", "3"),
            (2, "12 Heron Reach Way", "15", "B", "3"),
            (3, "5 Osprey Walk", "14", "C", "2"),
            (4, "", "16", "B", "3")):
        rows.append(dict(zip(FIELDS, ("0599" + f"{n:06}", "05", "99", f"{n:06}", street,
            "Sample Harbor", "00000", "", "1234", "82", section, block, lot, "54450", "S",
            "", "", "HERON REACH", f"LT {lot} BLK {block} SEC {section}", "FICTIONAL SAMPLE"))))
    return rows


class Directory:
    def __init__(self, db, demo=False):
        self.db = db
        self.demo = demo
        self.path = db.data_dir / "calvert-directory.sqlite3"
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread = None
        self.job = dict(running=False, loaded=0, expected=0, error="")
        if demo:
            sync(self.path, sample=_fictional())

    def status(self):
        snapshot = dict(total=0, refreshed="", source_stamp=0)
        if self.path.exists():
            with closing(_connect(self.path)) as conn:
                if conn.execute("SELECT 1 FROM sqlite_master WHERE name='info'").fetchone():
                    snapshot = _snapshot(conn)
        with self.lock:
            return {**snapshot, **self.job}

    def start(self):
        if self.demo:
            raise AppError("The sample directory uses fictional accounts only.", 403)
        with self.lock:
            if self.job["running"]:
                raise AppError("A Calvert refresh is already running.", 409)
            self.stop.clear()
            self.job.update(running=True, loaded=0, expected=0, error="")
            self.thread = threading.Thread(target=self._run, name="Calvert directory", daemon=True)
            self.thread.start()
        return self.status()

    def _progress(self, loaded, total):
        with self.lock:
            self.job.update(loaded=loaded, expected=total)

    def _run(self):
        error = ""
        try:
            sync(self.path, self._progress, self.stop.is_set)
        except AppError as exc:
            error = str(exc)
        except Exception:
            error = "Could not refresh the directory. Check available storage and portal access."
        finally:
            with self.lock:
                self.job.update(running=False, error=error)

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=2)

    def search(self, params):
        status = self.status()
        if not status["total"]:
            return dict(total=0, items=[], page=1, limit=30, status=status)
        terms = _terms(params.get("q", ""))
        with closing(_connect(self.path)) as conn:
            conn.execute("BEGIN")
            status.update(_snapshot(conn))
            # Prefix matching across the street, account, plat, lot and legal text.
            source = "FROM accounts a"
            order = "a.address='',a.address,a.city,a.account"
            args, clauses = [], []
            if terms:
                source += " JOIN directory_search ON directory_search.rowid=a.rowid"
                clauses.append("directory_search MATCH ?")
                args.append(terms)
                order = "rank," + order
            if params.get("account"):
                clauses.append("a.account=?")
                args.append(account_id(params["account"]))
            result = paged(conn, params, "a.record", source, clauses, args, order)
        records = [json.loads(row["record"]) for row in result["items"]]
        if records:
            with self.db.connection() as conn:
                linked = _company(conn, [r["parcel_id"] for r in records])
            for row in records:
                row["company"] = linked.get(row["parcel_id"], [])
        return {**result, "items": records, "status": status}

    def adopt(self, meta):
        try:
            pan = account_id(meta.get("account") or "")
        except (ValueError, AttributeError):
            raise AppError("Choose a valid Calvert tax account.") from None
        if not self.path.exists():
            raise AppError("Refresh the directory first.", 409)
        with closing(_connect(self.path)) as ref:
            ref.execute("BEGIN")
            stamp = _snapshot(ref)["refreshed"]
            row = ref.execute("SELECT record FROM accounts WHERE account=?", (pan,)).fetchone()
            if not row or not stamp or meta.get("refreshed") != stamp:
                raise AppError("This directory result is out of date. Search again before adding.", 409)
            record = json.loads(row[0])
        fields = {k: record[k] for k in ("county", "state", "parcel_id", "address", "city", "zip",
                                         "lot", "block", "section")}
        fields["subdivision"] = meta.get("subdivision", "")
        fields["notes"] = ("Fictional sample." if self.demo else
                           "Maryland Open Data ed4q-f8tm. Imported " + stamp[:10] + ".")
        if record["unit"]:
            fields["notes"] += " Unit " + record["unit"] + "."
        with self.db.connection(write=True) as conn:
            if _company(conn, [pan]):
                raise AppError("This tax account is already in Properties. Refresh to open it.", 409)
            return self.db.save_property_in(conn, None, fields)



if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=default_data_dir())
    parser.add_argument("--refresh", action="store_true", required=True)
    opts = parser.parse_args()
    opts.data_dir.mkdir(parents=True, exist_ok=True)
    try:
        print(sync(opts.data_dir / "calvert-directory.sqlite3", lambda n, t: print(n, "/", t, flush=True)))
    except (AppError, sqlite3.Error) as exc:
        raise SystemExit(str(exc))
