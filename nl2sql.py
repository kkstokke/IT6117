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
- End the statement with a semicolon.
- Layout: keywords upper case; one clause per line (SELECT / FROM / each JOIN / WHERE /
  GROUP BY / HAVING / ORDER BY / LIMIT); additional AND/OR conditions indented two spaces."""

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


# --- formatting -----------------------------------------------------------

FUNCS = ("count|sum|avg|min|max|coalesce|round|abs|extract|date_trunc|date_part|"
         "string_agg|array_agg|lower|upper|length|nullif|greatest|least|percentile_cont")
KEYWORDS = ("select|from|where|group\\s+by|order\\s+by|having|limit|offset|with|as|on|and|or|not|"
            "in|is|null|like|ilike|similar\\s+to|between|distinct|case|when|then|else|end|asc|desc|"
            "union\\s+all|union|intersect|except|exists|any|date|timestamp|interval|cast|"
            "inner|left|right|full|outer|cross|join|using|over|partition\\s+by|filter|within\\s+group")
BREAK = re.compile(
    r"(?<![\w.])("
    r"select|from|where|group\s+by|order\s+by|having|limit|offset|"
    r"union\s+all|union|intersect|except|"
    r"(?:(?:left|right|full|inner|cross)\s+)?(?:outer\s+)?join"
    r")(?![\w])", re.I)
CONJ = re.compile(r"(?<![\w.])(between|and|or)(?![\w])", re.I)


def _depths(s: str) -> list:
    """Paren nesting depth at each character index."""
    out, d = [], 0
    for ch in s:
        if ch == "(":
            out.append(d); d += 1
        elif ch == ")":
            d -= 1; out.append(d)
        else:
            out.append(d)
    return out


def format_sql(sql: str) -> str:
    """House style: one clause per line, AND/OR continuations indented two spaces,
    keywords upper case, function names lower case. Breaks only at paren depth 0, so
    subqueries and CTE bodies stay on one line and nesting never shifts the layout."""
    body = sql.strip().rstrip(";")

    lits = []                                    # mask literals: never reformat inside quotes
    def _mask(m):
        lits.append(m.group(0))
        return f"\x00{len(lits) - 1}\x00"
    body = re.sub(r"'(?:[^']|'')*'", _mask, body)

    body = re.sub(r"\s+", " ", body).strip()
    body = re.sub(rf"(?<![\w.])({KEYWORDS})(?![\w])",
                  lambda m: re.sub(r"\s+", " ", m.group(0)).upper(), body, flags=re.I)
    body = re.sub(rf"(?<![\w.])({FUNCS})(\s*\()",
                  lambda m: m.group(1).lower() + "(", body, flags=re.I)

    depth = _depths(body)
    cuts = {}                                    # char index -> indent width
    for m in BREAK.finditer(body):
        if depth[m.start()] == 0 and m.start() > 0:
            cuts[m.start()] = 0
    pending_between = 0                          # BETWEEN x AND y stays on one line
    for m in CONJ.finditer(body):
        if depth[m.start()] != 0:
            continue
        word = m.group(1).lower()
        if word == "between":
            pending_between += 1
        elif word == "and" and pending_between:
            pending_between -= 1
        else:
            cuts[m.start()] = 2

    lines, prev = [], 0
    for i in sorted(cuts):
        lines.append((" " * cuts.get(prev, 0)) + body[prev:i].strip())
        prev = i
    lines.append((" " * cuts.get(prev, 0)) + body[prev:].strip())

    out = "\n".join(l for l in lines if l.strip()) + ";"
    return re.sub(r"\x00(\d+)\x00", lambda m: lits[int(m.group(1))], out)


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
    return format_sql(text)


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
