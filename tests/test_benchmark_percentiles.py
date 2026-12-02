"""Percentile math in the scale baseline harness."""

import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_harness():
    spec = importlib.util.spec_from_file_location(
        "scale_baseline", REPO_ROOT / "benchmarks" / "scale_baseline.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


harness = _load_harness()


def test_empty_input_returns_sentinels():
    assert harness._percentiles([]) == {"mean": -1, "p50": -1, "p95": -1, "max": -1}


def test_percentiles_follow_nearest_rank_for_one_hundred_samples():
    stats = harness._percentiles(list(range(1, 101)))
    assert stats["p50"] == 50
    assert stats["p95"] == 95
    assert stats["mean"] == 50.5
    assert stats["max"] == 100


def test_percentiles_for_twenty_samples():
    # Pre-fix: p50 read index len//2 (the 11th value) and p95 read index
    # int(len*0.95) == 19 (the 20th, i.e. the max) - neither is a percentile
    stats = harness._percentiles(list(range(1, 21)))
    assert stats["p50"] == 10
    assert stats["p95"] == 19


def test_single_sample_and_unsorted_input():
    assert harness._percentiles([7]) == {"mean": 7, "p50": 7, "p95": 7, "max": 7}
    shuffled = [3, 1, 2]
    assert harness._percentiles(shuffled)["p95"] == 3
    assert harness._percentiles(shuffled)["p50"] == 2
