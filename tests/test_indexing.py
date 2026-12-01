from pathlib import Path
import json
import random

import pytest

from ir_hw5.indexing import BuildConfig, build_index
from ir_hw5.search import IndexReader


def documents():
    return [
        {"id": "8", "title": "Oil oil", "body": "wheat trade oil"},
        {"id": "2", "title": "Trade", "body": "grain wheat"},
        {"id": "11", "title": "OIL", "body": "grain merger"},
        {"id": "0", "title": "", "body": ""},
    ]


@pytest.mark.parametrize("algorithm", ["bsbi", "spimi"])
def test_complete_semantics_equal_basic_with_many_merge_passes(tmp_path, algorithm):
    config = BuildConfig(block_docs=1, capacity=2, merge_fan_in=2)
    build_index(iter(documents()), tmp_path / "basic", "basic", config)
    stats = build_index(iter(documents()), tmp_path / algorithm, algorithm, config)
    base, actual = IndexReader(tmp_path / "basic"), IndexReader(tmp_path / algorithm)
    assert actual.signature() == base.signature()
    assert actual.postings("oil") == [8, 11]
    assert actual.postings("wheat") == [2, 8]
    assert stats["merge_passes"] >= 2
    assert stats["documents"] == 4
    assert stats["final_index_bytes"] == sum((tmp_path / algorithm / p).stat().st_size
                                               for p in ("index.jsonl", "dictionary.json"))
    for word in actual.terms():
        posting = actual.postings(word)
        assert posting == sorted(set(posting))


def test_bsbi_sorts_numeric_pairs_and_uses_global_term_ids(tmp_path):
    build_index(documents(), tmp_path / "index", "bsbi", BuildConfig(1, 50, 2))
    trace = json.loads((tmp_path / "index/trace.json").read_text(encoding="utf-8"))
    assert trace["sorted_pairs"] == sorted(trace["raw_pairs"])
    term_ids = {row["term"]: row["term_id"] for row in trace["term_id_examples"]}
    oil_term_id = term_ids["oil"]
    rows = []
    for path in (tmp_path / "index/partial").glob("*.jsonl"):
        rows.extend(json.loads(line) for line in path.read_text(encoding="utf-8").splitlines())
    assert [posting for term_id, posting in rows if term_id == oil_term_id] == [[8], [11]]


@pytest.mark.parametrize("algorithm", ["bsbi", "spimi"])
def test_single_large_document_splits_at_entry_capacity(tmp_path, algorithm):
    docs = [{"id": "9", "title": "", "body": "alpha beta gamma alpha beta delta epsilon alpha"}]
    stats = build_index(docs, tmp_path / algorithm, algorithm, BuildConfig(100, 2, 2))
    assert stats["blocks"] >= 3
    blocks = json.loads((tmp_path / algorithm / "blocks.json").read_text(encoding="utf-8"))
    key = "pairs" if algorithm == "bsbi" else "postings"
    assert all(block[key] <= 2 for block in blocks)
    reader = IndexReader(tmp_path / algorithm)
    assert reader.postings("alpha") == [9]
    assert reader.postings("epsilon") == [9]


def test_boolean_queries_empty_oov_repetition_and_normalization(tmp_path):
    build_index(documents(), tmp_path / "basic", "basic")
    reader = IndexReader(tmp_path / "basic")
    assert reader.query("OIL", "SINGLE")["ids"] == [8, 11]
    assert reader.query("oil wheat", "AND")["ids"] == [8]
    assert reader.query("oil wheat", "OR")["ids"] == [2, 8, 11]
    assert reader.query("oil unknownzz", "AND")["ids"] == []
    assert reader.query("oil unknownzz", "OR")["ids"] == [8, 11]
    assert reader.query("oil unknownzz", "OR")["oov"] == ["unknownzz"]
    assert reader.query("oil oil", "SINGLE")["ids"] == [8, 11]
    assert reader.query("the", "AND")["ids"] == []
    assert reader.query("", "SINGLE")["ids"] == []
    with pytest.raises(ValueError):
        reader.query("oil wheat", "SINGLE")
    with pytest.raises(ValueError):
        reader.query("oil", "XOR")


@pytest.mark.parametrize("algorithm", ["basic", "bsbi", "spimi"])
def test_empty_corpus_and_refuse_overwrite(tmp_path, algorithm):
    destination = tmp_path / algorithm
    stats = build_index([], destination, algorithm)
    assert stats["documents"] == 0
    assert IndexReader(destination).terms() == []
    assert IndexReader(destination).query("oil")["ids"] == []
    with pytest.raises(FileExistsError):
        build_index([], destination, algorithm)


@pytest.mark.parametrize("doc_id", [-1, True, "x", None, 1.2])
def test_reject_invalid_document_ids(tmp_path, doc_id):
    with pytest.raises(ValueError):
        build_index([{"id": doc_id, "title": "oil"}], tmp_path / "bad", "spimi")
    with pytest.raises(ValueError, match="incomplete"):
        IndexReader(tmp_path / "bad")


def test_reject_duplicate_numeric_document_ids(tmp_path):
    with pytest.raises(ValueError, match="duplicate"):
        build_index([{"id": "01", "title": "oil"}, {"id": 1, "title": "wheat"}],
                    tmp_path / "bad", "bsbi")


@pytest.mark.parametrize("kwargs", [{"capacity": 0}, {"block_docs": -1}, {"merge_fan_in": 1}, {"capacity": True}])
def test_validate_configuration(kwargs):
    with pytest.raises(ValueError):
        BuildConfig(**kwargs)


def test_randomized_documents_match_independent_oracle(tmp_path):
    rng = random.Random(415)
    words = ["alpha", "beta", "gamma", "delta", "epsilon", "omega", "zeta"]
    ids = list(range(90))
    rng.shuffle(ids)
    docs, oracle = [], {}
    for doc_id in ids:
        tokens = rng.choices(words, k=rng.randrange(0, 35))
        docs.append({"id": doc_id, "title": "", "body": " ".join(tokens)})
        for word in set(tokens):
            oracle.setdefault(word, set()).add(doc_id)
    for algorithm in ("basic", "bsbi", "spimi"):
        destination = tmp_path / algorithm
        build_index(iter(docs), destination, algorithm, BuildConfig(4, 13, 3))
        reader = IndexReader(destination)
        assert reader.terms() == sorted(oracle)
        assert {term: reader.postings(term) for term in reader.terms()} == {
            term: sorted(doc_ids) for term, doc_ids in oracle.items()
        }
