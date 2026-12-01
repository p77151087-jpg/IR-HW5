"""Compare index builders on the same document partitions and measure peak RAM."""

import argparse
from datetime import datetime, timezone
import platform
import subprocess
import sys

import psutil

from .catalog import run_path
from .data import ROOT, iter_documents
from .indexing import BuildConfig, build_index
from .io import read_json, sha256, write_csv, write_json
from .ram_budget_experiment import (
    DOCUMENTS, MERGE_FAN_IN, METHODS, MIB, REPETITIONS,
    _provenance as _corpus_provenance, _verify_trials,
)

RUNS = ROOT / "artifacts" / "block_count_runs"
EXPERIMENT_FILES = ("ir_hw5/block_count_experiment.py", "ir_hw5/ram_budget_experiment.py", "scripts/verify_hw5.py")


def block_count_path(run_id):
    path = RUNS / run_path(run_id).name
    if path.resolve().parent != RUNS.resolve():
        raise ValueError("Invalid block count experiment path")
    return path


def _provenance():
    provenance = _corpus_provenance()
    provenance["source_sha256"][EXPERIMENT_FILES[0]] = sha256(ROOT / EXPERIMENT_FILES[0])
    return provenance


def load_block_count_run(run_id):
    directory = block_count_path(run_id).resolve()
    run = read_json(directory / "manifest.json")
    if run["status"] != "complete" or run["run_id"] != run_id or not run["validation"]["all_equal"]:
        raise ValueError("固定區塊數實驗未通過驗證。")
    if run["provenance"] != _provenance():
        raise ValueError("固定區塊數實驗的資料或程式指紋不符。")
    for name, expected in run["artifacts_sha256"].items():
        path = (directory / name).resolve()
        if not path.is_relative_to(directory) or sha256(path) != expected:
            raise ValueError(f"固定區塊數實驗成品指紋不符：{name}")
    return run


def _worker(run_id, trial, method):
    directory = block_count_path(run_id)
    run = read_json(directory / "manifest.json")
    if (run["run_id"] != run_id or run["status"] != "building"
            or trial not in range(1, run["repetitions"] + 1)):
        raise ValueError("Worker requires an active block count experiment")
    output = directory / f"trial-{trial}" / method
    # With a capacity this large, only the whole-document boundary triggers a spill.
    config = BuildConfig(block_docs=run["block_docs"], capacity=sys.maxsize, merge_fan_in=run["merge_fan_in"])
    process = psutil.Process()
    baseline = process.memory_info().rss
    stats = build_index(iter_documents(), output, method, config)
    peak = process.memory_info().peak_wset
    write_json(output / "measurement.json", {"baseline_rss_bytes": baseline, "peak_rss_bytes": peak})
    print(f"{method} {stats['build_seconds']:.3f}s, {peak / MIB:.2f} MiB peak RSS, "
          f"{stats['blocks']} blocks", flush=True)


def _measure(run, trial, method):
    run_id = run["run_id"]
    subprocess.run([
        sys.executable, "-B", "-X", "utf8", "-m", "ir_hw5.block_count_experiment",
        "_worker", run_id, str(trial), method,
    ], cwd=ROOT, check=True, timeout=180)
    directory = block_count_path(run_id) / f"trial-{trial}" / method
    stats = read_json(directory / "stats.json")
    blocks = read_json(directory / "blocks.json")
    expected_sizes = [
        min(run["block_docs"], run["documents"] - start)
        for start in range(0, run["documents"], run["block_docs"])
    ]
    if (len(blocks) != stats["blocks"] or len(blocks) > run["block_limit"]
            or [b["documents"] for b in blocks] != expected_sizes
            or any(b["reason"] not in {"document_capacity", "end_of_input"} for b in blocks)):
        raise AssertionError(f"Unexpected document partition for {method}")
    return {
        "trial": trial, "method": method, "block_limit": run["block_limit"],
        **{name: stats[name] for name in ("build_seconds", "blocks", "intermediate_files",
                                        "intermediate_bytes", "final_index_bytes", "merge_passes")},
        **read_json(directory / "measurement.json"),
    }


def build_block_count_run(run_id, block_limit):
    if sys.platform != "win32" or type(block_limit) is not int or not 1 <= block_limit <= DOCUMENTS:
        raise ValueError(f"Requires Windows and a block limit from 1 to {DOCUMENTS:,}")
    output = block_count_path(run_id)
    provenance = _provenance()
    output.mkdir(parents=True, exist_ok=False)
    manifest = output / "manifest.json"
    run = {
        "run_id": run_id, "status": "building", "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "documents": DOCUMENTS, "block_limit": block_limit,
        "block_docs": (DOCUMENTS + block_limit - 1) // block_limit, "merge_fan_in": MERGE_FAN_IN,
        "repetitions": REPETITIONS, "rss_kind": "Windows peak process working set",
        "platform": platform.platform(), "python": platform.python_version(), "provenance": provenance,
    }
    write_json(manifest, run)
    try:
        rows = []
        for trial in range(1, REPETITIONS + 1):
            print(f"Trial {trial}, at most {block_limit} blocks", flush=True)
            for method in METHODS if trial % 2 else METHODS[::-1]:
                rows.append(_measure(run, trial, method))
        print("Validating all indices and queries against the source corpus", flush=True)
        run["validation"] = _verify_trials(output)
        if provenance != _provenance():
            raise ValueError("Experiment sources changed during indexing")
        run["trials"] = rows
        write_csv(output / "comparison.csv", rows)
        run["artifacts_sha256"] = {
            path.relative_to(output).as_posix(): sha256(path)
            for path in sorted(output.rglob("*")) if path.is_file() and path != manifest
        }
    except BaseException as error:
        write_json(manifest, {**run, "status": "failed", "error": str(error)})
        raise
    write_json(manifest, {**run, "status": "complete"})
    print(f"Verified results saved in {output}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build")
    build.add_argument("run_id")
    build.add_argument("--blocks", type=int, required=True)
    worker = commands.add_parser("_worker")
    worker.add_argument("run_id")
    worker.add_argument("trial", type=int)
    worker.add_argument("method", choices=METHODS)
    args = parser.parse_args()
    if args.command == "build":
        build_block_count_run(args.run_id, args.blocks)
    else:
        _worker(args.run_id, args.trial, args.method)


if __name__ == "__main__":
    main()
