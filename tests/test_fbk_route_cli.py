"""Behavioral test for the PowerShell skill router command."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

CORE = Path(__file__).parents[1]
LAUNCHER = CORE / "bin" / "fbk.ps1"


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="PowerShell is unavailable")
def test_route_returns_json_decision_from_powershell(tmp_path):
    environment = {**os.environ, "FRANKENBRAIN_PYTHON": sys.executable}
    environment.pop("FRANKENBRAIN_CORE", None)
    command = f"& '{LAUNCHER}' route --prompt 'revisar links rotos del vault' --json"

    result = subprocess.run(
        ["pwsh", "-NoProfile", "-Command", command],
        cwd=tmp_path,
        env=environment,
        text=True,
        capture_output=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["decision"] in {"HIGH_CONFIDENCE", "AMBIGUOUS", "NO_MATCH"}
    assert isinstance(payload["selected"], list)
