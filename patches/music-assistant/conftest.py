"""Supply exact package source from outside the repository."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent


@pytest.fixture
def ma_fixture() -> Path:
    if not (fixture := os.getenv("MA_FIXTURE")):
        pytest.skip(
            "set MA_FIXTURE to unmodified Music Assistant 2.10.16 package source"
        )
    return Path(fixture).resolve(strict=True)


@pytest.fixture
def volume_stage(ma_fixture: Path, tmp_path: Path) -> Path:
    path = tmp_path / "volume-stage"
    subprocess.run(
        [sys.executable, "-B", str(HERE / "c3_volume.py"), str(ma_fixture), str(path)],
        check=True,
        text=True,
        capture_output=True,
        timeout=5,
    )
    return path
