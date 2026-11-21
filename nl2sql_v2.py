#!/usr/bin/env python3
"""
nl2sql.py -- natural language question -> PostgreSQL query. Nothing else is printed.

Usage:
    python nl2sql.py "How many patients were admitted in 2023?"
    python nl2sql.py --backend premsql "..."

Inputs (same directory):
    schema.sql / schema_compact.txt   DDL of the target database (schema only, no rows)
    examples.json                     [{"question": ..., "sql": ...}, ...] human-written pairs

The database is never contacted. Output is a single read-only SQL statement on stdout.
"""
import argparse, json, re, sys
from pathlib import Path

HERE = Path(__file__).parent
MODEL = "nl2sql-qwen"          # default; override with --model (see `ollama list` for names)
OLLAMA_URL = "http://localhost:11434/api/generate"

SYSTEM = """You are a PostgreSQL expert. Translate the question into exactly one PostgreSQL query.

Rules:
- Output SQL only. No prose, no explanation, no markdown fences.
- Use only tables and columns that appear in the schema below.
- The query must be read-only: a single SELECT, or WITH ... SELECT.
- Prefer explicit JOIN ... ON over comma joins; qualify columns with table aliases.
- End the statement with a semicolon."""

PROMPT = """{system}

# Database schema
{schema}

# Verified example translations
{shots}

# Question
{question}

# SQL
"""


def load_schema() -> str:
    for name in ("schema_compact.txt", "schema.sql"):
        p = HERE / name
        if p.exists():
            return p.read_text().strip()
    sys.exit("No schema.sql or schema_compact.txt found -- run dump_schema.sh first.")


def retrieve(question: str, examples: list, k: int = 5) -> list:
    """Top-k most similar human examples. TF-IDF: no extra model, no GPU, deterministic."""
    if len(examples) <= k:
        return examples
    try:
        from sklearn.feature_extraction.text import TfidfVectorizer
        from sklearn.metrics.pairwise import cosine_similarity
    except ImportError:
        return examples[:k]
    corpus = [e["question"] for e in examples]
    vec = TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True).fit(corpus + [question])
    sims = cosine_similarity(vec.transform([question]), vec.transform(corpus))[0]
    order = sims.argsort()[::-1][:k]
    # Most similar example last: closest to the question in the context window.
    return [examples[i] for i in reversed(order)]


def build_prompt(question: str, k: int) -> str:
    examples = json.loads((HERE / "examples.json").read_text())
    shots = "\n\n".join(
        f"-- Question: {e['question']}\n{e['sql'].rstrip(';')};" for e in retrieve(question, examples, k)
    )
    return PROMPT.format(system=SYSTEM, schema=load_schema(), shots=shots, question=question.strip())


# --- backends -------------------------------------------------------------

def gen_ollama(prompt: str, model: str, keep_alive: str | None = None) -> str:
    """keep_alive="0s" unloads the model as soon as it answers -- use it when
    comparing several models on a 16 GB machine, or Ollama holds all of them."""
    import requests
    payload = {
        "model": model, "prompt": prompt, "stream": False,
        "options": {"temperature": 0, "num_ctx": 8192, "num_predict": 512},
    }
    if keep_alive is not None:
        payload["keep_alive"] = keep_alive
    r = requests.post(OLLAMA_URL, json=payload, timeout=600)
    r.raise_for_status()
    return r.json()["response"]


def gen_premsql(prompt: str, model: str) -> str:
    """PremSQL generator-only path. Verify the two signatures below on first run:
         python -c "from premsql.generators import Text2SQLGeneratorOllama as G; help(G.generate)"
    """
    from premsql.generators import Text2SQLGeneratorOllama
    g = Text2SQLGeneratorOllama(model_name=model, experiment_name="nl2sql", type="test")
    return g.generate(data_blob={"prompt": prompt}, temperature=0.0, max_new_tokens=512)


# --- post-processing ------------------------------------------------------

WRITE = re.compile(r"\b(insert|update|delete|drop|alter|truncate|grant|revoke|create|copy)\b", re.I)


def clean(raw: str) -> str:
    text = raw.strip()
    fence = re.search(r"```(?:sql)?\s*(.+?)```", text, re.S | re.I)
    if fence:
        text = fence.group(1)
    # Drop any leading chatter before the first statement keyword.
    m = re.search(r"\b(with|select)\b", text, re.I)
    if not m:
        sys.exit("Model did not return a SELECT statement:\n" + raw.strip())
    text = text[m.start():]
    text = text.split(";")[0].strip()          # first statement only
    text = re.sub(r"\n\s*\n+", "\n", text)
    head = re.sub(r"'[^']*'", "''", text)      # ignore keywords inside string literals
    if WRITE.search(head):
        sys.exit("Refused: generated statement is not read-only:\n" + text)
    return text + ";"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("question")
    ap.add_argument("--backend", choices=["ollama", "premsql"], default="ollama")
    ap.add_argument("--model", default=MODEL,
                    help="Ollama model tag, e.g. nl2sql-qwen, qwen2.5-coder:14b-instruct-q4_K_M, sqlcoder:7b")
    ap.add_argument("-k", type=int, default=5, help="number of few-shot examples")
    ap.add_argument("--show-prompt", action="store_true")
    a = ap.parse_args()

    prompt = build_prompt(a.question, a.k)
    if a.show_prompt:
        print(prompt, file=sys.stderr)
    gen = gen_premsql if a.backend == "premsql" else gen_ollama
    sql = clean(gen(prompt, a.model))

    try:                                       # optional syntax gate, never executes
        import sqlglot
        sqlglot.parse_one(sql, dialect="postgres")
    except ImportError:
        pass
    except Exception as e:
        sys.exit(f"Generated SQL does not parse as PostgreSQL: {e}\n{sql}")

    print(sql)


if __name__ == "__main__":
    main()
