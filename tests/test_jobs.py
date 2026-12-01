"""Background jobs never overwrite a run or trust a recycled PID."""
from pathlib import Path
import subprocess

import pytest

from ir_hw5 import jobs
from ir_hw5.io import read_json, write_json


CONFIG = {"document_limit": 10, "block_docs": 2, "capacity": 100, "merge_fan_in": 2}


def _local(monkeypatch, tmp_path):
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    monkeypatch.setattr(jobs, "run_path", lambda name: tmp_path / "artifacts" / "runs" / name)


def test_existing_run_and_active_job_are_refused(monkeypatch, tmp_path):
    _local(monkeypatch, tmp_path)
    target = jobs.run_path("existing")
    target.mkdir(parents=True)
    with pytest.raises(FileExistsError):
        jobs.start_job("existing", CONFIG)
    monkeypatch.setattr(jobs, "list_jobs", lambda: [{"status": "running"}])
    with pytest.raises(RuntimeError, match="已有"):
        jobs.start_job("fresh", CONFIG)
    assert not (tmp_path / "reports/jobs/fresh").exists()


def test_invalid_run_identifier_is_rejected_before_writing(monkeypatch, tmp_path):
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    with pytest.raises(ValueError):
        jobs.start_job("../escape", CONFIG)
    assert not (tmp_path / "reports").exists()


def test_fast_child_completion_is_not_overwritten(monkeypatch, tmp_path):
    _local(monkeypatch, tmp_path)
    monkeypatch.setattr(jobs, "_identity_for_pid", lambda pid: {"pid": pid, "create_time": 123.0})
    calls = []

    def fake_popen(command, **kwargs):
        calls.append((command, kwargs))
        write_json(tmp_path / "reports/jobs/quick/status.json", {"run_id": "quick", "status": "complete"})
        return type("Child", (), {"pid": 456})()

    monkeypatch.setattr(jobs.subprocess, "Popen", fake_popen)
    result = jobs.start_job("quick", CONFIG)
    assert result["status"] == "complete"
    assert read_json(tmp_path / "reports/jobs/quick/status.json")["status"] == "complete"
    command, kwargs = calls[0]
    assert command[:7] == [jobs.sys.executable, "-B", "-X", "utf8", "-m", "ir_hw5.cli", "build"]
    assert "--job" in command and "--capacity" in command
    assert kwargs["cwd"] == str(tmp_path)
    assert kwargs["env"]["PYTHONDONTWRITEBYTECODE"] == "1"
    assert kwargs["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)


def test_dead_or_recycled_process_is_reported_failed_without_killing(monkeypatch, tmp_path):
    _local(monkeypatch, tmp_path)
    directory = tmp_path / "reports/jobs/dead"
    write_json(directory / "status.json", {"run_id": "dead", "status": "running"})
    write_json(directory / "identity.json", {"pid": 55, "create_time": 100.0})

    class OtherProcess:
        def create_time(self):
            return 200.0

        def kill(self):
            pytest.fail("The UI must never kill processes")

    monkeypatch.setattr(jobs.psutil, "Process", lambda pid: OtherProcess())
    result = jobs.job_status("dead")
    assert result["status"] == "failed"
    assert "身分" in result["error"]
    assert read_json(directory / "status.json")["status"] == "running"


def test_process_identity_requires_cli_command(monkeypatch):
    class Process:
        def create_time(self):
            return 100.0

        def cmdline(self):
            return ["python", "-m", "other.cli", "build", "test", "--job"]

    monkeypatch.setattr(jobs.psutil, "Process", lambda pid: Process())
    assert jobs._process_state({"pid": 123, "create_time": 100.0}, "test") == "gone"


@pytest.mark.parametrize("field,value", [("capacity", 0), ("document_limit", True), ("merge_fan_in", 1)])
def test_invalid_config_is_rejected_before_start(monkeypatch, tmp_path, field, value):
    _local(monkeypatch, tmp_path)
    with pytest.raises(ValueError):
        jobs.start_job("invalid", {**CONFIG, field: value})
    assert not (tmp_path / "reports/jobs").exists()
