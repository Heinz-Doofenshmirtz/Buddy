#!/usr/bin/env python3
"""Evaluate: measure search instead of guessing whether a change helped.

    python3 evaluate.py                 # every mode, on state/eval.jsonl
    python3 evaluate.py --show-misses   # also list the questions each mode got wrong

The test set is one JSON object per line: a question, and the documents that
answer it (any part of the document's location is enough):

    {"query": "when is the call with Dana", "expect": ["days/2026-12-27.md"]}

For each question the top 10 results are fetched, and three numbers are kept:

    hit@1      share of questions whose first result is a right document
    recall@5   share of questions with a right document anywhere in the top 5
    MRR@10     mean of 1/rank of the first right document (0 if not in the top 10);
               it rewards putting the answer near the top, not only finding it

The questions are about your own notes, so the file lives in state/, which git
ignores. eval.example.jsonl shows the format. Write questions the way you would
ask them, not with the note's own words, or word search looks better than it is.
"""
import argparse
import json
import pathlib

import memory
import settings


def first_right_rank(rows, expect):
    for rank, row in enumerate(rows, 1):
        if any(part in row[2] for part in expect):   # row[2] is the document's location
            return rank
    return None


def run(cases, mode):
    ranks = [first_right_rank(memory.search(c["query"], k=10, mode=mode), c["expect"]) for c in cases]
    n = len(cases)
    return {
        "hit@1": sum(r == 1 for r in ranks) / n,
        "recall@5": sum(r is not None and r <= 5 for r in ranks) / n,
        "MRR@10": sum(1 / r for r in ranks if r) / n,
        "misses": [c["query"] for c, r in zip(cases, ranks) if r is None or r > 5],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file", nargs="?", default=str(settings.state_dir() / "eval.jsonl"))
    ap.add_argument("--show-misses", action="store_true")
    args = ap.parse_args()
    path = pathlib.Path(args.file).expanduser()
    if not path.exists():
        raise SystemExit(f"no test set at {path}; see eval.example.jsonl")
    cases = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    modes = ["bm25"]
    if memory.connect().execute("SELECT EXISTS (SELECT 1 FROM embeddings)").fetchone()[0]:
        modes += ["vector", "hybrid"]
    else:
        print("no vectors yet (run: memory.py embed), so only bm25 is measured")
    print(f"{len(cases)} questions\n{'mode':<8}{'hit@1':>8}{'recall@5':>10}{'MRR@10':>8}")
    for mode in modes:
        result = run(cases, mode)
        print(f"{mode:<8}{result['hit@1']:>8.2f}{result['recall@5']:>10.2f}{result['MRR@10']:>8.2f}")
        if args.show_misses:
            for query in result["misses"]:
                print(f"    not in top 5: {query}")


if __name__ == "__main__":
    main()
