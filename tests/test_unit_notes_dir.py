"""R1: unit notes live in docs/units/, and one module owns that default.

With 10_Specs/ in the vault established as the single authoritative spec store,
a second directory named "specs" cannot exist -- the name asserts an authority
the directory does not have. The U-*.md files are ephemeral unit notes, not
durable contracts, so they move to docs/units/ and stop claiming otherwise.
This closes FB-SPEC-01, open since 2026-08-07.

The second assertion here is the one that matters longer-term. The default was
written out twice, in the generator and in the entrypoint, so "change the
default" was really two changes and nothing said so. A constant duplicated
across two modules is two defaults that agree today.
"""

from __future__ import annotations

from pathlib import Path

from src import kaizen_task_spec_generator as generator
from src import kaizen_unit_entrypoint as entrypoint


class TestUnitNotesDirectory:
    def test_generator_default_is_docs_units(self) -> None:
        assert generator.DEFAULT_OUTPUT_DIR == Path("docs/units")

    def test_no_module_still_points_at_docs_specs(self) -> None:
        assert generator.DEFAULT_OUTPUT_DIR != Path("docs/specs")
        assert entrypoint.DEFAULT_OUTPUT_DIR != Path("docs/specs")


class TestSingleOwnerOfTheDefault:
    """The entrypoint reuses the generator's constant instead of restating it."""

    def test_entrypoint_reuses_the_generator_default(self) -> None:
        assert entrypoint.DEFAULT_OUTPUT_DIR is generator.DEFAULT_OUTPUT_DIR


class TestGeneratorHonoursTheDirectory:
    def test_spec_is_written_into_the_given_directory(self, tmp_path: Path) -> None:
        out = tmp_path / "units"

        path = generator.generate_spec("U-TEST-01", "Una unidad de prueba", "docs", out)

        assert path.parent == out
        assert path.name.startswith("U-TEST-01_")
        assert path.is_file()
