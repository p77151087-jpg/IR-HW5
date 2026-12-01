"""One fresh process per method: keep memory and timing measurements separate."""
import argparse
from dataclasses import asdict
import os
import platform
import threading
import time

import psutil

from .data import ROOT, iter_documents
from .indexing import BuildConfig, build_index
from .io import write_json


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("algorithm", choices=["basic", "bsbi", "spimi"])
    parser.add_argument("output")
    parser.add_argument("--document-limit", type=int, default=21578)
    parser.add_argument("--block-docs", type=int, default=1000)
    parser.add_argument("--capacity", type=int, default=50000)
    parser.add_argument("--merge-fan-in", type=int, default=32)
    args = parser.parse_args()
    from pathlib import Path
    output = Path(args.output).resolve()
    if not output.is_relative_to((ROOT / "artifacts" / "runs").resolve()):
        raise ValueError("Worker outputs must stay in HW5 artifacts/runs")
    config = BuildConfig(args.block_docs, args.capacity, args.merge_fan_in)
    process = psutil.Process()
    baseline = process.memory_info().rss
    peak = [baseline]
    stop = threading.Event()

    def sample():
        while not stop.wait(0.005):
            peak[0] = max(peak[0], process.memory_info().rss)

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    try:
        stats = build_index(iter_documents(args.document_limit), output, args.algorithm, config)
    finally:
        stop.set()
        sampler.join()
    memory = process.memory_info()
    high_water = getattr(memory, "peak_wset", 0)
    peak_rss = max(peak[0], memory.rss, high_water)
    measurement = {"pid": os.getpid(), "baseline_rss_bytes": baseline, "peak_rss_bytes": peak_rss,
                   "rss_delta_bytes": max(0, peak_rss - baseline),
                   "rss_measurement": "Windows process peak working set" if high_water else "5 ms sampled RSS (may miss short peaks)",
                   "memory_note": "Total fresh Python process RSS, including interpreter, imports and buffers; delta is peak minus pre-build RSS, not exact object allocation.",
                   "timing_note": "build_seconds includes sequential JSONL read, tokenization, indexing, partial writes, merge and final dictionary; excludes process startup and fingerprint verification.",
                   "python": platform.python_version(), "platform": platform.platform(), "config": asdict(config)}
    write_json(output / "measurement.json", measurement)
    print(f"{args.algorithm}: {stats['documents']} documents, {stats['build_seconds']:.3f}s, peak RSS {peak_rss / 1048576:.2f} MiB", flush=True)


if __name__ == "__main__":
    main()
