"""File and directory lookup plugin: what yields, what filters, what declines."""

from radssh.plugins.file_lookup import lookup


def test_lookup_directory_yields_each_entry(tmp_path):
    (tmp_path / "alpha").write_text("")
    (tmp_path / "beta").write_text("")
    result = lookup(str(tmp_path))
    assert sorted(result) == [("alpha", "alpha", None), ("beta", "beta", None)]


def test_lookup_file_parses_labels_and_hosts(tmp_path):
    hosts = tmp_path / "hosts.txt"
    hosts.write_text("# comment line\n\nweb1.example.com\napi1 api.example.com\n")
    assert list(lookup(str(hosts))) == [
        ("web1.example.com", "web1.example.com", None),
        ("api1", "api.example.com", None),
    ]


def test_lookup_multiword_label_keeps_everything_but_the_last_field(tmp_path):
    hosts = tmp_path / "hosts.txt"
    hosts.write_text("west coast cache1.example.com\n")
    assert list(lookup(str(hosts))) == [("west coast", "cache1.example.com", None)]


def test_lookup_skips_comment_dot_and_section_lines(tmp_path):
    hosts = tmp_path / "hosts.txt"
    hosts.write_text("# comment\n.localhost\n[section]\nreal-host\n")
    assert list(lookup(str(hosts))) == [("real-host", "real-host", None)]


def test_lookup_empty_file_declines(tmp_path):
    empty = tmp_path / "empty.txt"
    empty.write_text("")
    assert lookup(str(empty)) is None


def test_lookup_symlink_reads_the_target(tmp_path):
    target = tmp_path / "real.txt"
    target.write_text("box1\n")
    link = tmp_path / "alias.txt"
    link.symlink_to(target)
    assert list(lookup(str(link))) == [("box1", "box1", None)]


def test_lookup_missing_path_declines(tmp_path):
    assert lookup(str(tmp_path / "no-such-file")) is None
