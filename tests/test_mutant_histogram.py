"""Unit tests for the mutmut survivor histogram (scripts/mutant_histogram.py).

Purpose oracle: the report runs after every `make mutmut` and drives the
pre-release security triage, so its mutant-id grammar and its count math
must not drift silently from what mutmut emits.
"""

import importlib.util
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_script():
    spec = importlib.util.spec_from_file_location(
        "mutant_histogram", REPO_ROOT / "scripts" / "mutant_histogram.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


script = _load_script()


def test_func_key_splits_a_module_level_function():
    assert script.func_key("radssh.ssh.x_run_local_command__mutmut_1") == (
        "ssh",
        "run_local_command",
    )


def test_func_key_keeps_the_leading_underscore_of_an_underscored_function():
    # x_ is the id separator, so x__importKey is _importKey, not __importKey
    assert script.func_key("radssh.authmgr.x__importKey__mutmut_1") == (
        "authmgr",
        "_importKey",
    )


def test_func_key_keeps_the_class_prefix_on_methods():
    mutant_id = "radssh.authmgr.x\u01c1AuthManager\u01c1read_auth_file__mutmut_14"
    assert script.func_key(mutant_id) == ("authmgr", "AuthManager.read_auth_file")


def test_func_key_passes_an_unparseable_id_through_instead_of_crashing():
    mutant_id = "something mutmut did not write"
    module, function = script.func_key(mutant_id)
    assert module == mutant_id
    assert function == "?"


def test_parse_results_reads_every_status_style_mutmut_emits():
    text = (
        "    radssh.ssh.x_a__mutmut_1: survived\n"
        "\n"
        "    radssh.ssh.x_b__mutmut_2: no tests\n"
        "    radssh.ssh.x_c__mutmut_3: timeout\n"
    )
    assert script.parse_results(text) == {
        "radssh.ssh.x_a__mutmut_1": "survived",
        "radssh.ssh.x_b__mutmut_2": "no tests",
        "radssh.ssh.x_c__mutmut_3": "timeout",
    }


def test_aggregate_counts_killed_as_total_minus_every_non_killed_status():
    statuses = {
        "radssh.ssh.x_f__mutmut_1": "survived",
        "radssh.ssh.x_f__mutmut_2": "no tests",
        "radssh.ssh.x_f__mutmut_3": "timeout",
    }
    report = script.aggregate(statuses, Counter({("ssh", "f"): 5}))
    row = report["modules"]["ssh"]
    assert row["total"] == 5
    assert row["killed"] == 2  # 5 - survived - no tests - timeout
    assert row.get("killed", 0) / row["total"] == 0.4
    assert script.kill_rate(row) == 40


def test_aggregate_ranks_functions_by_survivors_first():
    statuses = {
        "radssh.ssh.x_quiet__mutmut_1": "no tests",
        "radssh.ssh.x_noisy__mutmut_1": "survived",
        "radssh.ssh.x_noisy__mutmut_2": "survived",
    }
    totals = Counter({("ssh", "quiet"): 4, ("ssh", "noisy"): 3})
    report = script.aggregate(statuses, totals)
    assert next(iter(report["functions"])) == ("ssh", "noisy")
