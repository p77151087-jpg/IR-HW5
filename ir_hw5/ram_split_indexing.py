"""Build BSBI and SPIMI blocks using a shared byte-based spill threshold."""
from itertools import groupby
import json
from operator import itemgetter
from pathlib import Path
from sys import getsizeof
from time import perf_counter

from .indexing import BuildConfig, _json_bytes, _merge_all, _unique_sorted
from .io import write_json
from .text import document_text, terms


def _bsbi_rows(pairs):
    pairs.sort()
    for term_id, group in groupby(pairs, key=itemgetter(0)):
        yield term_id, _unique_sorted(doc_id for _, doc_id in group)


def build_ram_split_index(documents, output_dir, algorithm, block_budget_bytes, merge_fan_in):
    """Build from increasing document IDs, spilling after a block reaches its budget.

    Charge each block's containers, distinct document ID objects, and either
    pair tuples (BSBI) or word keys and posting lists (SPIMI). The containers'
    allocated capacity is measured after insertion. The global BSBI mapping,
    tokenizer, sorting scratch space and merge/output buffers have separate lifetimes.
    """
    if algorithm not in {"bsbi", "spimi"}:
        raise ValueError("algorithm must be bsbi or spimi")
    if type(block_budget_bytes) is not int or block_budget_bytes < 1:
        raise ValueError("block_budget_bytes must be a positive integer")
    config = BuildConfig(merge_fan_in=merge_fan_in)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=False)
    started = perf_counter()
    write_json(output_dir / "status.json", {"status": "building", "algorithm": algorithm})
    partial_dir = output_dir / "partial"
    partial_dir.mkdir()

    bsbi = algorithm == "bsbi"
    term_ids, id_terms = {}, []
    pairs, postings = [], {}
    pair_bytes = getsizeof((0, 0))
    key_and_list_bytes = document_id_bytes = block_bytes = 0
    last_block_doc = None
    block_documents = block_tokens = 0
    partial_paths, blocks = [], []

    def flush(reason):
        nonlocal key_and_list_bytes, document_id_bytes, block_bytes
        nonlocal last_block_doc, block_documents, block_tokens
        if not block_tokens:
            return
        path = partial_dir / f"block-{len(partial_paths) + 1:05d}.jsonl"
        # The input's increasing docIDs make SPIMI lists sorted as they are built.
        rows = _bsbi_rows(pairs) if bsbi else ((term, postings[term]) for term in sorted(postings))
        posting_count = vocabulary = 0
        with path.open("wb") as target:
            for key, ids in rows:
                target.write(_json_bytes([key, ids]))
                posting_count += len(ids)
                vocabulary += 1
        blocks.append({
            "block": len(partial_paths) + 1, "file": path.relative_to(output_dir).as_posix(),
            "reason": reason, "block_bytes": block_bytes, "documents": block_documents,
            "tokens": block_tokens, "postings": posting_count, "vocabulary": vocabulary,
            "file_bytes": path.stat().st_size,
        })
        partial_paths.append(path)
        pairs.clear()
        postings.clear()
        key_and_list_bytes = document_id_bytes = block_bytes = 0
        last_block_doc = None
        block_documents = block_tokens = 0

    previous_doc = -1
    document_count = token_count = 0
    for document in documents:
        raw_id = document["id"]
        if isinstance(raw_id, str) and raw_id.isascii() and raw_id.isdigit():
            raw_id = int(raw_id)
        if type(raw_id) is not int or raw_id <= previous_doc:
            raise ValueError("Document IDs must be nonnegative integers in increasing order")
        doc_id = previous_doc = raw_id
        document_count += 1
        document_tokens = terms(document_text(document))
        token_count += len(document_tokens)
        for term in document_tokens:
            block_tokens += 1
            if doc_id != last_block_doc:
                last_block_doc = doc_id
                block_documents += 1
                document_id_bytes += getsizeof(doc_id)
            if bsbi:
                term_id = term_ids.get(term)
                if term_id is None:
                    term_id = term_ids[term] = len(id_terms)
                    id_terms.append(term)
                pairs.append((term_id, doc_id))
                block_bytes = getsizeof(pairs) + len(pairs) * pair_bytes + document_id_bytes
            else:
                posting = postings.get(term)
                if posting is None:
                    posting = postings[term] = []
                    posting.append(doc_id)
                    key_and_list_bytes += getsizeof(term) + getsizeof(posting)
                elif posting[-1] != doc_id:
                    before = getsizeof(posting)
                    posting.append(doc_id)
                    key_and_list_bytes += getsizeof(posting) - before
                else:
                    continue
                block_bytes = getsizeof(postings) + key_and_list_bytes + document_id_bytes
                del posting
            if block_bytes >= block_budget_bytes:
                flush("ram_budget")
    flush("end_of_input")

    trace = {"merge_stages": []}
    merged = _merge_all(partial_paths, output_dir, config, trace)
    dictionary, posting_count = {}, 0
    index = output_dir / "index.jsonl"
    with index.open("wb") as target:
        if merged is not None:
            with merged.open("rb") as source:
                for line in source:
                    key, ids = json.loads(line)
                    term = id_terms[key] if bsbi else key
                    dictionary[term] = {"offset": target.tell(), "df": len(ids)}
                    target.write(_json_bytes([term, ids]))
                    posting_count += len(ids)
    dictionary_path = output_dir / "dictionary.json"
    write_json(dictionary_path, dictionary)
    write_json(output_dir / "blocks.json", blocks)
    write_json(output_dir / "trace.json", trace)
    merges = trace["merge_stages"]
    stats = {
        "status": "complete", "algorithm": algorithm, "documents": document_count,
        "tokens": token_count, "vocabulary": len(dictionary), "postings": posting_count,
        "block_budget_bytes": block_budget_bytes, "max_block_bytes": max((b["block_bytes"] for b in blocks), default=0),
        "budget_flushes": sum(b["reason"] == "ram_budget" for b in blocks),
        "blocks": len(blocks), "intermediate_files": len(blocks) + len(merges),
        "intermediate_bytes": sum(b["file_bytes"] for b in blocks) + sum(stage["bytes"] for stage in merges),
        "final_index_bytes": index.stat().st_size + dictionary_path.stat().st_size,
        "merge_fan_in": merge_fan_in, "merge_passes": max((stage["pass"] for stage in merges), default=0),
        "build_seconds": perf_counter() - started,
    }
    write_json(output_dir / "stats.json", stats)
    write_json(output_dir / "status.json", {"status": "complete", "algorithm": algorithm})
    return stats
