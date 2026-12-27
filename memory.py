#!/usr/bin/env python3
"""Memory: the retrieval half of the buddy. Version 1 is keyword search only.

    python3 memory.py build                    # rebuild the index from your notes folder
    python3 memory.py search "forg3t start"    # top chunks for a query
    python3 memory.py search "tennis" -k 3 --since 2026-12-01

How it works, in three steps:

1. LOAD   every markdown note in the notes folder (minus the files in SKIP).
2. CHUNK  each note into small pieces: one piece per "## section", and long
          sections are cut again at bullet boundaries. Each chunk remembers
          the file, the heading and the date it came from.
3. INDEX  the chunks in SQLite's full-text engine (FTS5). A search scores every
          chunk with BM25: a chunk ranks higher when it contains the query's
          rarer words, more often, in less text.

What is missing on purpose (next steps): vector search for matches by meaning
instead of by exact word, then a reranker, then a test set to measure both.
"""
import argparse
import pathlib
import re
import sqlite3
import textwrap

import settings

RECORD = settings.load()["record"]
DB = pathlib.Path(__file__).resolve().parent / "state" / "memory.db"
SKIP = {"CLAUDE.md", "LOG.md", "INDEX.md"}   # rules and indexes, not memories
MAX_CHARS = 900                               # upper size of one chunk

STOPWORDS = set("""a an and are as at be but by for from has have he how i if in is it its me my
of on or she so that the their them they this to was we were what when where which who why will
with you your about do does did can could should would today tomorrow""".split())


# ---------- 1. load + 2. chunk ----------

def note_date(path, text):
    """A note's date: its 'Date:' / 'Last updated:' line, else the date in its filename."""
    m = re.search(r"^(?:Date|Last updated):\s*(\d{4}-\d{2}-\d{2})", text, re.M)
    if m:
        return m.group(1)
    m = re.search(r"\d{4}-\d{2}-\d{2}", path.name)
    return m.group(0) if m else ""


def split_long(body):
    """Cut a long section into pieces under MAX_CHARS, breaking between lines.

    A single line longer than MAX_CHARS (a transcript, a dense paragraph) is first
    wrapped at word boundaries, so no chunk is ever much larger than the limit.
    """
    pieces, current = [], ""
    for line in body.splitlines():
        if len(line) > MAX_CHARS:
            line = "\n".join(textwrap.wrap(line, MAX_CHARS, break_long_words=False))
        for part in line.split("\n"):
            if current and len(current) + len(part) > MAX_CHARS:
                pieces.append(current.strip())
                current = ""
            current += part + "\n"
    if current.strip():
        pieces.append(current.strip())
    return pieces


def chunk_note(path):
    text = path.read_text(errors="replace")
    title_match = re.search(r"^# (.+)$", text, re.M)
    title = title_match.group(1).strip() if title_match else path.stem
    date = note_date(path, text)
    rel = str(path.relative_to(RECORD))
    # split on "## heading" lines; the part before the first heading is the preamble
    parts = re.split(r"^## (.+)$", text, flags=re.M)
    sections = [("", parts[0])] + list(zip(parts[1::2], parts[2::2]))
    for heading, body in sections:
        for piece in split_long(body):
            if len(piece) > 40:   # skip near-empty fragments such as a lone title line
                yield {"path": rel, "title": title, "heading": heading.strip(), "date": date, "text": piece}


def build():
    DB.parent.mkdir(exist_ok=True)
    db = sqlite3.connect(DB)
    db.execute("DROP TABLE IF EXISTS chunks")
    # 3. index: text, heading and title are searchable; path and date are stored alongside
    db.execute("CREATE VIRTUAL TABLE chunks USING fts5(text, heading, title, path UNINDEXED, date UNINDEXED, tokenize='porter unicode61')")
    count = 0
    for path in sorted(RECORD.rglob("*.md")):
        if path.name in SKIP:
            continue
        for c in chunk_note(path):
            db.execute("INSERT INTO chunks VALUES (?,?,?,?,?)", (c["text"], c["heading"], c["title"], c["path"], c["date"]))
            count += 1
    db.commit()
    return count


def stale():
    """True when any note changed after the index was last built."""
    if not DB.exists():
        return True
    built = DB.stat().st_mtime
    return any(p.stat().st_mtime > built for p in RECORD.rglob("*.md"))


# ---------- search ----------

def to_fts_query(query):
    """Turn free text into 'word OR word OR ...'. BM25 then ranks chunks matching more, rarer words higher."""
    words = [w for w in re.findall(r"[A-Za-z0-9]+", query.lower()) if w not in STOPWORDS]
    return " OR ".join(f'"{w}"' for w in words)


def search(query, k=5, since=None):
    if stale():
        build()
    fts = to_fts_query(query)
    if not fts:
        return []
    db = sqlite3.connect(DB)
    sql = """SELECT path, heading, date, text, bm25(chunks, 1.0, 2.0, 2.0) AS score
             FROM chunks WHERE chunks MATCH ? AND date >= ? ORDER BY score LIMIT ?"""
    return db.execute(sql, (fts, since or "", k)).fetchall()   # bm25: lower is better


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build")
    s = sub.add_parser("search")
    s.add_argument("query")
    s.add_argument("-k", type=int, default=5)
    s.add_argument("--since", help="only notes dated on or after YYYY-MM-DD")
    args = ap.parse_args()

    if args.cmd == "build":
        print(f"indexed {build()} chunks from {RECORD}")
        return
    rows = search(args.query, args.k, args.since)
    if not rows:
        print("no matches")
    for path, heading, date, text, score in rows:
        print(f"### {path} § {heading or '(top)'} · {date or 'undated'} · score {-score:.2f}\n{text}\n")


if __name__ == "__main__":
    main()
