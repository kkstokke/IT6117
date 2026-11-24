#!/usr/bin/env python3
"""
simple_eval.py -- evaluate generated SQL against gold SQL. No database.

    python simple_eval.py --models nl2sql-qwen --k 0 1 3        # 1. generate and screen
    python simple_eval.py --grade review.csv                    # 2. score your labels

examples.json holds the golden question/SQL pairs, and the same file is what the
RAG retrieves from. Scoring a golden question while its own pair sits in the
retrieval corpus would hand the model the answer, so the evaluation is
LEAVE-ONE-OUT: each golden question is answered with the OTHER pairs as the
corpus, and its own pair (plus any near-duplicate) withheld.

Pass --test other.json to score a separate held-out file instead; the same
withholding rule is applied to it.

Without a database, correctness cannot be decided automatically: two queries that
look different can return the same rows, and two that look similar can return
different ones. So this runs in two passes.

  Pass 1 writes review.csv -- gold and prediction side by side, with an empty
         `correct` column. The automatic scores below are a screen that tells you
         where to look and gives partial credit.
  Pass 2 (--grade) reads your 0/1 labels back and reports accuracy with a
         confidence interval and a paired test between configurations.

The human verdict is the metric. With a 5-item test set, labelling by hand is a
few minutes' work and is the only defensible number in the report.
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
import time
from pathlib import Path

import evalkit as ek

AUTO = ["table_f1", "column_f1", "literal_f1", "function_f1", "clause_match",
        "component_match", "exact_match"]

FIELDS = ["model", "k", "item_id", "question", "gold_sql", "pred_sql", "n_shots",
          "seconds", "cached", "gen_error", "valid", "schema_problems",
          "missing_tables", "extra_tables"] + AUTO


def grade(review_path: Path) -> None:
    """Pass 2: summarise the hand-labelled review sheet."""
    rows = list(csv.DictReader(review_path.open(encoding="utf-8")))
    labelled = [r for r in rows if str(r.get("correct", "")).strip() in ("0", "1")]
    if not labelled:
        sys.exit(f"no 0/1 values in the `correct` column of {review_path.name} yet")
    if len(labelled) < len(rows):
        print(f"note: {len(rows) - len(labelled)} of {len(rows)} rows are still unlabelled\n")

    configs: dict[str, dict[str, int]] = {}
    for r in labelled:
        key = f"{r['model']} k={r['k']}"
        configs.setdefault(key, {})[r["item_id"]] = int(r["correct"])

    print(f"{'configuration':<34} {'correct':>9} {'score':>7}  95 % CI")
    for key, by_item in configs.items():
        n, hits = len(by_item), sum(by_item.values())
        lo, hi = ek.wilson_ci(hits, n)
        print(f"{key:<34} {hits:>4}/{n:<4} {hits / n:>6.0%}  [{lo:.0%}, {hi:.0%}]")

    keys = list(configs)
    if len(keys) > 1:
        print("\npaired comparisons (exact McNemar, items both get right carry no information):")
        for i in range(len(keys)):
            for j in range(i + 1, len(keys)):
                a, b = configs[keys[i]], configs[keys[j]]
                shared = sorted(set(a) & set(b))
                bb = sum(1 for it in shared if a[it] and not b[it])
                cc = sum(1 for it in shared if b[it] and not a[it])
                print(f"  {keys[i]} vs {keys[j]}: +{bb}/-{cc} on {len(shared)} shared items, "
                      f"p = {ek.mcnemar_exact(bb, cc):.3f}")

    n = max(len(v) for v in configs.values())
    lo, hi = ek.wilson_ci(round(0.6 * n), n)
    print(f"\nAt n = {n} a 60 % score has a 95 % CI of [{lo:.0%}, {hi:.0%}]. Report the counts "
          f"('3 of 5'),\nnot the percentage, and treat any ranking of configurations as "
          f"provisional.")
    if n < 20:
        print(f"{n} test items cannot support a claim that one configuration beats another. "
              f"That\ntakes roughly 30-50 golden pairs; every pair added to examples.json "
              f"is used both\nas a test item and as a retrievable example.")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--grade", default="", help="score a hand-labelled review.csv and exit")
    ap.add_argument("--models", nargs="+", default=["nl2sql-qwen"])
    ap.add_argument("--k", nargs="+", type=int, default=[0, 1, 3],
                    help="number of retrieved examples; 0 = schema only")
    ap.add_argument("--corpus", default="examples.json")
    ap.add_argument("--test", default="",
                    help="held-out file; default: the corpus itself, leave-one-out")
    ap.add_argument("--out", "--results", dest="out", default="simple_results.csv",
                    help="where to write the per-row results")
    ap.add_argument("--review", default="review.csv")
    ap.add_argument("--cache", default=".gen_cache")
    ap.add_argument("--no-cache", action="store_true",
                    help="ignore cached model responses; use after rebuilding a model "
                         "under the same Ollama tag or editing its Modelfile")
    ap.add_argument("--leak-threshold", type=float, default=0.80,
                    help="drop corpus examples this similar to a test question "
                         "(1.1 disables leakage control)")
    ap.add_argument("--unload", action="store_true",
                    help="unload each model from Ollama after answering")
    a = ap.parse_args()

    here = ek.PROJECT_DIR
    if a.grade:
        return grade(here / a.grade)

    corpus_path = here / a.corpus
    if not corpus_path.exists():
        sys.exit(f"corpus file not found: {corpus_path}")
    corpus = json.loads(corpus_path.read_text(encoding="utf-8"))
    loo = not a.test or a.test == a.corpus
    test_name = a.corpus if loo else a.test
    if not loo and not (here / a.test).exists():
        sys.exit(f"test file not found: {here / a.test}")
    # A separate list of dicts even in leave-one-out mode: test items get private
    # keys (_corpus, id) that must not leak into the examples shown to the model.
    tests = [dict(e) for e in (corpus if loo else
                               json.loads((here / a.test).read_text(encoding="utf-8")))]
    tests = [t for t in tests if t.get("question", "").strip() and t.get("sql", "").strip()]
    if not tests:
        sys.exit(f"no question/sql pairs in {test_name}")
    for i, t in enumerate(tests):
        t.setdefault("id", f"t{i:02d}")
        t.setdefault("difficulty", ek.tag_difficulty(t["sql"]))

    # --- convention check --------------------------------------------------
    # Text-search configurations and project-specific functions are database
    # objects that never appear in the schema block, so the model can only learn
    # them from the retrieved examples. If the corpus and the gold queries
    # disagree about a name, retrieval actively teaches the model to fail, and
    # the resulting score says nothing about the model.
    tables_for_conv = ek.schema_table_names()

    def conventions(data):
        cfg, fns = set(), set()
        for e in data:
            cfg |= ek.text_search_configs(e["sql"])
            fns |= ek.custom_functions(e["sql"], tables_for_conv)
        return cfg, fns

    c_cfg, c_fns = conventions(corpus)
    t_cfg, t_fns = conventions(tests)
    if c_cfg != t_cfg and (c_cfg or t_cfg):
        print(f"WARNING: corpus and test set disagree on the text-search configuration.\n"
              f"  {a.corpus}: {sorted(c_cfg) or 'none'}\n"
              f"  {test_name}: {sorted(t_cfg) or 'none'}\n"
              f"  The retrieved examples will teach the model the corpus spelling, which the\n"
              f"  gold queries then score as wrong. Make both match whatever the database\n"
              f"  actually has (\\dF in psql lists the configurations) before trusting any\n"
              f"  number from a k > 0 run.\n", file=sys.stderr)
    only_corpus, only_test = c_fns - t_fns, t_fns - c_fns
    if only_test:
        print(f"note: {sorted(only_test)} used by gold queries but never by the corpus -- "
              f"the model has no way to learn them.", file=sys.stderr)
    if only_corpus:
        print(f"note: {sorted(only_corpus)} used by the corpus but not by any gold query.",
              file=sys.stderr)

    # --- leakage control ---------------------------------------------------
    # The golden pairs are also the retrieval corpus. Retrieved unmodified, the
    # model is handed the gold answer and the score is meaningless. For each
    # test item the corpus is therefore stripped of that item and of anything
    # close to it, which is leave-one-out retrieval.
    corpus_tf = ek.Tfidf([e["question"] for e in corpus])
    gold_norm = {ek.normalise_sql(e["sql"]): i for i, e in enumerate(corpus)}
    leak_report = []
    for t in tests:
        sims = corpus_tf.similarity(t["question"])
        t_norm = ek.normalise_sql(t["sql"])
        drop = {i for i, s in enumerate(sims) if s >= a.leak_threshold}
        if t_norm in gold_norm:
            drop.add(gold_norm[t_norm])
        t["_corpus"] = [e for i, e in enumerate(corpus) if i not in drop]
        remaining = [s for i, s in enumerate(sims) if i not in drop]
        t["_closest"] = max(remaining) if remaining else 0.0
        leak_report.append((t["id"], len(drop), t["_closest"]))

    n_dropped = sum(d for _, d, _ in leak_report)
    if n_dropped:
        print(f"leakage control: removed {n_dropped} corpus example(s) across "
              f"{len(tests)} test items (similarity >= {a.leak_threshold} or identical SQL)",
              file=sys.stderr)
        for item_id, d, closest in leak_report:
            print(f"  {item_id}: dropped {d}, closest remaining example {closest:.2f}",
                  file=sys.stderr)

    # nl2sql.retrieve returns the whole corpus, unranked, once k reaches its
    # size. Requesting more examples than exist would label a run "k=5" while
    # showing fewer, so k is capped at what every item can actually get.
    avail = min(len(t["_corpus"]) for t in tests)
    ks = sorted({min(k, avail) for k in a.k if k >= 0})
    if ks != sorted(set(a.k)):
        print(f"note: only {avail} example(s) are available per item after withholding; "
              f"k = {sorted(set(a.k))} becomes k = {ks}", file=sys.stderr)
    if avail and max(ks) >= avail:
        print(f"note: at k = {avail} every available example is shown, so nothing is "
              f"being retrieved -- that run measures few-shot prompting, not retrieval.",
              file=sys.stderr)

    if any(k > 0 for k in ks) and not ek.app_retriever_available():
        sys.exit("scikit-learn is missing, so nl2sql.retrieve() returns examples[:k] instead "
                 "of retrieving.\nInstall it before evaluating retrieval.")

    problem = ek.check_ollama(a.models)
    if problem:
        sys.exit(problem)

    tables = ek.schema_table_names()
    try:
        from schema_check import check, load_schema

        schema = load_schema()
    except Exception:
        schema, check = None, None

    schema_text = ek.load_schema_text()
    rows = []
    for model in a.models:
        for k in ks:
            for t in tests:
                shots = ek.select_examples(
                    {"id": t["id"], "question": t["question"], "sql": t["sql"]},
                    t["_corpus"], k, "none" if k == 0 else "tfidf",
                )
                prompt = ek.build_prompt(t["question"], shots, schema_text)
                try:
                    raw, secs, cached = ek.generate(
                        prompt, model, None if a.no_cache else here / a.cache,
                        keep_alive="0s" if a.unload else None,
                        mock_args=(t, shots, "tfidf"),
                    )
                    gen_error = ""
                except Exception as e:
                    raw, secs, cached, gen_error = "", 0.0, False, f"{type(e).__name__}: {e}"
                sql, err = ek.extract_sql(raw) if raw else ("", gen_error or "empty response")
                gen_error = gen_error or err

                problems = check(sql, schema) if (sql and check and schema) else []
                scores = ek.component_scores(t["sql"], sql, tables, schema)
                rows.append({
                    "model": model, "k": k, "item_id": t["id"], "question": t["question"],
                    "gold_sql": t["sql"], "pred_sql": sql, "n_shots": len(shots),
                    "seconds": round(secs, 2), "cached": int(cached), "gen_error": gen_error,
                    "valid": int(bool(sql) and not problems),
                    "schema_problems": "; ".join(problems),
                    **{m: round(float(scores[m]), 3) for m in AUTO},
                    "missing_tables": scores["missing_tables"],
                    "extra_tables": scores["extra_tables"],
                })
                print(f"  {model} k={k} {t['id']}", end="\r", file=sys.stderr)

    with (here / a.out).open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)

    review_cols = ["model", "k", "item_id", "question", "gold_sql", "pred_sql",
                   "correct", "error_category", "note"]
    with (here / a.review).open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=review_cols)
        w.writeheader()
        for r in rows:
            w.writerow({**{c: r.get(c, "") for c in review_cols},
                        "correct": "", "error_category": "", "note": ""})

    # ---- console ---------------------------------------------------------
    usable = sorted({len(t["_corpus"]) for t in tests})
    span = usable[0] if len(usable) == 1 else f"{usable[0]}-{usable[-1]}"
    if loo:
        print(f"\n{len(tests)} golden questions from {test_name}, leave-one-out: each is "
              f"answered with the\nother {span} pair(s) as the retrieval corpus, its own "
              f"pair withheld\n")
    else:
        print(f"\n{len(tests)} held-out questions from {test_name}; retrieval corpus "
              f"{len(corpus)} examples, {span} usable per item after withholding\n")
    print(f"{'model':<22} {'k':>2} {'valid':>6} {'tables':>7} {'cols':>6} {'values':>7} "
          f"{'funcs':>6} {'clauses':>8} {'exact':>6} {'med s':>6}")
    for model in a.models:
        for k in ks:
            sub = [r for r in rows if r["model"] == model and r["k"] == k]
            if not sub:
                continue
            mean = lambda c: sum(r[c] for r in sub) / len(sub)  # noqa: E731
            secs = sorted(r["seconds"] for r in sub)
            print(f"{model:<22} {k:>2} {mean('valid'):>6.0%} {mean('table_f1'):>7.2f} "
                  f"{mean('column_f1'):>6.2f} {mean('literal_f1'):>7.2f} "
                  f"{mean('function_f1'):>6.2f} {mean('clause_match'):>8.2f} "
                  f"{mean('exact_match'):>6.2f} {statistics.median(secs):>6.1f}")

    failed = [r for r in rows if r["gen_error"]]
    if failed:
        print(f"\n{len(failed)} of {len(rows)} generations produced no usable SQL and are "
              f"scored 0 above;\nthe reason is in the gen_error column, e.g.: "
              f"{failed[0]['gen_error'][:90]}")

    print("\nper item (component_match is a strict screen, not a verdict):")
    for r in rows:
        flags = []
        if r["missing_tables"]:
            flags.append(f"missing tables: {r['missing_tables']}")
        if r["extra_tables"]:
            flags.append(f"invented/extra tables: {r['extra_tables']}")
        if r["gen_error"]:
            flags.append(r["gen_error"][:60])
        print(f"  {r['item_id']} {r['model']} k={r['k']}: "
              f"values {r['literal_f1']:.2f}  funcs {r['function_f1']:.2f}  "
              f"clauses {r['clause_match']:.2f}"
              + ("  | " + "; ".join(flags) if flags else ""))

    print(f"\nwrote {a.out} and {a.review}")
    print(f"Next: open {a.review}, put 1 or 0 in the `correct` column for each row "
          f"(is the\npredicted query a correct answer to the question -- not "
          f"whether it matches the gold\ntext), then run:\n"
          f"  python simple_eval.py --grade {a.review}")


if __name__ == "__main__":
    main()
