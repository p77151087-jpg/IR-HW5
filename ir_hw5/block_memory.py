"""Reconstruct RAM estimates from verified index artifacts."""

from functools import lru_cache
from itertools import islice
import json
from sys import getsizeof
from typing import NamedTuple


class BSBITermTableMemory(NamedTuple):
    table_bytes: int
    shared_document_id_bytes: int


@lru_cache(maxsize=16)
def _saved_block_memory(method, path, _fingerprint, tokens):
    document_ids = set()
    terms = {}
    term_ids = []
    postings_count = vocabulary = term_bytes = list_bytes = 0
    with path.open(encoding="utf-8") as source:
        for line in source:
            term, ids = json.loads(line)
            document_ids.update(ids)
            postings_count += len(ids)
            vocabulary += 1
            if method == "spimi":
                terms[term] = None
                term_bytes += getsizeof(term)
                # Comprehensions grow by appending so the size includes reserved slots.
                list_bytes += getsizeof([None for _ in ids])
            else:
                term_ids.append(term)

    shared_id_bytes = None
    if method == "bsbi":
        components = {
            "pair_array": getsizeof([None for _ in range(tokens)]),
            "pair_tuples": tokens * getsizeof((0, 0)),
        }
        if all(term_id == index for index, term_id in enumerate(term_ids)):
            id_objects = {doc_id: doc_id for doc_id in document_ids}
            # CPython can reuse small integer objects in both structures.
            shared_id_bytes = sum(getsizeof(term_id) for term_id in term_ids
                                  if id_objects.get(term_id) is term_id)
    else:
        components = {"hash_table": getsizeof(terms), "term_strings": term_bytes, "posting_lists": list_bytes}
    components["document_ids"] = sum(map(getsizeof, document_ids))
    counts = {"documents": len(document_ids), "postings": postings_count, "vocabulary": vocabulary,
              "block_bytes": sum(components.values())}
    return components, counts, shared_id_bytes


def _reconciled_block_memory(method, path, fingerprint, block):
    components, counts, shared_id_bytes = _saved_block_memory(method, path, fingerprint, block["tokens"])
    if all(block[name] == value for name, value in counts.items()):
        return components, shared_id_bytes
    return None, None


def estimate_block_memory(method, path, fingerprint, block):
    """Return component sizes when they reconcile with the saved totals."""
    components, _ = _reconciled_block_memory(method, path, fingerprint, block)
    return components.copy() if components is not None else None


@lru_cache(maxsize=16)
def _saved_term_table_bytes(path, _fingerprint, vocabulary):
    term_to_id, id_to_term = {}, []
    with path.open(encoding="utf-8") as source:
        for line in islice(source, vocabulary):
            term, _ = json.loads(line)
            term_to_id[term] = len(id_to_term)
            id_to_term.append(term)
    if len(term_to_id) != vocabulary:
        return None
    # Both containers reference the same word strings.
    return (getsizeof(term_to_id) + getsizeof(id_to_term)
            + sum(map(getsizeof, id_to_term)) + sum(map(getsizeof, term_to_id.values())))


def estimate_bsbi_term_table(partial_path, partial_fingerprint, first_block, index_path, index_fingerprint):
    """Estimate the global table at the first spill using the final index's term-ID order."""
    if first_block["block"] != 1:
        return None
    _, shared_id_bytes = _reconciled_block_memory("bsbi", partial_path, partial_fingerprint, first_block)
    if shared_id_bytes is None:
        return None
    # Terms receive consecutive IDs from zero. The first block used that prefix,
    # and the final BSBI index writes words in increasing term-ID order.
    table_bytes = _saved_term_table_bytes(index_path, index_fingerprint, first_block["vocabulary"])
    if table_bytes is None:
        return None
    return BSBITermTableMemory(table_bytes, shared_id_bytes)
