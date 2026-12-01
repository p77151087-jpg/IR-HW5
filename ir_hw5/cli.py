import argparse
from datetime import datetime, timezone
import traceback

from .catalog import run_path
from .data import ROOT
from .io import read_json, write_json


def main():
    parser = argparse.ArgumentParser(description="Reuters HW5 inverted index laboratory")
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build")
    build.add_argument("run_id")
    build.add_argument("--document-limit", type=int, default=21578)
    build.add_argument("--block-docs", type=int, default=1000)
    build.add_argument("--capacity", type=int, default=50000)
    build.add_argument("--merge-fan-in", type=int, default=32)
    build.add_argument("--method-order", default="basic,bsbi,spimi")
    build.add_argument("--job", action="store_true")
    sub.add_parser("summarize")
    args = parser.parse_args()
    if args.command == "summarize":
        from .experiments import summarize_runs
        print(summarize_runs())
        return
    from .experiments import build_run
    run_path(args.run_id)
    status_path = ROOT / "reports/jobs" / args.run_id / "status.json"

    def update(**changes):
        if args.job:
            row = read_json(status_path) if status_path.exists() else {"run_id": args.run_id}
            row.update(changes, updated_at_utc=datetime.now(timezone.utc).isoformat())
            write_json(status_path, row)

    try:
        run_path(args.run_id)
        update(status="running", stage="preparing")
        build_run(args.run_id, args.document_limit, args.block_docs, args.capacity, args.merge_fan_in,
                  tuple(args.method_order.split(",")), progress=update)
        update(status="complete", stage="complete", completed_methods=3)
    except BaseException as error:
        update(status="failed", stage="failed", error=str(error))
        traceback.print_exc()
        raise SystemExit(1)


if __name__ == "__main__":
    main()
