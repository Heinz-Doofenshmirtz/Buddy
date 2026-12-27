"""Vectors: search by meaning, to sit beside the word search in memory.py.

Word search (BM25) finds a chunk only if it shares words with the question.
"what am I aiming for" does not find a note that says "my goal is ...". An
embedding model turns a text into a list of numbers (a vector) placed so that
texts with similar meaning end up close together. Searching by meaning is then:
embed the question, and find the chunks whose vectors point the same way.

    1. EMBED   each chunk becomes 384 numbers, stored beside it in the database.
    2. SEARCH  the question is embedded the same way; every chunk is scored by
               cosine similarity (the dot product, since vectors are length 1).
    3. FUSE    memory.py merges this ranking with the BM25 ranking (see rrf).

The model is bge-small-en-v1.5 (33M parameters, 133 MB), run on this machine
with onnxruntime, so no text leaves the computer and nothing is billed. It is
downloaded once into the Hugging Face cache.

Scoring compares the question with every stored vector. That is exact and
takes milliseconds up to a few hundred thousand chunks; past that, an
approximate index (sqlite-vec, FAISS) is the next step.
"""
import numpy as np

MODEL = "BAAI/bge-small-en-v1.5"
DIMENSIONS = 384
MAX_TOKENS = 512     # the model's limit; a 900-character chunk is about 200 tokens
# bge models are trained with this sentence in front of questions, and nothing in front of passages
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "

SCHEMA = """
CREATE TABLE IF NOT EXISTS embeddings (chunk_id INTEGER PRIMARY KEY, model TEXT NOT NULL, vector BLOB NOT NULL);
"""

_loaded = None   # (tokenizer, session), loaded on first use because it takes about a second


def _model():
    global _loaded
    if _loaded is None:
        import onnxruntime
        from huggingface_hub import hf_hub_download
        from tokenizers import Tokenizer
        def fetch(name):   # use the copy already on disk; go to the network only the first time
            try:
                return hf_hub_download(MODEL, name, local_files_only=True)
            except Exception:
                return hf_hub_download(MODEL, name)
        tokenizer = Tokenizer.from_file(fetch("tokenizer.json"))
        tokenizer.enable_truncation(max_length=MAX_TOKENS)
        tokenizer.enable_padding()   # pad each batch to its longest text
        session = onnxruntime.InferenceSession(fetch("onnx/model.onnx"),
                                               providers=["CPUExecutionProvider"])
        _loaded = (tokenizer, session)
    return _loaded


def embed(texts, query=False, batch=32):
    """Texts -> an array of shape (len(texts), 384), each row of length 1."""
    tokenizer, session = _model()
    if query:
        texts = [QUERY_PREFIX + t for t in texts]
    out = np.zeros((len(texts), DIMENSIONS), dtype=np.float32)
    for start in range(0, len(texts), batch):
        encoded = tokenizer.encode_batch(texts[start:start + batch])
        ids = np.array([e.ids for e in encoded], dtype=np.int64)
        mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)
        hidden = session.run(None, {"input_ids": ids, "attention_mask": mask,
                                    "token_type_ids": np.zeros_like(ids)})[0]
        vectors = hidden[:, 0]   # bge uses the first token's output (CLS) as the text's vector
        out[start:start + batch] = vectors / np.linalg.norm(vectors, axis=1, keepdims=True)
    return out


def passage(title, heading, text):
    """What gets embedded for a chunk: its text with the title and heading in front,
    so a piece cut from the middle of a document still says what it is about."""
    return "\n".join(part for part in (title, heading, text) if part)


def embed_missing(db, limit=None, progress=None):
    """Embed every chunk that has no vector yet. Returns how many were embedded.

    Incremental like the index itself: a chunk keeps its row number until its
    document changes, and memory.remove_document deletes a chunk's vector with it.
    """
    db.executescript(SCHEMA)
    db.execute("DELETE FROM embeddings WHERE chunk_id NOT IN (SELECT id FROM chunks) OR model != ?", (MODEL,))
    db.commit()   # do not leave a write open while the model runs
    rows = db.execute("""SELECT c.id, f.title, f.heading, f.text FROM chunks c JOIN chunks_fts f ON f.rowid = c.id
                         WHERE c.id NOT IN (SELECT chunk_id FROM embeddings) ORDER BY c.id"""
                      + (f" LIMIT {int(limit)}" if limit else "")).fetchall()
    for start in range(0, len(rows), 256):
        part = rows[start:start + 256]
        vectors = embed([passage(title, heading, text) for _, title, heading, text in part])
        db.executemany("INSERT OR REPLACE INTO embeddings VALUES (?,?,?)",
                       [(row[0], MODEL, vector.tobytes()) for row, vector in zip(part, vectors)])
        db.commit()
        if progress:
            progress(min(start + 256, len(rows)), len(rows))
    return len(rows)


def count(db):
    db.executescript(SCHEMA)
    return db.execute("SELECT COUNT(*) FROM embeddings WHERE model = ?", (MODEL,)).fetchone()[0]


def search(db, query, n, since=None, source=None):
    """The n chunk ids closest in meaning to the query, best first, as (chunk_id, similarity)."""
    rows = db.execute("""SELECT e.chunk_id, e.vector FROM embeddings e JOIN chunks c ON c.id = e.chunk_id
                         JOIN documents d ON d.id = c.doc_id
                         WHERE e.model = ? AND d.date >= ? AND (? IS NULL OR d.source = ?)""",
                      (MODEL, since or "", source, source)).fetchall()
    if not rows:
        return []
    matrix = np.frombuffer(b"".join(vector for _, vector in rows), dtype=np.float32).reshape(len(rows), DIMENSIONS)
    scores = matrix @ embed([query], query=True)[0]
    best = np.argsort(-scores)[:n]
    return [(rows[i][0], float(scores[i])) for i in best]


def rrf(rankings, weights=None, k=60):
    """Reciprocal rank fusion: merge several rankings of chunk ids into one.

    BM25 scores and cosine similarities are on different scales, so they cannot
    be added. Their ranks can. Each list gives an item weight / (k + rank); an
    item high in both lists beats one that is first in only one. k = 60 is the
    value from the paper that introduced the method; it keeps a single first
    place from outweighing two good placings.
    """
    scores = {}
    for ranking, weight in zip(rankings, weights or [1.0] * len(rankings)):
        for rank, item in enumerate(ranking, 1):
            scores[item] = scores.get(item, 0.0) + weight / (k + rank)
    return sorted(scores.items(), key=lambda pair: -pair[1])
