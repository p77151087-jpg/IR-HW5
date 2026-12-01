"""Stage monitoring must leave the builder's index artifacts unchanged."""

import pytest

from ir_hw5.data import iter_documents
from ir_hw5.indexing import BuildConfig, build_index
from ir_hw5.phase_measurement import measure_index
from ir_hw5.ram_split_indexing import build_ram_split_index
from ir_hw5.ram_split_phase_measurement import RAM_PHASES, measure_ram_split_index


@pytest.mark.parametrize("method", ["basic", "bsbi", "spimi"])
def test_phase_measurement_preserves_index_and_records_executed_stages(tmp_path, method):
    config = BuildConfig(block_docs=3, capacity=100, merge_fan_in=4)
    ordinary = tmp_path / "ordinary"
    observed = tmp_path / "observed"
    build_index(iter_documents(10), ordinary, method, config)
    stats, measurement, profile = measure_index(10, observed, method, config)

    for filename in ("index.jsonl", "dictionary.json", "blocks.json", "trace.json"):
        assert (observed / filename).read_bytes() == (ordinary / filename).read_bytes()

    phases = profile["phases"]
    executed = {step for step, record in phases.items() if record["elapsed_ns"] > 0}
    expected = {"input", "collect", "final", "overhead"}
    if method != "basic":
        assert stats["merge_passes"] > 0
        expected |= {"block_sort", "spill", "merge"}
    assert executed == expected
    assert phases["final"]["rss_samples"] >= 1
    for record in phases.values():
        if record["rss_samples"]:
            assert 0 < record["peak_rss_bytes"] <= measurement["peak_rss_bytes"]
        else:
            assert record["peak_rss_bytes"] is None


def test_single_block_does_not_report_a_merge(tmp_path):
    stats, _, profile = measure_index(1, tmp_path / "one-block", "spimi", BuildConfig())
    assert stats["blocks"] == 1
    assert stats["merge_passes"] == 0
    assert profile["phases"]["merge"] == {"elapsed_ns": 0, "peak_rss_bytes": None, "rss_samples": 0}


@pytest.mark.parametrize("method", ["bsbi", "spimi"])
def test_ram_spill_stage_measurement_preserves_exact_build_artifacts(tmp_path, method):
    ordinary = tmp_path / "ordinary"
    observed = tmp_path / "observed"
    build_ram_split_index(iter_documents(12), ordinary, method, 8192, 4)
    stats, profile = measure_ram_split_index(iter_documents(12), observed, method, 8192, 4)

    def deterministic_outputs(directory):
        return {path.relative_to(directory): path.read_bytes() for path in directory.rglob("*")
                if path.is_file() and path.name != "stats.json"}

    assert deterministic_outputs(ordinary) == deterministic_outputs(observed)
    assert stats["blocks"] > 1 and stats["merge_passes"] > 0
    assert profile["sort_calls"] == stats["blocks"]
    assert profile["phases"].keys() == RAM_PHASES.keys()
    for row in profile["phases"].values():
        assert row["elapsed_ns"] > 0 and row["rss_samples"] > 0
        assert 0 < row["peak_rss_bytes"] <= profile["peak_rss_bytes"]
