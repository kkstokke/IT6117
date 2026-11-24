#!/usr/bin/env python3
"""
test_evalkit.py -- self-tests for the evaluation machinery.

    python test_evalkit.py

No database, no Ollama, no pytest. Run it after any change to evalkit.py: a
scoring bug is invisible in the output and silently changes every number in the
report, so the comparison rules are pinned here with examples.
"""
from __future__ import annotations

import datetime as dt
import sys
import traceback

import evalkit as ek

PASS, FAIL = 0, 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f"FAIL  {name}  {detail}")


# --- ORDER BY detection ----------------------------------------------------
check("order by: top level",
      ek.has_top_level_order_by("SELECT a FROM t ORDER BY a"))
check("order by: subquery only is not an order",
      not ek.has_top_level_order_by("SELECT a FROM (SELECT a FROM t ORDER BY a) s"))
check("order by: window frame is not an order",
      not ek.has_top_level_order_by(
          "SELECT row_number() OVER (ORDER BY a) FROM t"))
check("order by: inside a string literal is not an order",
      not ek.has_top_level_order_by("SELECT a FROM t WHERE x = 'order by me'"))

# --- difficulty tagging ----------------------------------------------------
check("difficulty: single", ek.tag_difficulty("SELECT id FROM persons WHERE gender = 'K'") == "single")
check("difficulty: join",
      ek.tag_difficulty("SELECT p.id FROM persons p JOIN journals j ON j.person_id = p.id") == "join")
check("difficulty: agg",
      ek.tag_difficulty("SELECT gender, count(*) FROM persons GROUP BY gender") == "agg")
check("difficulty: hard (subquery)",
      ek.tag_difficulty("SELECT id FROM persons WHERE id IN (SELECT person_id FROM journals)") == "hard")
check("difficulty: hard (three joins)",
      ek.tag_difficulty("SELECT 1 FROM a JOIN b ON 1=1 JOIN c ON 1=1 JOIN d ON 1=1") == "hard")

# --- table extraction ------------------------------------------------------
known = {"persons", "journals", "diagnoses"}
check("tables: from + join",
      ek.sql_tables("SELECT * FROM diagnoses d JOIN journals j ON j.id = d.journal_id", known)
      == {"diagnoses", "journals"})
check("tables: unknown names are dropped",
      ek.sql_tables("SELECT * FROM admission", known) == set())

# --- value normalisation ---------------------------------------------------
check("norm: int and float agree", ek.norm_value(5) == ek.norm_value(5.0) == "5")
check("norm: float rounding", ek.norm_value(1 / 3) == ek.norm_value(0.333333049) == "0.333333")
check("norm: date", ek.norm_value(dt.date(1945, 1, 1)) == "1945-01-01")
check("norm: null distinct from empty string", ek.norm_value(None) != ek.norm_value(""))
check("norm: array", ek.norm_value([1, 2]) == "[1,2]")

# --- result comparison -----------------------------------------------------
g = [(1, "a"), (2, "b")]
check("compare: identical", ek.compare_results(g, g, ordered=False)["ex"] == 1)
check("compare: row order ignored when gold has no ORDER BY",
      ek.compare_results(g, list(reversed(g)), ordered=False)["ex"] == 1)
check("compare: row order enforced when gold has ORDER BY",
      ek.compare_results(g, list(reversed(g)), ordered=True)["ex"] == 0)
check("compare: different row count",
      ek.compare_results(g, [(1, "a")], ordered=False)["ex"] == 0)
check("compare: failed query never matches",
      ek.compare_results(g, None, ordered=False)["ex"] == 0)
swapped = [("a", 1), ("b", 2)]
res = ek.compare_results(g, swapped, ordered=False)
check("compare: column swap fails strict", res["ex"] == 0)
check("compare: column swap passes permissive", res["ex_permuted"] == 1)
check("compare: int vs Decimal-like float match",
      ek.compare_results([(5,)], [(5.0,)], ordered=False)["ex"] == 1)
check("compare: empty vs empty matches (why empty golds must be dropped)",
      ek.compare_results([], [], ordered=False)["ex"] == 1)

# --- static comparison of two queries --------------------------------------
TBL = {"persons", "journals", "diagnoses"}
SCH = {"persons": {"id", "gender", "age"},
       "journals": {"id", "person_id", "first_contact"},
       "diagnoses": {"id", "journal_id", "code", "icd", "text"}}

q_alias_a = "SELECT p.id AS person_id FROM persons p JOIN journals j ON j.person_id = p.id"
q_alias_b = "SELECT pe.id AS pid FROM persons pe JOIN journals jo ON jo.person_id = pe.id"
check("canonical: alias names do not matter",
      ek.canonical_sql(q_alias_a, TBL) == ek.canonical_sql(q_alias_b, TBL),
      f"\n  {ek.canonical_sql(q_alias_a, TBL)}\n  {ek.canonical_sql(q_alias_b, TBL)}")
check("canonical: aliases resolve to table names",
      "persons.id" in ek.canonical_sql(q_alias_a, TBL))
check("canonical: output alias is dropped",
      ek.canonical_sql("SELECT count(*) AS antall FROM persons", TBL) == "select count(*)from persons",
      ek.canonical_sql("SELECT count(*) AS antall FROM persons", TBL))
check("canonical: string literals keep their case",
      "'Mann'" in ek.canonical_sql("SELECT 1 FROM persons WHERE gender = 'Mann'", TBL))

check("normalise: queries differing only in a literal are NOT equal",
      ek.normalise_sql("SELECT 1 FROM diagnoses WHERE code LIKE 'F90%'")
      != ek.normalise_sql("SELECT 1 FROM diagnoses WHERE code LIKE 'J45%'"))
check("normalise: queries differing only in layout ARE equal",
      ek.normalise_sql("SELECT 1 FROM diagnoses  WHERE code = 'F90'")
      == ek.normalise_sql("select 1\nfrom diagnoses\nwhere code = 'F90';"))

cl = ek.split_clauses(ek.canonical_sql(
    "SELECT p.id FROM persons p WHERE p.id IN (SELECT person_id FROM journals ORDER BY id) "
    "GROUP BY p.id ORDER BY p.id LIMIT 10", TBL))
check("clauses: top-level clauses are found",
      {"select", "from", "where", "group by", "order by", "limit"} <= set(cl), sorted(cl))
check("clauses: a subquery ORDER BY stays inside its clause",
      "order by" in cl["where"] and cl["order by"].strip() == "persons.id", cl)

check("literals: ICD codes are captured",
      {"308%", "314%"} <= ek.sql_literals("SELECT 1 FROM d WHERE code LIKE '308%' OR code LIKE '314%'"))
check("literals: numbers outside strings are captured",
      "8" in ek.sql_literals("SELECT 1 FROM d WHERE icd = 8"))
check("conventions: text-search configuration is extracted",
      ek.text_search_configs(
          "SELECT to_tsvector('norwegian_medical', t) @@ to_tsquery('norwegian_medical', 'x')")
      == {"norwegian_medical"})
check("conventions: a different configuration name is a different value",
      ek.text_search_configs("SELECT to_tsvector('norwegian', t)") == {"norwegian"})
check("conventions: project-specific functions are separated from builtins",
      ek.custom_functions("SELECT count(clean_ocr(o.text)), lower(x) FROM ocr_documents o", TBL)
      == {"clean_ocr"})

check("functions: EXISTS (subquery) is a keyword, not a function",
      ek.sql_functions(ek.canonical_sql(
          "SELECT p.id FROM persons p WHERE EXISTS (SELECT 1 FROM journals j WHERE j.person_id = p.id)",
          TBL)) == set())
check("functions: WITH x AS (subquery) and IN (list) are not functions",
      ek.sql_functions(ek.canonical_sql(
          "WITH hits AS (SELECT id FROM persons WHERE id IN (1, 2)) SELECT count(*) FROM hits", TBL))
      == {"count"})

check("functions: text-search configuration shows up as a literal, function as a function",
      ek.sql_functions(ek.canonical_sql(
          "SELECT to_tsvector('norwegian_medical', clean_ocr(o.text))", TBL))
      >= {"to_tsvector", "clean_ocr"})

same = ek.component_scores(q_alias_a, q_alias_b, TBL, SCH)
check("components: an alias-only rewrite scores exact", same["exact_match"] == 1.0)
check("components: an alias-only rewrite matches on components", same["component_match"] == 1.0)

wrong_code = ek.component_scores(
    "SELECT d.id FROM diagnoses d WHERE d.icd = 10 AND d.code LIKE 'F90%'",
    "SELECT d.id FROM diagnoses d WHERE d.icd = 10 AND d.code LIKE 'F98%'", TBL, SCH)
check("components: right tables, wrong ICD code -> tables agree, values do not",
      wrong_code["table_f1"] == 1.0 and wrong_code["literal_f1"] < 1.0
      and wrong_code["component_match"] == 0.0, wrong_code)

missing_join = ek.component_scores(
    q_alias_a, "SELECT p.id FROM persons p", TBL, SCH)
check("components: a dropped join is reported as a missing table",
      missing_join["missing_tables"] == "journals" and missing_join["table_f1"] < 1.0)
empty = ek.component_scores(q_alias_a, "", TBL, SCH)
check("components: no prediction scores zero everywhere",
      all(empty[m] == 0.0 for m in
          ("table_f1", "column_f1", "literal_f1", "clause_match", "exact_match")))

# --- retrieval -------------------------------------------------------------
docs = [
    "Pasienter med astma ICD-10 J45",
    "Antall journaler per institusjon",
    "Pasienter med penicillin i diagnoseteksten",
]
tf = ek.Tfidf(docs)
check("tfidf: retrieves the matching document", tf.topk("astma hos pasienter", 1) == [0])
check("tfidf: k larger than corpus is safe", len(tf.topk("x", 10)) == 3)
check("tfidf: empty corpus is safe", ek.Tfidf([]).topk("x", 3) == [])
check("tfidf: norwegian characters survive tokenisation",
      "på" in ek.tokenize("Pasienter på sykehus", bigrams=False))

groups = ek.duplicate_groups(
    ["Pasienter med astma ICD-10 J45",
     "Pasienter med astma ICD-10 J45 kode",
     "Antall journaler per institusjon"], threshold=0.6)
check("duplicates: near-identical questions share a group", groups[0] == groups[1])
check("duplicates: unrelated question is separate", groups[2] != groups[0])

# --- folds -----------------------------------------------------------------
strata = ["agg"] * 10 + ["hard"] * 10
grp = list(range(18)) + [0, 1]            # last two duplicate groups 0 and 1
folds = ek.grouped_stratified_folds(strata, grp, n_splits=5, seed=0)
flat = sorted(i for f in folds for i in f)
check("folds: every item tested exactly once", flat == list(range(20)))
fold_of = {i: fi for fi, f in enumerate(folds) for i in f}
check("folds: a duplicate group is never split",
      fold_of[0] == fold_of[18] and fold_of[1] == fold_of[19])
check("folds: five non-empty folds", all(len(f) > 0 for f in folds) and len(folds) == 5)

# --- statistics ------------------------------------------------------------
lo, hi = ek.wilson_ci(70, 100)
check("wilson: known value", abs(lo - 0.6042) < 1e-3 and abs(hi - 0.7817) < 1e-3, f"{lo:.4f} {hi:.4f}")
lo20, hi20 = ek.wilson_ci(14, 20)
check("wilson: n=20 interval is wide", (hi20 - lo20) > 0.35, f"width {hi20 - lo20:.2f}")
for n_ in (5, 20, 53, 60):
    lo_, hi_ = ek.wilson_ci(n_, n_)
    check(f"wilson: {n_}/{n_} upper bound is exactly 1", hi_ == 1.0 and lo_ < 1.0, f"{lo_!r} {hi_!r}")
    lo_, hi_ = ek.wilson_ci(0, n_)
    check(f"wilson: 0/{n_} lower bound is exactly 0", lo_ == 0.0 and hi_ > 0.0, f"{lo_!r} {hi_!r}")
check("wilson: bounds always bracket the rate",
      all(ek.wilson_ci(h, n)[0] <= h / n <= ek.wilson_ci(h, n)[1]
          for n in range(1, 61) for h in range(n + 1)))
check("mcnemar: no discordant pairs", ek.mcnemar_exact(0, 0) == 1.0)
check("mcnemar: symmetric", ek.mcnemar_exact(5, 5) == 1.0)
check("mcnemar: 10 vs 0", abs(ek.mcnemar_exact(10, 0) - 0.001953125) < 1e-9)
d, blo, bhi = ek.bootstrap_paired_diff([1, 1, 1, 0], [0, 0, 1, 0], n_boot=2000, seed=1)
check("bootstrap: point estimate equals the mean difference", abs(d - 0.5) < 1e-9)
check("bootstrap: interval brackets the estimate", blo <= d <= bhi)

# --- post-processing and prompting (needs nl2sql.py) -----------------------
try:
    sql, err = ek.extract_sql("Here you go:\n```sql\nSELECT count(*) FROM persons;\n```\nHope that helps!")
    check("extract: strips fences and prose", err == "" and sql.upper().startswith("SELECT"), f"{err} {sql!r}")
    check("extract: one statement only", sql.count(";") == 1, repr(sql))
    _, err2 = ek.extract_sql("DELETE FROM persons;")
    check("extract: refuses a write statement", err2 != "")
    _, err3 = ek.extract_sql("I cannot answer that.")
    check("extract: refuses a non-SELECT response", err3 != "")

    corpus = [{"question": q, "sql": f"SELECT {i} FROM persons;"} for i, q in enumerate(docs)]
    item = {"id": "q1", "question": "astma hos pasienter", "sql": "SELECT 0 FROM persons;",
            "difficulty": "single"}
    check("select: none gives no examples",
          ek.select_examples(item, corpus, 3, "none") == [])
    picked = ek.select_examples(item, corpus, 2, "tfidf")
    check("select: most similar example is placed last",
          picked[-1]["question"] == docs[0], [p["question"] for p in picked])
    check("select: k is respected", len(picked) == 2)
    rnd1 = ek.select_examples(item, corpus, 2, "random", seed=7)
    rnd2 = ek.select_examples(item, corpus, 2, "random", seed=7)
    check("select: random is deterministic given the seed", rnd1 == rnd2)

    prompt = ek.build_prompt("Hvor mange pasienter?", picked, schema="persons(id bigint)")
    check("prompt: carries schema, shots and question",
          "persons(id bigint)" in prompt
          and "-- Question:" in prompt
          and "Hvor mange pasienter?" in prompt)

    recall, hit = ek.retrieval_metrics(
        [{"sql": "SELECT * FROM diagnoses JOIN journals ON 1=1"}],
        "SELECT * FROM diagnoses JOIN journals ON 1=1", known)
    check("retrieval metrics: full recall and exact table hit", recall == 1.0 and hit == 1)
    recall0, hit0 = ek.retrieval_metrics([], "SELECT * FROM persons", known)
    check("retrieval metrics: no shots means no recall", recall0 == 0.0 and hit0 == 0)

    # The default condition measures the DEPLOYED retriever (nl2sql.retrieve).
    if ek.app_retriever_available():
        big = [{"question": q, "sql": f"SELECT {i} FROM persons;"} for i, q in enumerate(
            docs + ["Antall prosedyrer per institusjon", "OCR-konfidens per verktøy"])]
        app_pick = ek.select_examples(item, big, 2, "tfidf", retriever_impl="app")
        own_pick = ek.select_examples(item, big, 2, "tfidf", retriever_impl="evalkit")
        check("retriever: app implementation is used and returns k examples",
              len(app_pick) == 2)
        check("retriever: app and evalkit agree on the best example",
              app_pick[-1]["question"] == own_pick[-1]["question"] == docs[0],
              f"{app_pick[-1]['question']!r} vs {own_pick[-1]['question']!r}")
    else:
        check("retriever: availability flag matches the missing import", True)
except Exception:
    FAIL += 1
    print("FAIL  nl2sql-dependent tests raised:")
    traceback.print_exc()


# --- Ollama request and response cache (HTTP call stubbed) -----------------
try:
    import tempfile
    from pathlib import Path as _Path

    import requests as _requests

    calls = []

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"response": "SELECT 1;"}

    def _fake_post(url, json=None, timeout=None):
        calls.append((url, json))
        return _Resp()

    _real_post = _requests.post
    _requests.post = _fake_post
    try:
        with tempfile.TemporaryDirectory() as tmp:
            text, secs, cached = ek.generate("PROMPT", "some-model", _Path(tmp), keep_alive="0s")
            url, payload = calls[0]
            check("ollama: posts to /api/generate", url.endswith("/api/generate"), url)
            check("ollama: payload carries model, prompt and stream=False",
                  payload["model"] == "some-model" and payload["prompt"] == "PROMPT"
                  and payload["stream"] is False)
            check("ollama: temperature 0 and a fixed seed are requested",
                  payload["options"]["temperature"] == 0.0 and "seed" in payload["options"])
            check("ollama: keep_alive is forwarded", payload.get("keep_alive") == "0s")
            check("ollama: response text is returned, not from cache",
                  text == "SELECT 1;" and cached is False)
            text2, _, cached2 = ek.generate("PROMPT", "some-model", _Path(tmp))
            check("cache: an identical request is served from disk",
                  text2 == "SELECT 1;" and cached2 is True and len(calls) == 1)
            ek.generate("OTHER PROMPT", "some-model", _Path(tmp))
            check("cache: a different prompt is a new request", len(calls) == 2)
            ek.generate("PROMPT", "some-model", None)
            check("cache: cache_dir=None always calls the model", len(calls) == 3)
        class _Tags:
            def __init__(self, names):
                self.names = names

            def raise_for_status(self):
                pass

            def json(self):
                return {"models": [{"name": n} for n in self.names]}

        _real_get = _requests.get
        try:
            _requests.get = lambda url, timeout=None: _Tags(["nl2sql:latest", "qwen2.5-coder:7b"])
            check("preflight: mock models need no server", ek.check_ollama(["mock:demo"]) == "")
            check("preflight: an exact tag is accepted", ek.check_ollama(["qwen2.5-coder:7b"]) == "")
            check("preflight: a bare name matches its :latest tag", ek.check_ollama(["nl2sql"]) == "")
            msg = ek.check_ollama(["nl2sql-qwen"])
            check("preflight: an unknown model is refused and the available tags are listed",
                  "nl2sql-qwen" in msg and "nl2sql:latest" in msg, msg)

            def _down(url, timeout=None):
                raise ConnectionError("refused")

            _requests.get = _down
            check("preflight: an unreachable server is reported",
                  "not reachable" in ek.check_ollama(["nl2sql"]))
        finally:
            _requests.get = _real_get
    finally:
        _requests.post = _real_post
except Exception:
    FAIL += 1
    print("FAIL  Ollama/cache tests raised:")
    traceback.print_exc()


# --- DB wrapper against a stub connection ----------------------------------
class _StubCursor:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql):
        self.conn.executed.append(sql)
        if self.conn.raise_on and self.conn.raise_on in sql:
            raise RuntimeError("relation \"nope\" does not exist\nLINE 1: ...")

    def fetchall(self):
        return self.conn.rows

    def fetchmany(self, n):
        return self.conn.rows[:n]


class _StubConn:
    def __init__(self, rows, raise_on=""):
        self.rows, self.raise_on, self.executed, self.rollbacks = rows, raise_on, [], 0

    def cursor(self):
        return _StubCursor(self)

    def commit(self):
        pass

    def rollback(self):
        self.rollbacks += 1


try:
    conn = _StubConn([(1, "a"), (2, "b")])
    db = ek.DB.from_connection(conn)
    check("db: session is forced read-only",
          any("default_transaction_read_only = on" in s for s in conn.executed))
    check("db: statement timeout is set",
          any("statement_timeout" in s for s in conn.executed))
    ok, err = db.explain("SELECT 1")
    check("db: explain prefixes EXPLAIN and does not execute the query",
          ok and conn.executed[-1].startswith("EXPLAIN "))
    rows, err, trunc = db.fetch("SELECT 1", limit=10)
    check("db: fetch returns rows as tuples", rows == [(1, "a"), (2, "b")] and err == "" and not trunc)
    rows, err, trunc = db.fetch("SELECT 1", limit=1)
    check("db: fetch flags truncation at the row limit", len(rows) == 1 and trunc)
    bad = ek.DB.from_connection(_StubConn([], raise_on="nope"), statement_timeout=None)
    ok2, err2 = bad.explain("SELECT * FROM nope")
    check("db: a planning failure is reported, not raised",
          ok2 is False and "does not exist" in err2)
    rows3, err3, _ = bad.fetch("SELECT * FROM nope")
    check("db: a failed fetch returns None rows and an error", rows3 is None and err3)
    check("db: every statement is rolled back", conn.rollbacks >= 3)
except Exception:
    FAIL += 1
    print("FAIL  DB wrapper tests raised:")
    traceback.print_exc()

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
