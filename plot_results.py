#!/usr/bin/env python3
"""
plot_results.py -- figures from simple_results.csv, and from review.csv once labelled.

    python plot_results.py
    python plot_results.py --results simple_results_other.csv --review review_other.csv

Writes, next to the results file:
    fig_scores.png    mean automatic score per metric, for each k (and each model)
    fig_items.png     per-question scores at each k, grouped by query shape
    fig_correct.png   share judged correct per k with a 95 % Wilson interval;
                      only once review.csv has 0/1 labels in `correct`

The automatic scores measure similarity to the gold query, not correctness.
fig_correct.png is the result to report; the other two show where to look.
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

import matplotlib as mpl
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

import evalkit as ek

METRICS = [
    ("valid", "valid SQL"),
    ("table_f1", "tables"),
    ("column_f1", "columns"),
    ("literal_f1", "values (codes, dates, words)"),
    ("function_f1", "functions"),
    ("clause_match", "clauses"),
    ("exact_match", "identical to gold"),
]

SHAPES = [
    ("icd", "ICD codes"),
    ("icd+text", "ICD + diagnosis text"),
    ("window+ocr", "code, dates + documents"),
    ("ocr-only", "documents only"),
    ("union", "diagnoses or documents"),
]

BASE, SMALL, TICK = 9, 8, 7          # three font sizes, mapped to role


def style() -> None:
    mpl.rcParams.update({
        "savefig.dpi": 300, "savefig.bbox": "tight", "font.size": BASE,
        "axes.titlesize": BASE, "axes.labelsize": BASE, "legend.fontsize": SMALL,
        "xtick.labelsize": TICK, "ytick.labelsize": TICK,
        "axes.titlelocation": "left", "axes.titlepad": 8, "legend.frameon": False,
        "axes.spines.top": False, "axes.spines.right": False,
        "xtick.direction": "out", "ytick.direction": "out",
    })


def gold_shape(sql: str) -> str:
    s = sql.strip()
    if s.upper().startswith("WITH"):
        return "union"
    if re.search(r"(?i)\bexists\b", s):
        return "window+ocr"
    if re.match(r"(?i)select\s+o\.person_id", s):
        return "ocr-only"
    return "icd+text" if re.search(r"(?i)d\.icd\s+is\s+null", s) else "icd"


def short_label(question: str, width: int = 26) -> str:
    q = re.sub(r"^Pasienter (med|der skannede dokumenter nevner)\s+", "", question.strip())
    q = re.split(r" \(| i journaler|, der|,", q)[0]
    q = q[0].upper() + q[1:] if q else q
    return q if len(q) <= width else q[: width - 1].rstrip() + "…"


def config_order(df: pd.DataFrame) -> list[tuple[str, int]]:
    return sorted({(m, int(k)) for m, k in zip(df["model"], df["k"])})


def config_label(model: str, k: int, many_models: bool, secs: float | None = None) -> str:
    head = f"{model}\n" if many_models else ""
    tail = f"\nmedian {secs:.1f} s" if secs is not None and secs == secs else ""
    return f"{head}k = {k}{tail}"


def cell_text(ax, value: float, x: int, y: int) -> None:
    ax.text(x, y, f"{value:.2f}", ha="center", va="center", fontsize=TICK,
            color="white" if value >= 0.6 else "#222222")


def fig_scores(df: pd.DataFrame, out: Path) -> None:
    configs = config_order(df)
    many = len({m for m, _ in configs}) > 1
    mat = np.zeros((len(METRICS), len(configs)))
    labels = []
    for j, (m, k) in enumerate(configs):
        sub = df[(df["model"] == m) & (df["k"] == k)]
        for i, (col, _) in enumerate(METRICS):
            mat[i, j] = pd.to_numeric(sub[col], errors="coerce").fillna(0).mean()
        fresh = sub.loc[sub["cached"] == 0, "seconds"]
        secs = (fresh if len(fresh) else sub["seconds"]).median()
        labels.append(config_label(m, k, many, secs))
    n = df.groupby(["model", "k"]).size().max()

    fig, ax = plt.subplots(figsize=(1.35 * len(configs) + 3.2, 3.6))
    im = ax.imshow(mat, cmap="Blues", vmin=0, vmax=1, aspect="auto")
    for i in range(mat.shape[0]):
        for j in range(mat.shape[1]):
            cell_text(ax, mat[i, j], j, i)
    ax.set_xticks(range(len(configs)), labels)
    ax.set_yticks(range(len(METRICS)), [lbl for _, lbl in METRICS])
    ax.tick_params(length=0)
    for side in ("left", "bottom"):
        ax.spines[side].set_visible(False)
    ax.xaxis.tick_top()
    cb = fig.colorbar(im, ax=ax, fraction=0.05, pad=0.03)
    cb.set_label("mean score (0 to 1, higher = better)", fontsize=SMALL)
    cb.ax.tick_params(labelsize=TICK)
    ax.set_title(f"Similarity to the gold query by number of examples (k), "
                 f"n = {n} questions", pad=30)
    fig.savefig(out)
    plt.close(fig)


def fig_items(df: pd.DataFrame, out: Path) -> None:
    configs = config_order(df)
    many = len({m for m, _ in configs}) > 1
    items = (df.drop_duplicates("item_id")[["item_id", "question", "gold_sql"]]
               .assign(shape=lambda d: d["gold_sql"].map(gold_shape)))
    rank = {s: i for i, (s, _) in enumerate(SHAPES)}
    items = items.sort_values(["shape", "item_id"], key=lambda c: c.map(rank) if c.name == "shape" else c)
    rows = items["item_id"].tolist()
    ylabels = [f"{i}  {short_label(q)}" for i, q in zip(items["item_id"], items["question"])]

    panels = [("literal_f1", "Values: codes, dates, search words"),
              ("clause_match", "Clauses reproduced exactly")]
    fig, axes = plt.subplots(1, 2, figsize=(2.0 + 1.6 * len(configs) * 2, 0.27 * len(rows) + 1.8),
                             sharey=True, gridspec_kw={"wspace": 0.08})
    for ax, (col, title) in zip(axes, panels):
        mat = np.full((len(rows), len(configs)), np.nan)
        bad = np.zeros_like(mat, dtype=bool)
        for j, (m, k) in enumerate(configs):
            sub = df[(df["model"] == m) & (df["k"] == k)].set_index("item_id")
            for i, it in enumerate(rows):
                if it in sub.index:
                    r = sub.loc[it]
                    mat[i, j] = float(pd.to_numeric(r[col], errors="coerce") or 0)
                    bad[i, j] = str(r["valid"]) == "0" or bool(str(r.get("gen_error", "")).strip()
                                                                and str(r["gen_error"]) != "nan")
        ax.imshow(np.nan_to_num(mat), cmap="Blues", vmin=0, vmax=1, aspect="auto")
        for i in range(len(rows)):
            for j in range(len(configs)):
                if mat[i, j] == mat[i, j]:
                    cell_text(ax, mat[i, j], j, i)
                if bad[i, j]:
                    ax.plot(j + 0.38, i - 0.3, marker="o", ms=3.2, color="#222222",
                            mec="white", mew=0.6)
        ax.set_xticks(range(len(configs)), [config_label(m, k, many) for m, k in configs])
        ax.xaxis.tick_top()
        ax.tick_params(length=0)
        for side in ("left", "bottom"):
            ax.spines[side].set_visible(False)
        ax.set_title(title, pad=24)
        shapes = items["shape"].tolist()
        for i in range(1, len(rows)):
            if shapes[i] != shapes[i - 1]:
                ax.axhline(i - 0.5, color="white", lw=2.5)
    axes[0].set_yticks(range(len(rows)), ylabels)

    names = dict(SHAPES)
    shapes = items["shape"].tolist()
    start = 0
    for i in range(1, len(rows) + 1):
        if i == len(rows) or shapes[i] != shapes[start]:
            axes[1].text(len(configs) - 0.5 + 0.15, (start + i - 1) / 2, names[shapes[start]],
                         va="center", ha="left", fontsize=SMALL, color="#444444")
            start = i
    if any(True for _ in [1]):
        axes[1].plot([], [], marker="o", ms=3.2, ls="", color="#222222", label="query fails schema check")
        axes[1].legend(loc="upper left", bbox_to_anchor=(1.0, 1.0 + 1.2 / len(rows)),
                       handletextpad=0.3, borderaxespad=0)
    fig.suptitle("Per question: where the generated query differs from the gold "
                 "(1 = same as gold, higher = better)", x=0.02, ha="left",
                 fontsize=BASE, y=1.0)
    fig.savefig(out)
    plt.close(fig)


def fig_correct(review: pd.DataFrame, out: Path) -> bool:
    lab = review[review["correct"].astype(str).str.strip().isin(["0", "1"])].copy()
    if lab.empty:
        return False
    lab["correct"] = lab["correct"].astype(str).str.strip().astype(int)
    lab["k"] = lab["k"].astype(int)
    configs = config_order(lab)
    many = len({m for m, _ in configs}) > 1
    hits = [int(lab[(lab["model"] == m) & (lab["k"] == k)]["correct"].sum()) for m, k in configs]
    ns = [int(((lab["model"] == m) & (lab["k"] == k)).sum()) for m, k in configs]
    rate = np.array([h / n for h, n in zip(hits, ns)])
    ci = np.array([ek.wilson_ci(h, n) for h, n in zip(hits, ns)])

    fig, ax = plt.subplots(figsize=(1.2 * len(configs) + 2.2, 3.4))
    xs = np.arange(len(configs))
    yerr = np.clip([rate - ci[:, 0], ci[:, 1] - rate], 0, None)
    ax.errorbar(xs, rate, yerr=yerr, fmt="none",
                ecolor="#444444", elinewidth=1.1, capsize=3, zorder=2)
    ax.scatter(xs, rate, s=55, color="#1f6fb4", zorder=3)
    for x, r, h, n in zip(xs, rate, hits, ns):
        ax.text(x + 0.09, r, f"{h}/{n}", va="center", ha="left", fontsize=SMALL)
    ax.set_xticks(xs, [config_label(m, k, many) for m, k in configs])
    ax.set_ylim(0, 1.02)
    ax.set_xlim(-0.5, len(configs) - 0.3)
    ax.set_ylabel("share judged correct")
    unl = len(review) - len(lab)
    note = f"; {unl} rows still unlabelled" if unl else ""
    ax.set_title(f"Judged correct by number of examples (k)\n"
                 f"bars are 95 % Wilson intervals, n = {max(ns)} questions{note}")
    fig.savefig(out)
    plt.close(fig)
    return True


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default="simple_results.csv")
    ap.add_argument("--review", default="review.csv")
    a = ap.parse_args()

    here = ek.PROJECT_DIR
    res_path = here / a.results
    df = pd.read_csv(res_path)
    df["k"] = df["k"].astype(int)
    style()
    out_dir = res_path.parent
    fig_scores(df, out_dir / "fig_scores.png")
    fig_items(df, out_dir / "fig_items.png")
    written = ["fig_scores.png", "fig_items.png"]

    rev_path = here / a.review
    if rev_path.exists():
        if fig_correct(pd.read_csv(rev_path, dtype={"correct": str}), out_dir / "fig_correct.png"):
            written.append("fig_correct.png")
        else:
            print(f"{a.review} has no 0/1 labels yet, so fig_correct.png was not drawn.")
    print("wrote " + ", ".join(written))


if __name__ == "__main__":
    main()
