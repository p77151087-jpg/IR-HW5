"""Record the one-time, independently copied source materials."""
from datetime import datetime, timezone
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ir_hw5.io import sha256, write_json


def main():
    origin = Path(r"C:\成大專案\IR-HW4")
    pairs = [(source, ROOT / source.relative_to(origin))
             for source in sorted((origin / "data/reuters-21578").rglob("*")) if source.is_file()]
    pairs.append((origin / "resources/stopwords.json", ROOT / "resources/stopwords.json"))
    copies = []
    for source, target in pairs:
        source_hash, target_hash = sha256(source), sha256(target)
        if source_hash != target_hash:
            raise ValueError(f"Copied source mismatch: {source}")
        copies.append({"source": str(source), "target": target.relative_to(ROOT).as_posix(),
                       "sha256": source_hash, "exact_copy": True})
    report = {"created_at_utc": datetime.now(timezone.utc).isoformat(), "source_project": str(origin),
              "target_project": str(ROOT), "copies": copies,
              "preprocessing": {"source": str(origin / "ir_hw4/text.py"),
                                "source_sha256": sha256(origin / "ir_hw4/text.py"),
                                "target": "ir_hw5/text.py", "target_sha256": sha256(ROOT / "ir_hw5/text.py"),
                                "adaptation": "Copied tokenizer, normalize, stopword, document_blocks and document_text rules; changed local imports, omitted unused SentenceSpan.",
                                "verification": "tests/test_integrity.py fixed Unicode, negation, repeated words and excluded metadata cases."},
              "independence": "No HW4 imports, sys.path entries, symlinks, model weights or copied virtual environment. Only this provenance script reads the source to record reuse; normal app uses local copies.",
              "omitted_hw4_features": ["Word2Vec models", "CBOW/Skip-Gram training", "PCA/t-SNE", "word-neighbor analysis", "P@10/MRR/nDCG evaluation"]}
    write_json(ROOT / "reports/reuse-provenance.json", report)
    print(f"Verified {len(copies)} exact copies; preprocessing adaptation recorded.")


if __name__ == "__main__":
    main()
