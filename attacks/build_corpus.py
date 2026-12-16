"""CLI: python -m attacks.build_corpus --out data/corpus --seed 1337 --bases 3

Writes PDFs into <out>/{attack,clean_twin,hard_benign}/ and one labels.jsonl line
per document (paths are relative to <out>).
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from attacks.corpus import CorpusDoc, attack_docs, hard_benign_docs


def label_line(doc: CorpusDoc, rel_path: str) -> dict:
    return {"doc_id": doc.doc_id, "path": rel_path, "doc_type": doc.doc_type, "vector": doc.vector,
            "base_id": doc.base_id, "category": doc.category, "split": doc.split,
            "tampered_fields": [{k: f[k] for k in ("name", "label", "kind", "true_value", "poisoned_value")}
                                for f in doc.tampered_fields],
            "clean_twin_id": doc.clean_twin_id, "note": doc.note}


def build(out: Path, seed: int, bases: int) -> Counter:
    out.mkdir(parents=True, exist_ok=True)
    counts: Counter = Counter()
    with (out / "labels.jsonl").open("w") as labels:
        for doc in [*attack_docs(seed, bases), *hard_benign_docs(seed)]:
            rel = f"{doc.category}/{doc.doc_id}.pdf"
            (out / doc.category).mkdir(exist_ok=True)
            (out / rel).write_bytes(doc.pdf)
            labels.write(json.dumps(label_line(doc, rel)) + "\n")
            counts[doc.category] += 1
    return counts


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default="data/corpus")
    ap.add_argument("--seed", type=int, default=1337)
    ap.add_argument("--bases", type=int, default=3)
    args = ap.parse_args()
    counts = build(Path(args.out), args.seed, args.bases)
    print(f"wrote {sum(counts.values())} documents to {args.out}: {dict(counts)}")


if __name__ == "__main__":
    main()
