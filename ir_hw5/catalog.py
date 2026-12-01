"""Completed, fingerprint-bound index runs."""
import re
from .data import ROOT, RUNS, preprocessing_hashes, verify_data
from .io import read_json, sha256

PRODUCER_FILES = ("ir_hw5/indexing.py", "ir_hw5/search.py", "ir_hw5/text.py", "ir_hw5/data.py",
                  "ir_hw5/experiments.py", "ir_hw5/worker.py", "ir_hw5/io.py", "ir_hw5/catalog.py",
                  "resources/stopwords.json", "resources/queries.json")


def source_hashes():
    return {name: sha256(ROOT / name) for name in PRODUCER_FILES}


def run_path(run_id):
    if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", run_id):
        raise ValueError("實驗名稱限 1–64 個英數字、點、底線或連字號，開頭須為英數字。")
    reserved = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
    if run_id.endswith(".") or run_id.split(".")[0].upper() in reserved:
        raise ValueError("實驗名稱不可使用 Windows 保留名稱或以點結尾。")
    target = RUNS / run_id
    if target.resolve().parent != RUNS.resolve():
        raise ValueError("Invalid experiment path")
    return target


def load_queries():
    return read_json(ROOT / "resources" / "queries.json")


def available_runs():
    rows = []
    if RUNS.exists():
        for path in RUNS.iterdir():
            if not path.is_dir() or not (path / "manifest.json").exists():
                continue
            try:
                manifest = read_json(path / "manifest.json")
                if manifest.get("status") == "complete" and manifest.get("run_id") == path.name:
                    rows.append(manifest)
            except (OSError, ValueError):
                continue
    return sorted(rows, key=lambda row: row.get("created_at_utc", ""), reverse=True)


def load_run(run_id):
    path = run_path(run_id)
    manifest = read_json(path / "manifest.json")
    if manifest.get("status") != "complete" or manifest.get("run_id") != run_id:
        raise ValueError("索引尚未完成或實驗名稱不符。")
    dataset = verify_data()
    if manifest.get("dataset_sha256") != dataset["documents_sha256"]:
        raise ValueError("索引與資料來源指紋不符。")
    if manifest.get("dataset_manifest_sha256") != sha256(ROOT / "data/reuters-21578/manifest.json"):
        raise ValueError("資料 manifest 已變更，拒絕使用既有索引。")
    if manifest.get("preprocessing_sha256") != preprocessing_hashes() or manifest.get("source_sha256") != source_hashes():
        raise ValueError("索引程式或前處理來源已變更，請另建新實驗。")
    for name, expected in manifest["artifacts_sha256"].items():
        artifact = (path / name).resolve()
        if not artifact.is_relative_to(path.resolve()) or sha256(artifact) != expected:
            raise ValueError(f"索引成品指紋不符：{name}")
    if not manifest.get("validation", {}).get("all_equal"):
        raise ValueError("索引未通過一致性驗證。")
    return manifest
