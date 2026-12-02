"""The `python -m radssh` runtime diagnostic must not crash on details."""

import sys
import types

import radssh.__main__ as diagnostic


def test_linux_distribution_info_uses_distro_when_available(monkeypatch):
    fake = types.ModuleType("distro")
    fake.linux_distribution = lambda: ("Ubuntu", "22.04", "jammy")  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "distro", fake)
    assert diagnostic.linux_distribution_info() == ("Ubuntu", "22.04", "jammy")


def test_linux_distribution_info_survives_removed_api(monkeypatch):
    # distro.linux_distribution() is deprecated and scheduled for removal;
    # pre-fix the diagnostic raised AttributeError on a distro without it
    fake = types.ModuleType("distro")
    monkeypatch.setitem(sys.modules, "distro", fake)
    assert diagnostic.linux_distribution_info() is None


def test_linux_distribution_info_swallows_lookup_errors(monkeypatch):
    fake = types.ModuleType("distro")

    def boom():
        raise RuntimeError("distribution database unavailable")

    fake.linux_distribution = boom  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "distro", fake)
    assert diagnostic.linux_distribution_info() is None
