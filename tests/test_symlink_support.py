"""A missing Windows privilege skips; other failures remain visible."""

from pathlib import Path

import pytest

from tests.symlink_support import require_symlink_support


def test_probe_accepts_file_and_directory_symlinks(
    tmp_path, monkeypatch, require_symlinks
):
    kinds = []
    symlink_to = Path.symlink_to

    def record(link, target, target_is_directory=False):
        kinds.append(target_is_directory)
        symlink_to(link, target, target_is_directory=target_is_directory)

    monkeypatch.setattr(Path, "symlink_to", record)
    require_symlink_support(tmp_path)
    assert kinds == [False, True]
    assert not (tmp_path / "file-link").is_symlink()
    assert not (tmp_path / "directory-link").is_symlink()


def test_probe_skips_when_windows_denies_the_symlink_privilege(tmp_path, monkeypatch):
    error = OSError("symlink privilege missing")
    error.winerror = 1314

    def denied(*args, **kwargs):
        raise error

    monkeypatch.setattr(Path, "symlink_to", denied)
    with pytest.raises(pytest.skip.Exception, match="WinError 1314"):
        require_symlink_support(tmp_path)


def test_probe_does_not_hide_posix_permission_errors(tmp_path, monkeypatch):
    def denied(*args, **kwargs):
        raise PermissionError("unexpected filesystem permission failure")

    monkeypatch.setattr(Path, "symlink_to", denied)
    with pytest.raises(PermissionError):
        require_symlink_support(tmp_path)
