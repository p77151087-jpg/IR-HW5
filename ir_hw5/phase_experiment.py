"""Build and publish a separate, fingerprinted stage-measurement experiment."""

import argparse
from datetime import datetime, timezone
from importlib.metadata import version
import os
import platform
import subprocess
import sys

from .catalog import load_run, run_path, source_hashes
from .data import ROOT, preprocessing_hashes, verify_data
from .experiments import METHODS, _report
from .indexing import BuildConfig
from .io import read_json, sha256, write_csv, write_json
from .phase_measurement import PHASES, SAMPLE_INTERVAL_MS, measure_index
from .search import IndexReader

REFERENCE_RUN = "reference-n21578-c50000-r3"
PROFILE_VERSION = 1
PROFILE_SOURCES = ("ir_hw5/phase_measurement.py", "ir_hw5/phase_experiment.py")


def _producer_fingerprints():
    return {name: sha256(ROOT / name) for name in PROFILE_SOURCES}


def _require_profile_version(metadata):
    if metadata["version"] != PROFILE_VERSION or metadata["source_sha256"] != _producer_fingerprints():
        raise ValueError("逐步量測程式的版本或指紋不符，無法驗證階段數據。")


def load_phase_measurements(run):
    """Read phase artifacts already fingerprint-checked by catalog.load_run."""
    metadata = run.get("phase_profile")
    if metadata is None:
        return None
    _require_profile_version(metadata)
    output = run_path(run["run_id"])
    results = {}
    for method in METHODS:
        relative = f"{method}/phase_measurement.json"
        if relative not in run["artifacts_sha256"]:
            raise ValueError(f"逐步量測缺少成品指紋：{relative}")
        report = read_json(output / relative)
        if (report["method"] != method or report["sample_interval_ms"] != metadata["sample_interval_ms"]
                or report["phases"].keys() != PHASES.keys()):
            raise ValueError(f"逐步量測格式不符：{relative}")
        results[method] = report["phases"]
    return results


def _worker(run_id, method):
    output = run_path(run_id)
    manifest = read_json(output / "manifest.json")
    if manifest["status"] != "building" or manifest["run_id"] != run_id:
        raise ValueError("逐步量測只能寫入正在建置的新實驗。")
    _require_profile_version(manifest["phase_profile"])
    document_limit = manifest["config"]["document_limit"]
    config = BuildConfig(**{key: value for key, value in manifest["config"].items() if key != "document_limit"})
    directory = output / method
    stats, measurement, phases = measure_index(document_limit, directory, method, config)
    write_json(directory / "measurement.json", measurement)
    write_json(directory / "phase_measurement.json", phases)
    print(f"{method}: {stats['build_seconds']:.3f}s, {measurement['peak_rss_bytes'] / 1048576:.2f} MiB", flush=True)


def _validate_results(output, reference, manifest):
    readers = {method: IndexReader(output / method) for method in METHODS}
    signatures = {method: reader.signature() for method, reader in readers.items()}
    if signatures != reference["validation"]["semantic_sha256"]:
        raise ValueError("逐步量測的索引與同設定參考實驗不一致。")
    for method in METHODS:
        for key in ("documents", "tokens", "vocabulary", "postings"):
            if manifest["methods"][method][key] != reference["methods"][method][key]:
                raise ValueError(f"逐步量測的 {method} {key} 與參考實驗不一致。")

    cases = []
    for case in reference["validation"]["query_cases"]:
        results = {method: reader.query(case["query"], case["mode"]) for method, reader in readers.items()}
        counts = {method: len(result["ids"]) for method, result in results.items()}
        if counts != case["counts"] or any(result["ids"] != results["basic"]["ids"] for result in results.values()):
            raise ValueError(f"逐步量測的查詢結果不一致：{case['query_id']} {case['mode']}")
        cases.append({**case, "terms": results["basic"]["terms"], "counts": counts, "consistent": True})
    return {
        "all_equal": True,
        "semantic_sha256": signatures,
        "query_cases": cases,
        "note": "Complete index signatures match the verified reference run. Fixed queries re-executed on all three new indices.",
    }


def _write_comparisons(output, manifest):
    columns = (
        "documents", "vocabulary", "postings", "build_seconds", "peak_rss_bytes", "baseline_rss_bytes",
        "rss_delta_bytes", "blocks", "intermediate_files", "intermediate_bytes", "final_index_bytes",
    )
    write_csv(output / "comparison.csv", [
        {"algorithm": method, **{key: manifest["methods"][method][key] for key in columns}}
        for method in METHODS
    ])
    write_csv(output / "query_validation.csv", [
        {"query": case["query"], "mode": case["mode"], **case["counts"], "consistent": case["consistent"]}
        for case in manifest["validation"]["query_cases"]
    ])
    phases = [
        {
            "algorithm": method, "phase": phase, "stage": PHASES[phase],
            "seconds": row["elapsed_ns"] / 1_000_000_000 if row["elapsed_ns"] else None,
            "peak_rss_bytes": row["peak_rss_bytes"], "rss_samples": row["rss_samples"],
        }
        for method in METHODS
        for phase, row in read_json(output / method / "phase_measurement.json")["phases"].items()
    ]
    write_csv(output / "phase_comparison.csv", phases)
    report = _report(manifest) + (
        "\n## 逐步量測\n\n"
        "這組實驗用同設定的參考實驗核對索引，再以全新子程序逐一執行三種方法。"
        "逐步秒數累計同一階段的所有工作。區塊排序只計整批配對或詞鍵排序，"
        "逐組文件清單的排序與去重計入局部索引整理及寫檔。Basic 的排序計入最終輸出。\n\n"
        f"各階段尖峰 RAM 是每 {SAMPLE_INTERVAL_MS} ms 與部分階段邊界取樣的程序 RSS，"
        "包括先前步驟仍保留的資料。短暫尖峰可能未取到。"
        "逐步量測有觀測開銷，與一般建置分開解讀。\n"
    )
    (output / "REPORT.md").write_text(report, encoding="utf-8", newline="\n")


def build_phase_run(run_id, reference_run=REFERENCE_RUN):
    # The ordinary benchmark summarizer reserves reference-* for comparable runs.
    if run_id.startswith("reference-"):
        raise ValueError("逐步量測實驗請使用與一般參考實驗不同的名稱，例如 phase-n21578-c50000-r1。")
    output = run_path(run_id)
    reference = load_run(reference_run)
    verify_data(include_raw=True)
    profile = {
        "version": PROFILE_VERSION,
        "reference_run": reference_run,
        "source_sha256": _producer_fingerprints(),
        "sample_interval_ms": SAMPLE_INTERVAL_MS,
    }
    manifest = {
        **{key: reference[key] for key in (
            "config", "dataset_sha256", "dataset_manifest_sha256", "source_sha256", "preprocessing_sha256", "method_order",
        )},
        "run_id": run_id,
        "status": "building",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "versions": {name: version(name) for name in ("regex", "psutil", "streamlit")},
        "host": {"python": platform.python_version(), "platform": platform.platform(), "logical_cpus": os.cpu_count()},
        "phase_profile": profile,
        "measurement_policy": "Fresh process per method with selected stage timing and RSS sampling. Shared OS cache.",
        "methods": {},
    }
    output.mkdir(parents=True, exist_ok=False)
    write_json(output / "manifest.json", manifest)
    try:
        for method in manifest["method_order"]:
            subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-m", "ir_hw5.phase_experiment", "worker", run_id, method],
                cwd=ROOT, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            directory = output / method
            manifest["methods"][method] = {**read_json(directory / "stats.json"), **read_json(directory / "measurement.json")}

        manifest["validation"] = _validate_results(output, reference, manifest)
        if (source_hashes() != manifest["source_sha256"]
                or _producer_fingerprints() != profile["source_sha256"]
                or preprocessing_hashes() != manifest["preprocessing_sha256"]
                or verify_data()["documents_sha256"] != manifest["dataset_sha256"]
                or sha256(ROOT / "data/reuters-21578/manifest.json") != manifest["dataset_manifest_sha256"]):
            raise ValueError("逐步量測期間資料或程式來源已變更。")
        write_json(output / "validation.json", manifest["validation"])
        _write_comparisons(output, manifest)
        manifest["artifacts_sha256"] = {
            path.relative_to(output).as_posix(): sha256(path)
            for path in sorted(output.rglob("*"))
            if path.is_file() and path != output / "manifest.json"
        }
        manifest.update(status="complete", completed_at_utc=datetime.now(timezone.utc).isoformat())
        write_json(output / "manifest.json", manifest)
    except BaseException as error:
        manifest.update(status="failed", error=str(error))
        write_json(output / "manifest.json", manifest)
        raise
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build")
    build.add_argument("run_id")
    build.add_argument("--reference", default=REFERENCE_RUN)
    worker = commands.add_parser("worker")
    worker.add_argument("run_id")
    worker.add_argument("method", choices=METHODS)
    args = parser.parse_args()
    if args.command == "build":
        manifest = build_phase_run(args.run_id, args.reference)
        print(f"Complete: {manifest['run_id']}", flush=True)
    else:
        _worker(args.run_id, args.method)


if __name__ == "__main__":
    main()
