#!/usr/bin/env python3
"""
evaluate.py -- measure NL2SQL quality per (model, k) on a held-out test set.

    python evaluate.py --models qwen2.5-coder:7b-instruct-q4_K_M qwen3:8b --k 0 5
    python evaluate.py --models nl2sql-qwen --k 5 --execute   # adds execution accuracy

Validity is checked in one of two ways, in order of strength:
  --dsn given : EXPLAIN against PostgreSQL. Validates tables, columns and types
                without executing the plan, so no patient row is read.
  no --dsn    : static check against the schema FILE (schema_check.py). No database
                needed. Catches invented tables and columns; cannot catch type errors.
--execute additionally runs gold and predicted queries and compares result sets.

Writes results.csv (one row per model x k x question) and prints a summary.
"""
import argparse, csv, json, math, os, re, sys, time
from pathlib import Path

from nl2sql import build_prompt, clean, gen_ollama
from schema_check import load_schema, check

HERE = Path(__file__).parent


def connect(dsn: str):
    try:
        import psycopg                                   # psycopg 3
        conn = psycopg.connect(dsn, autocommit=False)
    except ImportError:
        import psycopg2                                  # psycopg 2 fallback
        conn = psycopg2.connect(dsn)
    with conn.cursor() as cur:                           # belt and braces: no writes, no runaway scans
        cur.execute("SET default_transaction_read_only = on")
        cur.execute("SET statement_timeout = '30s'")
    conn.commit()
    return conn


def explain_ok(conn, sql: str):
    """True if PostgreSQL can plan the query. Catches invented tables/columns and
    type errors. EXPLAIN without ANALYZE does not execute, so no data is touched."""
    try:
        with conn.cursor() as cur:
            cur.execute("EXPLAIN " + sql)
            cur.fetchall()
        conn.rollback()
        return True, ""
    except Exception as e:
        conn.rollback()
        return False, str(e).strip().splitlines()[0]


def fetch(conn, sql: str, limit: int = 10000):
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            rows = cur.fetchmany(limit)
        conn.rollback()
        return rows, ""
    except Exception as e:
        conn.rollback()
        return None, str(e).strip().splitlines()[0]


def same_result(gold, pred, ordered: bool) -> bool:
    """Result-set equality. Order matters only when the gold query asks for an order."""
    if gold is None or pred is None:
        return False
    g = [tuple(str(v) for v in r) for r in gold]
    p = [tuple(str(v) for v in r) for r in pred]
    if len(g) != len(p):
        return False
    return g == p if ordered else sorted(g) == sorted(p)


def normalise(sql: str) -> str:
    try:
        import sqlglot
        return sqlglot.parse_one(sql, dialect="postgres").sql(dialect="postgres", normalize=True)
    except Exception:
        return re.sub(r"\s+", " ", sql.strip().lower())


def mcnemar(b: int, c: int) -> float:
    """Exact two-sided McNemar p-value for paired binary outcomes.
    b = A right & B wrong, c = A wrong & B right. Ties carry no information."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return min(1.0, 2 * tail)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", required=True)
    ap.add_argument("--k", nargs="+", type=int, default=[5])
    ap.add_argument("--testset", default="testset.json")
    ap.add_argument("--execute", action="store_true", help="also compare result sets (reads data)")
    ap.add_argument("--dsn", default=os.environ.get("NL2SQL_DSN", ""),
                    help="e.g. postgresql://readonly@localhost/mydb (or set NL2SQL_DSN)")
    ap.add_argument("--unload", action="store_true", help="free each model before the next loads")
    a = ap.parse_args()

    cases = json.loads((HERE / a.testset).read_text())
    conn = connect(a.dsn) if a.dsn else None
    schema = None if conn else load_schema()        # static fallback when no database
    if a.execute and conn is None:
        sys.exit("--execute needs --dsn or NL2SQL_DSN")

    rows = []
    for model in a.models:
        for k in a.k:
            for case in cases:
                prompt = build_prompt(case["question"], k)
                t0 = time.perf_counter()
                try:
                    sql = clean(gen_ollama(prompt, model, keep_alive="0s" if a.unload else None))
                    err = ""
                except SystemExit as e:                  # refused: not a read-only SELECT
                    sql, err = "", str(e).splitlines()[0]
                except Exception as e:
                    sql, err = "", f"{type(e).__name__}: {e}"
                secs = time.perf_counter() - t0

                rec = {"model": model, "k": k, "question": case["question"], "sql": sql,
                       "seconds": round(secs, 2), "gen_error": err,
                       "valid": "", "plan_error": "", "exec_match": "",
                       "exact_match": int(bool(sql) and normalise(sql) == normalise(case["sql"]))}

                if sql and conn is None:
                    probs = check(sql, schema)
                    rec["valid"], rec["plan_error"] = int(not probs), "; ".join(probs)
                elif sql:
                    ok, perr = explain_ok(conn, sql)
                    rec["valid"], rec["plan_error"] = int(ok), perr
                    if a.execute and ok:
                        ordered = bool(re.search(r"(?i)\border\s+by\b", case["sql"]))
                        gold, _ = fetch(conn, case["sql"])
                        pred, _ = fetch(conn, sql)
                        rec["exec_match"] = int(same_result(gold, pred, ordered))
                rows.append(rec)
                print(f"  {model} k={k}: {len(rows)}/{len(a.models) * len(a.k) * len(cases)}",
                      end="\r", file=sys.stderr)

    out = HERE / "results.csv"
    with out.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader(); w.writerows(rows)

    # --- summary ---------------------------------------------------------
    metric = "exec_match" if a.execute else "valid"
    how = "execution accuracy" if a.execute else ("EXPLAIN" if conn else "schema file")
    print(f"\n{len(cases)} questions, scoring on '{metric}' ({how})\n")
    print(f"{'model':<40} {'k':>3} {'score':>7} {'exact':>7} {'med s':>7}")
    configs = {}
    for model in a.models:
        for k in a.k:
            sub = [r for r in rows if r["model"] == model and r["k"] == k]
            hits = [1 if r[metric] == 1 else 0 for r in sub]
            configs[(model, k)] = hits
            secs = sorted(r["seconds"] for r in sub)
            exact = sum(r["exact_match"] for r in sub) / len(sub)
            print(f"{model:<40} {k:>3} {sum(hits) / len(sub):>6.1%} {exact:>6.1%} "
                  f"{secs[len(secs) // 2]:>7.1f}")

    keys = list(configs)
    if len(keys) > 1:
        print("\nPaired comparisons (exact McNemar):")
        for i in range(len(keys)):
            for j in range(i + 1, len(keys)):
                x, y = configs[keys[i]], configs[keys[j]]
                b = sum(1 for p, q in zip(x, y) if p and not q)
                c = sum(1 for p, q in zip(x, y) if q and not p)
                print(f"  {keys[i]} vs {keys[j]}: +{b}/-{c}  p = {mcnemar(b, c):.3f}")

    print(f"\nwrote {out}")


if __name__ == "__main__":
    main()
