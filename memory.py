#!/usr/bin/env python3
"""Memory: the retrieval half of the buddy. One local database, many sources.

    python3 memory.py add me                          # the notes folder (also happens by itself)
    python3 memory.py add chatgpt ~/Me/exports/chatgpt # a ChatGPT export
    python3 memory.py add takeout ~/Me/exports/google  # a Google Takeout export (see takeout.py)
    python3 memory.py add files ~/Documents/papers --source papers
    python3 memory.py embed                            # give new chunks a vector, for search by meaning
    python3 memory.py search "what is a good life" --source chatgpt -k 5
    python3 memory.py search "internship offer" --since 2026-11-01
    python3 memory.py stats

How it works:

1. ADAPT   an adapter (adapters.py) turns a source into documents with sections.
2. CHUNK   each section is cut into pieces of at most MAX_CHARS, at line breaks.
3. INDEX   chunks go into SQLite's full-text engine (FTS5). A search scores
           every chunk with BM25: a chunk ranks higher when it contains the
           query's rarer words, more often, in less text.
4. EMBED   optionally, each chunk also gets a vector (vectors.py), so a search
           can match by meaning when the words differ.
5. SEARCH  hybrid: the BM25 ranking and the vector ranking are merged by rank
           (reciprocal rank fusion). Words catch names, codes and exact phrases;
           vectors catch paraphrase. Until `embed` has been run, search is BM25 alone.

Adding is incremental. Each document's text is hashed; a document that has not
changed since last time is skipped, so re-running on a huge export is cheap.

The database:

    documents   one row per note, conversation or file: source, title, date, link, hash
    chunks      one row per piece: which document, its position, its heading
    chunks_fts  the searchable text of each chunk (same row number as chunks)
    embeddings  the vector of each chunk that has one (same row number as chunks)

A chunk keeps its row number until its document changes, so vectors are
computed once and refreshed for changed documents only. evaluate.py measures
BM25, vector and hybrid search against a list of questions with known answers.
Next step: a reranker over the fused top results.
"""
import argparse
import hashlib
import os
import pathlib
import re
import sqlite3
import textwrap

import adapters
import settings

DB = pathlib.Path(os.environ.get("BUDDY_DB") or settings.state_dir() / "memory.db")
MAX_K = 20               # most results one search may return
MAX_CHARS = 900          # upper size of one chunk
PER_DOCUMENT = 2         # at most this many chunks of one document in a result list
CANDIDATES = 8           # each ranking supplies k * CANDIDATES chunks before they are merged and trimmed
FUSION_WEIGHTS = [float(w) for w in os.environ.get("BUDDY_FUSION", "1,1").split(",")]   # words, meaning

STOPWORDS = set("""a an and are as at be but by for from has have he how i if in is it its me my
of on or she so that the their them they this to was we were what when where which who why will
with you your about do does did can could should would today tomorrow""".split())

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY, source TEXT NOT NULL, key TEXT NOT NULL, title TEXT, date TEXT,
    location TEXT, hash TEXT, chars INTEGER, UNIQUE (source, key));
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY, doc_id INTEGER NOT NULL REFERENCES documents(id), seq INTEGER, heading TEXT);
CREATE INDEX IF NOT EXISTS chunks_doc ON chunks(doc_id);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text, heading, title, tokenize='porter unicode61');
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS embeddings (chunk_id INTEGER PRIMARY KEY, model TEXT NOT NULL, vector BLOB NOT NULL);
"""


def connect():
    DB.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB)
    db.executescript(SCHEMA)
    return db


# ---------- 2. chunk ----------

def split_long(body):
    """Cut a long section into pieces under MAX_CHARS, breaking between lines.

    A single line longer than MAX_CHARS (a transcript, a dense paragraph) is first
    wrapped at word boundaries, and a "word" longer than the limit (minified data)
    is cut mid-word, so no chunk is ever larger than the limit.
    """
    pieces, current = [], ""
    for line in body.splitlines():
        if len(line) > MAX_CHARS:
            line = "\n".join(textwrap.wrap(line, MAX_CHARS, break_long_words=True))
        for part in line.split("\n"):
            if current and len(current) + len(part) + 1 > MAX_CHARS:
                pieces.append(current.strip())
                current = ""
            current += part + "\n"
    if current.strip():
        pieces.append(current.strip())
    return pieces


def chunks_of(document):
    for heading, body in document["sections"]:
        for piece in split_long(body):
            if len(piece) > 40:   # skip near-empty fragments such as a lone title line
                yield heading, piece


# ---------- 3. index, incrementally ----------

def remove_document(db, doc_id):
    ids = [row[0] for row in db.execute("SELECT id FROM chunks WHERE doc_id = ?", (doc_id,))]
    db.executemany("DELETE FROM chunks_fts WHERE rowid = ?", [(i,) for i in ids])
    db.executemany("DELETE FROM embeddings WHERE chunk_id = ?", [(i,) for i in ids])   # a row number can be reused
    db.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
    db.execute("DELETE FROM documents WHERE id = ?", (doc_id,))


def add(documents, prune_sources=()):
    """Index documents, skipping any whose text has not changed.

    prune_sources: for these sources the given documents are the complete set,
    so anything indexed earlier and no longer present is removed (deleted notes).
    """
    db = connect()
    counts = {"new": 0, "changed": 0, "unchanged": 0, "removed": 0, "chunks": 0}
    seen = set()
    for document in documents:
        text = "\x1e".join(f"{h}\x1f{b}" for h, b in document["sections"])
        digest = hashlib.sha1(text.encode()).hexdigest()
        seen.add((document["source"], document["key"]))
        row = db.execute("SELECT id, hash FROM documents WHERE source = ? AND key = ?",
                         (document["source"], document["key"])).fetchone()
        if row and row[1] == digest:
            db.execute("UPDATE documents SET date = ? WHERE id = ?", (document["date"], row[0]))   # same text, but its date may have been corrected
            counts["unchanged"] += 1
            continue
        if row:
            remove_document(db, row[0])
        counts["changed" if row else "new"] += 1
        doc_id = db.execute(
            "INSERT INTO documents (source, key, title, date, location, hash, chars) VALUES (?,?,?,?,?,?,?)",
            (document["source"], document["key"], document["title"], document["date"], document["location"], digest, len(text)),
        ).lastrowid
        for seq, (heading, piece) in enumerate(chunks_of(document)):
            chunk_id = db.execute("INSERT INTO chunks (doc_id, seq, heading) VALUES (?,?,?)", (doc_id, seq, heading)).lastrowid
            db.execute("INSERT INTO chunks_fts (rowid, text, heading, title) VALUES (?,?,?,?)",
                       (chunk_id, piece, heading, document["title"]))
            counts["chunks"] += 1
    for source in prune_sources:
        for doc_id, key in db.execute("SELECT id, key FROM documents WHERE source = ?", (source,)).fetchall():
            if (source, key) not in seen:
                remove_document(db, doc_id)
                counts["removed"] += 1
    db.commit()
    return counts


def sync_notes():
    """Bring the index in line with the notes folder. Cheap: unchanged notes are skipped."""
    record = settings.load()["record"]
    counts = add(adapters.me(record), prune_sources=("me", "saved"))
    db = connect()
    newest = max((p.stat().st_mtime for p in adapters.note_paths(record)), default=0)
    db.execute("INSERT OR REPLACE INTO meta VALUES ('notes_mtime', ?)", (str(newest),))
    db.commit()
    return counts


def notes_stale():
    """True when any note changed, appeared or disappeared since the last sync."""
    if not DB.exists():
        return True
    record = settings.load()["record"]
    db = connect()
    row = db.execute("SELECT value FROM meta WHERE key = 'notes_mtime'").fetchone()
    paths = adapters.note_paths(record)
    indexed = db.execute("SELECT COUNT(*) FROM documents WHERE source IN ('me', 'saved')").fetchone()[0]
    newest = max((p.stat().st_mtime for p in paths), default=0)
    return row is None or newest > float(row[0]) or indexed != len(paths)


# ---------- search ----------

def to_fts_query(query):
    """Turn free text into 'word OR word OR ...'. BM25 then ranks chunks matching more, rarer words higher."""
    words = [w for w in re.findall(r"[A-Za-z0-9]+", query.lower()) if w not in STOPWORDS]
    return " OR ".join(f'"{w}"' for w in words)


def bm25_ranking(db, query, n, since=None, source=None):
    """The n best chunks by words, best first, as (chunk_id, score). Higher is better."""
    fts = to_fts_query(query)
    if not fts:
        return []
    sql = """SELECT f.rowid, -bm25(chunks_fts, 1.0, 2.0, 2.0) AS score
             FROM chunks_fts f JOIN chunks c ON c.id = f.rowid JOIN documents d ON d.id = c.doc_id
             WHERE chunks_fts MATCH ? AND d.date >= ? AND (? IS NULL OR d.source = ?)
             ORDER BY score DESC LIMIT ?"""   # SQLite's bm25() is lower-is-better, so it is negated
    return db.execute(sql, (fts, since or "", source, source, n)).fetchall()


def search(query, k=5, since=None, source=None, mode="auto"):
    """The k best passages for a query, as rows of
    (source, title, location, heading, date, text, score). Higher score is better.

    mode: "bm25" (words), "vector" (meaning), "hybrid" (both, merged by rank),
    or "auto": hybrid once any chunk has a vector, otherwise bm25.
    """
    if notes_stale():
        sync_notes()
    db = connect()
    k = max(1, min(k, MAX_K))
    if mode == "auto":
        mode = "hybrid" if db.execute("SELECT EXISTS (SELECT 1 FROM embeddings)").fetchone()[0] else "bm25"
    rankings = []
    if mode in ("bm25", "hybrid"):
        rankings.append(bm25_ranking(db, query, k * CANDIDATES, since, source))
    if mode in ("vector", "hybrid"):
        import vectors   # imported here so word-only search never loads the model
        rankings.append(vectors.search(db, query, k * CANDIDATES, since, source))
    if len(rankings) == 1:
        ranked = rankings[0]
    else:
        import vectors
        ranked = vectors.rrf([[chunk_id for chunk_id, _ in ranking] for ranking in rankings], FUSION_WEIGHTS)
    results, per_document = [], {}
    for chunk_id, score in ranked:   # keep the best few chunks per document so one long chat cannot fill the list
        row = db.execute("""SELECT d.source, d.title, d.location, c.heading, d.date, f.text, d.id
                            FROM chunks c JOIN chunks_fts f ON f.rowid = c.id JOIN documents d ON d.id = c.doc_id
                            WHERE c.id = ?""", (chunk_id,)).fetchone()
        per_document[row[6]] = per_document.get(row[6], 0) + 1
        if per_document[row[6]] <= PER_DOCUMENT:
            results.append(row[:6] + (score,))
        if len(results) == k:
            break
    return results


def render(rows):
    """Search results as text, for a person or for the model."""
    if not rows:
        return "no matches"
    out = []
    for source, title, location, heading, date, text, score in rows:
        where = f"{location} § {heading}" if heading else location
        out.append(f"### [{source}] {title} · {date or 'undated'} · score {score:.3g}\n{where}\n{text}\n")
    return "\n".join(out)


def stats():
    db = connect()
    return db.execute("""SELECT d.source, COUNT(DISTINCT d.id), COUNT(c.id), COALESCE(MIN(NULLIF(d.date, '')), ''), COALESCE(MAX(d.date), '')
                         FROM documents d LEFT JOIN chunks c ON c.doc_id = d.id GROUP BY d.source ORDER BY d.source""").fetchall()


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="index a source")
    a.add_argument("adapter", choices=sorted(adapters.ADAPTERS))
    a.add_argument("path", nargs="?")
    a.add_argument("--source", help="label for a 'files' source, e.g. google-drive")
    sub.add_parser("build", help="same as: add me")
    sub.add_parser("stats")
    e = sub.add_parser("embed", help="give every chunk without a vector one; safe to stop and re-run")
    e.add_argument("--limit", type=int, help="embed at most this many chunks now")
    s = sub.add_parser("search")
    s.add_argument("query")
    s.add_argument("-k", type=int, default=5)
    s.add_argument("--since", help="only documents dated on or after YYYY-MM-DD")
    s.add_argument("--source", help="only this source: me, saved, chatgpt, google-mail, google-drive, ...")
    s.add_argument("--mode", choices=("auto", "bm25", "vector", "hybrid"), default="auto",
                   help="auto: hybrid once chunks have vectors, else bm25")
    args = ap.parse_args()

    if args.cmd in ("add", "build"):
        adapter = getattr(args, "adapter", "me")
        if adapter == "me":
            counts = sync_notes()
        elif not args.path:
            ap.error(f"add {adapter} needs a path")
        elif adapter == "files":
            report = {}
            counts = add(adapters.files(args.path, args.source or "files", report))
            counts.update(report)
        else:
            counts = add(adapters.ADAPTERS[adapter](args.path))
        print(", ".join(f"{k}: {v}" for k, v in counts.items()))
    elif args.cmd == "stats":
        print(f"{'source':<14}{'documents':>10}{'chunks':>9}   dates")
        for source, docs, chunks, first, last in stats():
            print(f"{source:<14}{docs:>10}{chunks:>9}   {first} to {last}")
        db = connect()
        chunks, embedded = (db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("chunks", "embeddings"))
        print(f"chunks with a vector: {embedded} of {chunks}" + ("" if embedded == chunks else "   (run: memory.py embed)"))
        print(f"database: {DB} ({DB.stat().st_size / 1e6:.1f} MB)")
    elif args.cmd == "embed":
        import vectors
        if notes_stale():
            sync_notes()
        done = vectors.embed_missing(connect(), args.limit, lambda n, total: print(f"  {n} of {total}", flush=True))
        print(f"embedded: {done}")
    else:
        print(render(search(args.query, args.k, args.since, args.source, args.mode)))


if __name__ == "__main__":
    main()
