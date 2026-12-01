"""Observe the RAM-split builder while running its original code and I/O."""
from contextlib import contextmanager
import inspect
import sys
from threading import Event, Thread
from types import CodeType

import psutil

from .indexing import _merge_all
from .phase_measurement import PHASES, SAMPLE_INTERVAL_MS, _PhaseMeter
from .ram_split_indexing import _bsbi_rows, build_ram_split_index

RAM_PHASES = {key: PHASES[key] for key in ("block_sort", "spill", "merge", "final")}


def _ram_builder_boundaries():
    # Fail if the observed code moves these boundaries. The original builder
    # stays intact, including its measured Python objects and spill checks.
    markers = {
        'path = partial_dir / f"block-{len(partial_paths) + 1:05d}.jsonl"': "spill",
        "dictionary, posting_count = {}, 0": "final",
        'write_json(output_dir / "blocks.json", blocks)': None,
    }
    source, first_line = inspect.getsourcelines(build_ram_split_index)
    lines = {number: markers[line.strip()] for number, line in enumerate(source, first_line)
             if line.strip() in markers}
    flushes = [code for code in build_ram_split_index.__code__.co_consts
               if isinstance(code, CodeType) and code.co_name == "flush"]
    if len(lines) != len(markers) or set(lines.values()) != set(markers.values()) or len(flushes) != 1:
        raise RuntimeError("The RAM-split builder no longer matches the profiler boundaries")
    return lines, flushes[0]


@contextmanager
def _observe_ram_split(meter):
    monitoring = sys.monitoring
    events = monitoring.events
    tool = monitoring.PROFILER_ID
    lines, flush = _ram_builder_boundaries()
    sort_code = _bsbi_rows.__code__
    sort_calls = 0
    code_events = {
        build_ram_split_index.__code__: events.LINE,
        flush: events.LINE | events.CALL | events.PY_RETURN,
        sort_code: events.CALL,
        _merge_all.__code__: events.PY_START | events.PY_RETURN,
    }

    def at_line(_code, line):
        if line not in lines:
            return monitoring.DISABLE
        meter.switch(lines[line], sample_boundary=True)

    def enter_merge(_code, _offset):
        meter.switch("merge")

    def leave_phase(_code, _offset, _value):
        meter.switch(None, sample_boundary=True)

    def before_call(code, _offset, function, _first_arg):
        nonlocal sort_calls
        if (code is sort_code and function is list.sort) or (code is flush and function is sorted):
            sort_calls += 1
            meter.switch("block_sort", sample_boundary=True)
        else:
            return monitoring.DISABLE

    def after_call(_code, _offset, _function, _first_arg):
        if meter.active[0] == "block_sort":
            meter.switch("spill", sample_boundary=True)

    callbacks = {
        events.LINE: at_line,
        events.PY_START: enter_merge,
        events.PY_RETURN: leave_phase,
        events.CALL: before_call,
        events.C_RETURN: after_call,
    }
    monitoring.use_tool_id(tool, "IR HW5 RAM-split stage timing")
    try:
        for event, callback in callbacks.items():
            monitoring.register_callback(tool, event, callback)
        for code, enabled in code_events.items():
            monitoring.set_local_events(tool, code, enabled)
        yield lambda: sort_calls
    finally:
        for code in code_events:
            monitoring.set_local_events(tool, code, 0)
        for event in callbacks:
            monitoring.register_callback(tool, event, None)
        monitoring.free_tool_id(tool)


def measure_ram_split_index(documents, output, method, budget_bytes, merge_fan_in):
    process = psutil.Process()
    meter = _PhaseMeter(process)
    stop = Event()

    def sample_periodically():
        while not stop.wait(SAMPLE_INTERVAL_MS / 1000):
            meter.sample()

    sampler = Thread(target=sample_periodically, daemon=True)
    with _observe_ram_split(meter) as sort_calls:
        sampler.start()
        try:
            stats = build_ram_split_index(documents, output, method, budget_bytes, merge_fan_in)
        finally:
            stop.set()
            sampler.join()
            meter.switch(None, sample_boundary=True)

    rows = meter.rows()
    phases = {name: rows[name] for name in RAM_PHASES}
    if not stats["merge_passes"]:
        # _merge_all also returns a sole block without reading or merging it.
        phases["merge"] = {"elapsed_ns": 0, "peak_rss_bytes": None, "rss_samples": 0}
    if sort_calls() != stats["blocks"]:
        raise AssertionError("The profiler must observe exactly one sort per written block")
    expected = {"final"}
    if stats["blocks"]:
        expected.update(("block_sort", "spill"))
    if stats["merge_passes"]:
        expected.add("merge")
    if any(not phases[name]["elapsed_ns"] or not phases[name]["rss_samples"] for name in expected):
        raise AssertionError("A performed RAM-split stage is missing time or RSS samples")
    memory = process.memory_info()
    return stats, {
        "method": method, "sample_interval_ms": SAMPLE_INTERVAL_MS, "sort_calls": sort_calls(),
        "peak_rss_bytes": max(memory.rss, getattr(memory, "peak_wset", 0), *meter.peaks.values()),
        "phases": phases,
    }
