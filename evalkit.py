#!/usr/bin/env python3
"""
evalkit.py -- building blocks for evaluating the NL2SQL system.

Imported by make_pool.py, run_cv.py and report_cv.py. Nothing here contacts the
database unless you construct a DB(); nothing here calls Ollama unless you call
generate().

Dependencies: numpy, requests (both already in .venv). psycopg or psycopg2 is
needed ONLY for execution accuracy. scikit-learn and sqlglot are used when
present but are never required -- the TF-IDF retriever and the SQL parsing here
are self-contained so that the evaluation cannot silently degrade.

The project directory (where nl2sql.py, schema_compact.txt and examples.json
live) is this file's directory, or $NL2SQL_DIR if set.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import math
import os
import random
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

PROJECT_DIR = Path(os.environ.get("NL2SQL_DIR", Path(__file__).resolve().parent))
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434/api/generate")


# =============================================================================
# SQL text utilities
# =============================================================================

_LITERAL = re.compile(r"'(?:[^']|'')*'")
_COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.S)


def strip_literals(sql: str) -> str:
    """Blank out string literals and comments so keyword matching is safe."""
    s = _COMMENT.sub(" ", sql)
    return _LITERAL.sub(" 'L' ", s)


def paren_depths(s: str) -> list[int]:
    """Nesting depth at each character index (the opening paren itself is at the
    outer depth, so a top-level '(' reports 0)."""
    out, d = [], 0
    for ch in s:
        if ch == "(":
            out.append(d)
            d += 1
        elif ch == ")":
            d -= 1
            out.append(d)
        else:
            out.append(d)
    return out


def has_top_level_order_by(sql: str) -> bool:
    """True when the query itself asks for an order.

    Only a top-level ORDER BY counts: an ORDER BY inside a subquery, a CTE body
    or a window frame does not make the result set ordered, and neither does the
    text 'order by' inside a string literal.
    """
    s = strip_literals(sql)
    depth = paren_depths(s)
    for m in re.finditer(r"(?i)(?<![\w.])order\s+by(?![\w])", s):
        if depth[m.start()] == 0:
            return True
    return False


def sql_tables(sql: str, known: set[str] | None = None) -> set[str]:
    """Tables referenced in FROM / JOIN clauses.

    Uses sqlglot when available, otherwise a regex. Restricted to `known` (the
    schema's table names) when given, which removes CTE names and aliases.
    """
    found: set[str] = set()
    try:
        import sqlglot
        from sqlglot import exp

        tree = sqlglot.parse_one(sql, dialect="postgres")
        for t in tree.find_all(exp.Table):
            if t.name:
                found.add(t.name.lower())
    except Exception:
        s = strip_literals(sql)
        for m in re.finditer(r"(?i)(?<![\w.])(?:from|join)\s+([a-z_][a-z0-9_]*)", s):
            found.add(m.group(1).lower())
    if known is not None:
        found &= {t.lower() for t in known}
    return found


_AGG = r"count|sum|avg|min|max|percentile_cont|percentile_disc|stddev|variance|array_agg|string_agg"


def tag_difficulty(sql: str) -> str:
    """Difficulty stratum, assigned from query structure.

    single   one table, no aggregation
    join     at least one join, no aggregation
    agg      aggregation or GROUP BY / HAVING
    hard     subquery, CTE, window function, set operation, EXISTS, or >= 3 joins

    Strata exist so accuracy can be reported per difficulty: small models
    typically collapse at `hard`, and an overall average hides that.
    """
    s = strip_literals(sql).lower()
    n_join = len(re.findall(r"(?<![\w.])join(?![\w])", s))
    has_agg = bool(re.search(rf"(?<![\w.])(?:group\s+by|having)(?![\w])|(?<![\w.])(?:{_AGG})\s*\(", s))
    has_hard = bool(
        re.search(r"(?<![\w.])(?:with|union|intersect|except|exists)(?![\w])", s)
        or re.search(r"(?<![\w.])over\s*\(", s)
        or re.search(r"\(\s*select(?![\w])", s)
    )
    if has_hard or n_join >= 3:
        return "hard"
    if has_agg:
        return "agg"
    if n_join >= 1:
        return "join"
    return "single"


def normalise_sql(sql: str) -> str:
    """Canonical form for the (weak) exact-match metric and for de-duplication.

    Falls back to canonical_sql, which PRESERVES string literals. An earlier
    version blanked them out, which made two queries differing only in their ICD
    codes compare equal -- value-blind, and wrong for both uses.
    """
    try:
        import sqlglot

        return sqlglot.parse_one(sql, dialect="postgres").sql(dialect="postgres", normalize=True)
    except Exception:
        return canonical_sql(sql)


def extract_sql(raw: str) -> tuple[str, str]:
    """Post-process a model response into one read-only statement.

    Delegates to nl2sql.clean so the evaluated system is exactly the deployed
    one; clean() exits the process on refusal, which is right for a CLI and
    wrong for a batch loop, so SystemExit is turned into an error string.

    Returns (sql, error). Exactly one of the two is non-empty.
    """
    try:
        import nl2sql

        return nl2sql.clean(raw), ""
    except SystemExit as e:
        msg = str(e).strip().splitlines()[0] if str(e).strip() else "refused"
        return "", msg
    except Exception as e:
        return "", f"{type(e).__name__}: {e}"


# =============================================================================
# Static comparison of two queries (no database)
# =============================================================================
#
# When the queries cannot be executed, the only thing left is to compare their
# structure. This is a SCREEN, not a verdict: it penalises a legitimate rewrite
# (a different but equivalent predicate) and it accepts a wrong one (the right
# tables and columns combined wrongly). The human verdict in review.csv is the
# metric; these numbers say where to look and give partial credit.

_ALIAS_STOP = {
    "on", "where", "group", "order", "having", "limit", "offset", "join", "left",
    "right", "inner", "full", "cross", "outer", "using", "union", "intersect",
    "except", "select", "as", "and", "or", "set", "window", "fetch", "natural",
}

_CLAUSE_RE = re.compile(
    r"(?i)(?<![\w.])(select|from|where|group\s+by|having|order\s+by|limit|offset)(?![\w])"
)


def canonical_sql(sql: str, tables: set[str] | None = None) -> str:
    """Rewrite a query into a comparable form.

    Table aliases are replaced by the table name (`p.id` -> `persons.id`), output
    aliases (`AS n`) are dropped, whitespace and case are normalised outside
    string literals, and `!=` becomes `<>`. Two queries that differ only in how
    they name things come out identical; literals are preserved exactly, because
    `'F90'` and `'F98'` are not interchangeable.
    """
    s = _COMMENT.sub(" ", sql).strip().rstrip(";")

    lits: list[str] = []

    def _mask(m):
        lits.append(m.group(0))
        return f"\x00{len(lits) - 1}\x00"

    s = _LITERAL.sub(_mask, s)
    s = re.sub(r"\s+", " ", s).lower()

    if tables is None:
        tables = schema_table_names()
    alias: dict[str, str] = {}
    for m in re.finditer(r"(?:from|join)\s+([a-z_][a-z0-9_]*)\s+(?:as\s+)?([a-z_][a-z0-9_]*)", s):
        tbl, al = m.group(1), m.group(2)
        if tbl in tables and al not in _ALIAS_STOP:
            alias[al] = tbl
    if alias:
        s = re.sub(r"(?<![\w.])([a-z_][a-z0-9_]*)\.",
                   lambda m: alias.get(m.group(1), m.group(1)) + ".", s)
        s = re.sub(r"((?:from|join)\s+[a-z_][a-z0-9_]*)\s+(?:as\s+)?([a-z_][a-z0-9_]*)",
                   lambda m: m.group(1) if m.group(2) in alias else m.group(0), s)
    s = re.sub(r"\s+as\s+[a-z_][a-z0-9_]*", "", s)
    s = s.replace("!=", "<>")
    s = re.sub(r"\s*([(),])\s*", r"\1", s)
    s = re.sub(r"\x00(\d+)\x00", lambda m: lits[int(m.group(1))], s)
    return s.strip()


def split_clauses(canon: str) -> dict[str, str]:
    """Top-level clauses of a canonical query, keyed by clause name.

    Only depth-0 keywords split, so a subquery stays inside the clause that
    contains it. JOIN ... ON conditions live in the `from` clause.
    """
    depth = paren_depths(canon)
    marks = [
        (m.start(), m.end(), re.sub(r"\s+", " ", m.group(1)).lower())
        for m in _CLAUSE_RE.finditer(canon)
        if depth[m.start()] == 0
    ]
    out: dict[str, list[str]] = {}
    for i, (start, end, name) in enumerate(marks):
        nxt = marks[i + 1][0] if i + 1 < len(marks) else len(canon)
        out.setdefault(name, []).append(canon[end:nxt].strip())
    return {k: " ".join(v).strip() for k, v in out.items()}


def sql_columns(canon: str, schema: dict[str, set] | None = None) -> set[str]:
    """Qualified columns (`persons.gender`) referenced by a canonical query.

    Only qualified references are counted. A bare column name cannot be assigned
    to a table without resolving the FROM clause, and guessing adds noise that
    swamps the signal -- in this project's queries everything is qualified.
    """
    if schema is None:
        try:
            from schema_check import load_schema as _ls

            schema = _ls()
        except Exception:
            schema = {}
    cols = set()
    for m in re.finditer(r"(?<![\w.])([a-z_][a-z0-9_]*)\.([a-z_][a-z0-9_]*)", canon):
        tbl, col = m.group(1), m.group(2)
        if tbl in schema and col in schema[tbl]:
            cols.add(f"{tbl}.{col}")
    return cols


def sql_literals(sql: str) -> set[str]:
    """Filter values: string literals and standalone numbers.

    The ICD codes live here. A query with the right tables and the wrong codes is
    the characteristic failure on this database, and only this component sees it.
    """
    s = _COMMENT.sub(" ", sql)
    strings = {m.group(0)[1:-1].lower() for m in _LITERAL.finditer(s)}
    numbers = {
        m.group(0)
        for m in re.finditer(r"(?<![\w.'])\d+(?:\.\d+)?(?![\w.'])", _LITERAL.sub(" 'L' ", s))
    }
    return strings | numbers


def sql_functions(canon: str) -> set[str]:
    """Function names called, aggregates included. Catches a missing
    `to_tsvector` or the wrong text-search configuration."""
    return {
        m.group(1)
        for m in re.finditer(r"(?<![\w.])([a-z_][a-z0-9_]*)\s*\(", canon)
        if m.group(1) not in _PAREN_KEYWORDS
    }


# Keywords that are legitimately followed by "(" without being function calls:
# EXISTS (subquery), WITH x AS (subquery), IN (list), OVER (window), ...
_PAREN_KEYWORDS = {
    "select", "from", "where", "and", "or", "not", "in", "on", "values", "exists",
    "as", "any", "all", "some", "over", "filter", "using", "join", "union",
    "intersect", "except", "when", "then", "else", "case", "having", "by",
    "with", "recursive", "lateral", "between", "like", "ilike", "is", "distinct",
}


_TSCONFIG = re.compile(r"(?i)to_ts(?:vector|query)\s*\(\s*'([a-z_0-9]+)'")

# Functions PostgreSQL ships with; anything else is project-specific and must be
# learned from the examples, because it is not in the schema block.
_BUILTIN_FUNCS = {
    "count", "sum", "avg", "min", "max", "round", "abs", "coalesce", "nullif",
    "greatest", "least", "extract", "date_trunc", "date_part", "age", "now",
    "lower", "upper", "length", "trim", "btrim", "substring", "replace", "split_part",
    "to_char", "to_date", "to_number", "cast", "array_agg", "string_agg", "unnest",
    "percentile_cont", "percentile_disc", "stddev", "variance", "row_number", "rank",
    "dense_rank", "to_tsvector", "to_tsquery", "plainto_tsquery", "phraseto_tsquery",
    "websearch_to_tsquery", "ts_rank", "ts_headline", "generate_series", "concat",
    "left", "right", "position", "regexp_replace", "regexp_matches", "nullif",
}


def text_search_configs(sql: str) -> set[str]:
    """Text-search configuration names passed to to_tsvector / to_tsquery.

    These are database objects that do not appear in the schema block, so the
    model can only learn them from the examples. If the examples and the gold
    queries disagree about the name, retrieval teaches the model to fail.
    """
    return {m.group(1).lower() for m in _TSCONFIG.finditer(sql)}


def custom_functions(sql: str, tables: set[str] | None = None) -> set[str]:
    """Non-builtin functions called -- also invisible in the schema block."""
    return sql_functions(canonical_sql(sql, tables)) - _BUILTIN_FUNCS


def sql_components(sql: str, tables: set[str] | None = None,
                   schema: dict[str, set] | None = None) -> dict:
    """Structural fingerprint of one query."""
    canon = canonical_sql(sql, tables)
    clauses = split_clauses(canon)
    return {
        "canonical": canon,
        "tables": sql_tables(sql, tables if tables is not None else schema_table_names()),
        "columns": sql_columns(canon, schema),
        "literals": sql_literals(sql),
        "functions": sql_functions(canon),
        "clauses": clauses,
        "n_joins": len(re.findall(r"(?<![\w.])join(?![\w])", canon)),
        "distinct": bool(re.search(r"(?<![\w.])distinct(?![\w])", canon)),
    }


def _f1(gold: set, pred: set) -> float:
    if not gold and not pred:
        return 1.0
    if not gold or not pred:
        return 0.0
    tp = len(gold & pred)
    if tp == 0:
        return 0.0
    precision, recall = tp / len(pred), tp / len(gold)
    return 2 * precision * recall / (precision + recall)


CLAUSE_NAMES = ("select", "from", "where", "group by", "having", "order by", "limit")


def component_scores(gold_sql: str, pred_sql: str, tables: set[str] | None = None,
                     schema: dict[str, set] | None = None) -> dict:
    """Compare two queries without running them.

    table_f1 / column_f1 / literal_f1 / function_f1
        overlap of each component. literal_f1 is the one that catches wrong ICD
        codes; function_f1 catches a missing to_tsvector or the wrong
        text-search configuration.
    clause_match
        fraction of the gold query's top-level clauses the prediction reproduces
        character-for-character after canonicalisation.
    component_match
        1 only when tables, columns, literals, functions and the join count all
        agree -- a strict screen, still not proof of equivalence.
    exact_match
        canonical strings identical.
    """
    if tables is None:
        tables = schema_table_names()
    g = sql_components(gold_sql, tables, schema)
    p = sql_components(pred_sql, tables, schema) if pred_sql else None
    if p is None:
        return {k: 0.0 for k in (
            "table_f1", "column_f1", "literal_f1", "function_f1", "clause_match",
            "component_match", "exact_match")} | {"missing_tables": "", "extra_tables": ""}

    clause_hits = sum(
        1 for name in CLAUSE_NAMES
        if name in g["clauses"] and g["clauses"].get(name) == p["clauses"].get(name)
    )
    clause_total = sum(1 for name in CLAUSE_NAMES if name in g["clauses"])
    return {
        "table_f1": _f1(g["tables"], p["tables"]),
        "column_f1": _f1(g["columns"], p["columns"]),
        "literal_f1": _f1(g["literals"], p["literals"]),
        "function_f1": _f1(g["functions"], p["functions"]),
        "clause_match": clause_hits / clause_total if clause_total else 0.0,
        "component_match": float(
            g["tables"] == p["tables"] and g["columns"] == p["columns"]
            and g["literals"] == p["literals"] and g["functions"] == p["functions"]
            and g["n_joins"] == p["n_joins"]
        ),
        "exact_match": float(g["canonical"] == p["canonical"]),
        "missing_tables": " ".join(sorted(g["tables"] - p["tables"])),
        "extra_tables": " ".join(sorted(p["tables"] - g["tables"])),
    }


# =============================================================================
# TF-IDF retrieval (numpy only)
# =============================================================================

_TOKEN = re.compile(r"[^\W\d_]+|\d+", re.UNICODE)


def tokenize(text: str, bigrams: bool = True) -> list[str]:
    """Unicode word tokens, lower-cased, plus bigrams. Keeps Norwegian
    characters, which a plain [a-z]+ pattern would split."""
    words = _TOKEN.findall(text.lower())
    if not bigrams:
        return words
    return words + [f"{a}_{b}" for a, b in zip(words, words[1:])]


class Tfidf:
    """Sublinear-tf, smoothed-idf, L2-normalised TF-IDF with cosine similarity.

    Self-contained on purpose: scikit-learn is not installed in the project venv,
    and nl2sql.retrieve() silently degrades to `examples[:k]` when the import
    fails. An evaluation must never depend on an optional import for the thing
    it is measuring.
    """

    def __init__(self, docs: list[str], bigrams: bool = True):
        self.docs = list(docs)
        self.bigrams = bigrams
        toks = [tokenize(d, bigrams) for d in self.docs]
        vocab: dict[str, int] = {}
        for t in toks:
            for w in t:
                vocab.setdefault(w, len(vocab))
        self.vocab = vocab
        n_docs = max(len(self.docs), 1)
        df = np.zeros(len(vocab) or 1)
        for t in toks:
            for w in set(t):
                df[vocab[w]] += 1
        self.idf = np.log((1.0 + n_docs) / (1.0 + df)) + 1.0
        self.matrix = (
            np.vstack([self._vector(t) for t in toks])
            if toks
            else np.zeros((0, len(vocab) or 1))
        )

    def _vector(self, toks: list[str]) -> np.ndarray:
        v = np.zeros(len(self.vocab) or 1)
        for w in toks:
            j = self.vocab.get(w)
            if j is not None:
                v[j] += 1.0
        nz = v > 0
        v[nz] = 1.0 + np.log(v[nz])
        v *= self.idf
        norm = float(np.linalg.norm(v))
        return v / norm if norm else v

    def similarity(self, query: str) -> np.ndarray:
        if self.matrix.shape[0] == 0:
            return np.zeros(0)
        return self.matrix @ self._vector(tokenize(query, self.bigrams))

    def topk(self, query: str, k: int) -> list[int]:
        """Indices of the k most similar documents, most similar first."""
        if k <= 0 or self.matrix.shape[0] == 0:
            return []
        sims = self.similarity(query)
        order = np.argsort(-sims, kind="stable")[:k]
        return [int(i) for i in order]


def duplicate_groups(texts: list[str], threshold: float = 0.80) -> list[int]:
    """Group near-duplicate questions with single-link clustering on cosine.

    Why this matters: the example pool contains families of near-identical
    questions (three asthma variants, several "patients with X" variants). If one
    lands in the retrieval corpus and its twin in the test fold, the model is
    handed the answer and accuracy is inflated. Items sharing a group are kept in
    the same fold -- grouped cross-validation, not plain k-fold.

    Returns a group id per text.
    """
    n = len(texts)
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[max(ri, rj)] = min(ri, rj)

    if n > 1:
        tf = Tfidf(texts)
        sim = tf.matrix @ tf.matrix.T
        for i in range(n):
            for j in range(i + 1, n):
                if sim[i, j] >= threshold:
                    union(i, j)
    roots = {}
    out = []
    for i in range(n):
        r = find(i)
        out.append(roots.setdefault(r, len(roots)))
    return out


# =============================================================================
# Cross-validation folds
# =============================================================================

def grouped_stratified_folds(
    strata: list[str], groups: list[int], n_splits: int = 5, seed: int = 0
) -> list[list[int]]:
    """Fold assignment that keeps a group whole and balances strata.

    Greedy: largest groups first, each to the fold currently holding the fewest
    items of the strata it contains. Deterministic given `seed`.

    Returns a list of n_splits index lists (the test items of each fold).
    """
    rng = random.Random(seed)
    by_group: dict[int, list[int]] = defaultdict(list)
    for i, g in enumerate(groups):
        by_group[g].append(i)
    members = sorted(by_group.values(), key=lambda ix: (-len(ix), rng.random()))

    folds: list[list[int]] = [[] for _ in range(n_splits)]
    counts: list[Counter] = [Counter() for _ in range(n_splits)]
    for ix in members:
        c = Counter(strata[i] for i in ix)
        target = min(
            range(n_splits),
            key=lambda j: (sum(counts[j][s] for s in c), len(folds[j]), rng.random()),
        )
        folds[target].extend(ix)
        counts[target].update(c)
    return [sorted(f) for f in folds]


# =============================================================================
# Prompt construction and example selection
# =============================================================================

def load_schema_text() -> str:
    """The schema block exactly as nl2sql.py sends it to the model."""
    import nl2sql

    return nl2sql.load_schema()


def schema_table_names() -> set[str]:
    """Table names from schema_compact.txt / schema.sql, for table-level metrics."""
    try:
        from schema_check import load_schema as _ls

        return {t.lower() for t in _ls()}
    except Exception:
        text = load_schema_text()
        return {m.group(1).lower() for m in re.finditer(r"(?m)^\s*([a-z_][a-z0-9_]*)\s*\(", text)}


def format_shots(examples: list[dict]) -> str:
    """Few-shot block in nl2sql.py's format."""
    return "\n\n".join(
        f"-- Question: {e['question']}\n{e['sql'].rstrip(';')};" for e in examples
    )


def build_prompt(question: str, examples: list[dict], schema: str | None = None) -> str:
    """The deployed prompt, but with the few-shot examples supplied by the caller.

    nl2sql.build_prompt always reads the whole of examples.json, which would leak
    the held-out fold into its own prompt. Same SYSTEM text and same template --
    only the example source differs.
    """
    import nl2sql

    return nl2sql.PROMPT.format(
        system=nl2sql.SYSTEM,
        schema=load_schema_text() if schema is None else schema,
        shots=format_shots(examples),
        question=question.strip(),
    )


CONDITIONS = ("none", "random", "tfidf", "oracle")


def app_retriever_available() -> bool:
    """True when nl2sql.retrieve can actually retrieve.

    nl2sql.retrieve catches ImportError on scikit-learn and returns
    `examples[:k]` -- the first k examples, not the retrieved ones. Evaluating
    that silently would measure the wrong system, so run_cv.py refuses to use the
    app retriever when this is False.
    """
    try:
        import sklearn  # noqa: F401

        return True
    except ImportError:
        return False


def select_examples(
    item: dict,
    corpus: list[dict],
    k: int,
    condition: str,
    seed: int = 0,
    retriever: Tfidf | None = None,
    sql_retriever: Tfidf | None = None,
    retriever_impl: str = "app",
) -> list[dict]:
    """Choose the few-shot examples for one test item.

    none    no examples (zero-shot over the schema) -- the baseline
    random  k random examples -- the control that separates "retrieval helps"
            from "any few-shot formatting helps"
    tfidf   k examples retrieved on question similarity -- the system
    oracle  k examples retrieved on similarity to the GOLD SQL -- an upper bound
            on what this retriever could deliver; not a deployable condition

    retriever_impl selects WHICH retriever the `tfidf` condition measures:
      "app"      nl2sql.retrieve -- the deployed one (scikit-learn). Default, so
                 the evaluation measures the system that actually ships.
      "evalkit"  the numpy Tfidf in this file. Use it to check that a result does
                 not depend on the retriever implementation, or when
                 scikit-learn is unavailable.

    Ordering matches nl2sql.retrieve: most similar example LAST, nearest the
    question in the context window.
    """
    if condition == "none" or k <= 0 or not corpus:
        return []
    if condition == "random":
        rng = random.Random(f"{seed}:{item['id']}")
        return rng.sample(corpus, min(k, len(corpus)))
    if condition == "tfidf":
        if retriever_impl == "app":
            import nl2sql

            return nl2sql.retrieve(item["question"], corpus, k)
        tf = retriever if retriever is not None else Tfidf([e["question"] for e in corpus])
        idx = tf.topk(item["question"], k)
    elif condition == "oracle":
        tf = sql_retriever if sql_retriever is not None else Tfidf([e["sql"] for e in corpus])
        idx = tf.topk(item["sql"], k)
    else:
        raise ValueError(f"unknown condition {condition!r}; expected one of {CONDITIONS}")
    return [corpus[i] for i in reversed(idx)]


def retrieval_metrics(shots: list[dict], gold_sql: str, known: set[str]) -> tuple[float, int]:
    """How good was the retrieval, independently of the model?

    recall  fraction of the gold query's tables covered by the retrieved examples
    hit     1 if some retrieved example uses exactly the gold table set

    Reported separately so a bad end-to-end score can be attributed to the
    retriever or to the model rather than to "the system".
    """
    gold = sql_tables(gold_sql, known)
    if not gold:
        return float("nan"), 0
    if not shots:
        return 0.0, 0
    sets = [sql_tables(e["sql"], known) for e in shots]
    covered = set().union(*sets) if sets else set()
    recall = len(gold & covered) / len(gold)
    hit = int(any(s == gold for s in sets))
    return recall, hit


# =============================================================================
# Generation (Ollama) with an on-disk cache
# =============================================================================

class MockModel:
    """Offline stand-in for Ollama, for testing the harness itself.

    Selected with --model mock:<name>. It fabricates responses whose quality
    rises with the number of retrieved examples, so the pipeline, the metrics and
    the report can be exercised end to end without a GPU. Numbers it produces are
    a fixture and must never be reported as results.
    """

    def __init__(self, name: str = "mock"):
        self.name = name

    def respond(self, item: dict, shots: list[dict], condition: str) -> str:
        h = int(hashlib.sha256(f"{self.name}|{item['id']}|{len(shots)}|{condition}".encode()).hexdigest(), 16)
        roll = (h % 1000) / 1000.0
        base = {"single": 0.75, "join": 0.60, "agg": 0.45, "hard": 0.25}.get(item["difficulty"], 0.5)
        shot_bonus = min(len(shots), 5) * 0.05
        if condition == "random":
            shot_bonus *= 0.4
        if roll < base + shot_bonus:
            return f"```sql\n{item['sql']}\n```"
        broken = re.sub(r"(?i)\bjournals\b", "journal", item["sql"], count=1)
        if broken == item["sql"]:
            broken = re.sub(r"(?i)\bwhere\b.*?(?=group\s+by|order\s+by|$)", "", item["sql"], count=1, flags=re.S)
        return broken if broken != item["sql"] else "SELECT count(*) FROM persons;"


def check_ollama(models: list[str], timeout: int = 10) -> str:
    """Pre-flight: is Ollama up, and does it have every requested model?

    Returns "" when everything is in place, otherwise a message to exit with.
    Without this, an unreachable server or a mistyped tag turns every generation
    into an error row, and the summary shows a table of zeros that reads exactly
    like a model that got everything wrong.
    """
    real = [m for m in models if not m.startswith("mock")]
    if not real:
        return ""
    import requests

    tags_url = OLLAMA_URL.rsplit("/api/", 1)[0] + "/api/tags"
    try:
        r = requests.get(tags_url, timeout=timeout)
        r.raise_for_status()
        have = [m.get("name", "") for m in r.json().get("models", [])]
    except Exception as e:
        return (f"Ollama is not reachable at {tags_url} ({type(e).__name__}).\n"
                f"Start it (`ollama serve`) or set OLLAMA_URL, then run again.")
    known = set(have) | {h.split(":")[0] for h in have if h.endswith(":latest")}
    missing = [m for m in real if m not in known]
    if missing:
        return (f"Ollama has no model named {', '.join(missing)}.\n"
                f"Available: {', '.join(sorted(have)) or '(none)'}\n"
                f"Pass one of those with --models.")
    return ""


def generate(
    prompt: str,
    model: str,
    cache_dir: Path | None = None,
    *,
    temperature: float = 0.0,
    seed: int = 0,
    num_ctx: int = 8192,
    num_predict: int = 512,
    keep_alive: str | None = None,
    timeout: int = 600,
    mock_args: tuple | None = None,
) -> tuple[str, float, bool]:
    """Return (response_text, seconds, from_cache).

    temperature=0 and a fixed seed are requested so a rerun reproduces the run.
    Responses are cached on disk keyed by the full request, so re-scoring, adding
    a metric or rebuilding the report costs no GPU time.
    """
    if model.startswith("mock"):
        if mock_args is None:
            raise ValueError("mock model needs mock_args=(item, shots, condition)")
        t0 = time.perf_counter()
        text = MockModel(model).respond(*mock_args)
        return text, time.perf_counter() - t0, False

    key_src = json.dumps(
        [model, prompt, temperature, seed, num_ctx, num_predict], ensure_ascii=False, sort_keys=True
    )
    key = hashlib.sha256(key_src.encode("utf-8")).hexdigest()
    cache_file = (cache_dir / f"{key}.json") if cache_dir else None
    if cache_file is not None and cache_file.exists():
        blob = json.loads(cache_file.read_text(encoding="utf-8"))
        return blob["response"], float(blob.get("seconds", 0.0)), True

    import requests

    payload = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": {
            "temperature": temperature,
            "seed": seed,
            "num_ctx": num_ctx,
            "num_predict": num_predict,
        },
    }
    if keep_alive is not None:
        payload["keep_alive"] = keep_alive
    t0 = time.perf_counter()
    r = requests.post(OLLAMA_URL, json=payload, timeout=timeout)
    r.raise_for_status()
    text = r.json()["response"]
    secs = time.perf_counter() - t0
    if cache_file is not None:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(
            json.dumps({"model": model, "response": text, "seconds": secs}, ensure_ascii=False),
            encoding="utf-8",
        )
    return text, secs, False


# =============================================================================
# Database execution and result comparison
# =============================================================================

class DB:
    """Read-only PostgreSQL access for execution accuracy.

    Every session is forced read-only and given a statement timeout, so a
    generated DELETE cannot run and a generated cross join cannot hang the
    machine. Needs psycopg (3) or psycopg2; neither is in the project venv yet:

        .venv/bin/pip install "psycopg[binary]"
    """

    def __init__(self, dsn: str, statement_timeout: str = "30s"):
        try:
            import psycopg

            self.conn = psycopg.connect(dsn)
        except ImportError:
            import psycopg2

            self.conn = psycopg2.connect(dsn)
        self._configure(statement_timeout)

    @classmethod
    def from_connection(cls, conn, statement_timeout: str | None = "30s") -> "DB":
        """Wrap an existing connection. Used by the self-tests, and useful if you
        already hold a pooled connection."""
        obj = cls.__new__(cls)
        obj.conn = conn
        if statement_timeout:
            obj._configure(statement_timeout)
        return obj

    def _configure(self, statement_timeout: str) -> None:
        with self.conn.cursor() as cur:
            cur.execute("SET default_transaction_read_only = on")
            cur.execute(f"SET statement_timeout = '{statement_timeout}'")
        self.conn.commit()

    def explain(self, sql: str) -> tuple[bool, str]:
        """Can PostgreSQL plan this query? Catches invented tables, invented
        columns and type errors. EXPLAIN without ANALYZE executes nothing, so no
        patient row is read."""
        try:
            with self.conn.cursor() as cur:
                cur.execute("EXPLAIN " + sql)
                cur.fetchall()
            self.conn.rollback()
            return True, ""
        except Exception as e:
            self.conn.rollback()
            return False, str(e).strip().splitlines()[0]

    def fetch(self, sql: str, limit: int = 10000) -> tuple[list | None, str, bool]:
        """Return (rows, error, truncated). rows is None when the query failed."""
        try:
            with self.conn.cursor() as cur:
                cur.execute(sql)
                rows = cur.fetchmany(limit + 1)
            self.conn.rollback()
            truncated = len(rows) > limit
            return [tuple(r) for r in rows[:limit]], "", truncated
        except Exception as e:
            self.conn.rollback()
            return None, str(e).strip().splitlines()[0], False

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass


def norm_value(v) -> str:
    """Canonical string for one cell.

    count(*) returns int 5 while avg returns Decimal('5.0'); both become "5", so
    a correct query is not marked wrong for its return type. Floats are rounded
    to 6 significant digits to absorb accumulation order.
    """
    if v is None:
        return "\x00NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int,)):
        return str(v)
    if isinstance(v, float) or type(v).__name__ == "Decimal":
        f = float(v)
        if f != f or f in (float("inf"), float("-inf")):
            return str(f)
        if abs(f) < 1e-9:
            return "0"
        r = f"{f:.6g}"
        return str(int(float(r))) if float(r).is_integer() else r
    if isinstance(v, (_dt.datetime, _dt.date, _dt.time)):
        return v.isoformat()
    if isinstance(v, (list, tuple)):
        return "[" + ",".join(norm_value(x) for x in v) + "]"
    if isinstance(v, (bytes, bytearray, memoryview)):
        return hashlib.sha256(bytes(v)).hexdigest()[:16]
    return str(v).strip()


def norm_rows(rows: list) -> list[tuple[str, ...]]:
    return [tuple(norm_value(v) for v in row) for row in rows]


def compare_results(gold_rows, pred_rows, ordered: bool) -> dict:
    """Execution-accuracy comparison of two result sets.

    ex           strict: same rows, same column order. Row order is compared only
                 when the gold query has a top-level ORDER BY; otherwise the rows
                 are compared as a multiset, so a differently-ordered but
                 identical result counts as correct.
    ex_permuted  permissive: ignores column order, by sorting the values within
                 each row before comparing. Approximate -- it can call two
                 genuinely different results equal -- so it is a diagnostic,
                 reported beside `ex` and never instead of it.

    `ex` is the metric to report.
    """
    out = {"ex": 0, "ex_permuted": 0, "gold_rows": None, "pred_rows": None}
    if gold_rows is None or pred_rows is None:
        return out
    g, p = norm_rows(gold_rows), norm_rows(pred_rows)
    out["gold_rows"], out["pred_rows"] = len(g), len(p)
    if len(g) != len(p):
        return out
    if ordered:
        out["ex"] = int(g == p)
    else:
        out["ex"] = int(sorted(g) == sorted(p))
    gp = sorted(tuple(sorted(r)) for r in g)
    pp = sorted(tuple(sorted(r)) for r in p)
    out["ex_permuted"] = int(gp == pp)
    return out


# =============================================================================
# Statistics
# =============================================================================

def wilson_ci(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for a proportion. Correct at the small n and the
    near-0/near-1 rates where the normal approximation is not."""
    if n == 0:
        return (float("nan"), float("nan"))
    p = successes / n
    denom = 1 + z * z / n
    centre = p + z * z / (2 * n)
    margin = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    lo, hi = (centre - margin) / denom, (centre + margin) / denom
    # At 0/n and n/n the bound equals p exactly in theory, but floating point can
    # land a hair on the wrong side (20/20 gave hi = 0.9999999999999998), which
    # makes an error bar negative. Clamp so that 0 <= lo <= p <= hi <= 1.
    return (max(0.0, min(lo, p)), min(1.0, max(hi, p)))


def mcnemar_exact(b: int, c: int) -> float:
    """Exact two-sided McNemar p-value for paired binary outcomes.

    b = A correct & B wrong, c = A wrong & B correct. Items both systems get
    right, or both get wrong, carry no information about which is better -- which
    is why a paired test is far more sensitive than comparing two accuracies.
    """
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / 2**n
    return min(1.0, 2 * tail)


def bootstrap_paired_diff(
    a: list[int], b: list[int], n_boot: int = 10000, seed: int = 0
) -> tuple[float, float, float]:
    """Observed accuracy difference a-b and its 95 % bootstrap CI, resampling
    items (not predictions) so the pairing is preserved."""
    av, bv = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    if av.size == 0 or av.size != bv.size:
        return (float("nan"),) * 3
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, av.size, size=(n_boot, av.size))
    diffs = av[idx].mean(axis=1) - bv[idx].mean(axis=1)
    return (
        float(av.mean() - bv.mean()),
        float(np.percentile(diffs, 2.5)),
        float(np.percentile(diffs, 97.5)),
    )


# =============================================================================
# Pool I/O
# =============================================================================

def load_pool(path: str | Path) -> list[dict]:
    items = json.loads(Path(path).read_text(encoding="utf-8"))
    for i, it in enumerate(items):
        it.setdefault("id", f"q{i:03d}")
    return items


def save_pool(items: list[dict], path: str | Path) -> None:
    Path(path).write_text(
        json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
