"""Run the verified RAM-split experiment again with stage timing and RSS samples."""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys

from .catalog import run_path
from .data import ROOT, iter_documents
from .io import read_json, sha256, write_csv, write_json
from .ram_split_experiment import (
    EXPERIMENT_FILES as REFERENCE_FILES, METHODS, MIB,
    _provenance as _reference_provenance, _verify_trials, load_ram_split_run, ram_split_path,
)
from .ram_split_phase_measurement import RAM_PHASES, SAMPLE_INTERVAL_MS, measure_ram_split_index

RUNS = ROOT / "artifacts" / "ram_split_phase_runs"
REFERENCE_RUN = "ram-split-n21578-b8-r1"
PROFILE_FILES = ("ir_hw5/phase_measurement.py", "ir_hw5/ram_split_phase_measurement.py",
                 "ir_hw5/ram_split_phase_experiment.py")
EXPERIMENT_FILES = (*REFERENCE_FILES, *PROFILE_FILES)


def ram_split_phase_path(run_id):
    path = RUNS / run_path(run_id).name
    if path.resolve().parent != RUNS.resolve():
        raise ValueError("Invalid RAM-split phase run path")
    return path


def _provenance():
    provenance = _reference_provenance()
    provenance["source_sha256"].update({name: sha256(ROOT / name) for name in PROFILE_FILES})
    return provenance


def load_ram_split_phase_run(run_id):
    directory = ram_split_phase_path(run_id).resolve()
    run = read_json(directory / "manifest.json")
    if (run["status"] != "complete" or run["run_id"] != run_id or not run["validation"]["all_equal"]
            or not run["validation"]["reference_artifacts_equal"]):
        raise ValueError("RAM 切塊逐步量測未通過驗證。")
    if run["provenance"] != _provenance():
        raise ValueError("RAM 切塊逐步量測的資料或程式指紋不符。")
    for name, expected in run["artifacts_sha256"].items():
        path = (directory / name).resolve()
        if not path.is_relative_to(directory) or sha256(path) != expected:
            raise ValueError(f"RAM 切塊逐步量測成品指紋不符：{name}")
    return run


def _worker(run_id, trial, method):
    output = ram_split_phase_path(run_id)
    run = read_json(output / "manifest.json")
    if (run["status"] != "building" or run["run_id"] != run_id
            or trial not in range(1, run["repetitions"] + 1)):
        raise ValueError("Stage measurements require an active RAM-split phase run")
    directory = output / f"trial-{trial}" / method
    stats, measurement = measure_ram_split_index(iter_documents(), directory, method,
                                                run["block_budget_bytes"], run["merge_fan_in"])
    write_json(directory / "phase_measurement.json", measurement)
    print(f"{method} {stats['build_seconds']:.3f}s, {measurement['peak_rss_bytes'] / MIB:.2f} MiB RSS, "
          f"{measurement['sort_calls']} sorts", flush=True)


def _trial_workload(directory, method):
    blocks = read_json(directory / "blocks.json")
    stages = read_json(directory / "trace.json")["merge_stages"]
    file_sizes = {block["file"]: block["file_bytes"] for block in blocks}
    passes = {}
    for stage in stages:
        row = passes.setdefault(stage["pass"], {"input_files": 0, "output_files": 0,
                                                "input_bytes": 0, "output_bytes": 0})
        row["input_files"] += len(stage["input_files"])
        row["input_bytes"] += sum(file_sizes[name] for name in stage["input_files"])
        row["output_files"] += 1
        row["output_bytes"] += stage["bytes"]
        file_sizes[stage["output_file"]] = stage["bytes"]
    return {
        "sort_items": sum(block["tokens" if method == "bsbi" else "vocabulary"] for block in blocks),
        "partial_bytes": sum(block["file_bytes"] for block in blocks),
        "merge_passes": [{"pass": number, **row} for number, row in passes.items()],
    }


def _measure(run_id, trial, method):
    subprocess.run([
        sys.executable, "-B", "-X", "utf8", "-m", "ir_hw5.ram_split_phase_experiment",
        "worker", run_id, str(trial), method,
    ], cwd=ROOT, check=True, timeout=180)
    directory = ram_split_phase_path(run_id) / f"trial-{trial}" / method
    stats = read_json(directory / "stats.json")
    measurement = read_json(directory / "phase_measurement.json")
    return {"trial": trial, "build_seconds": stats["build_seconds"], **measurement,
            "workload": _trial_workload(directory, method)}


def _build_artifacts(fingerprints):
    return {name: digest for name, digest in fingerprints.items()
            if name.startswith("trial-") and Path(name).name not in
            {"stats.json", "measurement.json", "phase_measurement.json"}}


def build_ram_split_phase_run(run_id, reference_run):
    reference_manifest = ram_split_path(reference_run) / "manifest.json"
    reference_digest = sha256(reference_manifest)
    reference = load_ram_split_run(reference_run)
    provenance = _provenance()
    output = ram_split_phase_path(run_id)
    output.mkdir(parents=True, exist_ok=False)
    manifest = output / "manifest.json"
    run = {
        "run_id": run_id, "status": "building", "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "reference_run": reference_run, "reference_manifest_sha256": reference_digest,
        **{key: reference[key] for key in ("documents", "block_budget_bytes", "merge_fan_in", "repetitions")},
        "sample_interval_ms": SAMPLE_INTERVAL_MS, "provenance": provenance,
    }
    write_json(manifest, run)
    try:
        trials = []
        for trial in range(1, run["repetitions"] + 1):
            print(f"Profile trial {trial}, {run['block_budget_bytes'] / MIB:g} MiB per block", flush=True)
            order = METHODS if trial % 2 else METHODS[::-1]
            for method in order:
                trials.append(_measure(run_id, trial, method))
        print("Verifying the profiled indices and exact block/merge outputs", flush=True)
        run["validation"] = _verify_trials(output)
        if provenance != _provenance() or reference_digest != sha256(reference_manifest):
            raise ValueError("Experiment sources or reference manifest changed during profiling")
        run["trials"] = trials
        write_csv(output / "phase_comparison.csv", [
            {"trial": row["trial"], "method": row["method"], "phase": phase, "stage": RAM_PHASES[phase],
             "elapsed_seconds": record["elapsed_ns"] / 10 ** 9, "peak_rss_bytes": record["peak_rss_bytes"],
             "rss_samples": record["rss_samples"]}
            for row in trials for phase, record in row["phases"].items()
        ])
        run["artifacts_sha256"] = {
            path.relative_to(output).as_posix(): sha256(path)
            for path in sorted(output.rglob("*")) if path.is_file() and path != manifest
        }
        if _build_artifacts(run["artifacts_sha256"]) != _build_artifacts(reference["artifacts_sha256"]):
            raise ValueError("The profiled build produced different index, block or merge files")
        run["validation"]["reference_artifacts_equal"] = True
    except BaseException as error:
        write_json(manifest, {**run, "status": "failed", "error": str(error)})
        raise
    write_json(manifest, {**run, "status": "complete"})
    print(f"Verified stage measurements saved in {output}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build")
    build.add_argument("run_id")
    build.add_argument("--reference", default=REFERENCE_RUN)
    worker = commands.add_parser("worker")
    worker.add_argument("run_id")
    worker.add_argument("trial", type=int)
    worker.add_argument("method", choices=METHODS)
    args = parser.parse_args()
    if args.command == "build":
        build_ram_split_phase_run(args.run_id, args.reference)
    else:
        _worker(args.run_id, args.trial, args.method)


if __name__ == "__main__":
    main()
