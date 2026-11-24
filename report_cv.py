#!/usr/bin/env python3
"""
report_cv.py -- turn cv_results.csv into the numbers and the figure for the report.

    python report_cv.py
    python report_cv.py --baseline "nl2sql-qwen|none|0" --metric ex

Produces
    summary.csv         one row per configuration: score, 95 % Wilson CI, validity,
                        latency, retrieval quality
    by_difficulty.csv   the same score split by difficulty stratum
    comparisons.csv     every configuration against the baseline: exact McNemar on
                        the paired outcomes, plus a bootstrap CI for the difference
    errors_to_label.csv every failed prediction, with an empty `error_category`
                        column to fill in by hand -- the error taxonomy
    fig_accuracy.png    accuracy by configuration and by difficulty

A single accuracy number is not a result. What carries the report is the
comparison against `none` (does few-shot help?) and against `random` (does
RETRIEVAL help, or only few-shot formatting?), each with an interval.
"""
from __future__ import annotations

import argparse
import math
from pathlib import Path

import matplotlib as mpl
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

import evalkit as ek

CATEGORIES = [
    "hallucinated_table_or_column", "wrong_join", "wrong_aggregation_or_grouping",
    "wrong_filter_value", "wrong_icd_mapping", "syntax_or_dialect",
    "correct_but_scored_wrong", "ambiguous_question",
]


def style() -> None:
    """Three font sizes mapped to role, outward ticks, no top/right spines."""
    mpl.rcParams.update({
        "figure.dpi": 110, "savefig.dpi": 300, "savefig.bbox": "tight",
        "font.size": 10, "axes.titlesize": 10, "axes.labelsize": 10,
        "legend.fontsize": 9, "xtick.labelsize": 8, "ytick.labelsize": 8,
        "axes.spines.top": False, "axes.spines.right": False,
        "axes.titlelocation": "left", "axes.titlepad": 8,
        "xtick.direction": "out", "ytick.direction": "out",
        "legend.frameon": False, "axes.grid": False,
    })


def config_label(model: str, condition: str, k: int) -> str:
    return f"{condition} k={k}" if condition != "none" else "none (zero-shot)"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default="cv_results.csv")
    ap.add_argument("--metric", default="auto", choices=["auto", "ex", "valid"],
                    help="auto: execution accuracy if present, else validity")
    ap.add_argument("--baseline", default="", help='"model|condition|k"; default: the none condition')
    ap.add_argument("--boot", type=int, default=10000)
    a = ap.parse_args()

    here = ek.PROJECT_DIR
    df = pd.read_csv(here / a.results)
    if df.empty:
        raise SystemExit("no rows in results file")

    metric = a.metric
    if metric == "auto":
        metric = "ex" if df.get("ex", pd.Series(dtype=float)).notna().any() else "valid"
    df[metric] = pd.to_numeric(df[metric], errors="coerce").fillna(0).astype(int)
    df["valid"] = pd.to_numeric(df["valid"], errors="coerce").fillna(0).astype(int)
    df["retr_recall"] = pd.to_numeric(df["retr_recall"], errors="coerce")
    metric_name = "execution accuracy" if metric == "ex" else "validity (EXPLAIN / schema check)"

    df["config"] = [config_label(m, c, k) for m, c, k in zip(df["model"], df["condition"], df["k"])]
    df["cfg_key"] = df["model"] + "|" + df["condition"] + "|" + df["k"].astype(str)

    # ---- summary ---------------------------------------------------------
    rows = []
    for (model, cond, k), g in df.groupby(["model", "condition", "k"], sort=False):
        n, hits = len(g), int(g[metric].sum())
        lo, hi = ek.wilson_ci(hits, n)
        rows.append({
            "model": model, "condition": cond, "k": k, "n": n,
            "score": hits / n, "ci_lo": lo, "ci_hi": hi,
            "valid_rate": g["valid"].mean(),
            "exact_match_rate": pd.to_numeric(g["exact_match"], errors="coerce").fillna(0).mean(),
            "median_seconds": g.loc[g["cached"] == 0, "seconds"].median()
                              if (g["cached"] == 0).any() else g["seconds"].median(),
            "retr_recall": g["retr_recall"].mean(),
            "retr_hit_rate": pd.to_numeric(g["retr_hit"], errors="coerce").fillna(0).mean(),
            "gen_errors": int((g["gen_error"].astype(str).str.len() > 0).sum()),
        })
    summary = pd.DataFrame(rows).sort_values(["model", "condition", "k"]).reset_index(drop=True)
    summary.to_csv(here / "summary.csv", index=False)

    # ---- per difficulty --------------------------------------------------
    bydiff = (df.groupby(["model", "condition", "k", "difficulty"])[metric]
                .agg(["size", "sum", "mean"]).reset_index()
                .rename(columns={"size": "n", "sum": "hits", "mean": "score"}))
    bydiff[["ci_lo", "ci_hi"]] = [ek.wilson_ci(int(h), int(n)) for h, n in zip(bydiff["hits"], bydiff["n"])]
    bydiff.to_csv(here / "by_difficulty.csv", index=False)

    # ---- paired comparisons against the baseline -------------------------
    keys = list(dict.fromkeys(df["cfg_key"]))
    base = a.baseline
    if not base:
        none_keys = [k for k in keys if k.split("|")[1] == "none"]
        base = none_keys[0] if none_keys else keys[0]
    if base not in keys:
        raise SystemExit(f"baseline {base!r} not among configurations: {keys}")

    pivot = df.pivot_table(index="item_id", columns="cfg_key", values=metric, aggfunc="first")
    comps = []
    for key in keys:
        if key == base:
            continue
        pair = pivot[[key, base]].dropna()
        x, y = pair[key].astype(int).tolist(), pair[base].astype(int).tolist()
        b = sum(1 for p, q in zip(x, y) if p and not q)
        c = sum(1 for p, q in zip(x, y) if q and not p)
        diff, lo, hi = ek.bootstrap_paired_diff(x, y, n_boot=a.boot)
        comps.append({
            "config": key, "baseline": base, "n_paired": len(pair),
            "config_only_correct": b, "baseline_only_correct": c,
            "diff": diff, "diff_ci_lo": lo, "diff_ci_hi": hi,
            "mcnemar_p": ek.mcnemar_exact(b, c),
        })
    comparisons = pd.DataFrame(comps)
    comparisons.to_csv(here / "comparisons.csv", index=False)

    # ---- error taxonomy worksheet ---------------------------------------
    errs = df[df[metric] == 0].copy()
    errs["error_category"] = ""
    errs["note"] = ""
    cols = ["item_id", "model", "condition", "k", "difficulty", "question",
            "gold_sql", "pred_sql", "gen_error", "plan_error", "exec_error",
            "gold_rows", "pred_rows", "error_category", "note"]
    errs[[c for c in cols if c in errs.columns]].to_csv(here / "errors_to_label.csv", index=False)

    # ---- figure ----------------------------------------------------------
    style()
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10, 4.1), width_ratios=[1.15, 1])

    s = summary.copy()
    s["label"] = [config_label(m, c, k) for m, c, k in zip(s["model"], s["condition"], s["k"])]
    order = {"none": 0, "random": 1, "tfidf": 2, "oracle": 3}
    s = s.sort_values(["model", "condition", "k"], key=lambda col: col.map(order) if col.name == "condition" else col)
    colors = {"none": "#8c8c8c", "random": "#b3a369", "tfidf": "#1f6fb4", "oracle": "#6a4c93"}
    xs = np.arange(len(s))
    err = np.clip(np.vstack([s["score"] - s["ci_lo"], s["ci_hi"] - s["score"]]), 0, None)
    ax1.errorbar(xs, s["score"], yerr=err, fmt="none", ecolor="#444444", elinewidth=1.1, capsize=3, zorder=2)
    ax1.scatter(xs, s["score"], s=58, zorder=3,
                color=[colors.get(c, "#1f6fb4") for c in s["condition"]])
    for x, v in zip(xs, s["score"]):
        ax1.vlines(x, 0, v, color="#cccccc", lw=1, zorder=1)
    ax1.set_xticks(xs)
    ax1.set_xticklabels(s["label"], rotation=30, ha="right")
    ax1.set_ylabel(metric_name)
    ax1.set_ylim(0, 1)
    ax1.set_title(f"Retrieval vs. random examples vs. zero-shot\nn = {int(s['n'].iloc[0])} items, "
                  f"bars are 95 % Wilson intervals")
    ax1.margins(x=0.06)

    best = s.loc[s["score"].idxmax()]
    base_model, base_cond, base_k = base.split("|")
    sel = bydiff[
        ((bydiff["condition"] == best["condition"]) & (bydiff["k"] == best["k"]) & (bydiff["model"] == best["model"]))
        | ((bydiff["condition"] == base_cond) & (bydiff["k"].astype(str) == base_k) & (bydiff["model"] == base_model))
    ].copy()
    strata = [d for d in ["single", "join", "agg", "hard"] if d in set(sel["difficulty"])]
    width = 0.36
    n_by_stratum = {}
    for i, (key, g) in enumerate(sel.groupby(["condition", "k"], sort=False)):
        vals = [g.loc[g["difficulty"] == d, "score"].mean() if d in set(g["difficulty"]) else np.nan
                for d in strata]
        for d in strata:
            n_by_stratum[d] = int(g.loc[g["difficulty"] == d, "n"].sum()) if d in set(g["difficulty"]) else 0
        pos = np.arange(len(strata)) + (i - 0.5) * width
        ax2.bar(pos, [0 if v != v else v for v in vals], width,
                color=colors.get(key[0], "#1f6fb4"),
                label=config_label(best["model"], key[0], key[1]))
        for p, v in zip(pos, vals):
            if v == 0 or v != v:                      # a zero bar must still be visible
                ax2.plot([p], [0.008], marker="_", color="#444444", ms=9)
    ax2.set_xticks(np.arange(len(strata)))
    ax2.set_xticklabels([f"{d}\n(n={n_by_stratum.get(d, 0)})" for d in strata])
    ax2.set_ylim(0, 1)
    ax2.set_ylabel(metric_name)
    ax2.set_title("Where the failures are")
    ax2.legend(loc="upper right", bbox_to_anchor=(1.0, 1.0))

    fig.tight_layout()
    fig.savefig(here / "fig_accuracy.png")

    # ---- console ---------------------------------------------------------
    pd.set_option("display.width", 160)
    print(f"\nscoring on '{metric}' ({metric_name}); {df['item_id'].nunique()} pool items\n")
    show = summary.assign(
        score=lambda d: d["score"].map("{:.1%}".format),
        ci=lambda d: [f"[{lo:.0%}, {hi:.0%}]" for lo, hi in zip(d["ci_lo"], d["ci_hi"])],
        valid=lambda d: d["valid_rate"].map("{:.0%}".format),
        recall=lambda d: d["retr_recall"].map(lambda v: "-" if v != v else f"{v:.2f}"),
        med_s=lambda d: d["median_seconds"].map(lambda v: "-" if v != v else f"{v:.1f}"),
    )[["model", "condition", "k", "n", "score", "ci", "valid", "recall", "med_s"]]
    print(show.to_string(index=False))

    if not comparisons.empty:
        print(f"\npaired against baseline {base}:")
        for _, r in comparisons.iterrows():
            stars = "*" if r["mcnemar_p"] < 0.05 else " "
            print(f"  {r['config']:<34} diff {r['diff']:+.1%} "
                  f"[{r['diff_ci_lo']:+.1%}, {r['diff_ci_hi']:+.1%}]  "
                  f"+{int(r['config_only_correct'])}/-{int(r['baseline_only_correct'])}  "
                  f"p = {r['mcnemar_p']:.3f}{stars}")

    n_items = df["item_id"].nunique()
    _, hi = ek.wilson_ci(int(0.7 * n_items), n_items)
    lo, _ = ek.wilson_ci(int(0.7 * n_items), n_items)
    print(f"\nresolution: at n = {n_items}, a 70 % score has a 95 % CI of "
          f"[{lo:.0%}, {hi:.0%}]. Differences smaller than roughly "
          f"{(hi - lo) / 2:.0%} are not resolvable -- say so in the report rather "
          f"than ranking configurations by a hair.")
    print(f"\nlabel the {len(errs)} failures in errors_to_label.csv using:\n  "
          + ", ".join(CATEGORIES))
    print("\nwrote summary.csv, by_difficulty.csv, comparisons.csv, "
          "errors_to_label.csv, fig_accuracy.png\n")


if __name__ == "__main__":
    main()
