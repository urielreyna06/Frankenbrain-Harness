"""Keep the Windows checkout line-ending contract explicit."""

from pathlib import Path


def test_line_endings_and_binary_attributes():
    lines = (Path(__file__).parents[1] / ".gitattributes").read_text().splitlines()
    assert "* text=auto eol=lf" in lines
    for extension in ("cmd", "bat"):
        assert f"*.{extension} text eol=crlf" in lines
    for extension in ("png", "jpg", "gif", "tgz", "zip", "pdf", "sqlite"):
        assert f"*.{extension} binary" in lines
