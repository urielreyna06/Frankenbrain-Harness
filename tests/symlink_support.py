"""Probe both symlink kinds without hiding unrelated filesystem failures."""

from pathlib import Path

import pytest


def require_symlink_support(directory: Path) -> None:
    for is_directory in (False, True):
        target = directory / ("directory" if is_directory else "file")
        if is_directory:
            target.mkdir()
        else:
            target.write_text("probe", encoding="utf-8")
        link = directory / (target.name + "-link")
        try:
            link.symlink_to(target, target_is_directory=is_directory)
        except OSError as error:
            if getattr(error, "winerror", None) == 1314:
                pytest.skip(
                    "Windows denies symlink creation (WinError 1314): enable "
                    "Developer Mode or grant the symlink privilege"
                )
            raise
        finally:
            if link.is_symlink():
                link.unlink()
