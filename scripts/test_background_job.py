"""Exercise the real website job API and preserve its output outside the run menu."""
from datetime import datetime, timezone
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ir_hw5.catalog import load_run, run_path
from ir_hw5.io import write_json
from ir_hw5.jobs import job_status, start_job


def main():
    name = "integration-background-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    started = start_job(name, {"document_limit": 100, "block_docs": 3, "capacity": 40, "merge_fan_in": 3})
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        status = job_status(name)
        if status["status"] in {"complete", "failed"}:
            break
        time.sleep(0.2)
    else:
        raise TimeoutError("Background job has not completed; retained for inspection")
    if status["status"] != "complete":
        raise AssertionError(status)
    run = load_run(name)
    if not run["validation"]["all_equal"]:
        raise AssertionError("Real background job failed validation")
    artifact_source = run_path(name)
    artifact_target = ROOT / "artifacts/development" / name
    job_source = ROOT / "reports/jobs" / name
    job_target = ROOT / "reports/development" / name
    for source, target in ((artifact_source, artifact_target), (job_source, job_target)):
        if not source.resolve().is_relative_to(ROOT.resolve()) or not target.resolve().is_relative_to(ROOT.resolve()):
            raise ValueError("Integration evidence must remain in HW5")
        target.parent.mkdir(parents=True, exist_ok=True)
        source.rename(target)
    report = {"status": "passed", "run_id": name, "initial_status": started["status"],
              "final_status": status["status"], "all_equal": True,
              "artifacts": artifact_target.relative_to(ROOT).as_posix(),
              "job_evidence": job_target.relative_to(ROOT).as_posix(),
              "note": "Real Popen from the same job API used by the website; completed index and job logs retained outside the formal run selector."}
    write_json(ROOT / "reports/background-job-verification.json", report)
    print(report)


if __name__ == "__main__":
    main()
