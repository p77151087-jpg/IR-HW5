"""Profile the two RAM-budget builders without changing their outputs."""

from contextlib import contextmanager
import inspect
import sys
from threading import Event, Thread
from types import CodeType

import psutil

from .data import iter_documents
from .indexing import _merge_all
from .phase_measurement import SAMPLE_INTERVAL_MS, _PhaseMeter
from .ram_split_indexing import _bsbi_rows, build_ram_split_index
from .ram_split_total_indexing import build_bsbi_with_term_table_budget


@contextmanager
def _observe_ram_builder(builder, meter):
    markers = {
        "document_tokens = terms(document_text(document))": "input",
        "token_count += len(document_tokens)": "collect",
        "dictionary, posting_count = {}, 0": "final",
        'write_json(output_dir / "blocks.json", blocks)': "overhead",
    }
    source, first_line = inspect.getsourcelines(builder)
    lines = {number: markers[line.strip()] for number, line in enumerate(source, first_line)
             if line.strip() in markers}
    flushes = [code for code in builder.__code__.co_consts
               if isinstance(code, CodeType) and code.co_name == "flush"]
    if len(lines) != len(markers) or set(lines.values()) != set(markers.values()) or len(flushes) != 1:
        raise RuntimeError("RAM builder no longer matches the profiling boundaries")

    monitoring = sys.monitoring
    events = monitoring.events
    tool = monitoring.PROFILER_ID
    flush, = flushes
    doc_stream = iter_documents.__code__
    sort_code = _bsbi_rows.__code__
    function_phases = {doc_stream: "input", flush: "spill", _merge_all.__code__: "merge"}
    entry_exit = events.PY_START | events.PY_RETURN
    code_events = {
        builder.__code__: events.LINE,
        doc_stream: entry_exit | events.PY_RESUME | events.PY_YIELD,
        flush: entry_exit | events.CALL,
        sort_code: events.CALL,
        _merge_all.__code__: entry_exit,
    }
    sort_calls = 0

    def at_line(_code, line):
        phase = lines.get(line)
        if phase is None:
            return monitoring.DISABLE
        meter.switch(phase, sample_boundary=phase in {"final", "overhead"})

    def enter(code, _offset):
        meter.switch(function_phases[code], sample_boundary=code is not doc_stream)

    def leave(code, _offset, _value):
        meter.switch("collect", sample_boundary=code is not doc_stream)

    def before_call(code, _offset, function, first_arg):
        nonlocal sort_calls
        if (code is sort_code and function is list.sort) or (
            code is flush and function is sorted and isinstance(first_arg, dict)
        ):
            sort_calls += 1
            meter.switch("block_sort")
        else:
            return monitoring.DISABLE

    def after_call(_code, _offset, _function, _first_arg):
        if meter.active[0] == "block_sort":
            meter.switch("spill", sample_boundary=True)

    callbacks = {
        events.LINE: at_line, events.PY_START: enter, events.PY_RESUME: enter,
        events.PY_RETURN: leave, events.PY_YIELD: leave, events.CALL: before_call,
        events.C_RETURN: after_call,
    }
    monitoring.use_tool_id(tool, "IR HW5 controlled RAM timing")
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


def measure_controlled_ram(documents, output, method, budget_bytes, merge_fan_in):
    if method == "bsbi":
        builder = build_bsbi_with_term_table_budget
        args = (iter_documents(documents), output, budget_bytes, merge_fan_in)
    else:
        builder = build_ram_split_index
        args = (iter_documents(documents), output, method, budget_bytes, merge_fan_in)
    meter = _PhaseMeter(psutil.Process())
    stop = Event()

    def sample_periodically():
        while not stop.wait(SAMPLE_INTERVAL_MS / 1000):
            meter.sample()

    sampler = Thread(target=sample_periodically, daemon=True)
    with _observe_ram_builder(builder, meter) as sort_calls:
        sampler.start()
        meter.switch("overhead")
        try:
            stats = builder(*args)
        finally:
            meter.switch(None, sample_boundary=True)
            stop.set()
            sampler.join()

    phases = meter.rows()
    if not stats["merge_passes"]:
        merge = phases["merge"]
        overhead = phases["overhead"]
        overhead["elapsed_ns"] += merge["elapsed_ns"]
        overhead["rss_samples"] += merge["rss_samples"]
        overhead["peak_rss_bytes"] = max(overhead["peak_rss_bytes"] or 0, merge["peak_rss_bytes"] or 0)
        phases["merge"] = {"elapsed_ns": 0, "peak_rss_bytes": None, "rss_samples": 0}
    if sort_calls() != stats["blocks"]:
        raise AssertionError("The profiler must observe one sort per block")
    return stats, {"method": method, "sample_interval_ms": SAMPLE_INTERVAL_MS, "phases": phases}
