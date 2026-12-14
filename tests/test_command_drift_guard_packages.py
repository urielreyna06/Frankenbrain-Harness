"""Drift-guard coverage for dotted module paths inside subpackages.

``mi_orquestador`` is the repo's first subpackage under ``src/``. Before it, an
invocation was always ``python3 -m src.<module>`` resolving to
``src/<module>.py``, so the guard only ever looked for a flat file and the
extractor stopped at the first dot.

Documenting ``python3 -m src.mi_orquestador.client`` under those rules reported
``absent`` for a module that exists -- a false positive that would train the
operator to ignore the guard, which is worse than not having one.
"""

from pathlib import Path

from src.command_drift_guard import ABSENT, extract_invocations, verify_command


def _package(tmp_path: Path, *, with_main: bool = True) -> Path:
    src = tmp_path / "src"
    pkg = src / "mi_orquestador"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    guard = 'if __name__ == "__main__":\n    raise SystemExit(main())\n'
    body = (
        "import argparse\n"
        "def main(argv=None):\n"
        "    p = argparse.ArgumentParser()\n"
        "    p.add_argument('--smoke', action='store_true')\n"
        "    p.parse_args(argv)\n"
        "    return 0\n"
    ) + (guard if with_main else "")
    (pkg / "client.py").write_text(body, encoding="utf-8")
    return src


def test_extract_keeps_the_dotted_path():
    # Arrange
    text = "Run `python3 -m src.mi_orquestador.client --smoke` to verify."

    # Act
    found = dict(extract_invocations(text))

    # Assert -- stopping at the first dot would yield "mi_orquestador"
    assert "mi_orquestador.client" in found


def test_extract_still_reads_a_flat_module():
    # Arrange
    text = "python3 -m src.write_note --force path.md"

    # Act
    found = dict(extract_invocations(text))

    # Assert
    assert "write_note" in found


def test_a_dotted_module_that_exists_is_not_absent(tmp_path):
    # Arrange
    src = _package(tmp_path)

    # Act
    check = verify_command(
        "mi_orquestador.client", ("--smoke",), src_dir=src, python="python3"
    )

    # Assert
    assert check.status != ABSENT


def test_a_dotted_module_that_does_not_exist_is_absent(tmp_path):
    # Arrange
    src = _package(tmp_path)

    # Act
    check = verify_command("mi_orquestador.ghost", (), src_dir=src, python="python3")

    # Assert
    assert check.status == ABSENT


def test_a_package_without_the_submodule_file_is_absent(tmp_path):
    # Arrange -- the package resolves but the named module does not.
    src = tmp_path / "src"
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "__init__.py").write_text("", encoding="utf-8")

    # Act
    check = verify_command("pkg.missing", (), src_dir=src, python="python3")

    # Assert
    assert check.status == ABSENT
