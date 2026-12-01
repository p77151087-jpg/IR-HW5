"""Inspectable basic, BSBI and SPIMI inverted-index construction.

Capacity counts pairs (BSBI) or buffered posting entries (SPIMI), not bytes.
The global BSBI term map, document-ID validation set, per-document tokenizer
output, and one posting list per merge input are outside that entry budget.
"""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import asdict, dataclass
from itertools import groupby
from pathlib import Path
from time import perf_counter
from typing import Iterable
import heapq
import json

from .text import document_text, terms


@dataclass(frozen=True)
class BuildConfig:
    block_docs: int = 1000
    capacity: int = 50000
    merge_fan_in: int = 32

    def __post_init__(self):
        for field in ("block_docs", "capacity", "merge_fan_in"):
            value = getattr(self, field)
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                raise ValueError(f"{field} must be a positive integer")
        if self.merge_fan_in < 2:
            raise ValueError("merge_fan_in must be at least 2")


def _json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def _write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _unique_sorted(values):
    """Deduplicate a sorted integer iterator without an additional set."""
    result, previous = [], None
    for value in values:
        if value != previous:
            result.append(value)
            previous = value
    return result


def _merge_group(paths, destination):
    """Merge sorted key/postings streams with bounded open-file fan-in."""
    with ExitStack() as stack, destination.open("wb") as target:
        sources = [stack.enter_context(path.open("rb")) for path in paths]
        queue = []

        def advance(i):
            line = sources[i].readline()
            if line:
                key, postings = json.loads(line)
                heapq.heappush(queue, (key, i, postings))

        for i in range(len(sources)):
            advance(i)
        while queue:
            key = queue[0][0]
            lists = []
            while queue and queue[0][0] == key:
                _, i, postings = heapq.heappop(queue)
                lists.append(postings)
                advance(i)
            merged = _unique_sorted(heapq.merge(*lists))
            target.write(_json_bytes([key, merged]))


def _merge_all(paths, output_dir, config, trace):
    if not paths:
        return None
    active, pass_number = list(paths), 0
    merge_dir = output_dir / "merge"
    while len(active) > 1:
        pass_number += 1
        merge_dir.mkdir(exist_ok=True)
        following = []
        for start in range(0, len(active), config.merge_fan_in):
            group = active[start:start + config.merge_fan_in]
            destination = merge_dir / f"pass-{pass_number:02d}-{len(following) + 1:05d}.jsonl"
            _merge_group(group, destination)
            trace["merge_stages"].append({
                "pass": pass_number,
                "input_files": [p.relative_to(output_dir).as_posix() for p in group],
                "output_file": destination.relative_to(output_dir).as_posix(),
                "bytes": destination.stat().st_size,
            })
            following.append(destination)
        active = following
    return active[0]


def build_index(documents: Iterable[dict], output_dir: Path, algorithm: str,
                config: BuildConfig | None = None) -> dict:
    """Build into a new directory; preserve intermediate evidence on disk.

    IDs must be unique nonnegative integers (numeric strings are accepted).
    A failed build remains an incomplete directory and is never overwritten.
    BSBI's numeric term IDs remain stable across every partial index.
    """
    if algorithm not in {"basic", "bsbi", "spimi"}:
        raise ValueError("algorithm must be basic, bsbi or spimi")
    config = BuildConfig() if config is None else config
    if not isinstance(config, BuildConfig):
        raise TypeError("config must be BuildConfig")
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=False)
    started = perf_counter()
    _write_json(output_dir / "status.json", {"status": "building", "algorithm": algorithm})
    partial_dir = output_dir / "partial"
    partial_dir.mkdir()
    seen_documents, term_ids, id_terms = set(), {}, []
    basic, pairs, posting_map = {}, [], {}
    block_documents, block_pairs, buffered_postings = set(), 0, 0
    block_rows, partial_paths = [], []
    document_count, token_count = 0, 0
    trace = {
        "algorithm": algorithm, "raw_pairs": [], "sorted_pairs": [],
        "term_id_examples": [], "postings_sample": [], "merge_stages": [],
        "notes": [
            "Capacity is an entry budget, not an RSS byte limit.",
            "A large document can span multiple partial indexes; merge removes repeated docIDs.",
            "BSBI retains a global term-to-ID map; SPIMI uses terms directly.",
            "Merging retains one posting list per input and the current merged term list.",
            "Tokenization materializes one document's tokens; document-ID validation retains a set of IDs.",
        ],
    }

    def flush(reason):
        nonlocal pairs, posting_map, block_pairs, buffered_postings, block_documents
        if not block_documents and not pairs and not posting_map:
            return
        path = partial_dir / f"block-{len(partial_paths) + 1:05d}.jsonl"
        distinct_postings = 0
        vocabulary = 0
        with path.open("wb") as target:
            if algorithm == "bsbi":
                if not partial_paths:
                    trace["raw_pairs"] = [list(pair) for pair in pairs[:24]]
                pairs.sort()
                if not partial_paths:
                    trace["sorted_pairs"] = [list(pair) for pair in pairs[:24]]
                for term_id, items in groupby(pairs, key=lambda item: item[0]):
                    posting = _unique_sorted(doc_id for _, doc_id in items)
                    target.write(_json_bytes([term_id, posting]))
                    distinct_postings += len(posting)
                    vocabulary += 1
            else:
                for term in sorted(posting_map):
                    posting = _unique_sorted(sorted(posting_map[term]))
                    target.write(_json_bytes([term, posting]))
                    distinct_postings += len(posting)
                    vocabulary += 1
        block_rows.append({
            "block": len(partial_paths) + 1,
            "file": path.relative_to(output_dir).as_posix(),
            "documents": len(block_documents), "pairs": block_pairs,
            "postings": distinct_postings, "vocabulary": vocabulary,
            "bytes": path.stat().st_size, "reason": reason,
        })
        partial_paths.append(path)
        pairs, posting_map = [], {}
        block_documents, block_pairs, buffered_postings = set(), 0, 0

    try:
        for document in documents:
            original_id = document.get("id")
            if isinstance(original_id, bool):
                raise ValueError("Document ID must be a nonnegative integer")
            if isinstance(original_id, int):
                doc_id = original_id
            elif isinstance(original_id, str) and original_id.isascii() and original_id.isdigit():
                doc_id = int(original_id)
            else:
                raise ValueError("Document ID must be a nonnegative integer")
            if doc_id < 0 or doc_id in seen_documents:
                raise ValueError(f"Invalid or duplicate document ID: {original_id}")
            seen_documents.add(doc_id)
            document_count += 1
            document_tokens = terms(document_text(document))
            token_count += len(document_tokens)
            if algorithm == "basic":
                for term in document_tokens:
                    basic.setdefault(term, set()).add(doc_id)
                continue
            block_documents.add(doc_id)
            for term in document_tokens:
                # A capacity flush may occur within this same document.
                block_documents.add(doc_id)
                block_pairs += 1
                if algorithm == "bsbi":
                    if term not in term_ids:
                        term_ids[term] = len(id_terms)
                        id_terms.append(term)
                    pairs.append((term_ids[term], doc_id))
                    if len(pairs) >= config.capacity:
                        flush("pair_capacity")
                else:
                    posting = posting_map.setdefault(term, [])
                    if not posting or posting[-1] != doc_id:
                        posting.append(doc_id)
                        buffered_postings += 1
                    if buffered_postings >= config.capacity:
                        flush("posting_capacity")
            if len(block_documents) >= config.block_docs:
                flush("document_capacity")
        if algorithm != "basic":
            flush("end_of_input")
        trace["term_id_examples"] = [{"term_id": i, "term": term} for i, term in enumerate(id_terms[:24])]
        merged_path = _merge_all(partial_paths, output_dir, config, trace) if algorithm != "basic" else None
        dictionary, posting_count = {}, 0
        with (output_dir / "index.jsonl").open("wb") as target:
            def emit(term, posting):
                nonlocal posting_count
                dictionary[term] = {"offset": target.tell(), "df": len(posting)}
                target.write(_json_bytes([term, posting]))
                posting_count += len(posting)
                if len(trace["postings_sample"]) < 12:
                    trace["postings_sample"].append({"term": term, "postings": posting[:30], "df": len(posting)})

            if algorithm == "basic":
                for term in sorted(basic):
                    emit(term, sorted(basic[term]))
            elif merged_path is not None:
                with merged_path.open("rb") as source:
                    for line in source:
                        key, posting = json.loads(line)
                        emit(id_terms[key] if algorithm == "bsbi" else key, posting)
        _write_json(output_dir / "dictionary.json", dictionary)
        _write_json(output_dir / "trace.json", trace)
        _write_json(output_dir / "blocks.json", block_rows)
        intermediate = partial_paths + sorted((output_dir / "merge").glob("*.jsonl"))
        index_bytes = (output_dir / "index.jsonl").stat().st_size
        dictionary_bytes = (output_dir / "dictionary.json").stat().st_size
        stats = {
            "status": "complete", "algorithm": algorithm, "documents": document_count,
            "tokens": token_count, "vocabulary": len(dictionary), "postings": posting_count,
            "blocks": len(partial_paths) if algorithm != "basic" else (1 if document_count else 0),
            "intermediate_files": len(intermediate),
            "intermediate_bytes": sum(path.stat().st_size for path in intermediate),
            "index_bytes": index_bytes, "dictionary_bytes": dictionary_bytes,
            "final_index_bytes": index_bytes + dictionary_bytes,
            "build_seconds": perf_counter() - started, "config": asdict(config),
            "merge_passes": max((s["pass"] for s in trace["merge_stages"]), default=0),
            "capacity_unit": "term-document pairs" if algorithm == "bsbi" else (
                "posting entries" if algorithm == "spimi" else "unbounded basic baseline"),
            "memory_limit_note": "Entry budget only; global maps, one-document tokenization and per-term merge buffers remain outside it.",
            "output_order": "stable global term-ID order" if algorithm == "bsbi" else "lexicographic term order",
        }
        _write_json(output_dir / "stats.json", stats)
        _write_json(output_dir / "status.json", {"status": "complete", "algorithm": algorithm})
        return stats
    except Exception as error:
        _write_json(output_dir / "status.json", {"status": "failed", "algorithm": algorithm,
                                                  "error": f"{type(error).__name__}: {error}"})
        raise
