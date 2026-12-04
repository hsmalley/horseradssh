"""Cluster.settings(): temporary overrides that always restore."""

import pytest

from radssh.console import RadSSHConsole, monochrome
from radssh.ssh import Cluster


def make_cluster(**defaults):
    base = {"ssh_config": ""}
    base.update(defaults)
    return Cluster(
        [],
        console=RadSSHConsole(formatter=monochrome),
        defaults=base,
    )


def test_settings_applies_and_restores():
    cluster = make_cluster(output_mode="stream")
    with cluster.settings(output_mode="ordered"):
        assert cluster.output_mode == "ordered"
    assert cluster.output_mode == "stream"


def test_settings_restores_on_exception():
    cluster = make_cluster(output_mode="stream")
    with pytest.raises(ValueError), cluster.settings(output_mode="off"):
        assert cluster.output_mode == "off"
        raise ValueError("boom")
    assert cluster.output_mode == "stream"


def test_settings_handles_dotted_names():
    cluster = make_cluster()
    old = cluster.quota.time_limit
    with cluster.settings(**{"quota.time_limit": 5}):
        assert cluster.quota.time_limit == 5
        # Sibling attributes are untouched: byte_limit still holds the
        # shipped default (4 MiB), not the override and not 0
        assert cluster.quota.byte_limit == 4194304
    assert cluster.quota.time_limit == old


def test_settings_unknown_name_applies_nothing():
    cluster = make_cluster(output_mode="stream")
    with (
        pytest.raises(AttributeError),
        cluster.settings(output_mode="ordered", nosuchsetting=1),
    ):
        pass
    # Validation happens before application, so no partial override
    assert cluster.output_mode == "stream"


def test_settings_restores_when_validation_fails():
    cluster = make_cluster(chunk_size=None)
    with pytest.raises(AttributeError), cluster.settings(chunk_size=10, **{"bad.path": 2}):
        pass
    assert cluster.chunk_size is None
