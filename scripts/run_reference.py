"""Run real repeated construction experiments; never overwrite an existing run."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ir_hw5.experiments import build_run, summarize_runs


def main():
    groups = [(1000, 50000), (10000, 50000), (21578, 5000), (21578, 500000), (21578, 50000)]
    orders = [("basic", "bsbi", "spimi"), ("bsbi", "spimi", "basic"), ("spimi", "basic", "bsbi")]
    for documents, capacity in groups:
        for repeat, order in enumerate(orders, 1):
            name = f"reference-n{documents}-c{capacity}-r{repeat}"
            build_run(name, documents, 1000, capacity, 16, method_order=order)
    rows = summarize_runs()
    print(f"Completed {len(groups) * len(orders)} runs; {len(rows)} aggregate rows", flush=True)


if __name__ == "__main__":
    main()
