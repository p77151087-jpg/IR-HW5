"""Profile the verified fixed-RAM and fixed-block experiments in separate processes."""

import argparse
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys

from . import block_count_experiment, ram_split_total_experiment
from .catalog import run_path
from .controlled_ram_measurement import measure_controlled_ram
from .data import ROOT
from .indexing import BuildConfig
from .io import read_json, sha256, write_csv, write_json
from .phase_measurement import PHASES, SAMPLE_INTERVAL_MS, measure_index
from .ram_budget_experiment import METHODS

RUNS = ROOT / "artifacts" / "controlled_phase_runs"
PROFILE_FILES = (
    "ir_hw5/controlled_phase_experiment.py", "ir_hw5/controlled_ram_measurement.py", "ir_hw5/phase_measurement.py",
)
_REFERENCES = {
    "ram": (ram_split_total_experiment.ram_split_path, ram_split_total_experiment.load_total_ram_split_run,
            ram_split_total_experiment._provenance, ram_split_total_experiment.EXPERIMENT_FILES),
    "blocks": (block_count_experiment.block_count_path, block_count_experiment.load_block_count_run,
               block_count_experiment._provenance, block_count_experiment.EXPERIMENT_FILES),
}


def controlled_phase_path(run_id):
    path = RUNS / run_path(run_id).name
    if path.resolve().parent != RUNS.resolve():
        raise ValueError("Invalid controlled stage experiment path")
    return path


def reference_manifest(run):
    path_for, _, _, _ = _REFERENCES[run["mode"]]
    return path_for(run["reference_run"]) / "manifest.json"


def verification_files(run):
    _, _, _, reference_files = _REFERENCES[run["mode"]]
    return (*reference_files, *PROFILE_FILES, reference_manifest(run).relative_to(ROOT).as_posix())


def _provenance(mode):
    _, _, base_provenance, _ = _REFERENCES[mode]
    provenance = base_provenance()
    provenance["source_sha256"].update({name: sha256(ROOT / name) for name in PROFILE_FILES})
    return provenance


def load_controlled_phase_run(run_id):
    directory = controlled_phase_path(run_id).resolve()
    run = read_json(directory / "manifest.json")
    if (run["status"] != "complete" or run["run_id"] != run_id
            or not run["validation"]["reference_artifacts_equal"]):
        raise ValueError("逐步量測尚未完成索引核對。")
    if (run["provenance"] != _provenance(run["mode"])
            or sha256(reference_manifest(run)) != run["reference_manifest_sha256"]):
        raise ValueError("逐步量測的資料、參考實驗或程式指紋不符。")
    for name, expected in run["artifacts_sha256"].items():
        path = (directory / name).resolve()
        if not path.is_relative_to(directory) or sha256(path) != expected:
            raise ValueError(f"逐步量測成品指紋不符：{name}")
    return run


def _worker(run_id, trial, method):
    directory = controlled_phase_path(run_id)
    run = read_json(directory / "manifest.json")
    if (run["status"] != "building" or run["run_id"] != run_id
            or trial not in range(1, run["repetitions"] + 1)):
        raise ValueError("Worker requires an active controlled stage experiment")
    output = directory / f"trial-{trial}" / method
    documents, fan_in = run["documents"], run["merge_fan_in"]
    if run["mode"] == "ram":
        stats, profile = measure_controlled_ram(documents, output, method, run["block_budget_bytes"], fan_in)
    else:
        config = BuildConfig(block_docs=run["block_docs"], capacity=sys.maxsize, merge_fan_in=fan_in)
        stats, _, profile = measure_index(documents, output, method, config)
    phases = profile["phases"]
    expected = set(PHASES)
    if not stats["merge_passes"]:
        expected.remove("merge")
    if any(not phases[phase]["elapsed_ns"] or not phases[phase]["rss_samples"] for phase in expected):
        raise AssertionError(f"A performed stage is missing measurements for {method}")
    write_json(output / "phase_measurement.json", profile)
    print(f"{method} {stats['build_seconds']:.3f}s, {stats['blocks']} blocks, "
          f"{stats['merge_passes']} merge passes", flush=True)


def _measure(run_id, trial, method):
    subprocess.run([
        sys.executable, "-B", "-X", "utf8", "-m", "ir_hw5.controlled_phase_experiment",
        "_worker", run_id, str(trial), method,
    ], cwd=ROOT, check=True, timeout=180)
    output = controlled_phase_path(run_id) / f"trial-{trial}" / method
    return {"trial": trial, **read_json(output / "phase_measurement.json")}


def _index_fingerprints(fingerprints):
    measured_files = {"stats.json", "measurement.json", "phase_measurement.json"}
    return {name: digest for name, digest in fingerprints.items()
            if name.startswith("trial-") and Path(name).name not in measured_files}


def _workload(directory, method):
    blocks = read_json(directory / "blocks.json")
    stages = read_json(directory / "trace.json")["merge_stages"]
    sizes = {block["file"]: block.get("file_bytes", block.get("bytes")) for block in blocks}
    passes = {}
    for stage in stages:
        row = passes.setdefault(stage["pass"], {"inputs": 0, "outputs": 0, "read_bytes": 0, "write_bytes": 0})
        row["inputs"] += len(stage["input_files"])
        row["outputs"] += 1
        row["read_bytes"] += sum(sizes[name] for name in stage["input_files"])
        row["write_bytes"] += stage["bytes"]
        sizes[stage["output_file"]] = stage["bytes"]
    return {
        "blocks": len(blocks), "partial_rows": sum(block["vocabulary"] for block in blocks),
        "sort_items": sum(block.get("tokens", block.get("pairs")) if method == "bsbi" else block["vocabulary"]
                          for block in blocks),
        "merge_passes": list(passes.values()),
    }


def build_controlled_phase_run(run_id, mode, reference_id):
    _, load_reference, _, _ = _REFERENCES[mode]
    reference = load_reference(reference_id)
    reference_path = reference_manifest({"mode": mode, "reference_run": reference_id})
    reference_digest = sha256(reference_path)
    provenance = _provenance(mode)
    output = controlled_phase_path(run_id)
    output.mkdir(parents=True, exist_ok=False)
    manifest = output / "manifest.json"
    condition_keys = ("block_budget_bytes",) if mode == "ram" else ("block_limit", "block_docs")
    run = {
        "run_id": run_id, "status": "building", "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "mode": mode, "reference_run": reference_id, "reference_manifest_sha256": reference_digest,
        **{key: reference[key] for key in ("documents", "merge_fan_in", "repetitions", *condition_keys)},
        "sample_interval_ms": SAMPLE_INTERVAL_MS, "provenance": provenance,
    }
    write_json(manifest, run)
    try:
        trials = []
        for trial in range(1, run["repetitions"] + 1):
            print(f"{mode} / {reference_id}, profile trial {trial}", flush=True)
            order = METHODS if trial % 2 else METHODS[::-1]
            for method in order:
                trials.append(_measure(run_id, trial, method))
        run["trials"] = trials
        run["workload"] = {method: _workload(output / "trial-1" / method, method) for method in METHODS}
        write_csv(output / "phase_comparison.csv", [
            {"trial": sample["trial"], "method": sample["method"], "phase": phase, "stage": PHASES[phase],
             "seconds": row["elapsed_ns"] / 10 ** 9, "peak_rss_bytes": row["peak_rss_bytes"],
             "rss_samples": row["rss_samples"]}
            for sample in trials for phase, row in sample["phases"].items()
        ])
        fingerprints = {
            path.relative_to(output).as_posix(): sha256(path)
            for path in sorted(output.rglob("*")) if path.is_file() and path != manifest
        }
        if _index_fingerprints(fingerprints) != _index_fingerprints(reference["artifacts_sha256"]):
            raise ValueError("Profiled index, block or merge files differ from the verified reference")
        if provenance != _provenance(mode) or reference_digest != sha256(reference_path):
            raise ValueError("Sources or reference experiment changed during profiling")
        run["artifacts_sha256"] = fingerprints
        run["validation"] = {**reference["validation"], "reference_artifacts_equal": True}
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
    build.add_argument("mode", choices=_REFERENCES)
    build.add_argument("reference_run")
    worker = commands.add_parser("_worker")
    worker.add_argument("run_id")
    worker.add_argument("trial", type=int)
    worker.add_argument("method", choices=METHODS)
    args = parser.parse_args()
    if args.command == "build":
        build_controlled_phase_run(args.run_id, args.mode, args.reference_run)
    else:
        _worker(args.run_id, args.trial, args.method)


if __name__ == "__main__":
    main()
