#!/usr/bin/env python3
"""
run_cv.py -- cross-validated evaluation of the NL2SQL system.

    # offline smoke test of the whole pipeline, no Ollama, no database
    python run_cv.py --models mock:demo --conditions none random tfidf oracle --k 3

    # the real run
    python run_cv.py --models nl2sql-qwen --conditions none random tfidf --k 1 3 5 \
        --dsn "postgresql://ro@localhost/arkiv" --execute

Every pool item is tested exactly once per configuration, with the retrieval
corpus being the rest of the pool minus its own duplicate group. That uses all
items for both purposes and gives n = |pool| scored predictions instead of the
20 a fixed holdout would give -- which is what makes a difference between
conditions measurable at this sample size.

Conditions
    none     zero-shot: schema only. The baseline.
    random   k random examples. The control: if `tfidf` does not beat this, the
             retrieval is adding nothing beyond few-shot formatting.
    tfidf    k retrieved examples. The system.
    oracle   k examples retrieved using the gold SQL. Upper bound for this
             retriever; not deployable, it reads the answer.

Writes one row per (model, condition, k, item) to cv_results.csv and appends as
it goes, so an interrupted run resumes with --resume.
"""
from __future__ import annotations

import argparse
import csv
import sys
import time
from pathlib import Path

import evalkit as ek

FIELDS = [
    "model", "condition", "k", "fold", "item_id", "difficulty", "group",
    "n_shots", "retr_recall", "retr_hit",
    "question", "gold_sql", "pred_sql",
    "seconds", "cached", "gen_error",
    "valid", "plan_error", "exec_error",
    "ex", "ex_permuted", "exact_match", "gold_rows", "pred_rows",
]


def configurations(models, conditions, ks):
    """(model, condition, k) combinations. 'none' is k-independent, so it runs
    once; the k-dependent conditions skip k=0, which would make them identical
    to 'none'."""
    out = []
    for m in models:
        for c in conditions:
            if c == "none":
                out.append((m, c, 0))
            else:
                for k in ks:
                    if k > 0:
                        out.append((m, c, k))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", required=True)
    ap.add_argument("--conditions", nargs="+", default=["none", "random", "tfidf"],
                    choices=list(ek.CONDITIONS))
    ap.add_argument("--k", nargs="+", type=int, default=[3])
    ap.add_argument("--pool", default="pool.json")
    ap.add_argument("--folds", type=int, default=5)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default="cv_results.csv")
    ap.add_argument("--cache", default=".gen_cache", help="on-disk cache of model responses")
    ap.add_argument("--dsn", default="")
    ap.add_argument("--execute", action="store_true",
                    help="run gold and predicted queries and compare result sets")
    ap.add_argument("--row-limit", type=int, default=10000)
    ap.add_argument("--resume", action="store_true", help="skip rows already in --out")
    ap.add_argument("--unload", action="store_true",
                    help="unload each model from Ollama after answering (16 GB machines)")
    ap.add_argument("--max-items", type=int, default=0, help="debug: use only the first N items")
    ap.add_argument("--retriever", default="app", choices=["app", "evalkit"],
                    help="which retriever the tfidf condition measures: 'app' is "
                         "nl2sql.retrieve (the deployed one)")
    a = ap.parse_args()

    if a.retriever == "app" and "tfidf" in a.conditions and not ek.app_retriever_available():
        sys.exit(
            "scikit-learn is missing, so nl2sql.retrieve() silently returns examples[:k]\n"
            "instead of retrieving. Evaluating that would measure the wrong system.\n"
            "Either install it (pip install scikit-learn) or pass --retriever evalkit."
        )

    problem = ek.check_ollama(a.models)
    if problem:
        sys.exit(problem)

    here = ek.PROJECT_DIR
    pool = ek.load_pool(here / a.pool)
    unusable = ("error", "empty", "broken")
    skipped = [it for it in pool if it.get("status") in unusable]
    pool = [it for it in pool if it.get("status") not in unusable]
    if a.max_items:
        pool = pool[: a.max_items]
    if skipped:
        print(f"excluding {len(skipped)} item(s) flagged {'/'.join(unusable)} by make_pool.py: "
              + ", ".join(it["id"] for it in skipped), file=sys.stderr)
    if not pool:
        sys.exit("pool is empty after filtering")
    if a.execute and not a.dsn:
        sys.exit("--execute needs --dsn")

    known = ek.schema_table_names()
    schema_text = ek.load_schema_text()

    folds = ek.grouped_stratified_folds(
        [it["difficulty"] for it in pool],
        [it.get("group", i) for i, it in enumerate(pool)],
        n_splits=a.folds, seed=a.seed,
    )
    fold_of = {}
    for fi, idx in enumerate(folds):
        for i in idx:
            fold_of[i] = fi
    print(f"{len(pool)} items, {a.folds} grouped folds "
          f"(sizes {[len(f) for f in folds]})", file=sys.stderr)

    db = ek.DB(a.dsn) if a.dsn else None
    static_schema = None
    if db is None:
        try:
            from schema_check import load_schema as _ls

            static_schema = _ls()
        except Exception:
            static_schema = None

    gold_cache: dict[str, tuple] = {}

    out_path = here / a.out
    done: set[tuple] = set()
    if a.resume and out_path.exists():
        with out_path.open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                done.add((r["model"], r["condition"], r["k"], r["item_id"]))
        print(f"resuming: {len(done)} rows already present", file=sys.stderr)

    new_file = not (a.resume and out_path.exists())
    fh = out_path.open("w" if new_file else "a", newline="", encoding="utf-8")
    writer = csv.DictWriter(fh, fieldnames=FIELDS)
    if new_file:
        writer.writeheader()

    configs = configurations(a.models, a.conditions, sorted(set(a.k)))
    total = len(configs) * len(pool)
    n_done = 0
    t_start = time.perf_counter()

    for model, condition, k in configs:
        for fi, test_idx in enumerate(folds):
            corpus_items = [pool[j] for j in range(len(pool)) if j not in set(test_idx)]
            # A near-duplicate of the test question in the corpus would hand the
            # model the answer; grouped folds already keep the group together,
            # this is the belt-and-braces check.
            q_retr = ek.Tfidf([e["question"] for e in corpus_items]) if corpus_items else None
            s_retr = ek.Tfidf([e["sql"] for e in corpus_items]) if corpus_items else None

            for i in test_idx:
                item = pool[i]
                n_done += 1
                key = (model, condition, str(k), item["id"])
                if key in done:
                    continue
                shots = ek.select_examples(
                    item, corpus_items, k, condition, seed=a.seed,
                    retriever=q_retr, sql_retriever=s_retr,
                    retriever_impl=a.retriever,
                )
                recall, hit = ek.retrieval_metrics(shots, item["sql"], known)
                prompt = ek.build_prompt(item["question"], shots, schema_text)

                try:
                    raw, secs, cached = ek.generate(
                        prompt, model, Path(here / a.cache),
                        seed=a.seed,
                        keep_alive="0s" if a.unload else None,
                        mock_args=(item, shots, condition),
                    )
                    gen_error = ""
                except Exception as e:
                    raw, secs, cached, gen_error = "", 0.0, False, f"{type(e).__name__}: {e}"

                sql, extract_err = ek.extract_sql(raw) if raw else ("", gen_error or "empty response")
                gen_error = gen_error or extract_err

                rec = {
                    "model": model, "condition": condition, "k": k, "fold": fi,
                    "item_id": item["id"], "difficulty": item["difficulty"],
                    "group": item.get("group", ""), "n_shots": len(shots),
                    "retr_recall": "" if recall != recall else round(recall, 3),
                    "retr_hit": hit,
                    "question": item["question"], "gold_sql": item["sql"], "pred_sql": sql,
                    "seconds": round(secs, 2), "cached": int(cached), "gen_error": gen_error,
                    "valid": "", "plan_error": "", "exec_error": "",
                    "ex": "", "ex_permuted": "", "gold_rows": "", "pred_rows": "",
                    "exact_match": int(bool(sql) and ek.normalise_sql(sql) == ek.normalise_sql(item["sql"])),
                }

                if sql and db is not None:
                    ok, perr = db.explain(sql)
                    rec["valid"], rec["plan_error"] = int(ok), perr
                    if a.execute:
                        if item["id"] not in gold_cache:
                            gold_cache[item["id"]] = db.fetch(item["sql"], a.row_limit)
                        gold_rows, gold_err, _ = gold_cache[item["id"]]
                        pred_rows, pred_err, _ = (db.fetch(sql, a.row_limit) if ok else (None, perr, False))
                        cmp = ek.compare_results(
                            gold_rows, pred_rows, ek.has_top_level_order_by(item["sql"])
                        )
                        rec.update(
                            ex=cmp["ex"], ex_permuted=cmp["ex_permuted"],
                            gold_rows=cmp["gold_rows"] if cmp["gold_rows"] is not None else "",
                            pred_rows=cmp["pred_rows"] if cmp["pred_rows"] is not None else "",
                            exec_error=pred_err or gold_err,
                        )
                elif sql and static_schema is not None:
                    from schema_check import check

                    probs = check(sql, static_schema)
                    rec["valid"], rec["plan_error"] = int(not probs), "; ".join(probs)
                elif not sql:
                    rec["valid"] = 0

                writer.writerow(rec)
                fh.flush()

                elapsed = time.perf_counter() - t_start
                eta = (total - n_done) * elapsed / max(n_done, 1) / 60
                msg = (f"  {n_done}/{total}  {model} {condition} k={k} fold={fi} "
                       f"{item['id']}  eta {eta:.1f} min")
                if sys.stderr.isatty():
                    print(msg + "      ", end="\r", file=sys.stderr)
                elif n_done % 25 == 0 or n_done == total:
                    print(msg, file=sys.stderr)       # redirected to a log: one line per 25

    fh.close()
    if db is not None:
        db.close()
    print(f"\nwrote {out_path}\nnow run:  python report_cv.py --results {a.out}\n",
          file=sys.stderr)


if __name__ == "__main__":
    main()
