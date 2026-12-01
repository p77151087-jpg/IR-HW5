"""Offset-based access and Boolean queries over an on-disk inverted index."""
from __future__ import annotations

from pathlib import Path
import hashlib
import json

from .text import terms as tokenize


class IndexReader:
    def __init__(self, directory):
        self.directory = Path(directory)
        status_path = self.directory / "status.json"
        if status_path.exists() and json.loads(status_path.read_text(encoding="utf-8"))["status"] != "complete":
            raise ValueError("Index build is incomplete")
        self.dictionary = json.loads((self.directory / "dictionary.json").read_text(encoding="utf-8"))

    def terms(self):
        return sorted(self.dictionary)

    def postings(self, term):
        entry = self.dictionary.get(term)
        if entry is None:
            return []
        with (self.directory / "index.jsonl").open("rb") as source:
            source.seek(entry["offset"])
            stored_term, posting = json.loads(source.readline())
        if stored_term != term or len(posting) != entry["df"]:
            raise ValueError("Index dictionary does not match postings")
        return posting

    def query(self, text, mode="AND"):
        mode = mode.upper()
        if mode not in {"SINGLE", "AND", "OR"}:
            raise ValueError("Query mode must be SINGLE, AND or OR")
        words = list(dict.fromkeys(tokenize(text)))
        if mode == "SINGLE" and words and len(words) != 1:
            raise ValueError("Single-term query requires exactly one normalized term")
        oov = [word for word in words if word not in self.dictionary]
        if not words:
            ids = []
        elif mode == "SINGLE":
            ids = self.postings(words[0])
        elif mode == "AND":
            if oov:
                ids = []
            else:
                ordered = sorted(words, key=lambda word: self.dictionary[word]["df"])
                matches = set(self.postings(ordered[0]))
                for word in ordered[1:]:
                    matches.intersection_update(self.postings(word))
                    if not matches:
                        break
                ids = sorted(matches)
        else:
            matches = set()
            for word in words:
                matches.update(self.postings(word))
            ids = sorted(matches)
        return {"terms": words, "ids": ids, "oov": oov}

    def signature(self):
        """Hash sorted semantic rows, independent of physical record order."""
        digest = hashlib.sha256()
        with (self.directory / "index.jsonl").open("rb") as source:
            for term in sorted(self.dictionary):
                entry = self.dictionary[term]
                source.seek(entry["offset"])
                stored_term, posting = json.loads(source.readline())
                if stored_term != term or len(posting) != entry["df"]:
                    raise ValueError("Index dictionary does not match postings")
                canonical = json.dumps([term, posting], ensure_ascii=False, separators=(",", ":")) + "\n"
                digest.update(canonical.encode("utf-8"))
        return digest.hexdigest()
