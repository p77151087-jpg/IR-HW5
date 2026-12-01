"""HW4 preprocessing rules, copied locally; no runtime dependence on HW4."""
from functools import lru_cache
import unicodedata
import regex

from .data import ROOT
from .io import read_json

TOKEN_RE = regex.compile(r"\p{N}+(?:\.\p{N}+)+|[\p{L}\p{N}][\p{L}\p{M}\p{N}]*(?:[-‐‑'’][\p{L}\p{N}][\p{L}\p{M}\p{N}]*)*")


def normalize(text):
    return unicodedata.normalize("NFC", text).casefold().replace("’", "'").replace("‐", "-").replace("‑", "-")


@lru_cache(maxsize=1)
def stopwords():
    return frozenset(read_json(ROOT / "resources" / "stopwords.json")["words"])


def terms(text):
    return [word for match in TOKEN_RE.finditer(text) if (word := normalize(match.group())) not in stopwords()]


def document_blocks(document):
    title, body = document.get("title", "").strip(), document.get("body", "").strip()
    return [part for part in (title, body) if part]


def document_text(document):
    return "\n".join(document_blocks(document))
