"""Explicit local build jobs with identity checks and no process termination."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

import psutil

from .catalog import run_path
from .data import ROOT
from .io import read_json, write_json


TERMINAL = {"complete", "failed"}


def _jobs_root():
    return ROOT / "reports" / "jobs"


def _now():
    return datetime.now(timezone.utc).isoformat()


def _identity_for_pid(pid):
    try:
        return {"pid": pid, "create_time": psutil.Process(pid).create_time()}
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return {"pid": pid, "create_time": None}


def _process_state(identity, run_id):
    """Return alive/gone/unknown; PID alone never establishes ownership."""
    try:
        process = psutil.Process(int(identity["pid"]))
        expected_time = identity.get("create_time")
        if expected_time is None:
            return "unknown" if process.is_running() else "gone"
        if abs(process.create_time() - float(expected_time)) > 0.05:
            return "gone"
        command = process.cmdline()
        expected = ["-m", "ir_hw5.cli", "build", run_id]
        if not any(command[i:i + 4] == expected for i in range(max(0, len(command) - 3))):
            return "gone"
        if "--job" not in command or not process.is_running():
            return "gone"
        if process.status() == psutil.STATUS_ZOMBIE:
            return "gone"
        return "alive"
    except (psutil.NoSuchProcess, psutil.ZombieProcess, KeyError, TypeError, ValueError):
        return "gone"
    except psutil.AccessDenied:
        return "unknown"


def _log_tail(path, maximum=14000):
    try:
        with Path(path).open("rb") as stream:
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            stream.seek(max(0, size - maximum))
            return stream.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def job_status(run_id):
    # Validate the identifier against the same path boundary as index builds.
    run_path(run_id)
    directory = _jobs_root() / run_id
    status_path = directory / "status.json"
    if not status_path.is_file():
        return {"run_id": run_id, "status": "unknown", "log_tail": "", "error": ""}
    status = read_json(status_path)
    status["run_id"] = run_id
    identity_path = directory / "identity.json"
    identity = read_json(identity_path) if identity_path.is_file() else None
    if identity:
        status.setdefault("pid", identity.get("pid"))
        status.setdefault("create_time", identity.get("create_time"))
    if status.get("status") not in TERMINAL:
        if identity:
            state = _process_state(identity, run_id)
            if state in {"alive", "unknown"}:
                status["status"] = "running"
                if state == "unknown":
                    status["identity_note"] = "無法完整讀取程序身分，保留執行中狀態以避免重複啟動。"
            else:
                # The child may have committed a terminal status since our first read.
                latest = read_json(status_path)
                if latest.get("status") in TERMINAL:
                    status.update(latest)
                else:
                    status.update(status="failed", error="建置程序已停止或程序身分不符；未完成的索引不會提供查詢。")
        else:
            try:
                elapsed = datetime.now(timezone.utc).timestamp() - status_path.stat().st_mtime
            except OSError:
                elapsed = 0
            if elapsed > 30:
                status.update(status="failed", error="啟動記錄沒有有效的程序身分，請使用新的實驗名稱重新建置。")
    status["log_tail"] = _log_tail(directory / "output.log")
    status.setdefault("error", "")
    return status


def list_jobs():
    root = _jobs_root()
    if not root.exists():
        return []
    directories = sorted((item for item in root.iterdir() if item.is_dir() and (item / "status.json").is_file()),
                         key=lambda item: (item / "status.json").stat().st_mtime, reverse=True)
    rows = []
    for directory in directories:
        try:
            rows.append(job_status(directory.name))
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            continue
    return rows


@contextmanager
def _start_lock():
    root = _jobs_root()
    root.mkdir(parents=True, exist_ok=True)
    lock = root / ".start.lock"
    try:
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        # A stale lock can only be removed after checking its exact process identity.
        stale = False
        try:
            owner = read_json(lock)
            process = psutil.Process(int(owner["pid"]))
            stale = abs(process.create_time() - float(owner["create_time"])) > 0.05 or not process.is_running()
        except psutil.NoSuchProcess:
            stale = True
        except (OSError, ValueError, KeyError, TypeError, psutil.AccessDenied):
            pass
        if not stale:
            raise RuntimeError("另一個建置啟動請求正在處理，請稍後重新整理。")
        lock.unlink()
        try:
            fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError as exc:
            raise RuntimeError("另一個建置啟動請求正在處理，請稍後重新整理。") from exc
    try:
        identity = _identity_for_pid(os.getpid())
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(identity, stream)
        yield
    finally:
        lock.unlink(missing_ok=True)


def start_job(run_id, config):
    target = run_path(run_id)
    keys = {"document_limit": (1, 21578), "block_docs": (1, 100000),
            "capacity": (1, 10000000), "merge_fan_in": (2, 128)}
    clean = {}
    for key, (low, high) in keys.items():
        value = config.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ValueError(f"{key} 必須是 {low} 至 {high} 之間的整數。")
        clean[key] = value
    with _start_lock():
        if target.exists():
            raise FileExistsError("實驗目錄已存在，請使用新的實驗名稱。")
        if any(row.get("status") in {"queued", "running"} for row in list_jobs()):
            raise RuntimeError("已有索引工作執行中，請等候完成後再開始下一組。")
        directory = _jobs_root() / run_id
        directory.mkdir(parents=True, exist_ok=False)
        status_path = directory / "status.json"
        write_json(status_path, {"run_id": run_id, "status": "queued", "stage": "啟動中",
                                 "created_at_utc": _now(), "config": clean})
        command = [sys.executable, "-B", "-X", "utf8", "-m", "ir_hw5.cli", "build", run_id]
        for key, value in clean.items():
            command.extend(["--" + key.replace("_", "-"), str(value)])
        command.append("--job")
        environment = os.environ.copy()
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        environment["PYTHONUTF8"] = "1"
        try:
            with (directory / "output.log").open("ab") as log:
                process = subprocess.Popen(command, cwd=str(ROOT), stdin=subprocess.DEVNULL, stdout=log,
                                           stderr=subprocess.STDOUT, env=environment,
                                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            identity = _identity_for_pid(process.pid)
            identity["command"] = command
            write_json(directory / "identity.json", identity)
            # The CLI owns status after spawn. Do not overwrite a quick child's
            # completed/failed status with a late parent-side "running" write.
        except (OSError, ValueError) as exc:
            write_json(status_path, {"run_id": run_id, "status": "failed", "error": str(exc),
                                     "created_at_utc": _now(), "config": clean})
            raise RuntimeError(f"無法啟動索引工作：{exc}") from exc
    return job_status(run_id)
