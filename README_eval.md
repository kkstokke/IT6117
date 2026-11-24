# Evaluating the NL2SQL system

Adds a cross-validated evaluation on top of `nl2sql.py`. Nothing in your existing
pipeline is modified: the harness imports `nl2sql.SYSTEM`, `nl2sql.PROMPT` and
`nl2sql.clean`, so what is measured is the deployed system, not a copy of it.

| file | what it does |
|---|---|
| `evalkit.py` | library: retrieval, folds, prompting, execution comparison, statistics |
| `make_pool.py` | builds and validates `pool.json` from `examples.json` + `testset.json` |
| `run_cv.py` | runs the experiment, writes `cv_results.csv` |
| `report_cv.py` | tables, significance tests, error worksheet, `fig_accuracy.png` |
| `simple_eval.py` | the simple route: score `new_examples.json` without a database |
| `test_evalkit.py` | 81 self-tests of the scoring rules — run after any edit |

There are two routes. **`simple_eval.py`** needs no database and uses
`new_examples.json` as a fixed held-out set — start here. **`run_cv.py`** is the
cross-validated version with execution accuracy; use it if you get database
access or grow the question pool.

---

# Route 1: `simple_eval.py` (no database)

```bash
python simple_eval.py --models nl2sql-qwen --k 0 3 5   # generate + screen
# open review.csv, put 1 or 0 in the `correct` column
python simple_eval.py --grade review.csv               # score your labels
```

Correctness cannot be decided automatically without executing the queries: two
queries that look different can return the same rows, and two that look alike can
return different ones. So the script runs in two passes, and **your 0/1 label in
`review.csv` is the metric**. With 5 test items that is a few minutes of work and
it is the only defensible number for the report.

The automatic scores are a screen that tells you where to look and gives partial
credit. All of them compare canonical forms, in which table aliases are resolved
to table names (`p.id` → `persons.id`) and output aliases dropped, so a rewrite
that only renames things scores as identical:

| column | what it catches |
|---|---|
| `valid` | invented table or column (`schema_check.py`) |
| `table_f1` | wrong or missing joins — `missing_tables` / `extra_tables` name them |
| `column_f1` | overlap of qualified columns |
| `literal_f1` | **wrong ICD codes** — the characteristic failure here |
| `function_f1` | missing `to_tsvector`, wrong text-search configuration |
| `clause_match` | fraction of the gold's top-level clauses reproduced exactly |
| `exact_match` | canonical strings identical — strict, and weak as a metric |

`--grade` reports each configuration's score with a Wilson interval and an exact
McNemar test between configurations.

## Two things to fix in the test set and the prompt

1. **`new_examples.json` overlaps `examples.json`.** All five questions appear in
   the retrieval corpus verbatim (cosine 1.00); the `_medical` edit changed the
   SQL but not the questions, so the overlap remains. Retrieved unmodified, the
   corpus hands the model the gold answer. `simple_eval.py` removes each test
   item's twin before retrieving (leave-one-out, `--leak-threshold`) and reports
   what it dropped. After the twin is gone the closest remaining example is only
   0.17–0.35 cosine, so the five items do work as a test set — but write the next
   batch separately from the corpus, and ideally from real user questions.
2. **The corpus and the test set disagree on the text-search configuration.**
   After the `_medical` edit the picture is:

   | source | configuration used |
   |---|---|
   | `nl2sql.py` `SYSTEM` prompt | `'norwegian'` |
   | `new_examples.json` (5 golds) | `'norwegian'` |
   | `examples.json` (52 uses) | `'norwegian_medical'` |

   The prompt and the test golds now agree, but the retrieval corpus does not.
   At k>0 the retrieved examples teach the model `'norwegian_medical'`, which the
   golds then score as wrong — so retrieval will look worse than it is, for a
   reason that has nothing to do with the model. `simple_eval.py` prints a
   warning when the two sides disagree.

   Which spelling is right depends on what the database actually has; `\dF` in
   psql lists the configurations. Make all three agree before trusting any k>0
   number. The same applies to `clean_ocr()`: it is used by both files and
   appears in neither `schema_compact.txt` nor `schema.sql`, so the model can
   only learn it from the examples.

## What n=5 supports

A 5-item test set gives a 95 % CI roughly 60 points wide. Report counts
("3 of 5"), not percentages, and do not rank configurations on it — `--grade`
prints this reminder with your own numbers. To claim that retrieval beats
zero-shot you need either ~30–50 genuinely new questions, or Route 2 below, which
reuses the whole 53-item pool through cross-validation.

---

# Route 2: `run_cv.py` (cross-validated, execution accuracy)

## State of the environment

`scikit-learn` 1.9.1, `psycopg` 3.3.9 and `sqlglot` 30.34.0 are installed, so
retrieval, execution accuracy, the syntax gate and parser-based table extraction
are all active. The regex fallbacks in `evalkit.py` remain for the case where
`sqlglot` is absent, and both paths are covered by the self-tests. All 55 gold
queries parse as PostgreSQL. One item outstanding:

- **Two gold queries reference tables that do not exist** in the schema: `q019`
  (`documents`) and `q053` (`admission`, from `testset.json`, which also uses
  `gender = 'male'` where the data uses Norwegian values). `make_pool.py` flags
  them `broken` and `run_cv.py` excludes them, leaving 53 items. Fix or delete
  them.

### Which retriever is measured

By default the `tfidf` condition calls `nl2sql.retrieve` — the deployed
retriever — so the evaluation measures the system that ships rather than a
parallel implementation. `--retriever evalkit` switches to the numpy TF-IDF in
`evalkit.py`; run it once to confirm a result does not hinge on the retriever
implementation.

One guard worth knowing about: `nl2sql.retrieve` catches `ImportError` on
scikit-learn and returns `examples[:k]` — the *first* k examples, not the
retrieved ones. That is how the earlier `results.csv` was produced. If
scikit-learn ever disappears from the venv, `run_cv.py` now refuses to start
rather than quietly measuring the wrong system.

## Running it

```bash
# 1. build and validate the pool  (--dsn runs every gold query: do this)
python make_pool.py --dsn "postgresql://readonly@localhost/arkiv"

# 2. check the harness itself
python test_evalkit.py

# 3. offline smoke test — no Ollama, no database, ~10 seconds
python run_cv.py --models mock:demo --conditions none random tfidf oracle --k 3
python report_cv.py

# 4. the real run
python run_cv.py --models nl2sql-qwen \
    --conditions none random tfidf --k 1 3 5 \
    --dsn "postgresql://readonly@localhost/arkiv" --execute --unload
python report_cv.py
```

Useful variations: `--conditions oracle` adds the upper bound, `--models a b`
compares two Ollama models in one run (their outcomes are then paired item by
item, which is what `comparisons.csv` needs), and `--retriever evalkit` repeats
the run with the other retriever implementation.

`mock:demo` is a fixture that fabricates answers to exercise the plumbing. Its
numbers are meaningless — never put them in the report.

Model responses are cached in `.gen_cache/`, keyed by the full request. Re-running
`report_cv.py`, adding a metric or rescoring costs no GPU time. `--resume` picks
up an interrupted run; `--unload` frees each model from Ollama before the next
loads, which matters on 16 GB.

## Why cross-validation instead of 20 train / 20 test

A fixed 20-item test set gives a 95 % CI about ±20 points wide — wide enough that
"with RAG 70 %" and "without RAG 55 %" are indistinguishable. Instead the whole
pool is used: in each of 5 folds, 80 % is the retrieval corpus and 20 % is the
test set, so every item is tested exactly once while never retrieving itself.
With your 53 usable items that is n = 53 scored predictions per configuration
instead of 20.

Folds are **grouped**: near-duplicate questions (cosine ≥ `--dup-threshold`, 0.80
by default) are kept in the same fold. Without this, one asthma variant in the
corpus and its twin in the test fold hands the model the answer. Your closest
pair is `q021`/`q049` at 0.64 — below the default threshold, so they currently
land in different folds. Look at them and decide; `--dup-threshold 0.6` groups
them.

The pool is still small. If you can write more items, the strata to grow are
`single` (5), `join` (2) and `hard` (3) — 43 of the 53 usable items are `agg`, so
the overall score is essentially the score on aggregation queries.

## The four conditions

| condition | what it answers |
|---|---|
| `none` | zero-shot over the schema. The baseline. |
| `random` | k random examples. **The control.** If `tfidf` does not beat this, retrieval adds nothing beyond few-shot formatting. |
| `tfidf` | k retrieved examples. The system. |
| `oracle` | k examples retrieved using the gold SQL. Upper bound for this retriever; not deployable. |

Reporting `tfidf` against `none` only shows that few-shot prompting helps.
`tfidf` against `random` is the claim about *retrieval*, and it is the comparison
the grader will look for.

## Metrics

- **Execution accuracy (`ex`)** — primary. Gold and predicted queries are run and
  the result sets compared. Row order is enforced only when the gold query has a
  top-level `ORDER BY`; `count(*)` returning `5` and `avg` returning `Decimal('5.0')`
  compare equal. Exact string match on SQL is not a metric — many correct queries
  are written differently — so `exact_match` is recorded only as a diagnostic.
- **`ex_permuted`** — ignores column order. Approximate; a diagnostic, never the
  headline.
- **Validity** — `EXPLAIN` succeeds (no invented table, column or type error).
  `EXPLAIN` without `ANALYZE` executes nothing, so no patient row is read. Used as
  the score automatically when you run without `--execute`.
- **Retrieval recall / hit rate** — does the retrieved set cover the tables the
  gold query uses? Evaluates the retriever separately from the model, so a bad
  score can be attributed rather than just observed.
- **Latency** — median seconds per query, cached responses excluded.

Every generated statement runs in a session forced `READ ONLY` with a 30 s
statement timeout, so a generated `DELETE` cannot execute and a generated cross
join cannot hang the machine.

### Empty gold result sets

If a gold query returns zero rows, a wrong prediction that also returns zero rows
is scored **correct**. `make_pool.py --dsn` flags these `empty` and `run_cv.py`
excludes them. This is the single most common silent bug in execution-accuracy
evaluation; run the validation with `--dsn` before trusting any number.

## Statistics

`report_cv.py` prints, for every configuration, the score with a **Wilson 95 % CI**
(correct at small n, unlike the normal approximation), and against the baseline:

- **exact McNemar** on the paired outcomes — items both systems get right carry no
  information, so the paired test is far more sensitive than comparing two
  accuracies;
- a **bootstrap CI** for the difference, resampling items so the pairing holds.

At n = 53 differences below roughly 12 points are not resolvable. Say that in the
report rather than ranking configurations by a hair.

## What goes in the report

1. `summary.csv` — the results table.
2. `comparisons.csv` — `tfidf` vs `none` and vs `random`, with p and CI.
3. `by_difficulty.csv` — where the model falls over; the overall average hides it.
4. `fig_accuracy.png`.
5. **The error taxonomy.** `report_cv.py` writes `errors_to_label.csv`, one row per
   failure with an empty `error_category` column. Label them by hand using:
   `hallucinated_table_or_column`, `wrong_join`, `wrong_aggregation_or_grouping`,
   `wrong_filter_value`, `wrong_icd_mapping`, `syntax_or_dialect`,
   `correct_but_scored_wrong`, `ambiguous_question`. This is usually what separates
   a good project report from a table of numbers, and `wrong_icd_mapping` is the
   category specific to this database — ICD-7/8/9/10 coexist in `diagnoses.code`.
6. **An inter-annotator ceiling.** Have a second person write gold SQL for ~10
   questions independently and report the agreement rate. If two humans agree only
   85 % of the time, the model cannot meaningfully score above that, and
   `ambiguous_question` failures are not model failures.

## Reproducibility

`temperature=0`, fixed `seed`, deterministic folds and deterministic random-example
selection. Quantized models under Ollama are not always bit-stable — run the
evaluation twice and report any drift, or note that you did not check.
