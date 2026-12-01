"""Independently verify every posting against the local Reuters source text.

This deliberately uses its own set-based reference implementation, not any of
the three index builders. Its memory use is outside the benchmark measurements.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from ir_hw5.data import DATA, ROOT
from ir_hw5.text import terms


def digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def source_documents(path: Path, limit: int | None = None):
    """Read source JSONL directly; do not call the production document loader."""
    if limit is not None and limit <= 0:
        raise ValueError("Document limit must be positive")
    seen = 0
    with path.open("r", encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            yield json.loads(line)
            seen += 1
            if limit is not None and seen >= limit:
                break


def build_reference(documents):
    """Create a simple independent oracle from TITLE and BODY only."""
    postings = defaultdict(set)
    doc_ids = set()
    split_counts = Counter()
    tokens = 0
    empty_documents = 0
    for document in documents:
        doc_id = int(document["id"])
        if doc_id <= 0 or doc_id in doc_ids:
            raise ValueError(f"Invalid or duplicate source document ID: {doc_id}")
        doc_ids.add(doc_id)
        split_counts[document.get("split", "unknown")] += 1
        # Keep extraction independent of ir_hw5.text.document_text, while using
        # the exact shared tokenizer required for documents and queries.
        text = "\n".join(
            value for field in ("title", "body")
            if (value := document.get(field, "").strip())
        )
        document_terms = terms(text)
        tokens += len(document_terms)
        empty_documents += not document_terms
        for term in set(document_terms):
            postings[term].add(doc_id)
    expected = {term: sorted(ids) for term, ids in postings.items()}
    return expected, doc_ids, {
        "documents": len(doc_ids),
        "tokens": tokens,
        "empty_documents": int(empty_documents),
        "vocabulary": len(expected),
        "postings": sum(map(len, expected.values())),
        "split_counts": dict(split_counts),
    }


def canonical_signature(postings: dict) -> str:
    hasher = hashlib.sha256()
    for term in sorted(postings):
        line = json.dumps(
            [term, postings[term]], ensure_ascii=False, separators=(",", ":")
        ) + "\n"
        hasher.update(line.encode("utf-8"))
    return hasher.hexdigest()


def validate_physical_index(directory: Path, dictionary: dict, expected: dict) -> dict:
    """Also detect duplicate/orphan rows that dictionary lookups could miss."""
    seen = set()
    with (directory / "index.jsonl").open("rb") as stream:
        while True:
            offset = stream.tell()
            line = stream.readline()
            if not line:
                break
            if not line.strip():
                raise AssertionError("Blank row in final index")
            row = json.loads(line)
            if not isinstance(row, list) or len(row) != 2:
                raise AssertionError("Invalid final index row")
            term, ids = row
            if term in seen:
                raise AssertionError(f"Duplicate physical term row: {term!r}")
            if term not in expected or term not in dictionary:
                raise AssertionError(f"Orphan physical term row: {term!r}")
            if dictionary[term]["offset"] != offset:
                raise AssertionError(f"Incorrect byte offset for {term!r}")
            if ids != expected[term]:
                raise AssertionError(f"Physical postings differ from source for {term!r}")
            seen.add(term)
    if seen != set(expected):
        raise AssertionError("Final index is missing physical term rows")
    return {"physical_rows": len(seen),
            "index_bytes": (directory / "index.jsonl").stat().st_size,
            "dictionary_bytes": (directory / "dictionary.json").stat().st_size}


def validate_postings(reader, expected: dict, allowed_ids: set[int]) -> dict:
    """Fail even when all production builders make the same mistake."""
    actual_terms = set(reader.dictionary)
    expected_terms = set(expected)
    if actual_terms != expected_terms:
        missing = sorted(expected_terms - actual_terms)[:10]
        extra = sorted(actual_terms - expected_terms)[:10]
        raise AssertionError(f"Vocabulary mismatch: missing={missing}, extra={extra}")
    checked_postings = 0
    actual_signature = hashlib.sha256()
    for term in sorted(expected):
        actual = reader.postings(term)
        if not isinstance(actual, list) or any(type(value) is not int for value in actual):
            raise AssertionError(f"Non-integer document IDs for {term!r}")
        if actual != sorted(set(actual)):
            raise AssertionError(f"Unsorted or duplicate document IDs for {term!r}")
        if not set(actual).issubset(allowed_ids):
            raise AssertionError(f"Out-of-scope document IDs for {term!r}")
        if reader.dictionary[term]["df"] != len(actual):
            raise AssertionError(f"DF mismatch for {term!r}")
        if actual != expected[term]:
            raise AssertionError(f"Postings mismatch against source text for {term!r}")
        checked_postings += len(actual)
        line = json.dumps([term, actual], ensure_ascii=False, separators=(",", ":")) + "\n"
        actual_signature.update(line.encode("utf-8"))
    return {
        "checked_terms": len(expected),
        "checked_postings": checked_postings,
        "canonical_signature": actual_signature.hexdigest(),
    }


def expected_query(expected: dict, text: str, mode: str) -> tuple[list[str], list[int]]:
    query_terms = list(dict.fromkeys(terms(text)))
    if not query_terms:
        return query_terms, []
    if mode == "SINGLE":
        if len(query_terms) != 1:
            raise ValueError("SINGLE requires exactly one normalized term")
        result = set(expected.get(query_terms[0], ()))
    elif mode == "AND":
        result = set(expected.get(query_terms[0], ()))
        for term in query_terms[1:]:
            result.intersection_update(expected.get(term, ()))
    elif mode == "OR":
        result = set()
        for term in query_terms:
            result.update(expected.get(term, ()))
    else:
        raise ValueError(f"Unknown mode: {mode}")
    return query_terms, sorted(result)


def validate_queries(readers: dict, expected: dict, queries: list[dict]) -> list[dict]:
    cases = []
    for query in queries:
        normalized = terms(query["text"])
        if not normalized:
            raise AssertionError("Fixed query cannot be empty after preprocessing")
        cases.extend([
            {"query_id": query.get("id", ""), "text": normalized[0], "mode": "SINGLE"},
            {"query_id": query.get("id", ""), "text": query["text"], "mode": "AND"},
            {"query_id": query.get("id", ""), "text": query["text"], "mode": "OR"},
        ])
    unknown = "zzzzhw5unknownterm"
    while unknown in expected:
        unknown += "x"
    known = sorted(expected)[0] if expected else "oil"
    cases.extend([
        {"query_id": "empty", "text": "", "mode": "AND"},
        {"query_id": "empty", "text": "", "mode": "OR"},
        {"query_id": "oov", "text": unknown, "mode": "SINGLE"},
        {"query_id": "mixed-oov", "text": f"{known} {unknown}", "mode": "AND"},
        {"query_id": "mixed-oov", "text": f"{known} {unknown}", "mode": "OR"},
        {"query_id": "repeated", "text": f"{known} {known}", "mode": "AND"},
    ])
    results = []
    for case in cases:
        normalized, expected_ids = expected_query(expected, case["text"], case["mode"])
        counts = {}
        for name, reader in readers.items():
            actual = reader.query(case["text"], case["mode"])
            if actual["ids"] != expected_ids:
                raise AssertionError(f"{name}: query differs from source oracle: {case}")
            if list(dict.fromkeys(actual["terms"])) != normalized:
                raise AssertionError(f"{name}: normalized query terms differ: {case}")
            actual_oov = sorted(set(actual.get("oov", ())))
            expected_oov = sorted(set(normalized) - expected.keys())
            if actual_oov != expected_oov:
                raise AssertionError(f"{name}: query OOV reporting differs: {case}")
            counts[name] = len(actual["ids"])
        results.append({**case, "terms": normalized, "expected_count": len(expected_ids),
                        "counts": counts, "consistent": True})
    return results


def verify_source_files(data_dir: Path = DATA) -> dict:
    manifest_path = data_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected_files = {
        "documents.jsonl": manifest["documents_sha256"],
        "reuters21578.tar.gz": manifest["archive_sha256"],
        "README.original.txt": manifest["readme_sha256"],
        **manifest["raw_sha256"],
    }
    if len(manifest["raw_sha256"]) != 22:
        raise AssertionError("Expected all 22 original Reuters SGML files")
    root = data_dir.resolve()
    actual = {}
    for relative, expected_hash in expected_files.items():
        path = (root / relative).resolve()
        if not path.is_relative_to(root):
            raise AssertionError("Source manifest path leaves local data directory")
        actual[relative] = digest(path)
        if actual[relative] != expected_hash:
            raise AssertionError(f"Source SHA256 mismatch: {relative}")
    return {"manifest_sha256": digest(manifest_path), "files": actual,
            "all_sha256_match": True}


def verify(run_id: str | None = None, output: Path | None = None) -> dict:
    from ir_hw5.catalog import available_runs, load_queries, load_run, run_path
    from ir_hw5.search import IndexReader

    if run_id is None:
        candidates = available_runs()
        if not candidates:
            raise ValueError("No completed index run. Build a run first.")
        # Prefer the largest corpus, then the most recent completed run.
        selected = max(candidates, key=lambda item: (
            int(item["config"]["document_limit"]), item.get("created_at_utc", "")
        ))
        run_id = selected["run_id"]
    manifest = load_run(run_id)
    source = verify_source_files()
    limit = int(manifest["config"]["document_limit"])
    expected, allowed_ids, summary = build_reference(
        source_documents(DATA / "documents.jsonl", limit)
    )
    if summary["documents"] != limit:
        raise AssertionError("Run document count differs from source JSONL")
    readers = {name: IndexReader(run_path(run_id) / name)
               for name in ("basic", "bsbi", "spimi")}
    methods = {}
    expected_signature = canonical_signature(expected)
    reader_signatures = {}
    for name, reader in readers.items():
        result = validate_postings(reader, expected, allowed_ids)
        physical = validate_physical_index(run_path(run_id) / name, reader.dictionary, expected)
        result.update(physical)
        if result["canonical_signature"] != expected_signature:
            raise AssertionError(f"{name}: canonical source signature differs")
        stats = manifest["methods"][name]
        for key in ("documents", "vocabulary", "postings"):
            if stats[key] != summary[key]:
                raise AssertionError(f"{name}: manifest {key} differs from source oracle")
        if stats["final_index_bytes"] != physical["index_bytes"] + physical["dictionary_bytes"]:
            raise AssertionError(f"{name}: final index size differs from physical files")
        reader_signatures[name] = reader.signature()
        if reader_signatures[name] != expected_signature:
            raise AssertionError(f"{name}: reader signature differs from independent source signature")
        methods[name] = result
    if len(set(reader_signatures.values())) != 1:
        raise AssertionError("Production semantic signatures differ between methods")
    queries = load_queries()
    if len(queries) < 5:
        raise AssertionError("Assignment requires at least five fixed query groups")
    query_cases = validate_queries(readers, expected, queries)
    report = {
        "status": "passed", "run_id": run_id,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "oracle": "Independent direct JSONL scan; shared tokenizer; TITLE plus BODY only; set-based document membership.",
        "benchmark_note": "Verification memory and time are not included in indexing benchmark measurements.",
        "source": source, "summary": summary, "methods": methods,
        "checked_terms": len(expected), "checked_postings": summary["postings"],
        "checked_queries": len(query_cases), "fixed_query_groups": len(queries),
        "canonical_signature": expected_signature,
        "reader_signatures": reader_signatures,
        "query_cases": query_cases, "all_equal": True,
    }
    output = output or ROOT / "reports" / "verification.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", dest="run_id")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = verify(args.run_id, args.output)
    print(json.dumps({key: report[key] for key in (
        "status", "run_id", "checked_terms", "checked_postings", "checked_queries", "all_equal"
    )}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
