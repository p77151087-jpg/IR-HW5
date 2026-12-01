"""Benchmark the existing builders under a shared Windows working-set limit."""
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
from pathlib import Path
import platform
import subprocess
import sys

import psutil

from .catalog import load_queries, run_path, source_hashes
from .data import DATA, ROOT, iter_documents, preprocessing_hashes, verify_data
from .indexing import BuildConfig, build_index
from .io import read_json, sha256, write_csv, write_json
from .search import IndexReader

RUNS = ROOT / "artifacts" / "ram_budget_runs"
METHODS = ("bsbi", "spimi")
MIB = 1024 ** 2
DOCUMENTS = 21_578
MERGE_FAN_IN = 16
REPETITIONS = 3
CALIBRATION_HEADROOM_MIB = 2
ENTRY_THRESHOLDS = (2_000_000, 1_000_000, 500_000, 250_000, 125_000, 50_000)
HARD_WORKING_SET_MAX = 0x00000004


def ram_budget_path(run_id):
    path = RUNS / run_path(run_id).name
    if path.resolve().parent != RUNS.resolve():
        raise ValueError("Invalid RAM budget run path")
    return path


def _provenance():
    return {
        "dataset_sha256": verify_data()["documents_sha256"],
        "dataset_manifest_sha256": sha256(DATA / "manifest.json"),
        "preprocessing_sha256": preprocessing_hashes(),
        "source_sha256": {
            **source_hashes(),
            "ir_hw5/ram_budget_experiment.py": sha256(Path(__file__)),
            "scripts/verify_hw5.py": sha256(ROOT / "scripts" / "verify_hw5.py"),
        },
    }


def load_ram_budget_run(run_id):
    path = ram_budget_path(run_id)
    run = read_json(path / "manifest.json")
    if run["status"] != "complete" or run["run_id"] != run_id or not run["validation"]["all_equal"]:
        raise ValueError("RAM 預算實驗未通過驗證。")
    if run["provenance"] != _provenance():
        raise ValueError("RAM 預算實驗的資料或程式指紋不符。")
    for name, expected in run["artifacts_sha256"].items():
        artifact = (path / name).resolve()
        if not artifact.is_relative_to(path.resolve()) or sha256(artifact) != expected:
            raise ValueError(f"RAM 預算實驗成品指紋不符：{name}")
    return run


def _enforce_working_set_limit(budget_bytes):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.argtypes = []
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.GetProcessWorkingSetSizeEx.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(ctypes.c_size_t),
        ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(wintypes.DWORD),
    ]
    kernel.GetProcessWorkingSetSizeEx.restype = wintypes.BOOL
    kernel.SetProcessWorkingSetSizeEx.argtypes = [
        wintypes.HANDLE, ctypes.c_size_t, ctypes.c_size_t, wintypes.DWORD,
    ]
    kernel.SetProcessWorkingSetSizeEx.restype = wintypes.BOOL
    process = kernel.GetCurrentProcess()
    minimum, maximum, flags = ctypes.c_size_t(), ctypes.c_size_t(), wintypes.DWORD()
    limit_info = (process, ctypes.byref(minimum), ctypes.byref(maximum), ctypes.byref(flags))
    if not kernel.GetProcessWorkingSetSizeEx(*limit_info):
        raise ctypes.WinError(ctypes.get_last_error())
    if not kernel.SetProcessWorkingSetSizeEx(process, minimum.value, budget_bytes, HARD_WORKING_SET_MAX):
        raise ctypes.WinError(ctypes.get_last_error())
    if not kernel.GetProcessWorkingSetSizeEx(*limit_info):
        raise ctypes.WinError(ctypes.get_last_error())
    if maximum.value != budget_bytes or not (flags.value & HARD_WORKING_SET_MAX):
        raise RuntimeError("Windows did not apply the requested hard working-set limit")
    return {"maximum_bytes": maximum.value, "flags": flags.value}


def _worker(output, method, capacity, budget_mib):
    output = Path(output).resolve()
    if not output.is_relative_to(RUNS.resolve()):
        raise ValueError("Worker output must stay in artifacts/ram_budget_runs")
    process = psutil.Process()
    budget_bytes = budget_mib * MIB
    applied_limit = _enforce_working_set_limit(budget_bytes) if budget_bytes else None
    baseline_rss = process.memory_info().rss
    config = BuildConfig(block_docs=DOCUMENTS + 1, capacity=capacity, merge_fan_in=MERGE_FAN_IN)
    stats = build_index(iter_documents(DOCUMENTS), output, method, config)
    peak_rss = process.memory_info().peak_wset
    if budget_bytes and peak_rss > budget_bytes:
        raise RuntimeError(f"Process peak working set exceeded the budget: {peak_rss} > {budget_bytes}")
    write_json(output / "measurement.json", {
        "baseline_rss_bytes": baseline_rss, "peak_rss_bytes": peak_rss, "limit": applied_limit,
    })
    print(f"{method} {capacity:,} entries, {stats['build_seconds']:.3f}s, "
          f"{peak_rss / MIB:.2f} MiB, {stats['blocks']} blocks", flush=True)


def _measure(output, method, capacity, budget_mib):
    subprocess.run([
        sys.executable, "-B", "-m", "ir_hw5.ram_budget_experiment", "_worker",
        str(output), method, str(capacity), str(budget_mib),
    ], cwd=ROOT, check=True, timeout=180)
    stats = read_json(output / "stats.json")
    measurement = read_json(output / "measurement.json")
    return {
        "method": method, "capacity": capacity, "capacity_unit": stats["capacity_unit"],
        "build_seconds": stats["build_seconds"], "peak_rss_bytes": measurement["peak_rss_bytes"],
        "blocks": stats["blocks"], "merge_passes": stats["merge_passes"],
        "limit": measurement["limit"],
    }


def _calibrate(output, budget_mib):
    print(f"Calibrating with uncapped pilots and {CALIBRATION_HEADROOM_MIB} MiB headroom", flush=True)
    threshold = (budget_mib - CALIBRATION_HEADROOM_MIB) * MIB
    candidates = []
    capacities = {}
    for method in METHODS:
        for capacity in ENTRY_THRESHOLDS:
            result = _measure(output / "calibration" / method / str(capacity), method, capacity, 0)
            fits = result["peak_rss_bytes"] <= threshold
            candidates.append({**result, "fits": fits})
            if fits:
                capacities[method] = capacity
                break
        else:
            raise ValueError(f"No {method} entry threshold stayed within the calibration target")
    return capacities, candidates


def _verify_trials(output):
    from scripts.verify_hw5 import (
        build_reference, canonical_signature, source_documents,
        validate_physical_index, validate_queries, verify_source_files,
    )

    source = verify_source_files()
    expected, _, summary = build_reference(source_documents(DATA / "documents.jsonl"))
    if summary["documents"] != DOCUMENTS:
        raise AssertionError("Unexpected Reuters document count")
    for trial in range(1, REPETITIONS + 1):
        readers = {}
        for method in METHODS:
            directory = output / f"trial-{trial}" / method
            reader = IndexReader(directory)
            if reader.dictionary.keys() != expected.keys() or any(
                entry["df"] != len(expected[term]) for term, entry in reader.dictionary.items()
            ):
                raise AssertionError(f"Vocabulary or document frequency differs in trial {trial} / {method}")
            validate_physical_index(directory, reader.dictionary, expected)
            stats = read_json(directory / "stats.json")
            if any(stats[field] != summary[field] for field in ("documents", "tokens", "vocabulary", "postings")):
                raise AssertionError(f"Index counts differ in trial {trial} / {method}")
            readers[method] = reader
        queries = validate_queries(readers, expected, load_queries())
    return {
        "all_equal": True, "source": source, "summary": summary,
        "canonical_signature": canonical_signature(expected), "checked_queries_per_trial": len(queries),
    }


def build_ram_budget_run(run_id, budget_mib):
    if sys.platform != "win32" or budget_mib <= CALIBRATION_HEADROOM_MIB:
        raise ValueError("Requires Windows and a valid working-set budget")
    provenance = _provenance()
    output = ram_budget_path(run_id)
    output.mkdir(parents=True, exist_ok=False)
    run = {
        "run_id": run_id, "status": "building", "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "documents": DOCUMENTS, "merge_fan_in": MERGE_FAN_IN, "budget_mib": budget_mib,
        "budget_kind": "Windows hard process working-set limit",
        "calibration_headroom_mib": CALIBRATION_HEADROOM_MIB, "entry_thresholds": ENTRY_THRESHOLDS,
        "platform": platform.platform(), "python": platform.python_version(), "provenance": provenance,
    }
    manifest = output / "manifest.json"
    write_json(manifest, run)
    try:
        capacities, calibration = _calibrate(output, budget_mib)
        run.update(capacities=capacities, calibration=calibration)
        print(f"Measuring under the {budget_mib} MiB working-set limit", flush=True)
        rows = []
        for trial in range(1, REPETITIONS + 1):
            order = METHODS if trial % 2 else METHODS[::-1]
            for method in order:
                result = _measure(output / f"trial-{trial}" / method, method, capacities[method], budget_mib)
                rows.append({"trial": trial, **result})
        print("Checking all measured indices and queries against the source corpus", flush=True)
        run["validation"] = _verify_trials(output)
        if provenance != _provenance():
            raise ValueError("Experiment sources changed during the run")
        write_csv(output / "comparison.csv", [
            {key: value for key, value in row.items() if key != "limit"} for row in rows
        ])
        run["trials"] = rows
        run["artifacts_sha256"] = {
            path.relative_to(output).as_posix(): sha256(path)
            for path in sorted(output.rglob("*")) if path.is_file() and path != manifest
        }
    except Exception as error:
        write_json(manifest, {**run, "status": "failed", "error": str(error)})
        raise
    write_json(manifest, {**run, "status": "complete"})
    print(f"Verified results saved in {output}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    build = subcommands.add_parser("build")
    build.add_argument("run_id")
    build.add_argument("--budget-mib", type=int, default=96)
    worker = subcommands.add_parser("_worker")
    worker.add_argument("output")
    worker.add_argument("method", choices=METHODS)
    worker.add_argument("capacity", type=int)
    worker.add_argument("budget_mib", type=int)
    args = parser.parse_args()
    if args.command == "build":
        build_ram_budget_run(args.run_id, args.budget_mib)
    else:
        _worker(args.output, args.method, args.capacity, args.budget_mib)


if __name__ == "__main__":
    main()
