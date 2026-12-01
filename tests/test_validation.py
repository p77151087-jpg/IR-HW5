"""Check that independent verification catches shared indexing mistakes."""
from copy import deepcopy
import json

import pytest

from scripts.verify_hw5 import (
    build_reference, canonical_signature, expected_query, source_documents,
    validate_physical_index, validate_postings, validate_queries,
)


class FakeReader:
    def __init__(self, postings, wrong_query=False):
        self.values = deepcopy(postings)
        self.dictionary = {term: {"df": len(ids), "offset": 0}
                           for term, ids in postings.items()}
        self.wrong_query = wrong_query

    def postings(self, term):
        return self.values.get(term, [])

    def query(self, text, mode="AND"):
        normalized, ids = expected_query(self.values, text, mode)
        return {"terms": normalized, "ids": [] if self.wrong_query else ids,
                "oov": sorted(set(normalized) - self.values.keys())}


def test_reference_uses_text_and_membership_without_topics_or_duplicate_tf():
    expected, ids, summary = build_reference([
        {"id": "1", "title": "Crude oil", "body": "oil oil exports", "topics": ["secretlabel"], "split": "train"},
        {"id": "3", "title": "Wheat", "body": "grain oil", "split": "unused"},
        {"id": "8", "title": "", "body": "", "split": "test"},
    ])
    assert ids == {1, 3, 8}
    assert expected["oil"] == [1, 3]
    assert "secretlabel" not in expected
    assert summary["documents"] == 3
    assert summary["empty_documents"] == 1
    assert summary["split_counts"] == {"train": 1, "unused": 1, "test": 1}


def test_oracle_rejects_the_same_missing_term_in_every_method():
    expected = {"oil": [1, 2], "wheat": [2]}
    for name in ("basic", "bsbi", "spimi"):
        with pytest.raises(AssertionError, match="Vocabulary mismatch"):
            validate_postings(FakeReader({"oil": [1, 2]}), expected, {1, 2})


@pytest.mark.parametrize("values,error", [
    ([2, 1], "Unsorted or duplicate"),
    ([1, 1, 2], "Unsorted or duplicate"),
    ([1, 9], "Out-of-scope"),
    ([1], "Postings mismatch"),
    (["1", 2], "Non-integer"),
])
def test_postings_checks_order_scope_type_and_source(values, error):
    reader = FakeReader({"oil": values})
    with pytest.raises(AssertionError, match=error):
        validate_postings(reader, {"oil": [1, 2]}, {1, 2})


def test_df_and_canonical_signature_are_checked():
    expected = {"oil": [1, 2], "wheat": [2]}
    reader = FakeReader(expected)
    result = validate_postings(reader, expected, {1, 2})
    assert result["checked_postings"] == 3
    assert result["canonical_signature"] == canonical_signature(expected)
    reader.dictionary["oil"]["df"] = 999
    with pytest.raises(AssertionError, match="DF mismatch"):
        validate_postings(reader, expected, {1, 2})


def test_query_oracle_covers_boolean_oov_empty_and_repeated_terms():
    expected = {"oil": [1, 2], "wheat": [2, 3]}
    queries = [{"id": "Q01", "text": "oil wheat"}]
    results = validate_queries({"bsbi": FakeReader(expected), "spimi": FakeReader(expected)}, expected, queries)
    assert len(results) == 9
    assert results[1]["expected_count"] == 1
    assert results[2]["expected_count"] == 3
    assert all(row["consistent"] for row in results)
    with pytest.raises(AssertionError, match="query differs"):
        validate_queries({"bsbi": FakeReader(expected, wrong_query=True)}, expected, queries)


def test_source_loader_limit_and_duplicate_ids(tmp_path):
    path = tmp_path / "documents.jsonl"
    rows = [{"id": "1", "title": "oil", "body": ""},
            {"id": "1", "title": "wheat", "body": ""}]
    path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    assert len(list(source_documents(path, 1))) == 1
    with pytest.raises(ValueError, match="duplicate source document"):
        build_reference(source_documents(path))
    with pytest.raises(ValueError, match="positive"):
        list(source_documents(path, 0))


def test_physical_scan_detects_orphan_or_duplicate_rows_and_wrong_offsets(tmp_path):
    expected = {"oil": [1, 2]}
    path = tmp_path / "index.jsonl"
    row = json.dumps(["oil", [1, 2]]) + "\n"
    path.write_text(row, encoding="utf-8")
    dictionary = {"oil": {"offset": 0, "df": 2}}
    (tmp_path / "dictionary.json").write_text(json.dumps(dictionary), encoding="utf-8")
    assert validate_physical_index(tmp_path, dictionary, expected)["physical_rows"] == 1
    path.write_text(row + row, encoding="utf-8")
    with pytest.raises(AssertionError, match="Duplicate physical"):
        validate_physical_index(tmp_path, dictionary, expected)
    path.write_text(row + json.dumps(["orphan", [1]]) + "\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="Orphan physical"):
        validate_physical_index(tmp_path, dictionary, expected)
    path.write_text(row, encoding="utf-8")
    dictionary["oil"]["offset"] = 12
    with pytest.raises(AssertionError, match="Incorrect byte offset"):
        validate_physical_index(tmp_path, dictionary, expected)
