#!/usr/bin/env python3
"""
app.py -- Streamlit GUI for nl2sql.py, with side-by-side model comparison.
Shows the generated SQL; never executes it.

    pip install streamlit
    streamlit run app.py --server.address 127.0.0.1
"""
import json
import re
import time

import requests
import streamlit as st

from nl2sql import build_prompt, clean, gen_ollama, MODEL, HERE
from schema_check import load_schema, check

st.set_page_config(page_title="NL2SQL", layout="wide")


@st.cache_data(ttl=60)
def installed_models() -> list:
    """Model tags Ollama currently has locally, default first."""
    try:
        tags = requests.get("http://localhost:11434/api/tags", timeout=5).json()
        names = [m["name"] for m in tags.get("models", [])]
        return sorted(names, key=lambda n: (n != MODEL, n))
    except Exception:
        return [MODEL]


@st.cache_data
def n_examples() -> int:
    return len(json.loads((HERE / "examples.json").read_text()))


def normalise(sql: str) -> str:
    """Canonical form for 'did two models agree?' -- case and whitespace only.
    Deliberately not semantic: equivalent-but-different SQL counts as a difference."""
    try:
        import sqlglot
        return sqlglot.parse_one(sql, dialect="postgres").sql(dialect="postgres", normalize=True)
    except Exception:
        return re.sub(r"\s+", " ", sql.strip().lower())


def run_one(prompt: str, model: str, unload: bool) -> dict:
    """Generate with one model. Never raises -- failures are reported per column."""
    t0 = time.perf_counter()
    try:
        raw = gen_ollama(prompt, model, keep_alive="0s" if unload else None)
        return {"model": model, "sql": clean(raw), "secs": time.perf_counter() - t0, "error": None}
    except SystemExit as e:                     # clean() rejects non-SELECT / unparseable output
        return {"model": model, "sql": None, "secs": time.perf_counter() - t0, "error": str(e)}
    except requests.exceptions.ConnectionError:
        return {"model": model, "sql": None, "secs": time.perf_counter() - t0,
                "error": "No response from Ollama on localhost:11434 (brew services start ollama)"}
    except Exception as e:
        return {"model": model, "sql": None, "secs": time.perf_counter() - t0,
                "error": f"{type(e).__name__}: {e}"}


# --- sidebar --------------------------------------------------------------

available = installed_models()

with st.sidebar:
    st.header("Settings")
    models = st.multiselect("Models to compare", available, default=available[:1])
    k = st.slider("Few-shot examples", 0, min(10, n_examples()), min(5, n_examples()))
    unload = st.checkbox("Unload each model after answering", value=len(models) > 1,
                         help="Sends keep_alive=0s. Prevents several models sitting in RAM "
                              "at once on a 16 GB machine; costs reload time per run.")
    show_prompt = st.checkbox("Show assembled prompt")
    st.divider()
    st.caption(f"{n_examples()} human-written pairs available")
    if not available or available == [MODEL]:
        st.caption("Model list could not be read from Ollama; showing the default only.")

# --- main -----------------------------------------------------------------

st.title("Natural language to SQL")
st.caption("Generates read-only PostgreSQL from the schema and verified examples. "
           "The database is never contacted.")

question = st.text_area("Question", placeholder="Hvor mange pasientjournaler finnes i registerer?", height=90)

if st.button("Generate SQL", type="primary", disabled=not (question.strip() and models)):
    prompt = build_prompt(question, k)
    bar = st.progress(0.0, text="Starting...")
    results = []
    for i, m in enumerate(models):
        bar.progress(i / len(models), text=f"Generating with {m} ({i + 1}/{len(models)})")
        results.append(run_one(prompt, m, unload))   # sequential: one model in RAM at a time
    bar.empty()
    st.session_state["run"] = {"question": question, "prompt": prompt, "k": k, "results": results}

run = st.session_state.get("run")
if run:
    results = run["results"]
    st.markdown(f"**Question:** {run['question']}  \u2003 *k = {run['k']}*")

    ok = [r for r in results if r["sql"]]
    if len(ok) > 1:
        forms = {normalise(r["sql"]) for r in ok}
        if len(forms) == 1:
            st.success(f"All {len(ok)} models produced the same query.")
        else:
            st.info(f"{len(forms)} distinct queries from {len(ok)} models -- compare below.")

    columns = st.columns(len(results)) if len(results) <= 3 else [st.container() for _ in results]
    for col, r in zip(columns, results):
        with col:
            st.subheader(r["model"], divider="gray")
            st.caption(f"{r['secs']:.1f} s")
            if r["error"]:
                st.error(r["error"])
            else:
                st.code(r["sql"], language="sql")
                try:
                    probs = check(r["sql"], load_schema())
                except Exception:
                    probs = []                       # no schema file: skip the check
                if probs:
                    st.warning("Not in the schema: " + "; ".join(probs))

    if len(ok) > 1:
        st.download_button(
            "Download comparison (JSON)",
            json.dumps({"question": run["question"], "k": run["k"],
                        "results": [{kk: vv for kk, vv in r.items() if kk != "secs"} |
                                    {"seconds": round(r["secs"], 2)} for r in results]}, indent=2),
            file_name="comparison.json", mime="application/json")

    st.caption("Review before running. Nothing has been executed against the database.")

    if show_prompt:
        with st.expander("Prompt sent to the models"):
            st.text(run["prompt"])
