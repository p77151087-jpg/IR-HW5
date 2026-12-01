"""Stream the independently copied corpus; no HW4 imports or network access."""
from collections import Counter
from functools import lru_cache
import json
from pathlib import Path

from .io import read_json, sha256, write_json

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "reuters-21578"
RUNS = ROOT / "artifacts" / "runs"
PREPROCESS_FILES = ("ir_hw5/text.py", "resources/stopwords.json")


def preprocessing_hashes():
    return {name: sha256(ROOT / name) for name in PREPROCESS_FILES}


def corpus_manifest():
    return read_json(DATA / "manifest.json")


def verify_data(include_raw=False):
    manifest = corpus_manifest()
    if sha256(DATA / "documents.jsonl") != manifest["documents_sha256"]:
        raise ValueError("Reuters 資料指紋不符，拒絕使用。")
    if include_raw:
        paths = {**manifest["raw_sha256"], "reuters21578.tar.gz": manifest["archive_sha256"],
                 "README.original.txt": manifest["readme_sha256"]}
        for name, expected in paths.items():
            if sha256(DATA / name) != expected:
                raise ValueError(f"Reuters 原始資料指紋不符：{name}")
    return manifest


def iter_documents(limit=None):
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 1):
        raise ValueError("document limit must be a positive integer")
    previous = 0
    with (DATA / "documents.jsonl").open(encoding="utf-8") as stream:
        for count, line in enumerate(stream, 1):
            if limit is not None and count > limit:
                break
            doc = json.loads(line)
            doc_id = int(doc["id"])
            if doc_id <= previous:
                raise ValueError("Corpus document IDs must be strictly increasing")
            previous = doc_id
            yield doc


def prepare_summary():
    from .text import document_text, terms
    manifest = verify_data(include_raw=True)
    vocabulary, splits, offsets = set(), Counter(), {}
    count = tokens = empty = 0
    with (DATA / "documents.jsonl").open("rb") as stream:
        while True:
            offset = stream.tell()
            line = stream.readline()
            if not line:
                break
            doc = json.loads(line)
            sequence = terms(document_text(doc))
            vocabulary.update(sequence)
            tokens += len(sequence)
            empty += not sequence
            count += 1
            splits[doc["split"]] += 1
            if doc["id"] in offsets:
                raise ValueError("Duplicate document ID")
            offsets[doc["id"]] = [offset, len(line)]
    if count != 21578 or dict(splits) != manifest["counts"]:
        raise ValueError("Corpus counts mismatch")
    write_json(DATA / "document_offsets.json", offsets)
    summary = {"documents": count, "vocabulary": len(vocabulary), "tokens": tokens,
               "empty_documents": empty, "split_counts": dict(splits),
               "documents_sha256": manifest["documents_sha256"],
               "preprocessing_sha256": preprocessing_hashes(),
               "offsets_sha256": sha256(DATA / "document_offsets.json"),
               "scope": "All 21,578 documents; TITLE+BODY only, no topics/date/ID tokens."}
    write_json(DATA / "summary.json", summary)
    return summary


def corpus_summary():
    summary = read_json(DATA / "summary.json")
    if summary["documents_sha256"] != corpus_manifest()["documents_sha256"] or summary["preprocessing_sha256"] != preprocessing_hashes():
        raise ValueError("資料概況已過期，請重新準備資料。")
    return summary


@lru_cache(maxsize=1)
def _offsets():
    summary = corpus_summary()
    if sha256(DATA / "document_offsets.json") != summary["offsets_sha256"]:
        raise ValueError("Document offsets fingerprint mismatch")
    return read_json(DATA / "document_offsets.json")


def get_document(doc_id):
    location = _offsets().get(str(doc_id))
    if location is None:
        return None
    with (DATA / "documents.jsonl").open("rb") as stream:
        stream.seek(location[0])
        doc = json.loads(stream.read(location[1]))
    if str(doc["id"]) != str(doc_id):
        raise ValueError("Document offset points to an incorrect ID")
    return doc
