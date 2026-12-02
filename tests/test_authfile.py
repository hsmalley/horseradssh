"""AuthFile loading: path handling."""

from radssh.authmgr import AuthManager


def test_read_auth_file_expands_home(tmp_path, monkeypatch):
    # Pre-fix: open("~/.radssh_auth") ran unexpanded, the OSError was
    # swallowed, and the authfile silently loaded nothing - while every doc
    # shows auth_file="~/.radssh_auth"
    home = tmp_path / "home"
    home.mkdir()
    (home / ".radssh_auth").write_text("password|neptune|s3cret\n")
    monkeypatch.setenv("HOME", str(home))

    manager = AuthManager(default_user="u", auth_file="~/.radssh_auth", try_auth_none=False)
    assert len(manager.passwords) == 1
    scope, password = manager.passwords[0]
    assert scope == "neptune"
    assert str(password) == "s3cret"


def test_read_auth_file_missing_file_stays_quiet(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    manager = AuthManager(default_user="u", auth_file="~/.no_such_authfile", try_auth_none=False)
    assert manager.passwords == []
    assert manager.keys == []
