"""Compare BSBI and SPIMI with all retained indexing structures charged to the RAM threshold."""

import argparse
from datetime import datetime, timezone
import platform
import subprocess
import sys

import psutil

from .data import ROOT, iter_documents
from .io import read_json, sha256, write_csv, write_json
from .ram_split_experiment import (
    DOCUMENTS, EXPERIMENT_FILES as BLOCK_ONLY_FILES, MEASURED_FIELDS, MERGE_FAN_IN,
    METHODS, MIB, REPETITIONS, _provenance as _block_only_provenance, _verify_trials, ram_split_path,
)
from .ram_split_indexing import build_ram_split_index
from .ram_split_total_indexing import BLOCK_AND_TERM_TABLE, build_bsbi_with_term_table_budget


TOTAL_BUDGET_FILES = ("ir_hw5/ram_split_total_indexing.py", "ir_hw5/ram_split_total_experiment.py")
EXPERIMENT_FILES = (*BLOCK_ONLY_FILES, *TOTAL_BUDGET_FILES)


def _provenance():
    provenance = _block_only_provenance()
    provenance["source_sha256"].update({name: sha256(ROOT / name) for name in TOTAL_BUDGET_FILES})
    return provenance


def load_total_ram_split_run(run_id):
    directory = ram_split_path(run_id).resolve()
    run = read_json(directory / "manifest.json")
    if (run["status"] != "complete" or run["run_id"] != run_id
            or run["block_budget_scope"] != BLOCK_AND_TERM_TABLE or not run["validation"]["all_equal"]):
        raise ValueError("含全域詞表的 RAM 實驗未通過驗證。")
    if run["provenance"] != _provenance():
        raise ValueError("含全域詞表的 RAM 實驗資料或程式指紋不符。")
    for name, expected in run["artifacts_sha256"].items():
        path = (directory / name).resolve()
        if not path.is_relative_to(directory) or sha256(path) != expected:
            raise ValueError(f"RAM 切塊實驗成品指紋不符：{name}")
    return run


def _worker(run_id, trial, method):
    output = ram_split_path(run_id)
    run = read_json(output / "manifest.json")
    if (run["run_id"] != run_id or run["status"] != "building"
            or run["block_budget_scope"] != BLOCK_AND_TERM_TABLE or trial not in range(1, run["repetitions"] + 1)):
        raise ValueError("Worker requires an active RAM experiment that budgets for the global table")
    directory = output / f"trial-{trial}" / method
    budget, fan_in = run["block_budget_bytes"], run["merge_fan_in"]
    process = psutil.Process()
    baseline = process.memory_info().rss
    if method == "bsbi":
        stats = build_bsbi_with_term_table_budget(iter_documents(), directory, budget, fan_in)
    else:
        stats = build_ram_split_index(iter_documents(), directory, method, budget, fan_in)
    peak = process.memory_info().peak_wset
    write_json(directory / "measurement.json", {"baseline_rss_bytes": baseline, "peak_rss_bytes": peak})
    print(f"{method} {stats['build_seconds']:.3f}s, {peak / MIB:.2f} MiB RSS, "
          f"{stats['blocks']} blocks ({stats['budget_flushes']} RAM-triggered)", flush=True)


def _measure(run_id, trial, method, budget):
    subprocess.run([
        sys.executable, "-B", "-X", "utf8", "-m", "ir_hw5.ram_split_total_experiment",
        "_worker", run_id, str(trial), method,
    ], cwd=ROOT, check=True, timeout=180)
    directory = ram_split_path(run_id) / f"trial-{trial}" / method
    stats = read_json(directory / "stats.json")
    blocks = read_json(directory / "blocks.json")
    used_bytes = []
    for block in blocks:
        used = block["block_bytes"]
        if method == "bsbi":
            used += block["term_table_bytes"] - block["shared_document_id_bytes"]
            if used != block["budget_used_bytes"] or block["term_table_bytes"] >= budget:
                raise AssertionError("Global table accounting disagrees with the BSBI spill record")
        if (used >= budget) != (block["reason"] == "ram_budget"):
            raise AssertionError(f"Block trace disagrees with the RAM spill policy for {method}")
        used_bytes.append(used)
    max_used_bytes = max(used_bytes, default=0)
    if (len(blocks) != stats["blocks"] or sum(used >= budget for used in used_bytes) != stats["budget_flushes"]
            or stats.get("max_budget_used_bytes", stats["max_block_bytes"]) != max_used_bytes):
        raise AssertionError(f"Inconsistent RAM experiment statistics for {method}")
    return {
        "trial": trial, "method": method, "block_budget_bytes": budget, "max_budget_used_bytes": max_used_bytes,
        **{field: stats[field] for field in MEASURED_FIELDS}, **read_json(directory / "measurement.json"),
    }


def build_total_ram_split_run(run_id, budget_mib):
    if sys.platform != "win32" or type(budget_mib) is not int or budget_mib < 1:
        raise ValueError("Requires Windows and a positive integer RAM threshold in MiB")
    budget_bytes = budget_mib * MIB
    provenance = _provenance()
    output = ram_split_path(run_id)
    output.mkdir(parents=True, exist_ok=False)
    manifest = output / "manifest.json"
    run = {
        "run_id": run_id, "status": "building", "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "documents": DOCUMENTS, "merge_fan_in": MERGE_FAN_IN, "block_budget_bytes": budget_bytes,
        "block_budget_scope": BLOCK_AND_TERM_TABLE,
        "block_budget_kind": "CPython index structures: active block and persistent BSBI term table, after insertion",
        "rss_kind": "Windows peak process working set", "repetitions": REPETITIONS,
        "platform": platform.platform(), "python": platform.python_version(), "provenance": provenance,
    }
    write_json(manifest, run)
    try:
        rows = []
        for trial in range(1, REPETITIONS + 1):
            print(f"Trial {trial}, {budget_mib} MiB including the persistent term table", flush=True)
            order = METHODS if trial % 2 else METHODS[::-1]
            for method in order:
                rows.append(_measure(run_id, trial, method, budget_bytes))
        print("Validating each final index and query against the source corpus", flush=True)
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
    subcommands = parser.add_subparsers(dest="command", required=True)
    build = subcommands.add_parser("build")
    build.add_argument("run_id")
    build.add_argument("--budget-mib", type=int, default=8)
    worker = subcommands.add_parser("_worker")
    worker.add_argument("run_id")
    worker.add_argument("trial", type=int)
    worker.add_argument("method", choices=METHODS)
    args = parser.parse_args()
    if args.command == "build":
        build_total_ram_split_run(args.run_id, args.budget_mib)
    else:
        _worker(args.run_id, args.trial, args.method)


if __name__ == "__main__":
    main()
