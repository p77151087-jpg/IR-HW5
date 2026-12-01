"""Measure BSBI and SPIMI when both spill at the same block-memory threshold."""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import platform
import subprocess
import sys

import psutil

from .catalog import run_path
from .data import ROOT, iter_documents
from .io import read_json, sha256, write_csv, write_json
from .ram_budget_experiment import (
    DOCUMENTS, MERGE_FAN_IN, METHODS, MIB, REPETITIONS,
    _provenance as _shared_provenance, _verify_trials,
)
from .ram_split_indexing import build_ram_split_index

RUNS = ROOT / "artifacts" / "ram_split_runs"
EXPERIMENT_FILES = (
    "ir_hw5/ram_split_indexing.py", "ir_hw5/ram_split_experiment.py",
    "ir_hw5/ram_budget_experiment.py", "scripts/verify_hw5.py",
)
MEASURED_FIELDS = (
    "build_seconds", "blocks", "intermediate_files", "intermediate_bytes",
    "final_index_bytes", "merge_passes", "max_block_bytes", "budget_flushes",
)


def ram_split_path(run_id):
    path = RUNS / run_path(run_id).name
    if path.resolve().parent != RUNS.resolve():
        raise ValueError("Invalid RAM split run path")
    return path


def _provenance():
    provenance = _shared_provenance()
    provenance["source_sha256"].update({
        name: sha256(ROOT / name) for name in EXPERIMENT_FILES
        if name not in provenance["source_sha256"]
    })
    return provenance


def load_ram_split_run(run_id):
    directory = ram_split_path(run_id).resolve()
    run = read_json(directory / "manifest.json")
    if run["status"] != "complete" or run["run_id"] != run_id or not run["validation"]["all_equal"]:
        raise ValueError("RAM 切塊實驗未通過驗證。")
    if run["provenance"] != _provenance():
        raise ValueError("RAM 切塊實驗的資料或程式指紋不符。")
    for name, expected in run["artifacts_sha256"].items():
        path = (directory / name).resolve()
        if not path.is_relative_to(directory) or sha256(path) != expected:
            raise ValueError(f"RAM 切塊實驗成品指紋不符：{name}")
    return run


def _worker(output, method, budget_bytes):
    output = Path(output).resolve()
    if not output.is_relative_to(RUNS.resolve()):
        raise ValueError("Worker output must stay in artifacts/ram_split_runs")
    process = psutil.Process()
    baseline = process.memory_info().rss
    stats = build_ram_split_index(iter_documents(), output, method, budget_bytes, MERGE_FAN_IN)
    peak_rss = process.memory_info().peak_wset
    write_json(output / "measurement.json", {
        "baseline_rss_bytes": baseline, "peak_rss_bytes": peak_rss,
    })
    print(f"{method} {stats['build_seconds']:.3f}s, {peak_rss / MIB:.2f} MiB RSS, "
          f"{stats['blocks']} blocks ({stats['budget_flushes']} RAM-triggered)", flush=True)


def _measure(output, method, budget_bytes):
    subprocess.run([
        sys.executable, "-B", "-X", "utf8", "-m", "ir_hw5.ram_split_experiment",
        "_worker", str(output), method, str(budget_bytes),
    ], cwd=ROOT, check=True, timeout=180)
    stats = read_json(output / "stats.json")
    blocks = read_json(output / "blocks.json")
    ram_flushes = sum(block["reason"] == "ram_budget" for block in blocks)
    if (len(blocks) != stats["blocks"] or ram_flushes != stats["budget_flushes"]
            or any((block["block_bytes"] >= budget_bytes) != (block["reason"] == "ram_budget")
                   for block in blocks)):
        raise AssertionError(f"Block trace disagrees with the RAM spill policy for {method}")
    return {
        "method": method, "block_budget_bytes": budget_bytes,
        **{field: stats[field] for field in MEASURED_FIELDS},
        **read_json(output / "measurement.json"),
    }


def build_ram_split_run(run_id, block_mib):
    if sys.platform != "win32" or type(block_mib) is not int or block_mib < 1:
        raise ValueError("Requires Windows and a positive integer block budget in MiB")
    budget_bytes = block_mib * MIB
    provenance = _provenance()
    output = ram_split_path(run_id)
    output.mkdir(parents=True, exist_ok=False)
    manifest = output / "manifest.json"
    run = {
        "run_id": run_id, "status": "building", "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "documents": DOCUMENTS, "merge_fan_in": MERGE_FAN_IN, "block_budget_bytes": budget_bytes,
        "block_budget_kind": "CPython object sizes for the active block, measured after insertion",
        "rss_kind": "Windows peak process working set", "repetitions": REPETITIONS,
        "platform": platform.platform(), "python": platform.python_version(), "provenance": provenance,
    }
    write_json(manifest, run)
    try:
        rows = []
        for trial in range(1, REPETITIONS + 1):
            print(f"Trial {trial}, block RAM threshold {block_mib} MiB", flush=True)
            order = METHODS if trial % 2 else METHODS[::-1]
            for method in order:
                result = _measure(output / f"trial-{trial}" / method, method, budget_bytes)
                rows.append({"trial": trial, **result})
        print("Checking all measured indices and queries against the source corpus", flush=True)
        run["validation"] = _verify_trials(output)
        if provenance != _provenance():
            raise ValueError("Experiment sources changed during the run")
        run["trials"] = rows
        write_csv(output / "comparison.csv", rows)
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
    build.add_argument("--block-mib", type=int, default=8)
    worker = subcommands.add_parser("_worker")
    worker.add_argument("output")
    worker.add_argument("method", choices=METHODS)
    worker.add_argument("budget_bytes", type=int)
    args = parser.parse_args()
    if args.command == "build":
        build_ram_split_run(args.run_id, args.block_mib)
    else:
        _worker(args.output, args.method, args.budget_bytes)


if __name__ == "__main__":
    main()
