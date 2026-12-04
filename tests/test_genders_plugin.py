"""The genders plugin's matching logic, on a stub database.

`genders` is an optional dependency, so *genders and genders: lookups ship
disabled in a default install - and the single test for the plugin skipped
itself whenever the module was missing, which is always in CI. Seven in ten
statements of the plugin were never executed anywhere.

A stub stands in for the module's tiny API surface (query/getattrval/
getattr/isnode), so the part the plugin actually owns - mapping genders
attributes to label, ip/fqdn/host and the default port 22 - is exercised on
every platform, plus the disabled message a default install really prints.
"""

from types import SimpleNamespace

import radssh.extra_plugins.genders_plugin as genders_plugin

# node -> attributes, in the shape genders exposes them
DATABASE = {
    "alpha": {"cluster": "web", "ip": "192.0.2.1"},
    "beta": {"cluster": "web", "fqdn": "beta.example.com", "port": "2222"},
    "gamma": {"cluster": "db"},
}

# filenames every stub database was constructed with, reset per test
constructed_with: list = []


class _StubGenders:
    """The four methods the plugin calls, over the DATABASE above."""

    def __init__(self, filename=None):
        constructed_with.append(filename)

    def query(self, attr):
        # genders query syntax: "attr" matches presence, "attr=value" a value
        if "=" in attr:
            key, _sep, value = attr.partition("=")
            return [host for host, attrs in DATABASE.items() if attrs.get(key) == value]
        return [host for host, attrs in DATABASE.items() if attr in attrs]

    def getattrval(self, attr, host):
        return DATABASE.get(str(host), {}).get(attr)

    def getattr(self, host):
        return list(DATABASE.get(str(host), {}))

    def isnode(self, host):
        return str(host) in DATABASE


def _install_stub(monkeypatch):
    monkeypatch.setattr(
        genders_plugin,
        "genders",
        SimpleNamespace(Genders=lambda filename=None: _StubGenders(filename)),
    )
    # init() writes the module global; pin it so one test's file choice
    # cannot leak into the next
    monkeypatch.setattr(genders_plugin, "genders_file", None)
    constructed_with.clear()


def test_genders_lookup_prefers_ip_then_fqdn_then_the_bare_host(monkeypatch):
    _install_stub(monkeypatch)
    # alpha: ip wins (default port); beta: fqdn with an explicit port;
    # gamma has neither attribute, so a cluster=db query proves the
    # host-as-address fallback
    assert list(genders_plugin.lookup("genders:cluster=web")) == [
        ("alpha", "192.0.2.1:22", None),
        ("beta", "beta.example.com:2222", None),
    ]
    assert list(genders_plugin.lookup("genders:cluster=db")) == [("gamma", "gamma:22", None)]


def test_genders_lookup_ignores_labels_that_are_not_genders_queries(monkeypatch):
    _install_stub(monkeypatch)
    # A plain host label must pass through to the next resolver untouched
    assert genders_plugin.lookup("web1") is None
    assert genders_plugin.lookup("") is None


def test_genders_file_setting_reaches_the_database(monkeypatch):
    _install_stub(monkeypatch)
    genders_plugin.init(defaults={"genders_file": "/etc/genders.d/fleet"})
    assert list(genders_plugin.lookup("genders:cluster=db"))
    assert constructed_with == ["/etc/genders.d/fleet"]


def test_gender_star_command_prints_attributes_and_flags_unknown_nodes(monkeypatch, capsys):
    _install_stub(monkeypatch)
    genders_plugin.gender_lookup([], None, "*genders", "alpha", "node-not-in-db")
    assert capsys.readouterr().out == (
        "alpha : cluster=web,ip=192.0.2.1\nnode-not-in-db : not in genders database\n"
    )


def test_gender_star_command_with_no_args_iterates_the_cluster(monkeypatch, capsys):
    _install_stub(monkeypatch)
    # No arguments means "report every host in the session"
    genders_plugin.gender_lookup(["alpha", "gamma"], None, "*genders")
    assert capsys.readouterr().out == ("alpha : cluster=web,ip=192.0.2.1\ngamma : cluster=db\n")


def test_disabled_genders_says_so_instead_of_crashing(monkeypatch, capsys):
    # The default-install experience: no genders package, no traceback,
    # a plain message on both the star command and the resolver
    monkeypatch.setattr(genders_plugin, "genders", None)
    genders_plugin.gender_lookup(None, None, "*genders", "alpha")
    assert "genders package not installed; *genders is disabled" in capsys.readouterr().out
    assert genders_plugin.lookup("genders:cluster=web") is None


def test_a_query_matching_nothing_returns_an_empty_iterator(monkeypatch):
    _install_stub(monkeypatch)
    assert list(genders_plugin.lookup("genders:cluster=nonexistent")) == []


def test_genders_plugin_registers_its_star_command():
    assert "*genders" in genders_plugin.star_commands
    assert genders_plugin.star_commands["*genders"] is genders_plugin.gender_lookup
