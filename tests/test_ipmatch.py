"""Tests for the ipaddress port of netaddr (IPGlob/IPNetwork/IPAddress).

Expected values are the empirically probed netaddr 1.3.0 contract that
radssh/ipmatch.py reproduces; see docs/reference/authfile-format.md
(Filters) for the user-facing forms.
"""

import pytest

from radssh.ipmatch import glob_addresses, glob_contains, parse_address, parse_network


def test_address_forms():
    assert str(parse_address("192.0.2.5")) == "192.0.2.5"
    assert str(parse_address("::1")) == "::1"
    with pytest.raises(ValueError):
        parse_address("192.0.2.5/24")
    with pytest.raises(ValueError):
        parse_address("nope")
    with pytest.raises(ValueError):
        parse_address("192.0.2.256")


def test_network_forms_are_lenient_about_host_bits():
    net = parse_network("192.0.2.5/24")
    assert str(net) == "192.0.2.0/24"
    assert net  # membership, not presentation, is the contract
    assert str(parse_network("192.0.2.5")) == "192.0.2.5/32"
    assert str(parse_network("2001:db8::/64")) == "2001:db8::/64"
    with pytest.raises(ValueError):
        parse_network("192.0.2.5/24b")
    with pytest.raises(ValueError):
        parse_network("nope")


def test_glob_last_octet_range():
    # netaddr parity: [192.0.2.1, 192.0.2.2, 192.0.2.3]
    assert [str(a) for a in glob_addresses("192.0.2.1-3")] == [
        "192.0.2.1",
        "192.0.2.2",
        "192.0.2.3",
    ]
    # the authfile-format example
    inside = parse_address("203.0.113.110")
    outside = parse_address("203.0.113.121")
    assert glob_contains("203.0.113.100-120", inside)
    assert not glob_contains("203.0.113.100-120", outside)


def test_glob_wildcard_is_256_addresses():
    addresses = list(glob_addresses("192.0.2.*"))
    assert len(addresses) == 256
    assert str(addresses[0]) == "192.0.2.0"
    assert str(addresses[-1]) == "192.0.2.255"


@pytest.mark.parametrize(
    "bad",
    [
        "192.0.2-3.4-5",  # netaddr rejects multi-octet ranges
        "192.0.2.1-192.0.2.5",  # netaddr rejects full-address ranges
        "192.0.2.1,198.51.100.1",  # netaddr rejects comma lists
        "192.1-2.3-4.5",  # ranges outside the fourth octet
        "192.0.2.256",
        "203.0.113.",
        "nope",
    ],
)
def test_glob_rejects_forms_netaddr_rejected(bad):
    with pytest.raises(ValueError):
        list(glob_addresses(bad))


def test_hostname_globs_fall_through_to_fnmatch_tier():
    # The three-tier auth filter contract: neither address nor network nor
    # IP-glob accepts "*.dmz.example.org", which is fnmatch's job.
    for tier in (parse_address, parse_network):
        with pytest.raises(ValueError):
            tier("*.dmz.example.org")
    with pytest.raises(ValueError):
        list(glob_addresses("*.dmz.example.org"))


def test_lookup_expands_small_networks_but_refuses_huge_ones(capsys):
    # The shell materializes whatever lookup() yields into connection
    # tuples: expanding 192.0.2.0/8 would build 16M of them and hang the
    # session before the first connect attempt.
    from radssh.plugins.ip import MAX_NETWORK_HOSTS, lookup

    small = lookup("192.0.2.0/30")
    assert small is not None
    assert [str(host) for host, _label, _conn in small] == [
        "192.0.2.0",
        "192.0.2.1",
        "192.0.2.2",
        "192.0.2.3",
    ]

    assert lookup("192.0.2.0/8") is None
    assert "Refusing 192.0.2.0/8" in capsys.readouterr().out

    # The limit itself still expands (it is the boundary, not past it)
    huge = lookup("192.0.2.0/16")
    assert huge is not None
    assert MAX_NETWORK_HOSTS == 65536
