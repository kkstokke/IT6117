#!/usr/bin/env python3
"""
plot_similarity.py -- one figure: mean similarity to the gold query, per k.

    python plot_similarity.py
    python plot_similarity.py --results simple_results_other.csv --out fig_similarity_other.png

Reads the results file written by simple_eval.py and draws a heatmap with one
row per similarity metric and one column per k (one column per model and k when
the file holds several models). Each cell is the mean over the test questions.

The scores measure similarity to the gold query, not correctness.
"""
import argparse
from pathlib import Path

import matplotlib.pyplot as plt
import pandas as pd

METRICS = [
    ("valid", "valid SQL"),
    ("table_f1", "tables"),
    ("column_f1", "columns"),
    ("literal_f1", "values (codes, dates, words)"),
    ("function_f1", "functions"),
    ("clause_match", "clauses"),
    ("exact_match", "identical to gold"),
]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default="simple_results.csv")
    ap.add_argument("--out", default="fig_similarity.png")
    a = ap.parse_args()

    df = pd.read_csv(Path(a.results))
    df["k"] = df["k"].astype(int)
    for col, _ in METRICS:
        df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)

    configs = sorted({(m, k) for m, k in zip(df["model"], df["k"])})
    many_models = len({m for m, _ in configs}) > 1
    n_questions = df.groupby(["model", "k"]).size().max()

    values, labels = [], []
    for model, k in configs:
        sub = df[(df["model"] == model) & (df["k"] == k)]
        values.append([sub[col].mean() for col, _ in METRICS])
        fresh = sub.loc[sub["cached"] == 0, "seconds"]          # cached answers took ~0 s
        secs = (fresh if len(fresh) else sub["seconds"]).median()
        labels.append((f"{model}\n" if many_models else "") + f"k = {k}\nmedian {secs:.1f} s")
    matrix = list(map(list, zip(*values)))                       # rows = metrics

    plt.rcParams.update({"font.size": 9, "xtick.labelsize": 7, "ytick.labelsize": 7,
                         "savefig.dpi": 300, "savefig.bbox": "tight"})
    fig, ax = plt.subplots(figsize=(1.35 * len(configs) + 3.2, 3.6))
    im = ax.imshow(matrix, cmap="Blues", vmin=0, vmax=1, aspect="auto")
    for i, row in enumerate(matrix):
        for j, v in enumerate(row):
            ax.text(j, i, f"{v:.2f}", ha="center", va="center", fontsize=7,
                    color="white" if v >= 0.6 else "#222222")

    ax.set_xticks(range(len(configs)), labels)
    ax.set_yticks(range(len(METRICS)), [name for _, name in METRICS])
    ax.xaxis.tick_top()
    ax.tick_params(length=0)
    for spine in ax.spines.values():
        spine.set_visible(False)

    cb = fig.colorbar(im, ax=ax, fraction=0.05, pad=0.03)
    cb.set_label("mean score (0 to 1, higher = better)", fontsize=8)
    cb.ax.tick_params(labelsize=7)
    ax.set_title(f"Similarity to the gold query by number of examples (k), "
                 f"n = {n_questions} questions", loc="left", pad=30)

    fig.savefig(a.out)
    print(f"wrote {a.out}")


if __name__ == "__main__":
    main()
