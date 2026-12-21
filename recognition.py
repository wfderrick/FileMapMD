"""Deterministic metadata hints from relative paths. Never opens a file."""
from functools import lru_cache
from pathlib import PureWindowsPath
import re

from library import AppError, CATEGORIES, clean, file_format


_FIELDS = ("subdivision", "lot", "block", "section", "project_number")
_TOKENS = {"{" + field + "}": field for field in _FIELDS}
_CATEGORIES = {name.casefold(): name for name in CATEGORIES}
_CODE = re.compile(r"[A-Za-z][A-Za-z0-9]{0,15}")


def _settings(rules):
    if rules is None:
        rules = {}
    if (not isinstance(rules, dict) or rules.keys() - {"layout", "project_prefix", "aliases"}
            or any(not isinstance(value, str) for value in rules.values())):
        raise AppError("Invalid recognition rules.")
    return _compile(**rules)


@lru_cache(maxsize=64)
def _compile(layout="", project_prefix="", aliases=""):
    """Validate and compile once per set of source settings."""
    layout = clean(layout, 512).replace("\\", "/")
    parts = layout.split("/") if layout else []
    seen = set()
    for part in parts:
        if part in _TOKENS:
            if part in seen:
                raise AppError("Use each folder field only once.")
            seen.add(part)
        elif part != "*" and (not part.strip() or part in (".", "..") or
                              re.search(r'[{}:*?"<>|\x00-\x1f]', part)):
            raise AppError("Use literal folder names, * or a supported field such as {lot}.")
    if layout and not seen:
        raise AppError("Include at least one field in the folder layout.")
    prefix = clean(project_prefix, 17)
    if prefix and not _CODE.fullmatch(prefix.removesuffix("-")):
        raise AppError("Use a project prefix of up to 16 letters and digits, starting with a letter.")
    prefix = prefix.removesuffix("-").upper()
    codes = {}
    for pair in re.split(r"[,;\n]", clean(aliases, 2048)):
        if not pair.strip():
            continue
        code, _, name = pair.partition("=")
        code = code.strip()
        category = _CATEGORIES.get(name.strip().casefold())
        if not _CODE.fullmatch(code) or not category or code.upper() in codes:
            raise AppError("Use unique abbreviations and listed document types, e.g. HLP=House location.")
        codes[code.upper()] = category
    normalized = {"layout": layout, "project_prefix": prefix,
                  "aliases": ",".join(f"{key}={value}" for key, value in codes.items())}
    custom = re.compile(r"(?<![^\W_])" + re.escape(prefix) + r"[-_ ]?\d{1,8}(?:-\d{1,6})?[A-Z]?(?![^\W_])",
                        re.I) if prefix else None
    return normalized, parts, custom, codes


def validate_rules(rules):
    """Normalize source settings. Neither aliases nor folder names are regexes."""
    return _settings(rules)[0].copy()


_WORD = re.compile(r"[^\W_]+")
_ID = r"(?:[A-Z]?[0-9]{1,5}[A-Z]?|[A-Z]|II|III|IV|VI{1,3}|IX|XI{1,2})"
_LABELS = {"lot": "lot", "lt": "lot", "block": "block", "blk": "block", "section": "section", "sec": "section"}
_LABEL = re.compile(r"(?<![^\W_])(?a:(" + "|".join(_LABELS) +
                    r")(?:[ ._#-]+(?:no[ ._#-]+)?|(?=\d))(" + _ID + r"))(?![^\W_]|-\d)", re.I)
_SUB = re.compile(r"(?<![^\W_])sub(?:division|div|d)(?![^\W_])", re.I)
_REV = re.compile(r"(?<![^\W_])(?:rev(?:ision)?[ ._#-]*([A-Z]\d{0,2}|\d{1,3}[A-Z]?)"
                  r"|[rv](\d{1,2}[A-Z]?)|version[ ._#-]*(\d{1,3}))(?![^\W_])", re.I)
_PROJECT_CODE = r"(?:[A-Z]{1,16}-?)?\d{1,8}(?:-\d{1,6})?[A-Z]?"
_JOB = re.compile(r"(?<![^\W_])(?:job|proj(?:ect)?)(?:[ ._#-]+(?:(?:no|number)[ ._#-]+)?|(?=\d))("
                  + _PROJECT_CODE + r")(?![^\W_]|-\d)", re.I)
_NUMBER = re.compile(r"(?<![^\W_])(?<!\d-)(?:(?:19|20)?\d{2}-\d{3,4}|SIM-\d{4})(?![^\W_]|-\d)", re.I)
_NONJOB = re.compile(r"(?<![^\W_])(?:parcel|account|acct|tax|sdat|lot|block|blk|sec(?:tion)?)"
                     r"(?:[ ._#-]+(?:id|no))?[ ._#-]*$", re.I)
_ADDRESS = re.compile(r"^[-_ ]+(?:[A-Z0-9']+[-_ ]+){1,4}"
                      r"(?:st|street|rd|road|ln|lane|dr|drive|ave|avenue|ct|court|way|blvd)(?![^\W_])", re.I)


def _number(text):
    # Never extract a partial code from a date or a longer, multipart parcel ID.
    for match in _NUMBER.finditer(text):
        code = match.group()
        if (_NONJOB.search(text[:match.start()]) or _ADDRESS.match(text[match.end():])
                or re.fullmatch(r"(?:0[1-9]|1[0-2]|(?:19|20)\d{2})-(?:19|20)\d{2}", code)):
            continue
        return code.upper()
    return ""


def _subdivision(text):
    name = _LABEL.split(text, maxsplit=1)[0]
    name = re.split(r"(?i)(?<![^\W_])(?:plat|plan|survey|hlp|site[ _-]*plan|job|proj(?:ect)?)(?![^\W_])",
                    name, maxsplit=1)[0]
    name = " ".join(name.replace("_", " ").strip(" .,-#").split())
    return name if any(c.isalpha() for c in name) else ""


def _labeled(part):
    found = {}
    for label, value in _LABEL.findall(part):
        key = _LABELS[label.lower()]
        # A drawing covering several lots cannot identify one of them reliably.
        if found.setdefault(key, value.upper()) != value.upper():
            found[key] = ""
    if sub := _SUB.search(part):
        rest = part[sub.end():].strip(" ._#-")
        found["subdivision"] = _subdivision(rest) or _subdivision(part[:sub.start()])
    if (job := _JOB.search(part)) and not _ADDRESS.match(part[job.end():]):
        found["project_number"] = job[1].upper()
    return found


def _layout_fields(layout, folders):
    """Match a complete prefix from the source root, allowing deeper folders."""
    if len(folders) < len(layout):
        return {}
    result = {}
    for token, folder in zip(layout, folders):
        if token in _TOKENS:
            key = _TOKENS[token]
            value = _labeled(folder).get(key)
            if not value:
                if key == "subdivision":
                    value = _subdivision(folder)
                elif key == "project_number":
                    value = _number(folder)
                    if not value and re.fullmatch(_PROJECT_CODE, folder, re.I):
                        value = folder.upper()
                elif re.fullmatch(_ID, folder, re.I):
                    value = folder.upper()
            if value:
                result[key] = value
        elif token != "*" and token.casefold() != folder.casefold():
            return {}
    return result


# Match complete words. Specific sheet titles precede generic words like "survey".
_TYPES = (
    ("As-built", r"as ?builts?|asb|record drawing"),
    ("House location", r"hlp|hls|house ?loc(?:ation)?|house ?plat|location survey"),
    ("Site plan", r"sp|site ?plans?|site layout"),
    ("Grading plan", r"gp|lgp|grade|grading"),
    ("Utility plan", r"utl|util|utilit(?:y|ies)|sewer|water (?:line|service)"),
    ("Stormwater", r"swm|swppp|storm(?: ?water)?|drainage"),
    ("Field data", r"field|points|traverse|fieldbook"),
    ("Boundary survey", r"bnd|bndy|boundary"),
    ("Subdivision plat", r"plats?"),
    ("Permit", r"permits?"),
    ("Report", r"reports?|study"),
    ("Boundary survey", r"surveys?"),
)
_PATTERNS = [(category, re.compile(r"\b(?:" + pattern + r")\b")) for category, pattern in _TYPES]


def _category(parts, aliases, filename):
    for i, part in enumerate(parts):
        words = _WORD.findall(part)
        if aliases:
            for word in words:
                if word.upper() in aliases:
                    return aliases[word.upper()]
        text = " ".join(words).casefold()
        for category, pattern in _PATTERNS:
            if pattern.search(text):
                return category
        if i == 0 and file_format(filename) == "Data":
            return "Field data"
    return "Other"


def recognize(relative_path, rules=None):
    """Return string hints. Source layouts win, then labels nearest the file."""
    _, layout, custom, aliases = _settings(rules)
    path = PureWindowsPath(relative_path)
    folders = path.parts[:-1]
    revisions = _REV.findall(path.stem)
    stem = _REV.sub(" ", path.stem)
    parts = [stem, *reversed(folders)]
    result = dict.fromkeys(_FIELDS, "")
    result.update(_layout_fields(layout, folders))
    for i, part in enumerate(parts):
        for key, value in _labeled(part).items():
            if not result[key]:
                result[key] = value
        if i > 1 and not result["subdivision"] and part.casefold() in {"subdivision", "subdivisions"}:
            result["subdivision"] = _subdivision(parts[i - 1])
    # Some house-location archives use "<lot>-Section-<section>" under
    # the subdivision directory. Require the operator's subdivision layout.
    if "{subdivision}" in layout and result["subdivision"] and not result["lot"] and result["section"]:
        short = re.fullmatch(r"(\d{1,5}[a-z]?)[ _-]+sec(?:tion)?[ _-]+" + _ID, stem.strip(), re.I)
        if short:
            result["lot"] = short[1].upper()
    if custom and not result["project_number"]:
        for part in parts:
            if code := custom.search(part):
                result["project_number"] = re.sub(r"[_ ]", "-", code.group().upper())
                break
    if not result["project_number"]:
        result["project_number"] = next((code for part in parts if (code := _number(part))), "")
    result["category"] = _category(parts, aliases, path.name)
    result["revision"] = "".join(revisions[-1]).upper() if revisions else ""
    result["family"] = " ".join(_WORD.findall(stem.casefold()))
    return result
