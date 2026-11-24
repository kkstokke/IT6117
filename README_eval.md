# Evaluating the NL2SQL system

`examples.json` holds the golden question/SQL pairs. The same file is what the
RAG in `nl2sql.py` retrieves from. The evaluation scripts import
`nl2sql.SYSTEM`, `nl2sql.PROMPT`, `nl2sql.retrieve` and `nl2sql.clean`, so what
is measured is the deployed prompt, retriever and post-processing.

| file | what it does |
|---|---|
| `simple_eval.py` | the evaluation; no database |
| `testset_synthetic.json` | 20 synthetic question/SQL pairs written to the conventions of `examples.json` |
| `evalkit.py` | library: retrieval, prompting, query comparison, statistics |
| `test_evalkit.py` | 96 self-tests of the scoring rules; run after any edit |
| `make_pool.py`, `run_cv.py`, `report_cv.py` | optional second route with execution accuracy; needs database access |

## Running it

```bash
python test_evalkit.py                                   # checks the harness, no Ollama needed
python simple_eval.py --models <ollama-tag> --test testset_synthetic.json   # 1. generate and screen
# open review.csv and put 1 or 0 in the `correct` column of every row
python simple_eval.py --grade review.csv                 # 2. score your labels
```

This asks the 20 test questions with all five golden pairs available to the RAG,
at k = 0, 1 and 3 (60 rows to label). `<ollama-tag>` is a name from
`ollama list`. Before generating, the script asks Ollama which models it has; if
the server is down or the tag does not exist it stops and prints the available
tags, instead of writing a table of zeros.

Adding `--models mock:demo` instead runs the whole thing offline with a fixture
that fabricates answers. Its numbers are meaningless; never report them.

## The synthetic test set

`testset_synthetic.json` was written by an AI assistant, not by a person with
access to the archive, and **no query in it has been executed.** Treat it as a
draft gold set: read the 20 pairs once and correct or delete any you disagree
with before reporting numbers from it.

It follows the conventions found in the five golden pairs:

| convention | as in the examples |
|---|---|
| result | person id and hit count, `GROUP BY` person, `ORDER BY n DESC` |
| join path | `diagnoses d` to `journals j` to `persons p` |
| ICD codes | version in `d.icd`; ICD-7/8/9 with `LIKE 'nnn%'`, ICD-10 with `ILIKE 'Xnn%'` |
| diagnosis text | searched only when the ICD version is missing (`d.icd IS NULL`) |
| scanned documents | `to_tsvector('norwegian', o.text) @@ to_tsquery('norwegian', ...)` |
| dates | "etter 1995" is `>= DATE '1996-01-01'`; "før 2008" is `< DATE '2008-01-01'` |
| question | Norwegian, and it states the ICD codes and the search words |

The 20 questions cover the five query shapes in the examples:

| shape | items | example it follows |
|---|---|---|
| ICD codes per version | 5 | none exactly (see below) |
| ICD codes, plus diagnosis text when the version is missing | 3 | ADHD, hysteri |
| ICD-10 code, contact window, word in scanned documents | 4 | lårbensbrudd |
| scanned documents only | 5 | LSD |
| diagnoses and scanned documents combined (`WITH hits ... UNION ALL`) | 3 | prostatakreft |

What was checked mechanically, with all 20 passing: each query parses as
PostgreSQL, references only tables and columns in the schema, uses the
`'norwegian'` configuration and no custom function, has a syntactically valid
`to_tsquery` string, and contains exactly the ICD codes, ICD versions and dates
its question states. No test question duplicates a golden pair; the closest is
at 0.71 cosine similarity, below the 0.80 withholding threshold.

What was not checked:

- **Whether the queries return rows.** A gold that matches nothing in the archive
  is a weak test item.
- **The ICD codes against a code list.** They were written from memory. Because
  each question states its codes, a wrong code makes the question clinically
  wrong but leaves the question and its gold consistent with each other.
- **How codes are stored.** The golds assume three-character prefixes without a
  dot, as the examples do.

One thing the set exposes about the corpus: the five plain ICD questions (astma,
diabetes, epilepsi, schizofreni, Parkinson) have no example of their own shape.
The retriever ranks the prostatakreft pair first for all five, so at k = 1 the
model is shown a query that also searches scanned documents, which those
questions do not ask for. Whether the model copies that is a real property of
the system, and worth looking for in `review.csv`.

## Without a test file: leave-one-out

`python simple_eval.py --models <ollama-tag>` with no `--test` evaluates the
golden pairs themselves.

The golden pairs are also the retrieval corpus. Asked a golden question with its
own pair retrievable, the model is handed the answer and every score is 100 % by
copying. So each golden question is answered with the **other** pairs as the
corpus and its own pair withheld, along with any corpus question at cosine
similarity 0.80 or above (`--leak-threshold`). The script prints what it
withheld for each item.

With the current five pairs, four are available per item and the closest
remaining question is at 0.16 to 0.30 similarity, so no item has a near-copy left
in its corpus.

Two consequences of having only five pairs:

1. **This measures few-shot prompting more than retrieval.** At `k = 3` the
   retriever picks three of four examples; at `k = 4` it returns all of them and
   nothing is retrieved. Requests above four are capped, and the script says so.
   A claim about *retrieval* needs a corpus large enough for the choice to matter.
2. **The deployed app has five examples, the evaluation gives it four.** The
   score is therefore for a slightly smaller corpus than the one that ships.

## The two passes

Without executing the queries, correctness cannot be decided automatically: two
queries that look different can return the same rows, and two that look alike
can return different ones. So **your 0/1 label in `review.csv` is the metric.**
Label whether the predicted query correctly answers the question, not whether it
matches the gold text.

Pass 1 also writes `simple_results.csv` with automatic scores. They are a screen
that shows where to look, and they give partial credit. All of them compare
canonical forms in which table aliases are resolved to table names
(`p.id` becomes `persons.id`) and output aliases are dropped:

| column | what it catches |
|---|---|
| `valid` | invented table or column (`schema_check.py`) |
| `table_f1` | wrong or missing joins; `missing_tables` / `extra_tables` name them |
| `column_f1` | overlap of qualified columns |
| `literal_f1` | wrong ICD codes or other filter values |
| `function_f1` | missing or extra function calls, such as a missing `to_tsvector` |
| `clause_match` | fraction of the gold's top-level clauses reproduced exactly |
| `exact_match` | canonical strings identical; strict, and weak as a metric |
| `gen_error` | why no SQL came back (timeout, refusal, non-SELECT output) |

`--grade` prints each configuration's count, a Wilson 95 % interval, and an exact
McNemar test between configurations.

## What the sample sizes support

With the 20 synthetic questions, a score of 14 of 20 has a 95 % interval of 48 %
to 85 %. Two configurations differ significantly (exact McNemar, p < 0.05) only
with a lopsided split of the questions they disagree on: 6 to 0 is enough
(p = 0.031), 5 to 0 is not (p = 0.062), and with one question going the other
way it takes 8 to 1 (p = 0.039). Report counts ("14 of 20") beside any
percentage.

With leave-one-out over the five golden pairs, 3 of 5 has an interval of 23 % to
88 %; report counts only and do not rank `k` values on them.

Results on the synthetic set describe how well the model reproduces the
conventions of `examples.json` on questions phrased like the examples. They say
nothing about questions phrased the way real users of the archive would ask
them, so name the test set as synthetic in the report.

## Things to know

- **Text-search configuration is consistent.** The `SYSTEM` prompt and all golden
  queries use `'norwegian'`. If a separate `--test` file ever disagrees with the
  corpus on this, the script prints a warning.
- **Cached responses.** Model answers are stored in `.gen_cache/`, keyed by model
  tag and prompt, so re-running costs no GPU time. The key cannot see a model
  rebuilt under the same tag: after `ollama create` with a changed Modelfile, run
  with `--no-cache` or delete `.gen_cache/`.
- **Other flags.** `--models a b` compares models, `--unload` frees each model
  from Ollama after it answers (16 GB machines), `--test other.json` scores a
  separate held-out file with the same withholding rule.
- **`testset.json` is no longer read** by these scripts. One of its two queries
  references a table (`admission`) that is not in the schema.

## Optional: execution accuracy (`run_cv.py`)

Only useful with read access to the database. It executes gold and predicted
queries in a session forced read-only with a 30 s statement timeout and compares
result sets, which removes the hand-labelling.

```bash
python make_pool.py --dsn "postgresql://readonly@localhost/arkiv"   # validates every gold query
python run_cv.py --models <ollama-tag> --conditions none random tfidf --k 1 3 \
    --dsn "postgresql://readonly@localhost/arkiv" --execute
python report_cv.py
```

With five pairs the five folds hold one item each, so this is the same
leave-one-out design. It adds a `random` condition (k random examples, the
control that separates retrieval from few-shot formatting), and `make_pool.py
--dsn` flags gold queries that fail or return zero rows. A gold that returns
nothing would score any wrong-but-empty prediction as correct.

## Reproducibility

`temperature = 0` and a fixed seed are sent to Ollama, and example selection is
deterministic. Quantized models are not always bit-stable; repeat the run
with `--no-cache` and report whether the answers changed.
