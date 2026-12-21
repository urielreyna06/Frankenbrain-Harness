"""Capability fixtures shared by portability tests."""

import pytest

from tests.symlink_support import require_symlink_support


@pytest.fixture(autouse=True)
def disable_ci_selfheal_by_default(monkeypatch):
    monkeypatch.setenv("FBK_CI_SELFHEAL", "0")


@pytest.fixture(scope="session")
def require_symlinks(tmp_path_factory):
    require_symlink_support(tmp_path_factory.mktemp("symlink-capability"))
