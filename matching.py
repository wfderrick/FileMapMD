"""Suggest links from path metadata. Only an explicit review changes a property."""
from collections import defaultdict
import re

SCHEMA = """
CREATE TABLE IF NOT EXISTS matcher_revision (
    singleton INTEGER PRIMARY KEY, revision INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS match_candidates (
    document_id INTEGER NOT NULL REFERENCES documents(id),
    property_id INTEGER NOT NULL REFERENCES properties(id),
    reason TEXT NOT NULL, confidence TEXT NOT NULL, property_updated TEXT NOT NULL,
    decision TEXT NOT NULL DEFAULT 'pending',
    PRIMARY KEY(document_id,property_id)
);
CREATE INDEX IF NOT EXISTS candidates_review
    ON match_candidates(decision,confidence,document_id,property_id);
CREATE TABLE IF NOT EXISTS county_match_candidates (
    document_id INTEGER NOT NULL REFERENCES documents(id),
    county_slug TEXT NOT NULL,
    parcel_id TEXT NOT NULL,
    address TEXT NOT NULL,
    city TEXT NOT NULL,
    subdivision TEXT NOT NULL,
    lot TEXT NOT NULL,
    block TEXT NOT NULL,
    section TEXT NOT NULL,
    reason TEXT NOT NULL,
    confidence TEXT NOT NULL,
    decision TEXT NOT NULL DEFAULT 'pending',
    PRIMARY KEY(document_id,county_slug,parcel_id)
);
CREATE INDEX IF NOT EXISTS county_candidates_review
    ON county_match_candidates(decision,confidence,document_id);
CREATE TABLE IF NOT EXISTS match_settings (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    auto_assign_exact INTEGER NOT NULL DEFAULT 0,
    auto_assign_project INTEGER NOT NULL DEFAULT 0
);
"""

_ABBREV = {
    "avenue": "ave", "boulevard": "blvd", "circle": "cir", "court": "ct",
    "drive": "dr", "highway": "hwy", "lane": "ln", "parkway": "pkwy",
    "place": "pl", "point": "pt", "road": "rd", "route": "rte", "street": "st",
    "terrace": "ter", "trail": "trl", "north": "n", "south": "s",
    "east": "e", "west": "w", "saint": "st",
}
_WORD = re.compile(r"[^\W_]+")


def _words(text):
    return _WORD.findall(text.casefold().replace("'", "").replace("’", ""))


def _street(words):
    return tuple(_ABBREV.get(w, w) for w in words)


def _qualifier(value, labels):
    """Compare 'Blk. 02A' with '2a' without turning '1-2' into '12'."""
    words = _words(value)
    if words and words[0] in labels:
        words.pop(0)
        if words and words[0] in ("no", "number"):
            words.pop(0)
    if len(words) == 2 and words[0].isdigit() and words[1].isalpha():
        words = ["".join(words)]
    return tuple(re.sub(r"^0+(?=\d)", "", w) for w in words)


def _plat(fields):
    name = _words(fields.get("subdivision", ""))
    if name and name[0] == "subdivision":
        name.pop(0)
    if name and name[-1] == "subdivision":
        name.pop()
    return (tuple(name), _qualifier(fields.get("lot", ""), ("lot",)),
            _qualifier(fields.get("block", ""), ("block", "blk")),
            _qualifier(fields.get("section", ""), ("section", "sec")))


def invalidate(conn):
    """Advance the cross-process cache key inside the catalog edit transaction."""
    conn.execute("""INSERT INTO matcher_revision(singleton,revision) VALUES(1,1)
        ON CONFLICT(singleton) DO UPDATE SET revision=matcher_revision.revision+1""")


def revision(conn):
    row = conn.execute("SELECT revision FROM matcher_revision WHERE singleton=1").fetchone()
    return row[0] if row else 0


class Matcher:
    """Build property and project lookups once per scan."""
    def __init__(self, conn):
        self.updated = {}
        self.counties = {}
        self.streets = defaultdict(list)
        self.lengths = set()
        self.codes = defaultdict(dict)
        self.max_code = 0
        self.projects = defaultdict(dict)
        self.plats = {}
        self.lots = defaultdict(list)
        import workflows
        import maryland
        self.subdiv_aliases = workflows.load_alias_map(conn)
        self.alias_scopes = {workflows._alias_key(alias): scope for alias, scope in
                             conn.execute("SELECT alias,county_slug FROM subdivision_aliases WHERE county_slug<>''")}
        self.slugs = {}
        for row in conn.execute("""SELECT id,address,parcel_id,updated_at,county,state,
                                subdivision,lot,block,section FROM properties"""):
            pid = row["id"]
            self.updated[pid] = row["updated_at"]
            street = _street(_words(row["address"]))
            if len(street) >= 3 and street[0][0].isdigit():
                self.streets[street].append((pid, row["address"]))
                self.lengths.add(len(street))
            slug = maryland.county_slug_for_property(row)
            self.slugs[pid] = slug
            pan = maryland.normalize_county_account(slug, row["parcel_id"])
            if pan:
                county = maryland.COUNTIES[slug]
                self.counties[pid] = county["short"]
                self._add_code(pid, "Parcel", pan)
                self._add_code(pid, "County account", county["code"] + pan.replace("-", ""))
            else:
                self._add_code(pid, "Parcel", row["parcel_id"])
            plat = _plat(dict(row))
            if any(plat):
                self.plats[pid] = plat
                if all(plat[:2]):
                    self.lots[plat[:2]].append(pid)
        for row in conn.execute("""SELECT DISTINCT property_id, project_number FROM documents
                                WHERE property_id IS NOT NULL AND project_number<>''"""):
            self._add_code(row["property_id"], "Project", row["project_number"])

    def _add_code(self, pid, kind, value):
        code = "".join(_words(value))
        if pid not in self.updated or not any(c.isdigit() for c in code):
            return
        # An explicitly recognized job may be shorter than a safe bare path token.
        if kind == "Project":
            self.projects[code][pid] = value
        # Avoid years, lot numbers and generic words as stand-alone identifiers.
        if len(code) >= (6 if code.isdigit() else 5):
            self.codes[code][pid, kind] = value
            self.max_code = max(self.max_code, len(code))

    def _evidence(self, path):
        results = defaultdict(dict)
        # A number in one directory must never complete an address in another.
        parts = re.split(r"[\\/]", str(path))
        parts[-1] = parts[-1].rsplit(".", 1)[0]
        for part in parts:
            words = _words(part)
            street = _street(words)
            for start, word in enumerate(words):
                # A labeled lot is not a street number, parcel or project code.
                if (word == "lot" or re.fullmatch(r"lot\d+[a-z]?", word)
                        or start and words[start - 1] == "lot"
                        or words[start - 2:start] in (["lot", "no"], ["lot", "number"])):
                    continue
                if word[0].isdigit():
                    for length in self.lengths:
                        if start + length <= len(words):
                            for pid, address in self.streets.get(street[start:start + length], ()):
                                results[pid]["Address"] = address
                code = ""
                for token in words[start:start + 6]:
                    code += token
                    if len(code) > self.max_code:
                        break
                    if code in self.codes:
                        for (pid, kind), value in self.codes[code].items():
                            results[pid][kind] = value
        return results

    def suggest(self, conn, doc_id, relative_path, facts=None):
        """Refresh pending evidence in the scan transaction, preserving decisions."""
        facts = facts or {}
        evidence = self._evidence(relative_path)
        # A staff correction supersedes project numbers found anywhere in the path.
        manual = facts.get("manual_project")
        if manual is not None:
            for pid in list(evidence):
                evidence[pid].pop("Project", None)
                if not evidence[pid]:
                    del evidence[pid]
        project = "".join(_words(facts.get("project_number", "") if manual is None else manual))
        for pid, number in self.projects.get(project, {}).items():
            evidence[pid]["Project"] = number

        plat = _plat(facts)
        sub_norm = " ".join(plat[0])
        if sub_norm in self.subdiv_aliases:
            canonical_words = tuple(self.subdiv_aliases[sub_norm].split())
            plat = (canonical_words, plat[1], plat[2], plat[3])
        for pid in self.lots.get(plat[:2], ()):
            if self.alias_scopes.get(sub_norm) and self.slugs[pid] != self.alias_scopes[sub_norm]:
                continue
            known = self.plats[pid]
            if any(a and b and a != b for a, b in zip(plat[2:], known[2:])):
                continue
            # Count subdivision and lot together as one independent clue.
            label = f'{facts["subdivision"]} · Lot {facts["lot"]}'
            if plat[2] and known[2]:
                label += f' · Block {facts["block"]}'
            if plat[3] and known[3]:
                label += f' · Section {facts["section"]}'
            evidence[pid]["Subdivision"] = label

        # A prior suggestion can disappear even if no new match replaces it.
        pending = conn.execute("""SELECT m.property_id, d.property_id AS assigned
            FROM match_candidates m JOIN documents d ON d.id=m.document_id
            WHERE m.document_id=? AND m.decision='pending'""", (doc_id,))
        stale = [(doc_id, row["property_id"]) for row in pending
                 if row["assigned"] is not None or row["property_id"] not in evidence]
        if stale:
            conn.executemany("""DELETE FROM match_candidates
                WHERE document_id=? AND property_id=? AND decision='pending'""", stale)

        for pid, clues in evidence.items():
            reason = " · ".join(f"{kind} {value}" for kind, value in clues.items())
            confidence = "Review"
            conflict = any(a and b and a != b for a, b in zip(plat, self.plats.get(pid, ())))
            if conflict:
                reason += " · Conflicting subdivision or lot details"
            if pid in self.counties and ("Parcel" in clues or "County account" in clues):
                reason += " · " + self.counties[pid]
            if len(evidence) > 1:
                reason += " · Multiple properties match"
            elif pid in self.counties and set(clues) == {"Parcel"}:
                reason += " · Verify county"
            elif not conflict and ("County account" in clues or "Parcel" in clues or len(clues) > 1):
                confidence = "High"
            conn.execute("""INSERT INTO match_candidates
                    (document_id,property_id,reason,confidence,property_updated)
                SELECT id,?,?,?,? FROM documents WHERE id=? AND property_id IS NULL
                ON CONFLICT(document_id,property_id) DO UPDATE SET
                    reason=excluded.reason, confidence=excluded.confidence,
                    property_updated=excluded.property_updated
                WHERE match_candidates.decision='pending' AND
                    (match_candidates.reason<>excluded.reason OR
                     match_candidates.confidence<>excluded.confidence OR
                     match_candidates.property_updated<>excluded.property_updated)""",
                         (pid, reason, confidence, self.updated[pid], doc_id))


_FROM = """FROM match_candidates m
    JOIN documents d ON d.id=m.document_id
    JOIN properties p ON p.id=m.property_id
    JOIN versions v ON v.document_id=d.id
    LEFT JOIN source_files sf ON sf.version_id=v.id
    LEFT JOIN sources src ON src.id=sf.source_id"""
_PENDING = """m.decision='pending' AND d.property_id IS NULL AND v.storage='link'
    AND p.updated_at=m.property_updated AND coalesce(sf.missing,0)=0
    AND coalesce(src.state,'')<>'disabled'"""


def queue(db, params):
    from library import clean, paged, positive
    clauses = [_PENDING]
    args = []
    conf = clean(params.get("confidence", ""), 20)
    if conf in ("High", "Review"):
        clauses.append("m.confidence=?")
        args.append(conf)
    if params.get("source_id"):
        clauses.append("sf.source_id=?")
        args.append(positive(params["source_id"], "source"))
    text = clean(params.get("q", ""), 160).lower()
    if text:
        like = f"%{text}%"
        clauses.append("""(lower(d.title) LIKE ? OR lower(v.location) LIKE ? OR lower(p.address) LIKE ?
            OR lower(p.subdivision) LIKE ? OR lower(m.reason) LIKE ? OR lower(d.project_number) LIKE ?)""")
        args.extend([like] * 6)
    with db.connection() as conn:
        return paged(conn, params, """m.document_id,m.property_id,m.reason,m.confidence,m.property_updated,
            d.title,v.filename,v.location AS source_path,sf.source_id,p.address,p.city,p.state,
            p.county,p.parcel_id,p.subdivision,p.lot,p.block,p.section,d.project_number""", _FROM, clauses, args,
                     "m.confidence,m.document_id,m.property_id")


def decide(db, document_id, property_id, action):
    item = {"document_id": document_id, "property_id": property_id}
    return decide_many(db, [item], action)["items"][0]


def decide_many(db, items, action):
    """Validate each selection against the live queue, then commit the batch once."""
    from library import AppError, positive, timestamp
    if action not in ("accept", "dismiss"):
        raise AppError("Choose accept or dismiss.")
    if not isinstance(items, list) or not 1 <= len(items) <= 100:
        raise AppError("Select between 1 and 100 suggestions.")
    pairs = []
    for item in items:
        if not isinstance(item, dict):
            raise AppError("Invalid suggestion.")
        pairs.append((positive(item.get("document_id"), "document"),
                      positive(item.get("property_id"), "property")))
    if len(set(pairs)) != len(pairs):
        raise AppError("Select each suggestion only once.")
    if action == "accept" and len({doc for doc, _ in pairs}) != len(pairs):
        raise AppError("Select only one property per document.")
    decision = "accepted" if action == "accept" else "dismissed"
    with db.connection(write=True) as conn:
        # Both backends serialize writers. One join checks all pairs before any edits.
        placeholders = ",".join("(?,?)" for _ in pairs)
        rows = conn.execute(f"""WITH selected(document_id,property_id) AS (VALUES {placeholders})
            SELECT m.document_id,m.property_id,m.reason,m.confidence,m.property_updated {_FROM}
            JOIN selected s ON s.document_id=m.document_id AND s.property_id=m.property_id
            WHERE {_PENDING}""",
                            [value for pair in pairs for value in pair])
        current = {(r["document_id"], r["property_id"]): r for r in rows}
        # When the operator sends the exact evidence displayed, reject changes
        # even if a rescan left the same document/property pair pending.
        if any(pair not in current or any(k in item and item[k] != current[pair][k]
                for k in ("reason", "confidence", "property_updated")) for pair, item in zip(pairs, items)):
            raise AppError("This suggestion has changed. Refresh the review queue.", 409)
        now = timestamp()
        if action == "accept":
            invalidate(conn)
        for doc_id, pid in pairs:
            saved = conn.execute("""UPDATE match_candidates SET decision=?
                WHERE document_id=? AND property_id=? AND decision='pending' RETURNING document_id""",
                                 (decision, doc_id, pid))
            if not saved.fetchone():
                raise AppError("This suggestion has already been reviewed.", 409)
            if action == "accept":
                changed = conn.execute("""UPDATE documents SET property_id=?,updated_at=?
                    WHERE id=? AND property_id IS NULL RETURNING id""", (pid, now, doc_id))
                if not changed.fetchone():
                    raise AppError("This document already has a property.", 409)
                conn.execute("DELETE FROM match_candidates WHERE document_id=? AND decision='pending'", (doc_id,))
                conn.execute("DELETE FROM county_match_candidates WHERE document_id=? AND decision='pending'", (doc_id,))
                db._index(conn, doc_id)
    results = [{"document_id": doc, "property_id": pid, "decision": decision} for doc, pid in pairs]
    return {"count": len(results), "decision": decision, "items": results}


_PAN_TOKEN = re.compile(r"(?<!\d)(\d{2})[- ](\d{6,8})(?!\d)")
_MD_FULL_CODE = re.compile(r"(?<!\d)(02|05|09|17|19)[-\s]?(\d{2})[-\s]?(\d{6,8})(?!\d)")
_MAP_PARCEL_TOKEN = re.compile(
    r"\b(?:tax\s+)?map\s*[:#.]?\s*(\d{1,4})"
    r"(?:\s*,?\s*(?:grid|grd)\s*[:#.]?\s*(\d{1,4}))?"
    r"\s*,?\s*(?:parcel|par|pcl)\s*[:#.]?\s*(\d{1,5}[A-Z]?)\b",
    re.I,
)
_LIBER_FOLIO_TOKEN = re.compile(
    r"\b(?:(plat|deed|pb|db)\s*(?:book|bk|ref|reference)?\s*)?(?:liber|lib|pb|bk)\s*[:#.]?\s*(\d{1,6})"
    r"\s*[,/\s-]*\s*(?:folio|fol|pg|page|f)\s*[:#.]?\s*(\d{1,6})\b",
    re.I,
)
_STREET_TOKEN = re.compile(
    r"\b(\d{1,6}\s+[A-Za-z0-9][A-Za-z0-9 '\-]{1,36}?\s+"
    r"(?:Rd|Road|St|Street|Ave|Avenue|Ln|Lane|Dr|Drive|Ct|Court|Way|Blvd|Pkwy|Pl|Cir|Trl))\b",
    re.I,
)


def _norm_num(value: str) -> str:
    s = re.sub(r"^0+(?=\d)", "", (value or "").strip().upper())
    return s


def get_settings(db):
    with db.connection() as conn:
        row = conn.execute(
            "SELECT auto_assign_exact, auto_assign_project FROM match_settings WHERE singleton=1"
        ).fetchone()
    if not row:
        return {"auto_assign_exact": False, "auto_assign_project": False}
    return {
        "auto_assign_exact": bool(row[0]),
        "auto_assign_project": bool(row[1]),
    }


def save_settings(db, meta):
    from library import AppError
    if not isinstance(meta, dict):
        raise AppError("Invalid settings.")
    current = get_settings(db)
    exact = current["auto_assign_exact"] if "auto_assign_exact" not in meta else bool(meta["auto_assign_exact"])
    project = current["auto_assign_project"] if "auto_assign_project" not in meta else bool(meta["auto_assign_project"])
    with db.connection(write=True) as conn:
        conn.execute(
            "INSERT INTO match_settings(singleton,auto_assign_exact,auto_assign_project) VALUES(1,?,?) "
            "ON CONFLICT(singleton) DO UPDATE SET auto_assign_exact=excluded.auto_assign_exact, "
            "auto_assign_project=excluded.auto_assign_project",
            (int(exact), int(project)),
        )
    return {"auto_assign_exact": exact, "auto_assign_project": project}


def _doc_extra_text(conn, doc_id):
    """Fetch PDF cover pages (1–3) and CAD title block/report text for matching."""
    return _doc_extra_texts(conn, [doc_id]).get(doc_id, [])


def _doc_extra_texts(conn, doc_ids):
    """Batch PDF/CAD snippets for county matching instead of querying each document."""
    extras = {doc_id: [] for doc_id in doc_ids}
    if not doc_ids:
        return extras
    from library import batches
    pdf_chunks = defaultdict(list)
    try:
        for batch in batches(doc_ids):
            placeholders = ",".join("?" for _ in batch)
            for doc_id, content in conn.execute(
                f"SELECT document_id, content FROM pdf_pages WHERE document_id IN ({placeholders}) "
                "AND page_number<=3 ORDER BY document_id, page_number",
                batch,
            ):
                if content:
                    pdf_chunks[doc_id].append(content)
    except Exception:
        pdf_chunks = {}
    for doc_id, parts in pdf_chunks.items():
        pdf_text = " ".join(parts)[:12000]
        if pdf_text:
            extras[doc_id].append(("PDF text", pdf_text))
    try:
        for batch in batches(doc_ids):
            placeholders = ",".join("?" for _ in batch)
            for doc_id, body in conn.execute(
                f"SELECT document_id, body FROM cad_reports WHERE document_id IN ({placeholders})",
                batch,
            ):
                if body:
                    extras[doc_id].append(("CAD drawing", str(body)[:8000]))
    except Exception:
        pass
    return extras


def _record_meta(row):
    import json
    rec = json.loads(row[7])
    return {
        "address": row[1], "city": row[2],
        "subdivision": row[3] or rec.get("subdivision_name", ""),
        "lot": row[4] or rec.get("lot", ""),
        "block": row[5] or rec.get("block", ""),
        "section": row[6] or rec.get("section", ""),
        "tax_map": rec.get("tax_map", ""),
        "grid": rec.get("grid", ""),
        "parcel_no": rec.get("parcel_no", ""),
        "plat_liber": rec.get("plat_liber", ""),
        "plat_folio": rec.get("plat_folio", ""),
        "deed_liber": rec.get("deed_liber", ""),
        "deed_folio": rec.get("deed_folio", ""),
    }


def assign_document_to_parcel(db, hub, document_id, county_slug, account, extra=None):
    """Auto-create/reuse the company property for a county parcel and assign a document to it."""
    from library import AppError, positive, timestamp
    import maryland
    doc_id = positive(document_id, "document")
    if county_slug not in maryland.COUNTIES:
        raise AppError("Unknown Maryland county.")
    prop = hub.get(county_slug).ensure_property(account, extra=extra)
    with db.connection(write=True) as conn:
        exists = conn.execute("SELECT id FROM documents WHERE id=?", (doc_id,)).fetchone()
        if not exists:
            raise AppError("Document not found.", 404)
        now = timestamp()
        conn.execute("UPDATE documents SET property_id=?, updated_at=? WHERE id=?", (prop["id"], now, doc_id))
        conn.execute("DELETE FROM match_candidates WHERE document_id=? AND decision='pending'", (doc_id,))
        conn.execute("DELETE FROM county_match_candidates WHERE document_id=? AND decision='pending'", (doc_id,))
        invalidate(conn)
        db._index(conn, doc_id)
    return {"document_id": doc_id, "property": prop}


def suggest_from_counties(db, hub, *, limit=500):
    """Scan unassigned linked files against downloaded county directories using path, PDF/OCR, CAD, and plat clues."""
    import sqlite3
    import maryland

    settings = get_settings(db)
    auto_exact = settings["auto_assign_exact"]
    auto_project = settings["auto_assign_project"]

    available = []
    for slug, info in maryland.COUNTIES.items():
        d = hub.get(slug)
        if d.path.exists():
            try:
                conn = maryland._connect(d.path, readonly=True)
                has = conn.execute("SELECT 1 FROM sqlite_master WHERE name='directory_search'").fetchone()
                cnt = conn.execute("SELECT total FROM info LIMIT 1").fetchone() if conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='info'"
                ).fetchone() else None
                if has and cnt and cnt[0]:
                    available.append((slug, info, conn))
                else:
                    conn.close()
            except (OSError, sqlite3.Error):
                continue

    try:
        with db.connection() as conn:
            # Map project numbers that belong unambiguously to a single company property
            project_props = defaultdict(set)
            for row in conn.execute(
                "SELECT DISTINCT lower(trim(project_number)), property_id FROM documents "
                "WHERE property_id IS NOT NULL AND trim(project_number)<>''"
            ):
                project_props[row[0]].add(row[1])
            unique_project_prop = {k: next(iter(v)) for k, v in project_props.items() if len(v) == 1}

            docs = conn.execute("""
                SELECT d.id, d.title, d.project_number, v.filename, v.location,
                       coalesce(df.subdivision, '') AS subdivision,
                       coalesce(df.lot, '') AS lot,
                       coalesce(df.block, '') AS block,
                       coalesce(df.section, '') AS section
                FROM documents d
                JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
                LEFT JOIN source_files sf ON sf.version_id=v.id
                LEFT JOIN sources src ON src.id=sf.source_id
                LEFT JOIN document_facts df ON df.document_id=d.id
                WHERE d.property_id IS NULL
                  AND v.storage='link'
                  AND coalesce(sf.missing, 0)=0
                  AND coalesce(src.state, '')<>'disabled'
                ORDER BY d.id DESC
                LIMIT ?
            """, (max(1, min(2000, int(limit))),)).fetchall()
            extra_texts = _doc_extra_texts(conn, [doc["id"] for doc in docs])

        auto_assigned_project = 0
        auto_assigned_exact = 0
        new_rows = []
        exact_queue = []

        for doc in docs:
            doc_id = doc["id"]
            proj_key = (doc["project_number"] or "").strip().lower()
            # 0. Confirmed project-number propagation (opt-in auto-assign)
            if auto_project and proj_key in unique_project_prop:
                pid = unique_project_prop[proj_key]
                from library import timestamp
                with db.connection(write=True) as wconn:
                    changed = wconn.execute(
                        "UPDATE documents SET property_id=?, updated_at=? WHERE id=? AND property_id IS NULL RETURNING id",
                        (pid, timestamp(), doc_id),
                    ).fetchone()
                    if changed:
                        wconn.execute("DELETE FROM match_candidates WHERE document_id=? AND decision='pending'", (doc_id,))
                        wconn.execute("DELETE FROM county_match_candidates WHERE document_id=? AND decision='pending'", (doc_id,))
                        invalidate(wconn)
                        db._index(wconn, doc_id)
                        auto_assigned_project += 1
                        continue

            if not available:
                continue

            sources = [("Path", f"{doc['location']} {doc['filename']} {doc['title']}")]
            sources.extend(extra_texts.get(doc_id) or ())
            candidates = {}  # (slug, pan) -> (meta_dict, clues_set, has_exact_full_code)

            def add_hit(slug, row, clue, exact_full=False):
                key = (slug, row[0])
                entry = candidates.get(key)
                if entry is None:
                    entry = (_record_meta(row), set(), exact_full)
                    candidates[key] = entry
                entry[1].add(clue)
                if exact_full:
                    candidates[key] = (entry[0], entry[1], True)

            for src_label, text in sources:
                tag = "" if src_label == "Path" else f" ({src_label})"
                # 1. Full MD county-prefixed tax accounts (highest precision)
                for m in _MD_FULL_CODE.finditer(text):
                    code, dist, num = m.group(1), m.group(2), m.group(3)
                    slug_info = maryland.COUNTY_BY_CODE.get(code)
                    if not slug_info:
                        continue
                    target_slug = slug_info[0]
                    pan = f"{dist}-{num}"
                    for slug, info, cconn in available:
                        if slug != target_slug:
                            continue
                        row = cconn.execute(
                            "SELECT account,address,city,subdivision_name,parsed_lot,parsed_block,parsed_section,record "
                            "FROM accounts WHERE account=? LIMIT 1", (pan,)
                        ).fetchone()
                        if row:
                            add_hit(slug, row, f"County account {code}-{pan}{tag}", exact_full=True)

                # 2. Explicit district-account patterns (e.g. 01-100001)
                for m in _PAN_TOKEN.finditer(text):
                    pan = f"{m.group(1)}-{m.group(2)}"
                    for slug, info, cconn in available:
                        row = cconn.execute(
                            "SELECT account,address,city,subdivision_name,parsed_lot,parsed_block,parsed_section,record "
                            "FROM accounts WHERE account=? LIMIT 1", (pan,)
                        ).fetchone()
                        if row:
                            add_hit(slug, row, f"Tax account {pan}{tag}")

                # 3. Tax Map / Grid / Parcel references (e.g. Map 25 Grid 10 Parcel 101)
                if not candidates:
                    for m in _MAP_PARCEL_TOKEN.finditer(text):
                        mp, grd, pcl = _norm_num(m.group(1)), _norm_num(m.group(2) or ""), _norm_num(m.group(3))
                        if not mp or not pcl:
                            continue
                        mp_terms = f'("map {mp}" OR "map {mp.zfill(4)}")'
                        pcl_terms = f'("parcel {pcl}" OR "parcel {pcl.zfill(4)}")'
                        terms = f"{mp_terms} AND {pcl_terms}"
                        for slug, info, cconn in available:
                            rows = cconn.execute(
                                "SELECT a.account,a.address,a.city,a.subdivision_name,a.parsed_lot,"
                                "a.parsed_block,a.parsed_section,a.record "
                                "FROM directory_search s JOIN accounts a ON a.rowid=s.rowid "
                                "WHERE directory_search MATCH ? LIMIT 8", (terms,)
                            ).fetchall()
                            for row in rows:
                                meta = _record_meta(row)
                                if _norm_num(meta["tax_map"]) != mp or _norm_num(meta["parcel_no"]) != pcl:
                                    continue
                                if grd and meta["grid"] and _norm_num(meta["grid"]) != grd:
                                    continue
                                clue = f"Map {mp}" + (f" Grid {grd}" if grd else "") + f" Parcel {pcl}{tag}"
                                add_hit(slug, row, clue)

                # 4. Plat / Deed Liber & Folio references
                if not candidates:
                    for m in _LIBER_FOLIO_TOKEN.finditer(text):
                        kind_hint = (m.group(1) or "").lower()
                        lib, fol = _norm_num(m.group(2)), _norm_num(m.group(3))
                        if not lib or not fol:
                            continue
                        terms = f'("liber {lib}" OR "liber {lib.zfill(4)}" OR "liber {lib.zfill(5)}") AND ("folio {fol}" OR "folio {fol.zfill(4)}")'
                        for slug, info, cconn in available:
                            rows = cconn.execute(
                                "SELECT a.account,a.address,a.city,a.subdivision_name,a.parsed_lot,"
                                "a.parsed_block,a.parsed_section,a.record "
                                "FROM directory_search s JOIN accounts a ON a.rowid=s.rowid "
                                "WHERE directory_search MATCH ? LIMIT 8", (terms,)
                            ).fetchall()
                            for row in rows:
                                meta = _record_meta(row)
                                plat_ok = _norm_num(meta["plat_liber"]) == lib and _norm_num(meta["plat_folio"]) == fol
                                deed_ok = _norm_num(meta["deed_liber"]) == lib and _norm_num(meta["deed_folio"]) == fol
                                if kind_hint in ("plat", "pb") and plat_ok:
                                    add_hit(slug, row, f"Plat Liber {lib} / Folio {fol}{tag}")
                                elif kind_hint in ("deed", "db") and deed_ok:
                                    add_hit(slug, row, f"Deed Liber {lib} / Folio {fol}{tag}")
                                elif not kind_hint and (plat_ok or deed_ok):
                                    which = "Plat" if plat_ok else "Deed"
                                    add_hit(slug, row, f"{which} Liber {lib} / Folio {fol}{tag}")

            # 5. Subdivision + Lot (+ optional Block/Section) from parsed path facts
            sub = (doc["subdivision"] or "").strip()
            lot = (doc["lot"] or "").strip()
            blk = (doc["block"] or "").strip()
            sec = (doc["section"] or "").strip()
            if sub and lot and not candidates:
                terms = maryland._terms(f"{sub} lot {lot}")
                if terms:
                    doc_plat = _plat({"subdivision": sub, "lot": lot, "block": blk, "section": sec})
                    for slug, info, cconn in available:
                        rows = cconn.execute(
                            "SELECT a.account,a.address,a.city,a.subdivision_name,a.parsed_lot,"
                            "a.parsed_block,a.parsed_section,a.record "
                            "FROM directory_search s JOIN accounts a ON a.rowid=s.rowid "
                            "WHERE directory_search MATCH ? LIMIT 8", (terms,)
                        ).fetchall()
                        for row in rows:
                            meta = _record_meta(row)
                            rplat = _plat({
                                "subdivision": meta["subdivision"], "lot": meta["lot"],
                                "block": meta["block"], "section": meta["section"],
                            })
                            if rplat[0] != doc_plat[0] or rplat[1] != doc_plat[1]:
                                continue
                            if any(a and b and a != b for a, b in zip(doc_plat[2:], rplat[2:])):
                                continue
                            clue = f"{sub} · Lot {lot}"
                            if doc_plat[2] and rplat[2]:
                                clue += f" · Block {blk}"
                            if doc_plat[3] and rplat[3]:
                                clue += f" · Section {sec}"
                            add_hit(slug, row, clue)

            # 6. Street address match across path, PDF text, and CAD drawing
            if not candidates:
                for src_label, text in sources:
                    tag = "" if src_label == "Path" else f" ({src_label})"
                    for m in _STREET_TOKEN.finditer(text):
                        phrase = m.group(1)
                        target_street = _street(_words(phrase))
                        if len(target_street) < 3 or not target_street[0][0].isdigit():
                            continue
                        terms = maryland._terms(" ".join(target_street[:2]))
                        if not terms:
                            continue
                        for slug, info, cconn in available:
                            rows = cconn.execute(
                                "SELECT a.account,a.address,a.city,a.subdivision_name,a.parsed_lot,"
                                "a.parsed_block,a.parsed_section,a.record "
                                "FROM directory_search s JOIN accounts a ON a.rowid=s.rowid "
                                "WHERE directory_search MATCH ? LIMIT 6", (terms,)
                            ).fetchall()
                            for row in rows:
                                if _street(_words(row[1])) != target_street:
                                    continue
                                add_hit(slug, row, f"Address {row[1]}{tag}")

            if not candidates or len(candidates) > 4:
                continue

            if len(candidates) == 1 and auto_exact:
                (only_slug, only_pan), (_, _, has_exact) = next(iter(candidates.items()))
                if has_exact:
                    exact_queue.append((doc_id, only_slug, only_pan))
                    continue

            for (slug, pan), (meta, clues, has_exact) in candidates.items():
                reason = " · ".join(sorted(clues)) + f" · {maryland.COUNTIES[slug]['short']} public record"
                if len(candidates) > 1:
                    confidence = "Review"
                    reason += " · Multiple counties/lots match"
                elif has_exact or any(
                    c.startswith(("Address ", "Map ", "Plat Liber ", "Deed Liber "))
                    or ("Block " in c or "Section " in c)
                    for c in clues
                ):
                    confidence = "High"
                else:
                    confidence = "Review"
                new_rows.append((
                    doc_id, slug, pan, meta["address"], meta["city"],
                    meta["subdivision"], meta["lot"], meta["block"], meta["section"],
                    reason, confidence,
                ))

        found = 0
        if new_rows:
            with db.connection(write=True) as conn:
                for row in new_rows:
                    cur = conn.execute("""
                        INSERT INTO county_match_candidates
                            (document_id,county_slug,parcel_id,address,city,subdivision,lot,block,section,reason,confidence)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(document_id,county_slug,parcel_id) DO UPDATE SET
                            address=excluded.address, city=excluded.city, subdivision=excluded.subdivision,
                            lot=excluded.lot, block=excluded.block, section=excluded.section,
                            reason=excluded.reason, confidence=excluded.confidence
                        WHERE county_match_candidates.decision='pending'
                    """, row)
                    found += cur.rowcount

        for doc_id, slug, pan in exact_queue:
            try:
                assign_document_to_parcel(db, hub, doc_id, slug, pan)
                auto_assigned_exact += 1
            except Exception:
                continue

        return {
            "scanned": len(docs),
            "found": found,
            "auto_assigned": auto_assigned_exact + auto_assigned_project,
            "auto_assigned_exact": auto_assigned_exact,
            "auto_assigned_project": auto_assigned_project,
            "counties": len(available),
        }
    finally:
        for _, _, cconn in available:
            cconn.close()


def county_queue(db, params):
    from library import clean, paged, positive
    import maryland
    clauses = [
        "cm.decision='pending'",
        "d.property_id IS NULL",
        "v.storage='link'",
        "coalesce(sf.missing,0)=0",
        "coalesce(src.state,'')<>'disabled'",
    ]
    args = []
    conf = clean(params.get("confidence", ""), 20)
    if conf in ("High", "Review"):
        clauses.append("cm.confidence=?")
        args.append(conf)
    if params.get("source_id"):
        clauses.append("sf.source_id=?")
        args.append(positive(params["source_id"], "source"))
    text = clean(params.get("q", ""), 160).lower()
    if text:
        like = f"%{text}%"
        clauses.append("""(lower(d.title) LIKE ? OR lower(v.location) LIKE ? OR lower(cm.address) LIKE ?
            OR lower(cm.subdivision) LIKE ? OR lower(cm.reason) LIKE ? OR lower(cm.parcel_id) LIKE ?)""")
        args.extend([like] * 6)
    src = """FROM county_match_candidates cm
        JOIN documents d ON d.id=cm.document_id
        JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
        LEFT JOIN source_files sf ON sf.version_id=v.id
        LEFT JOIN sources src ON src.id=sf.source_id"""
    with db.connection() as conn:
        result = paged(
            conn, params,
            "cm.document_id,cm.county_slug,cm.parcel_id,cm.address,cm.city,cm.subdivision,"
            "cm.lot,cm.block,cm.section,cm.reason,cm.confidence,"
            "d.title,v.filename,v.location AS source_path,sf.source_id,d.project_number",
            src, clauses, args, "cm.confidence,cm.document_id,cm.county_slug,cm.parcel_id",
        )
    for item in result["items"]:
        item["county"] = maryland.COUNTIES.get(item["county_slug"], {}).get("short", item["county_slug"])
        item["state"] = "MD"
    return result


def decide_county(db, hub, document_id, county_slug, parcel_id, action):
    from library import AppError, positive
    import maryland
    if action not in ("accept", "dismiss"):
        raise AppError("Choose accept or dismiss.")
    doc_id = positive(document_id, "document")
    if county_slug not in maryland.COUNTIES:
        raise AppError("Unknown Maryland county.")
    pan = maryland.normalize_county_account(county_slug, parcel_id)
    if not pan:
        raise AppError("Invalid Maryland tax account.")
    if action == "dismiss":
        with db.connection(write=True) as conn:
            cur = conn.execute("""UPDATE county_match_candidates SET decision='dismissed'
                WHERE document_id=? AND county_slug=? AND parcel_id=? AND decision='pending'
                RETURNING document_id""", (doc_id, county_slug, pan))
            if not cur.fetchone():
                raise AppError("This suggestion has already been reviewed.", 409)
        return {"document_id": doc_id, "county_slug": county_slug, "parcel_id": pan, "decision": "dismissed"}
    res = assign_document_to_parcel(db, hub, doc_id, county_slug, pan)
    with db.connection(write=True) as conn:
        conn.execute("""UPDATE county_match_candidates SET decision='accepted'
            WHERE document_id=? AND county_slug=? AND parcel_id=?""", (doc_id, county_slug, pan))
    return {"document_id": doc_id, "county_slug": county_slug, "parcel_id": pan,
            "decision": "accepted", "property": res["property"]}


def decide_county_many(db, hub, items, action):
    from library import AppError, positive
    if action not in ("accept", "dismiss"):
        raise AppError("Choose accept or dismiss.")
    if not isinstance(items, list) or not 1 <= len(items) <= 200:
        raise AppError("Select between 1 and 200 county suggestions.")
    if action == "accept":
        doc_ids = [positive(it.get("document_id"), "document") for it in items if isinstance(it, dict)]
        if len(set(doc_ids)) != len(doc_ids):
            raise AppError("Select only one parcel per document.")
    count = 0
    for it in items:
        if not isinstance(it, dict):
            raise AppError("Invalid county suggestion.")
        decide_county(db, hub, it.get("document_id"), it.get("county_slug"), it.get("parcel_id"), action)
        count += 1
    return {"count": count, "decision": "accepted" if action == "accept" else "dismissed"}


def accept_high_county(db, hub):
    """Assign all unambiguous High-confidence county suggestions in one click."""
    with db.connection() as conn:
        rows = conn.execute("""
            SELECT cm.document_id, cm.county_slug, cm.parcel_id
            FROM county_match_candidates cm
            JOIN documents d ON d.id=cm.document_id
            JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
            LEFT JOIN source_files sf ON sf.version_id=v.id
            LEFT JOIN sources src ON src.id=sf.source_id
            WHERE cm.decision='pending' AND cm.confidence='High'
              AND d.property_id IS NULL AND v.storage='link'
              AND coalesce(sf.missing,0)=0 AND coalesce(src.state,'')<>'disabled'
              AND (SELECT count(*) FROM county_match_candidates x
                   WHERE x.document_id=cm.document_id AND x.decision='pending') = 1
            ORDER BY cm.document_id
            LIMIT 200
        """).fetchall()
    assigned = 0
    for doc_id, slug, pan in rows:
        try:
            decide_county(db, hub, doc_id, slug, pan, "accept")
            assigned += 1
        except Exception:
            continue
    return {"count": assigned}


def _parent_folder(location: str) -> str:
    text = (location or "").strip()
    if not text:
        return ""
    sep = "\\" if "\\" in text and "/" not in text else "/"
    parts = re.split(r"[\\/]", text)
    if len(parts) <= 1:
        return ""
    return sep.join(parts[:-1])


def unassigned_groups(db, params):
    """Group unassigned linked files by parent folder or project number for bulk assignment."""
    from library import clean
    mode = (params.get("mode") or "folder").strip().lower()
    if mode not in ("folder", "project"):
        mode = "folder"
    q = clean(params.get("q", ""), 160).lower()
    limit = max(1, min(100, int(params.get("limit") or 25)))
    with db.connection() as conn:
        rows = conn.execute("""
            SELECT d.id, d.title, d.project_number, v.filename, v.location
            FROM documents d
            JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
            LEFT JOIN source_files sf ON sf.version_id=v.id
            LEFT JOIN sources src ON src.id=sf.source_id
            WHERE d.property_id IS NULL AND v.storage='link'
              AND coalesce(sf.missing,0)=0 AND coalesce(src.state,'')<>'disabled'
            ORDER BY d.id DESC
            LIMIT 5000
        """).fetchall()
        pending_folders = set()
        for row in conn.execute("SELECT folder_path FROM folder_match_candidates WHERE decision='pending'"):
            pending_folders.add(row[0].replace("/", "\\").lower())
            pending_folders.add(row[0].replace("\\", "/").lower())
    groups = {}
    for row in rows:
        if mode == "project":
            key = (row["project_number"] or "").strip()
            if not key:
                continue
            norm_key = key.lower()
            label = key
        else:
            key = _parent_folder(row["location"])
            if not key:
                continue
            if key.replace("/", "\\").lower() in pending_folders or key.replace("\\", "/").lower() in pending_folders:
                continue
            norm_key = key.lower()
            label = key
        if q and q not in norm_key and q not in (row["filename"] or "").lower():
            continue
        g = groups.get(norm_key)
        if g is None:
            g = {"group_key": key, "label": label, "count": 0, "sample_files": []}
            groups[norm_key] = g
        g["count"] += 1
        if len(g["sample_files"]) < 3:
            g["sample_files"].append(row["filename"] or row["title"])
    items = sorted(groups.values(), key=lambda x: (-x["count"], x["label"].lower()))
    return {"mode": mode, "total": len(items), "items": items[:limit]}


def assign_group(db, hub, mode, group_key, *, property_id=None, county_slug="", account=""):
    """Assign every unassigned linked file in a folder or project in one click."""
    from library import AppError, positive, timestamp
    import maryland
    mode = (mode or "folder").strip().lower()
    key = (group_key or "").strip()
    if mode not in ("folder", "project") or not key:
        raise AppError("Choose a valid folder or project group.")
    if property_id:
        pid = positive(property_id, "property")
        with db.connection() as conn:
            prop = db._property(conn, pid)
    else:
        slug = (county_slug or "calvert").strip().lower()
        if slug not in maryland.COUNTIES:
            raise AppError("Unknown Maryland county.")
        prop = hub.get(slug).ensure_property(account)
        pid = prop["id"]

    with db.connection() as conn:
        rows = conn.execute("""
            SELECT d.id, d.project_number, v.location
            FROM documents d
            JOIN versions v ON v.id=(SELECT id FROM versions WHERE document_id=d.id ORDER BY id DESC LIMIT 1)
            LEFT JOIN source_files sf ON sf.version_id=v.id
            LEFT JOIN sources src ON src.id=sf.source_id
            WHERE d.property_id IS NULL AND v.storage='link'
              AND coalesce(sf.missing,0)=0 AND coalesce(src.state,'')<>'disabled'
        """).fetchall()
    target_lower = key.lower()
    doc_ids = []
    for row in rows:
        if mode == "project":
            if (row["project_number"] or "").strip().lower() == target_lower:
                doc_ids.append(row["id"])
        else:
            if _parent_folder(row["location"]).lower() == target_lower:
                doc_ids.append(row["id"])
    if not doc_ids:
        return {"count": 0, "property": prop}
    now = timestamp()
    with db.connection(write=True) as conn:
        invalidate(conn)
        for doc_id in doc_ids:
            conn.execute("UPDATE documents SET property_id=?, updated_at=? WHERE id=? AND property_id IS NULL",
                         (pid, now, doc_id))
            conn.execute("DELETE FROM match_candidates WHERE document_id=? AND decision='pending'", (doc_id,))
            conn.execute("DELETE FROM county_match_candidates WHERE document_id=? AND decision='pending'", (doc_id,))
            db._index(conn, doc_id)
    return {"count": len(doc_ids), "property": prop}
