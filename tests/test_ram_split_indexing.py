from sys import getsizeof

import pytest

from ir_hw5.block_memory import estimate_block_memory, estimate_bsbi_term_table
from ir_hw5.io import read_json, sha256
from ir_hw5.ram_split_indexing import build_ram_split_index
from ir_hw5.ram_split_total_indexing import build_bsbi_with_term_table_budget
from ir_hw5.search import IndexReader
from scripts.verify_hw5 import build_reference, validate_physical_index


def test_ram_cut_inside_document_preserves_postings_in_both_builders(tmp_path):
    documents = [
        {"id": "1", "body": "quasar andromeda " + "quasar " * 79 + "nebula"},
        {"id": 2, "body": "quasar nebula copper"},
        {"id": 3, "body": ""},
    ]
    reference, _, counts = build_reference(documents)
    budget = 512
    statistics = {}
    for method in ("bsbi", "spimi"):
        directory = tmp_path / method
        stats = build_ram_split_index(documents, directory, method, budget, merge_fan_in=2)
        blocks = read_json(directory / "blocks.json")
        assert stats["blocks"] == len(blocks)
        assert stats["tokens"] == sum(block["tokens"] for block in blocks) == counts["tokens"]
        assert stats["max_block_bytes"] == max(block["block_bytes"] for block in blocks)
        assert all(block["reason"] == "ram_budget" and block["block_bytes"] >= budget for block in blocks[:-1])
        if blocks[-1]["reason"] == "end_of_input":
            assert blocks[-1]["block_bytes"] < budget
        first = blocks[0]
        partial = directory / first["file"]
        fingerprint = sha256(partial)
        footprint = estimate_block_memory(method, partial, fingerprint, first)
        assert sum(footprint.values()) == first["block_bytes"]
        assert footprint["document_ids"] == first["documents"] * getsizeof(1)
        if method == "bsbi":
            assert footprint["pair_tuples"] == first["tokens"] * getsizeof((0, 0))
            index = directory / "index.jsonl"
            vocab = estimate_bsbi_term_table(partial, fingerprint, first, index, sha256(index))
            first_terms = [term for term in ("quasar", "andromeda")]
            first_ids = {term: number for number, term in enumerate(first_terms)}
            assert first["vocabulary"] == len(first_terms) < stats["vocabulary"]
            assert vocab.table_bytes == (getsizeof(first_terms) + getsizeof(first_ids)
                                         + sum(map(getsizeof, first_terms)) + sum(map(getsizeof, first_ids.values())))
            assert vocab.shared_document_id_bytes == getsizeof(1)
        else:
            assert set(footprint) == {"hash_table", "term_strings", "posting_lists", "document_ids"}
        assert estimate_block_memory(method, partial, fingerprint,
                                     {**first, "block_bytes": first["block_bytes"] + 1}) is None
        reader = IndexReader(directory)
        validate_physical_index(directory, reader.dictionary, reference)
        assert reader.query("quasar", "SINGLE")["ids"] == [1, 2]
        statistics[method] = stats
    assert statistics["bsbi"]["blocks"] > statistics["spimi"]["blocks"]
    assert statistics["bsbi"]["merge_passes"] > 1


def test_spimi_charges_word_bytes_even_if_entry_count_is_the_same(tmp_path):
    for name, term, reason in (("short", "copper", "end_of_input"), ("long", "z" * 300, "ram_budget")):
        output = tmp_path / name
        build_ram_split_index([{"id": 1, "body": term}], output, "spimi", 400, merge_fan_in=2)
        block, = read_json(output / "blocks.json")
        assert block["reason"] == reason
        assert block["tokens"] == block["postings"] == 1


def test_bsbi_charges_the_persistent_table_at_every_spill(tmp_path):
    documents = [
        {"id": "1", "body": "quasar andromeda " + "quasar " * 50},
        {"id": 2, "body": "quasar andromeda"},
    ]
    budget = 896
    output = tmp_path / "bsbi"
    stats = build_bsbi_with_term_table_budget(documents, output, budget, merge_fan_in=2)
    blocks = read_json(output / "blocks.json")
    assert len(blocks) > 1
    assert blocks[0]["block_bytes"] < budget <= blocks[0]["budget_used_bytes"]
    assert blocks[0]["shared_document_id_bytes"] == getsizeof(1)
    assert all(block["global_vocabulary"] == 2 for block in blocks)
    assert all(block["term_table_bytes"] == blocks[0]["term_table_bytes"] for block in blocks)
    for block in blocks:
        assert block["budget_used_bytes"] == (
            block["block_bytes"] + block["term_table_bytes"] - block["shared_document_id_bytes"]
        )
        assert (block["budget_used_bytes"] >= budget) == (block["reason"] == "ram_budget")
    assert stats["max_budget_used_bytes"] == max(block["budget_used_bytes"] for block in blocks)
    reference, _, _ = build_reference(documents)
    validate_physical_index(output, IndexReader(output).dictionary, reference)


def test_bsbi_reports_when_flushing_cannot_make_room_for_the_term_table(tmp_path):
    with pytest.raises(MemoryError, match="global term table reached"):
        build_bsbi_with_term_table_budget(
            [{"id": 1, "body": "galaxy"}], tmp_path / "bsbi", 256, merge_fan_in=2,
        )
