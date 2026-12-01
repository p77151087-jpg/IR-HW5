"""Build BSBI with the active pairs and the persistent term table in one budget."""

import json
from pathlib import Path
from sys import getsizeof
from time import perf_counter

from .indexing import BuildConfig, _json_bytes, _merge_all
from .io import write_json
from .ram_split_indexing import _bsbi_rows
from .text import document_text, terms


BLOCK_AND_TERM_TABLE = "block_and_term_table"


def build_bsbi_with_term_table_budget(documents, output_dir, budget_bytes, merge_fan_in):
    """Spill after the accounted Python index structures reach the threshold."""
    if type(budget_bytes) is not int or budget_bytes < 1:
        raise ValueError("budget_bytes must be a positive integer")
    config = BuildConfig(merge_fan_in=merge_fan_in)
    output_dir = Path(output_dir)
    partial_dir = output_dir / "partial"
    output_dir.mkdir(parents=True, exist_ok=False)
    partial_dir.mkdir()
    started = perf_counter()
    write_json(output_dir / "status.json", {"status": "building", "algorithm": "bsbi"})

    term_ids, id_terms = {}, []
    term_objects_bytes = 0
    term_table_bytes = getsizeof(term_ids) + getsizeof(id_terms)
    pairs, blocks, partial_paths = [], [], []
    pair_size = getsizeof((0, 0))
    block_docs = document_id_bytes = shared_id_bytes = 0
    last_block_doc = None
    pending_shared_ids = {}

    def flush(reason):
        nonlocal block_docs, document_id_bytes, shared_id_bytes, last_block_doc
        block_bytes = getsizeof(pairs) + len(pairs) * pair_size + document_id_bytes
        path = partial_dir / f"block-{len(blocks) + 1:05d}.jsonl"
        posting_count = vocabulary = 0
        with path.open("wb") as target:
            for key, ids in _bsbi_rows(pairs):
                target.write(_json_bytes([key, ids]))
                posting_count += len(ids)
                vocabulary += 1
        blocks.append({
            "block": len(blocks) + 1, "file": path.relative_to(output_dir).as_posix(),
            "reason": reason, "block_bytes": block_bytes, "documents": block_docs,
            "tokens": len(pairs), "postings": posting_count, "vocabulary": vocabulary,
            "term_table_bytes": term_table_bytes, "global_vocabulary": len(term_ids),
            "shared_document_id_bytes": shared_id_bytes,
            "budget_used_bytes": block_bytes + term_table_bytes - shared_id_bytes,
            "file_bytes": path.stat().st_size,
        })
        partial_paths.append(path)
        pairs.clear()
        pending_shared_ids.clear()
        block_docs = document_id_bytes = shared_id_bytes = 0
        last_block_doc = None

    previous_doc = -1
    document_count = token_count = 0
    for document in documents:
        doc_id = document["id"]
        if isinstance(doc_id, str) and doc_id.isascii() and doc_id.isdigit():
            doc_id = int(doc_id)
        if type(doc_id) is not int or doc_id <= previous_doc:
            raise ValueError("Document IDs must be nonnegative integers in increasing order")
        previous_doc = doc_id
        document_count += 1
        document_tokens = terms(document_text(document))
        token_count += len(document_tokens)
        for term in document_tokens:
            if doc_id != last_block_doc:
                last_block_doc = doc_id
                block_docs += 1
                document_id_bytes += getsizeof(doc_id)
                # Only CPython's cached nonnegative integers can be shared with len(id_terms).
                if doc_id <= 256:
                    if doc_id >= len(id_terms):
                        pending_shared_ids[doc_id] = doc_id
                    elif term_ids[id_terms[doc_id]] is doc_id:
                        shared_id_bytes += getsizeof(doc_id)

            term_id = term_ids.get(term)
            if term_id is None:
                term_id = term_ids[term] = len(id_terms)
                id_terms.append(term)
                term_objects_bytes += getsizeof(term) + getsizeof(term_id)
                term_table_bytes = getsizeof(term_ids) + getsizeof(id_terms) + term_objects_bytes
                if term_table_bytes >= budget_bytes:
                    raise MemoryError(
                        f"BSBI global term table reached the {budget_bytes:,} B budget at "
                        f"document {doc_id:,} ({term_table_bytes:,} B, {len(term_ids):,} terms). "
                        "Writing a block cannot reclaim this table."
                    )
                if pending_shared_ids.get(term_id) is term_id:
                    shared_id_bytes += getsizeof(term_id)
            pairs.append((term_id, doc_id))
            block_bytes = getsizeof(pairs) + len(pairs) * pair_size + document_id_bytes
            if block_bytes + term_table_bytes - shared_id_bytes >= budget_bytes:
                flush("ram_budget")
    if pairs:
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
                    term = id_terms[key]
                    dictionary[term] = {"offset": target.tell(), "df": len(ids)}
                    target.write(_json_bytes([term, ids]))
                    posting_count += len(ids)
    dictionary_path = output_dir / "dictionary.json"
    write_json(dictionary_path, dictionary)
    write_json(output_dir / "blocks.json", blocks)
    write_json(output_dir / "trace.json", trace)
    merges = trace["merge_stages"]
    stats = {
        "status": "complete", "algorithm": "bsbi", "documents": document_count,
        "tokens": token_count, "vocabulary": len(dictionary), "postings": posting_count,
        "block_budget_bytes": budget_bytes, "block_budget_scope": BLOCK_AND_TERM_TABLE,
        "max_block_bytes": max((block["block_bytes"] for block in blocks), default=0),
        "max_budget_used_bytes": max((block["budget_used_bytes"] for block in blocks), default=0),
        "budget_flushes": sum(block["reason"] == "ram_budget" for block in blocks),
        "blocks": len(blocks), "intermediate_files": len(blocks) + len(merges),
        "intermediate_bytes": sum(block["file_bytes"] for block in blocks) + sum(stage["bytes"] for stage in merges),
        "final_index_bytes": index.stat().st_size + dictionary_path.stat().st_size,
        "merge_fan_in": merge_fan_in, "merge_passes": max((stage["pass"] for stage in merges), default=0),
        "build_seconds": perf_counter() - started,
    }
    write_json(output_dir / "stats.json", stats)
    write_json(output_dir / "status.json", {"status": "complete", "algorithm": "bsbi"})
    return stats
