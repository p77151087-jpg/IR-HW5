"""Measure the existing index builder without changing its source or outputs."""

from collections import defaultdict
from contextlib import contextmanager
import inspect
import os
import platform
import sys
from threading import Event, Lock, Thread
from time import perf_counter_ns
from types import CodeType

import psutil

from .data import iter_documents
from .indexing import _merge_all, build_index

PHASES = {
    "input": "讀取文件與斷詞",
    "collect": "累積記憶體內索引資料",
    "block_sort": "排序整塊的配對或詞鍵",
    "spill": "整理並寫出局部索引",
    "merge": "合併局部索引",
    "final": "寫出最終索引與詞典",
    "overhead": "初始化與保存統計",
}
SAMPLE_INTERVAL_MS = 5


class _PhaseMeter:
    def __init__(self, process):
        self.process = process
        self.active = (None, 0)
        self.elapsed_ns = defaultdict(int)
        self.peaks = {}
        self.samples = defaultdict(int)
        self.sample_lock = Lock()

    def switch(self, phase, *, sample_boundary=False):
        previous, since = self.active
        if previous == phase:
            return
        now = perf_counter_ns()
        if previous is not None:
            self.elapsed_ns[previous] += now - since
            if sample_boundary:
                self.sample()
                now = perf_counter_ns()
        self.active = (phase, now)

    def sample(self):
        # Discard a read if the builder changed stages while psutil was in the OS.
        active = self.active
        phase, _ = active
        if phase is None:
            return
        rss = self.process.memory_info().rss
        with self.sample_lock:
            if active is self.active:
                self.peaks[phase] = max(self.peaks.get(phase, 0), rss)
                self.samples[phase] += 1

    def rows(self):
        return {
            phase: {
                "elapsed_ns": self.elapsed_ns[phase],
                "peak_rss_bytes": self.peaks.get(phase),
                "rss_samples": self.samples[phase],
            }
            for phase in PHASES
        }


def _builder_boundaries():
    # These statements delimit work that is inline in build_index. Fail closed
    # if the producer is reorganized instead of silently mislabeling measurements.
    statements = {
        "document_tokens = terms(document_text(document))": "input",
        "token_count += len(document_tokens)": "collect",
        "dictionary, posting_count = {}, 0": "final",
        '_write_json(output_dir / "trace.json", trace)': "overhead",
    }
    source, first_line = inspect.getsourcelines(build_index)
    boundaries = {
        line_no: statements[line.strip()]
        for line_no, line in enumerate(source, first_line)
        if line.strip() in statements
    }
    flush = [
        value for value in build_index.__code__.co_consts
        if isinstance(value, CodeType) and value.co_name == "flush"
    ]
    if len(boundaries) != len(statements) or set(boundaries.values()) != set(statements.values()) or len(flush) != 1:
        raise RuntimeError("Index builder no longer matches the phase profiler boundaries.")
    return boundaries, flush[0]


@contextmanager
def _observe_builder(meter):
    # CPython 3.12 monitoring enables only the selected code objects. Line and
    # call events outside our boundaries are disabled after their first hit.
    monitoring = sys.monitoring
    events = monitoring.events
    tool = monitoring.PROFILER_ID
    boundaries, flush = _builder_boundaries()
    doc_stream = iter_documents.__code__
    function_phases = {doc_stream: "input", flush: "spill", _merge_all.__code__: "merge"}
    entry_exit = events.PY_START | events.PY_RETURN
    code_events = {
        build_index.__code__: events.LINE,
        doc_stream: entry_exit | events.PY_RESUME | events.PY_YIELD,
        flush: entry_exit | events.CALL,
        _merge_all.__code__: entry_exit,
    }

    def enter(code, _offset):
        meter.switch(function_phases[code], sample_boundary=code is not doc_stream)

    def leave(code, _offset, _value):
        meter.switch("collect", sample_boundary=code is not doc_stream)

    def at_line(_code, line):
        phase = boundaries.get(line)
        if phase is None:
            return monitoring.DISABLE
        meter.switch(phase, sample_boundary=phase in {"final", "overhead"})

    def before_call(_code, _offset, function, first_arg):
        if function is list.sort or (function is sorted and isinstance(first_arg, dict)):
            meter.switch("block_sort")
        else:
            return monitoring.DISABLE

    def after_call(_code, _offset, _function, _first_arg):
        if meter.active[0] == "block_sort":
            meter.switch("spill", sample_boundary=True)

    callbacks = {
        events.LINE: at_line,
        events.PY_START: enter,
        events.PY_RESUME: enter,
        events.PY_RETURN: leave,
        events.PY_YIELD: leave,
        events.CALL: before_call,
        events.C_RETURN: after_call,
    }
    monitoring.use_tool_id(tool, "IR HW5 stage timing")
    try:
        for event, callback in callbacks.items():
            monitoring.register_callback(tool, event, callback)
        for code, enabled in code_events.items():
            monitoring.set_local_events(tool, code, enabled)
        yield
    finally:
        for code in code_events:
            monitoring.set_local_events(tool, code, 0)
        for event in callbacks:
            monitoring.register_callback(tool, event, None)
        monitoring.free_tool_id(tool)


def measure_index(document_limit, output, method, config):
    process = psutil.Process()
    meter = _PhaseMeter(process)
    stop = Event()

    def sample_periodically():
        while not stop.wait(SAMPLE_INTERVAL_MS / 1000):
            meter.sample()

    sampler = Thread(target=sample_periodically, daemon=True)
    with _observe_builder(meter):
        baseline = process.memory_info().rss
        sampler.start()
        meter.switch("overhead")
        try:
            stats = build_index(iter_documents(document_limit), output, method, config)
        finally:
            meter.switch(None, sample_boundary=True)
            stop.set()
            sampler.join()

    phases = meter.rows()
    if stats["merge_passes"] == 0:
        # The builder can call _merge_all for a single file without merging it.
        unused = phases["merge"]
        overhead = phases["overhead"]
        overhead["elapsed_ns"] += unused["elapsed_ns"]
        overhead["rss_samples"] += unused["rss_samples"]
        overhead["peak_rss_bytes"] = max(overhead["peak_rss_bytes"] or 0, unused["peak_rss_bytes"] or 0)
        phases["merge"] = {"elapsed_ns": 0, "peak_rss_bytes": None, "rss_samples": 0}

    memory = process.memory_info()
    high_water = getattr(memory, "peak_wset", 0)
    peak = max(baseline, memory.rss, high_water, *meter.peaks.values())
    measurement = {
        "pid": os.getpid(),
        "baseline_rss_bytes": baseline,
        "peak_rss_bytes": peak,
        "rss_delta_bytes": peak - baseline,
        "rss_measurement": "Windows process peak working set" if high_water else "Sampled process RSS",
        "python": platform.python_version(),
        "platform": platform.platform(),
    }
    stage_measurement = {
        "method": method,
        "sample_interval_ms": SAMPLE_INTERVAL_MS,
        "phases": phases,
    }
    return stats, measurement, stage_measurement
