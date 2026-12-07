import logging

import pytest

main = pytest.importorskip("app.main")


def test_warns_about_directory_open_to_other_users(tmp_path, caplog):
    shared, private = tmp_path / "shared", tmp_path / "private"
    shared.mkdir(mode=0o755)
    shared.chmod(0o755)
    private.mkdir(mode=0o700)
    with caplog.at_level(logging.WARNING):
        main._warn_if_shared(str(private))
        main._warn_if_shared(str(tmp_path / "missing"))
        assert caplog.text == ""
        main._warn_if_shared(str(shared))
    assert "accessible to other users" in caplog.text and "755" in caplog.text
