"""Preview one Calvert County account, then optionally create a FileMapMD property."""
import argparse
import json
from pathlib import Path
import re
import sys
import ssl
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from library import AppError, clean, default_data_dir

URL = "https://opendata.maryland.gov/resource/ed4q-f8tm.json"
KEYS = ("record_key_county_code_sdat_field_1", "record_key_district_ward_sdat_field_2",
        "record_key_account_number_sdat_field_3")
ADDRESS = ("mdp_street_address_mdp_field_address", "mdp_street_address_city_mdp_field_city",
           "mdp_street_address_zip_code_mdp_field_zipcode")


def account_id(value):
    match = re.fullmatch(r"(?:05[- ]?)?([0-9]{2})[- ]?([0-9]{6})", value.strip())
    if not match:
        raise ValueError("Use the two-digit district and six-digit tax account, DD-AAAAAA.")
    return "-".join(match.groups())


_SSL_CONTEXT = None


def reset_ssl_context():
    """Rebuild the cached TLS context (e.g. after an AV/root certificate rotation)."""
    global _SSL_CONTEXT
    _SSL_CONTEXT = None


def _get_ssl_context():
    global _SSL_CONTEXT
    if _SSL_CONTEXT is None:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_default_certs()
        try:
            import certifi
            context.load_verify_locations(cafile=certifi.where())
        except Exception:
            pass
        _SSL_CONTEXT = context
    return _SSL_CONTEXT


def open_portal(request, timeout=20):
    # Use the machine's trusted roots (plus certifi when installed) with full verification.
    return urlopen(request, timeout=timeout, context=_get_ssl_context())


def fetch(account):
    pan = account_id(account)
    values = ("05", *pan.split("-"))
    # Only validated, fixed-width ASCII digits reach the query.
    query = urlencode({
        "$select": ",".join(KEYS + ADDRESS),
        "$where": " AND ".join(f"{key}='{value}'" for key, value in zip(KEYS, values)),
        "$limit": 2,
    })
    try:
        request = Request(URL + "?" + query, headers={"User-Agent": "FileMapMD/0.2",
                                                     "Accept": "application/json"})
        with open_portal(request) as response:
            rows = json.loads(response.read(65536))
    except (OSError, ValueError) as exc:
        raise AppError("Maryland Open Data did not return a usable response. Retry later.") from exc
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise AppError("Expected exactly one Calvert account. Check the district and number.")
    row = rows[0]
    if tuple(row.get(key) for key in KEYS) != values:
        raise AppError("The returned county, district or account does not match.")
    street, city, postal = [clean(row.get(key, ""), size) for key, size in zip(ADDRESS, (300, 120, 24))]
    return {"parcel_id": pan, "county": "Calvert", "state": "MD", "address": street,
            "city": city, "zip": postal, "notes": "Maryland Open Data, ed4q-f8tm. SDAT tax account."}


def exists(db, record):
    with db.connection() as conn:
        rows = conn.execute("""SELECT parcel_id FROM properties WHERE lower(trim(county))
                            IN ('calvert','calvert county') AND lower(trim(state)) IN ('md','maryland','')""")
        for row in rows:
            code = re.sub(r"[\s.-]", "", row["parcel_id"])
            pan = record["parcel_id"].replace("-", "")
            if code in (pan, "05" + pan):
                return True
    return False


def add_if_new(db, record):
    if exists(db, record):
        return False
    db.create_property(record)
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description="Look up one tax account on Maryland Open Data.")
    parser.add_argument("--account", required=True, type=account_id, metavar="DD-AAAAAA")
    parser.add_argument("--data-dir", type=Path, default=default_data_dir())
    parser.add_argument("--apply", action="store_true", help="add a new property if absent")
    args = parser.parse_args(argv)
    try:
        record = fetch(args.account)
        if not args.apply:
            fields = ", ".join(key for key in ("address", "city", "zip") if record[key])
            print("Verified one Calvert tax account. Available address fields -", fields or "none")
            print("Preview only. Use --apply to add the property.")
            return 0
        from library import open_library
        added = add_if_new(open_library(args.data_dir), record)
        print("Added one property." if added else "Account already cataloged. Existing details preserved.")
        return 0
    except AppError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
