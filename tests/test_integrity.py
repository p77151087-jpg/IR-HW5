"""Fingerprint and path boundaries, tested entirely against temporary files."""
from copy import deepcopy
import json
import os

import pytest

from ir_hw5 import catalog, data
from ir_hw5.io import sha256
from ir_hw5.text import document_text, terms
from ir_hw5.view_runs import index_reader, load_run as load_run_for_view


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


@pytest.fixture
def local_run(tmp_path, monkeypatch):
    """A completed, internally consistent fake project, never the real corpus."""
    root = tmp_path / "hw5"
    corpus = root / "data" / "reuters-21578"
    runs = root / "artifacts" / "runs"
    run = runs / "test-run"
    corpus.mkdir(parents=True)
    run.mkdir(parents=True)
    monkeypatch.setattr(data, "ROOT", root)
    monkeypatch.setattr(data, "DATA", corpus)
    monkeypatch.setattr(data, "RUNS", runs)
    monkeypatch.setattr(catalog, "ROOT", root)
    monkeypatch.setattr(catalog, "RUNS", runs)
    for relative in set(catalog.PRODUCER_FILES) | set(data.PREPROCESS_FILES):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"fixture content: {relative}\n", encoding="utf-8")
    document = {"id": "1", "title": "Crude oil", "body": "Oil exports", "topics": ["hidden"], "split": "train"}
    (corpus / "documents.jsonl").write_text(json.dumps(document) + "\n", encoding="utf-8")
    raw = corpus / "raw" / "reut2-000.sgm"
    raw.parent.mkdir()
    raw.write_text("<REUTERS>fixture</REUTERS>", encoding="utf-8")
    (corpus / "reuters21578.tar.gz").write_bytes(b"fixture archive")
    (corpus / "README.original.txt").write_text("fixture readme", encoding="utf-8")
    dataset = {"documents": 1, "counts": {"train": 1},
               "documents_sha256": sha256(corpus / "documents.jsonl"),
               "raw_sha256": {"raw/reut2-000.sgm": sha256(raw)},
               "archive_sha256": sha256(corpus / "reuters21578.tar.gz"),
               "readme_sha256": sha256(corpus / "README.original.txt")}
    write_json(corpus / "manifest.json", dataset)
    artifact = run / "bsbi" / "index.jsonl"
    artifact.parent.mkdir()
    artifact.write_text('["oil",[1]]\n', encoding="utf-8")
    manifest = {
        "status": "complete", "run_id": "test-run", "created_at_utc": "2026-11-13T00:00:00+00:00",
        "dataset_sha256": dataset["documents_sha256"],
        "dataset_manifest_sha256": sha256(corpus / "manifest.json"),
        "preprocessing_sha256": data.preprocessing_hashes(),
        "source_sha256": catalog.source_hashes(),
        "artifacts_sha256": {"bsbi/index.jsonl": sha256(artifact)},
        "validation": {"all_equal": True},
    }
    write_json(run / "manifest.json", manifest)
    return {"root": root, "data": corpus, "runs": runs, "run": run,
            "manifest": manifest, "artifact": artifact}


def test_unchanged_source_data_and_artifacts_are_accepted(local_run):
    assert data.verify_data(include_raw=True)["documents"] == 1
    assert catalog.load_run("test-run")["status"] == "complete"


def test_modified_documents_are_rejected(local_run):
    with (local_run["data"] / "documents.jsonl").open("a", encoding="utf-8") as stream:
        stream.write("\n")
    with pytest.raises(ValueError, match="資料指紋不符"):
        data.verify_data()
    with pytest.raises(ValueError, match="資料指紋不符"):
        catalog.load_run("test-run")


@pytest.mark.parametrize("relative", ["raw/reut2-000.sgm", "reuters21578.tar.gz", "README.original.txt"])
def test_modified_original_source_files_are_rejected(local_run, relative):
    path = local_run["data"] / relative
    path.write_bytes(path.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="原始資料指紋不符"):
        data.verify_data(include_raw=True)


def test_dataset_manifest_change_is_rejected(local_run):
    path = local_run["data"] / "manifest.json"
    dataset = json.loads(path.read_text(encoding="utf-8"))
    dataset["scope"] = "changed after indexing"
    write_json(path, dataset)
    with pytest.raises(ValueError, match="manifest 已變更"):
        catalog.load_run("test-run")


def test_run_cannot_point_to_another_corpus_hash(local_run):
    manifest = deepcopy(local_run["manifest"])
    manifest["dataset_sha256"] = "0" * 64
    write_json(local_run["run"] / "manifest.json", manifest)
    with pytest.raises(ValueError, match="資料來源指紋不符"):
        catalog.load_run("test-run")


@pytest.mark.parametrize("relative", ["ir_hw5/indexing.py", "ir_hw5/search.py", "ir_hw5/text.py", "resources/stopwords.json", "resources/queries.json"])
def test_changed_producer_or_preprocessing_is_rejected(local_run, relative):
    path = local_run["root"] / relative
    path.write_bytes(path.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="程式或前處理來源已變更"):
        catalog.load_run("test-run")


def test_modified_artifact_is_rejected(local_run):
    local_run["artifact"].write_text('["oil",[999]]\n', encoding="utf-8")
    with pytest.raises(ValueError, match="成品指紋不符"):
        catalog.load_run("test-run")


@pytest.mark.parametrize(("target", "message"), [
    ("artifact", "成品指紋不符"),
    ("documents", "資料指紋不符"),
    ("source", "程式或前處理來源已變更"),
])
def test_view_reuses_verification_and_rechecks_same_size_edits(local_run, monkeypatch, target, message):
    original_load = catalog.load_run
    checked = []

    def count_load(run_id):
        checked.append(run_id)
        return original_load(run_id)

    monkeypatch.setattr(catalog, "load_run", count_load)
    assert load_run_for_view("test-run")["status"] == "complete"
    assert load_run_for_view("test-run")["status"] == "complete"
    assert checked == ["test-run"]

    path = {
        "artifact": local_run["artifact"],
        "documents": local_run["data"] / "documents.jsonl",
        "source": local_run["root"] / "ir_hw5" / "indexing.py",
    }[target]
    before = path.stat()
    content = path.read_bytes()
    path.write_bytes(bytes([content[0] ^ 1]) + content[1:])
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    with pytest.raises(ValueError, match=message):
        load_run_for_view("test-run")
    assert checked == ["test-run", "test-run"]


def test_artifact_path_cannot_escape_the_run(local_run):
    outside = local_run["runs"] / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    manifest = deepcopy(local_run["manifest"])
    manifest["artifacts_sha256"] = {"../outside.txt": sha256(outside)}
    write_json(local_run["run"] / "manifest.json", manifest)
    with pytest.raises(ValueError, match="成品指紋不符"):
        catalog.load_run("test-run")
    with pytest.raises(ValueError, match="成品指紋不符"):
        load_run_for_view("test-run")


def test_view_reuses_reader_only_for_matching_artifact_fingerprints(local_run):
    directory = local_run["artifact"].parent
    manifest = local_run["manifest"]
    dictionary = directory / "dictionary.json"
    write_json(dictionary, {"oil": {"offset": 0, "df": 1}})
    write_json(directory / "status.json", {"status": "complete"})
    for name in ("dictionary.json", "status.json"):
        manifest["artifacts_sha256"][f"bsbi/{name}"] = sha256(directory / name)
    write_json(local_run["run"] / "manifest.json", manifest)

    first = index_reader(load_run_for_view("test-run"), "bsbi")
    assert first is index_reader(load_run_for_view("test-run"), "bsbi")
    assert first.query("oil", "SINGLE")["ids"] == [1]

    write_json(dictionary, {"coal": {"offset": 0, "df": 1}})
    with pytest.raises(ValueError, match="成品指紋不符"):
        load_run_for_view("test-run")
    local_run["artifact"].write_text('["coal",[1]]\n', encoding="utf-8")
    for name in ("dictionary.json", "index.jsonl"):
        manifest["artifacts_sha256"][f"bsbi/{name}"] = sha256(directory / name)
    write_json(local_run["run"] / "manifest.json", manifest)

    changed = index_reader(load_run_for_view("test-run"), "bsbi")
    assert changed is not first
    assert changed.query("coal", "SINGLE")["ids"] == [1]


@pytest.mark.parametrize("updates", [
    {"status": "building"}, {"run_id": "other-run"},
    {"validation": {"all_equal": False}},
])
def test_incomplete_misidentified_or_inconsistent_run_is_rejected(local_run, updates):
    manifest = {**local_run["manifest"], **updates}
    write_json(local_run["run"] / "manifest.json", manifest)
    with pytest.raises(ValueError):
        catalog.load_run("test-run")


@pytest.mark.parametrize("run_id", [
    "", ".", "..", "../escape", "..\\escape", "C:\\escape", "/absolute", "a/b", "a\\b",
    "has space", "colon:name", "a<b", "a>b", "a\"b", "a|b", "a?b", "a*b", "a\x00b", "x" * 65,
    "CON", "con.txt", "PRN", "AUX", "NUL", "COM1", "LPT9", "run.", "run..",
    None, 12,
])
def test_run_names_reject_traversal_and_windows_invalid_paths(local_run, run_id):
    with pytest.raises(ValueError):
        catalog.run_path(run_id)


@pytest.mark.parametrize("run_id", ["r", "reference-full-r1", "trial_01", "capacity.50000", "x" * 64])
def test_normal_run_names_stay_directly_inside_runs(local_run, run_id):
    target = catalog.run_path(run_id)
    assert target == local_run["runs"] / run_id
    assert target.resolve().parent == local_run["runs"].resolve()


def test_text_extraction_never_indexes_topics_dates_or_document_ids():
    document = {"id": "987654321", "title": "  Crude OIL  ", "body": "  Oil exports  ",
                "topics": ["secretcategory"], "date": "secretdate", "split": "secretpartition"}
    assert document_text(document) == "Crude OIL\nOil exports"
    assert terms(document_text(document)) == ["crude", "oil", "oil", "exports"]


def test_shared_preprocessing_has_fixed_unicode_negation_and_tf_behavior():
    assert terms("The OIL oil NO not without 12.5 company's co‐op e\u0301 Foo_Bar") == [
        "oil", "oil", "no", "not", "without", "12.5", "company's", "co-op", "é", "foo", "bar"
    ]
