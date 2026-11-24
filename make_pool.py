#!/usr/bin/env python3
"""
make_pool.py -- build and validate the evaluation pool.

    python make_pool.py                                   # build pool.json, static checks
    python make_pool.py --dsn "postgresql://ro@localhost/arkiv"   # + execute every gold query

Reads the golden question/SQL pairs (examples.json), tags each item with a
difficulty stratum, the tables its gold query touches, and a duplicate-group id,
then checks the gold SQL. Writes pool.json and pool_report.csv.

Why validate the gold set at all: a gold query that fails, or that returns zero
rows, silently breaks execution accuracy. A wrong prediction that also returns
zero rows is scored CORRECT against an empty gold. Every item flagged `empty` or
`error` below must be fixed or dropped before you run the evaluation.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path

import evalkit as ek


def build(sources: list[Path], dup_threshold: float = 0.80) -> list[dict]:
    items: list[dict] = []
    seen: set[str] = set()
    for src in sources:
        if not src.exists():
            print(f"  skipped (missing): {src.name}", file=sys.stderr)
            continue
        raw = json.loads(src.read_text(encoding="utf-8"))
        for rec in raw:
            q, s = rec.get("question", "").strip(), rec.get("sql", "").strip()
            if not q or not s:
                continue
            key = ek.normalise_sql(s) + "|" + q.lower()
            if key in seen:
                continue
            seen.add(key)
            items.append({"question": q, "sql": s, "source": src.name})
    known = ek.schema_table_names()
    for i, it in enumerate(items):
        it["id"] = f"q{i:03d}"
        it["difficulty"] = ek.tag_difficulty(it["sql"])
        it["tables"] = sorted(ek.sql_tables(it["sql"], known))
        it["ordered"] = ek.has_top_level_order_by(it["sql"])
    groups = ek.duplicate_groups([it["question"] for it in items], threshold=dup_threshold)
    for it, g in zip(items, groups):
        it["group"] = int(g)
    return items


def static_problems(item: dict) -> tuple[list[str], list[str]]:
    """Checks that need no database.

    Returns (hard, soft). Hard problems make an item unusable. Soft notes come
    from schema_check.py, which flags casts (`::numeric`), `NULLS FIRST` and the
    `FROM` inside `EXTRACT(YEAR FROM col)` as unknown identifiers; those are
    false positives, so they are reported but do not condemn an item.
    """
    hard: list[str] = []
    soft: list[str] = []
    if not item["tables"]:
        hard.append("no known table referenced -- gold query uses a table that is not in the schema")
    try:
        import sqlglot

        sqlglot.parse_one(item["sql"], dialect="postgres")
    except ImportError:
        pass
    except Exception as e:
        hard.append(f"does not parse as PostgreSQL: {str(e).splitlines()[0]}")
    try:
        from schema_check import check, load_schema

        soft += check(item["sql"], load_schema())
    except Exception as e:
        soft.append(f"schema_check unavailable: {type(e).__name__}")
    return hard, soft


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sources", nargs="+", default=["examples.json"],
                    help="files of golden question/sql pairs")
    ap.add_argument("--out", default="pool.json")
    ap.add_argument("--report", default="pool_report.csv")
    ap.add_argument("--dsn", default="", help="execute every gold query (reads data)")
    ap.add_argument("--limit", type=int, default=10000)
    ap.add_argument("--dup-threshold", type=float, default=0.80)
    a = ap.parse_args()

    here = ek.PROJECT_DIR
    items = build([here / s for s in a.sources], dup_threshold=a.dup_threshold)
    if not items:
        sys.exit("no question/SQL pairs found")

    db = ek.DB(a.dsn) if a.dsn else None
    rows = []
    for it in items:
        hard, soft = static_problems(it)
        status, n_rows, secs = "ok", "", ""
        if db is not None:
            import time

            t0 = time.perf_counter()
            res, err, trunc = db.fetch(it["sql"], a.limit)
            secs = round(time.perf_counter() - t0, 2)
            if res is None:
                status = "error"
                hard = hard + [err]
            elif len(res) == 0:
                status = "empty"
                hard = hard + ["gold returns 0 rows: any wrong-but-empty prediction scores as correct"]
            else:
                n_rows = len(res)
                if trunc:
                    hard = hard + [f"gold returns more than {a.limit} rows (truncated)"]
            it["gold_rows"] = n_rows if n_rows != "" else 0
        if status == "ok" and hard:
            status = "broken"
        it["status"] = status
        rows.append(
            {
                "id": it["id"], "source": it["source"], "difficulty": it["difficulty"],
                "group": it["group"], "ordered": int(it["ordered"]),
                "tables": " ".join(it["tables"]), "status": status,
                "gold_rows": n_rows, "seconds": secs,
                "problems": " | ".join(hard), "schema_check_notes": " | ".join(soft),
                "question": it["question"],
            }
        )
    if db is not None:
        db.close()

    ek.save_pool(items, here / a.out)
    with (here / a.report).open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    # ---- summary ---------------------------------------------------------
    strata = Counter(it["difficulty"] for it in items)
    status = Counter(it["status"] for it in items)
    n_groups = len({it["group"] for it in items})
    dupes = [g for g, c in Counter(it["group"] for it in items).items() if c > 1]

    print(f"\npool: {len(items)} items -> {a.out}")
    print("  difficulty:", ", ".join(f"{k}={v}" for k, v in sorted(strata.items())))
    print("  status:    ", ", ".join(f"{k}={v}" for k, v in sorted(status.items())))
    print(f"  duplicate groups: {n_groups} groups for {len(items)} items "
          f"({len(dupes)} group(s) hold near-duplicates, cosine >= {a.dup_threshold})")
    if not a.dsn:
        print("\n  no --dsn given: gold queries were NOT executed. Empty-gold items, which"
              "\n  silently inflate execution accuracy, cannot be detected without it.")
    # The pairs just below the grouping threshold are the ones worth eyeballing:
    # a leaked near-duplicate is the most common way a CV score gets inflated.
    qs = [it["question"] for it in items]
    tf = ek.Tfidf(qs)
    sim = tf.matrix @ tf.matrix.T
    pairs = sorted(
        ((float(sim[i, j]), i, j) for i in range(len(qs)) for j in range(i + 1, len(qs))),
        reverse=True,
    )[:5]
    print("  most similar question pairs (check these are genuinely different questions):")
    for s_, i, j in pairs:
        print(f"    {s_:.2f}  {items[i]['id']} {qs[i][:44]}")
        print(f"          {items[j]['id']} {qs[j][:44]}")

    bad = [r for r in rows if r["status"] in ("error", "empty", "broken")]
    if bad:
        print(f"\n  {len(bad)} item(s) must be fixed or dropped before evaluation:")
        for r in bad[:20]:
            print(f"    {r['id']} [{r['status']}] {r['question'][:60]}")
            print(f"           {r['problems'][:130]}")
    noisy = [r for r in rows if r["schema_check_notes"] and r["status"] == "ok"]
    if noisy:
        print(f"\n  {len(noisy)} item(s) carry schema_check notes (usually false positives on"
              f"\n  casts, NULLS FIRST and EXTRACT(... FROM ...)); see pool_report.csv.")
    n_eff = len(items) - len(bad)
    lo, hi = ek.wilson_ci(int(0.7 * n_eff), n_eff) if n_eff else (0, 0)
    print(f"\n  with {n_eff} usable items a 70 % score carries a 95 % CI of "
          f"[{lo:.0%}, {hi:.0%}] -- width {hi - lo:.0%}.")
    print(f"  wrote {a.report}\n")


if __name__ == "__main__":
    main()
