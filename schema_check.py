#!/usr/bin/env python3
"""
schema_check.py -- static validation of generated SQL against the schema FILE.

No database connection and no third-party packages. Catches the dominant
small-model failure: referring to a table or column that does not exist.
Deliberately conservative -- it reports only identifiers it can prove are absent,
so a clean result means "nothing provably wrong", not "semantically correct".

    from schema_check import load_schema, check
    problems = check(sql, load_schema())
"""
import re
from pathlib import Path

HERE = Path(__file__).parent

ALIAS_STOP = {"on", "where", "group", "order", "having", "limit", "offset", "join", "left",
              "right", "inner", "full", "cross", "outer", "using", "union", "select", "as",
              "and", "or", "set", "returning", "window", "fetch", "intersect", "except"}
SQL_WORDS = {"select", "from", "where", "group", "by", "order", "having", "limit", "offset",
             "join", "on", "as", "and", "or", "not", "in", "is", "null", "like", "ilike",
             "between", "distinct", "case", "when", "then", "else", "end", "asc", "desc",
             "union", "all", "with", "interval", "date", "timestamp", "cast", "exists",
             "left", "right", "inner", "full", "outer", "cross", "using", "true", "false"}


def _strip(sql: str) -> str:
    """Remove string literals and comments; collapse whitespace."""
    sql = re.sub(r"--[^\n]*", " ", sql)
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    sql = re.sub(r"'(?:[^']|'')*'", " 'L' ", sql)
    return re.sub(r"\s+", " ", sql)


def load_schema(path: str | None = None) -> dict:
    """{table: {columns}} from schema_compact.txt or schema.sql."""
    if path:
        files = [HERE / path]
    else:
        files = [HERE / "schema_compact.txt", HERE / "schema.sql"]
    for f in files:
        if not f.exists():
            continue
        text = f.read_text()
        if f.name.endswith(".txt"):                       # table(col type, col type)
            out = {}
            for line in text.splitlines():
                m = re.match(r"\s*([\w.]+)\s*\((.*)\)\s*$", line)
                if m:
                    cols = {c.strip().split()[0].lower() for c in m.group(2).split(",") if c.strip()}
                    out[m.group(1).split(".")[-1].lower()] = cols
            if out:
                return out
        out = {}                                          # CREATE TABLE ... ( ... )
        for m in re.finditer(r"CREATE\s+(?:UNLOGGED\s+|TEMP\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?"
                             r"([\w.\"]+)\s*\((.*?)\n\)\s*;", text, re.S | re.I):
            table = m.group(1).replace('"', "").split(".")[-1].lower()
            cols = set()
            for line in m.group(2).split("\n"):
                line = line.strip().strip(",")
                w = re.match(r'["]?([a-zA-Z_]\w*)["]?\s+\S', line)
                if w and w.group(1).lower() not in {"constraint", "primary", "foreign",
                                                    "unique", "check", "exclude", "like"}:
                    cols.add(w.group(1).lower())
            if cols:
                out[table] = cols
        if out:
            return out
    raise FileNotFoundError("No schema_compact.txt or schema.sql found")


def check(sql: str, schema: dict) -> list:
    """List of human-readable problems; empty means nothing provably wrong."""
    s = _strip(sql)
    low = s.lower()
    problems = []

    ctes = {m.group(1).lower() for m in re.finditer(r"(?:with|,)\s+(\w+)\s+as\s*\(", low)}
    known = set(schema) | ctes

    # table references and their aliases
    aliases, used = {}, set()
    for m in re.finditer(r"\b(?:from|join)\s+([\w.\"]+)(?:\s+(?:as\s+)?(\w+))?", low):
        table = m.group(1).replace('"', "").split(".")[-1]
        alias = m.group(2)
        if alias in ALIAS_STOP:
            alias = None
        if table not in known:
            problems.append(f"unknown table: {table}")
            continue
        used.add(table)
        aliases[alias or table] = table

    # qualified references: alias.column
    for m in re.finditer(r"\b(\w+)\.(\w+)\b", low):
        a, col = m.group(1), m.group(2)
        if a in SQL_WORDS or col == "*":
            continue
        table = aliases.get(a)
        if table is None:
            if a not in known:
                problems.append(f"unknown alias or table: {a}")
            continue
        if table in ctes:
            continue                                       # derived columns: not checkable
        if col not in schema[table]:
            problems.append(f"unknown column: {a}.{col} (table {table})")

    # bare columns must exist in at least one referenced base table
    if used and not ctes:
        pool = set().union(*(schema[t] for t in used))
        select_aliases = {m.group(1).lower() for m in re.finditer(r"\bas\s+(\w+)", low)}
        masked = re.sub(r"\b\w+\.\w+\b", " ", low)         # drop qualified refs
        masked = re.sub(r"\b(\w+)\s*\(", " ", masked)      # drop function names
        for m in re.finditer(r"\b([a-z_]\w*)\b", masked):
            w = m.group(1)
            if w in SQL_WORDS or w in known or w in aliases or w in select_aliases or w == "l":
                continue
            if w not in pool:
                problems.append(f"unknown column: {w}")

    seen, out = set(), []
    for p in problems:
        if p not in seen:
            seen.add(p); out.append(p)
    return out
