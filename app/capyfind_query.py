"""Everything-style search subset. SQL identifiers come exclusively from this module."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from fnmatch import fnmatchcase
import re


SORTS = {"name": "name_key", "path": "path_key", "size": "size", "mtime": "mtime",
         "extension": "ext", "kind": "kind"}
_TOKENS = re.compile(r'(?:[^"\s|]+|"[^"]*")+|\||\s+')
_SIZE = re.compile(r"([0-9]{1,18})(b|kb|mb|gb|tb)?")
_COMPARE = re.compile(r"(>=|<=|!=|==|=|<|>)?(.*)", re.DOTALL)
_UNITS = {None: 1, "b": 1, "kb": 1024, "mb": 1024**2, "gb": 1024**3, "tb": 1024**4}


def _glob(text):
    # SQLite and fnmatch accept brackets as syntax. Everything treats them literally.
    return text.replace("[", "[[]")


def path_glob(pattern, path):
    """Match entire path components. A complete ** component can also cross folders."""
    names = path.split("\\")
    positions = {0}
    for part in pattern.split("\\"):
        if not positions:
            return False
        if part == "**":
            positions = set(range(min(positions), len(names) + 1))
        else:
            positions = {i + 1 for i in positions if i < len(names) and fnmatchcase(names[i], part)}
    return len(names) in positions


def _size(value):
    m = _SIZE.fullmatch(value)
    if not m:
        raise ValueError("Use whole bytes, KB, MB, GB or TB for size.")
    unit = _UNITS[m[2]]
    size = int(m[1]) * unit
    if size + unit > 2**63 - 1:
        raise ValueError("Size exceeds the index range.")
    return size, size + unit


def _day(value):
    try:
        if value in ("today", "yesterday"):
            day = date.today() - timedelta(days=int(value == "yesterday"))
        elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            day = date.fromisoformat(value)
        else:
            raise ValueError
        def midnight(d):
            return datetime.combine(d, datetime.min.time()).timestamp()
        return midnight(day), midnight(day + timedelta(days=1))
    except (ValueError, OSError, OverflowError):
        raise ValueError("Use a local date such as 2026-01-31, today or yesterday.") from None


def _comparison(column, text):
    op, value = _COMPARE.fullmatch(text).groups()
    bounds = _size if column == "size" else _day
    if ".." in value and not op:
        left, right = value.split("..", 1)
        lo = bounds(left)[0]
        hi = bounds(right)[1] if column == "mtime" else bounds(right)[0] + 1
        return f"({column} >= ? AND {column} < ?)", [lo, hi]
    lo, hi = bounds(value)
    if not op or (column == "mtime" and op in ("=", "==", "!=")):
        match = f"({column} >= ? AND {column} < ?)"
        return ("NOT " + match if op == "!=" else match), [lo, hi]
    if column == "mtime" and op in (">", "<="):
        return f"{column} {'>=' if op == '>' else '<'} ?", [hi]
    return f"{column} {op} ?", [lo]


def _term(raw, mode):
    negate = raw.startswith("!")
    if negate:
        raw = raw[1:]
    prefix = re.match(r"([a-z][a-z-]+):", raw, re.I)
    field = prefix[1].lower() if prefix else ""
    value = (raw[prefix.end():] if prefix else raw).replace('"', "").casefold()
    if field in ("size", "dm", "datemodified", "date-modified"):
        clause, args = _comparison("size" if field == "size" else "mtime", value)
    elif field == "ext":
        parts = value.split(";")
        if len(parts) > 32:
            raise ValueError("Use up to 32 extensions per filter.")
        args = [_glob(p.removeprefix("*.").removeprefix(".")) for p in parts]
        clause = "(kind = 'file' AND (" + " OR ".join("ext GLOB ?" for _ in parts) + "))"
    else:
        if field not in ("", "name", "file", "folder", "path"):
            raise ValueError("Unsupported search filter. See Search help for supported filters.")
        clauses, args = [], []
        if field in ("file", "folder"):
            clauses.append("kind = ?")
            args.append(field)
        if value:
            path = mode == "path" or field == "path" or any(c in value for c in ("\\", "/", ":"))
            if field == "name":
                path = False
            column = "path_key" if path else "name_key"
            value = value.replace("/", "\\") if path else value
            if "<" in value or ">" in value:
                raise ValueError("Angle-bracket groups are outside the supported search syntax.")
            wildcard = "*" in value or "?" in value
            if wildcard and path:
                clauses.append("path_glob(?, path_key)")
                args.append(_glob(value))
            elif wildcard:
                clauses.append("name_key GLOB ?")
                args.append(_glob(value))
            else:
                clauses.append(f"instr({column}, ?) > 0")
                args.append(value)
            # A required literal of three characters gives the trigram index a selective seed.
            literal = max(re.split(r"[*?]+", value), key=len)
            if not path and len(literal) >= 3:
                clauses.append("id IN (SELECT rowid FROM names WHERE names MATCH ?)")
                args.append('"' + literal.replace('"', '""') + '"')
        if not clauses:
            raise ValueError("A search term is missing.")
        clause = " AND ".join(clauses)
    return ("NOT " if negate else "") + "(" + clause + ")", args


def compile_query(query, mode):
    """Translate OR-before-AND terms to bound SQLite predicates."""
    groups, args = [], []
    pending_or = False
    pos = 0
    terms = 0
    for m in _TOKENS.finditer(query):
        if m.start() != pos:
            raise ValueError("Close the quoted search text.")
        pos = m.end()
        token = m[0]
        if token.isspace():
            continue
        if token == "|":
            if not groups or pending_or:
                raise ValueError("Put a search term on each side of |.")
            pending_or = True
            continue
        terms += 1
        if terms > 40:
            raise ValueError("Use up to 40 search terms.")
        clause, params = _term(token, mode)
        if pending_or:
            groups[-1].append(clause)
        else:
            groups.append([clause])
        pending_or = False
        args.extend(params)
    if pos != len(query) or pending_or:
        raise ValueError("Complete the last search term or close its quotes.")
    return " AND ".join("(" + " OR ".join(group) + ")" for group in groups) or "1", args
