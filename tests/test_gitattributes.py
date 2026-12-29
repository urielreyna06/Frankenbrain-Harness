"""Keep the Windows checkout line-ending contract explicit."""

import subprocess
from pathlib import Path

ROOT = Path(__file__).parents[1]


def test_line_endings_and_binary_attributes():
    lines = (ROOT / ".gitattributes").read_text().splitlines()
    assert "* text=auto eol=lf" in lines
    for extension in ("cmd", "bat"):
        # Exact bytes: with "text eol=crlf" the mirror, which copies the CRLF
        # working files, showed them as modified in every clone.
        assert f"*.{extension} -text" in lines
    for extension in ("png", "jpg", "gif", "tgz", "zip", "pdf", "sqlite"):
        assert f"*.{extension} binary" in lines


def test_batch_files_are_stored_with_crlf():
    done = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "--eol", "*.cmd", "*.bat"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert done.stdout
    assert all(line.startswith("i/crlf") for line in done.stdout.splitlines())
