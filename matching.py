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
                db._index(conn, doc_id)
    results = [{"document_id": doc, "property_id": pid, "decision": decision} for doc, pid in pairs]
    return {"count": len(results), "decision": decision, "items": results}
