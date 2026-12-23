"""Re-running the generation pipeline (`sampmap pipeline`) must reproduce the committed map.

Needs the local binaries and a SAMP-API checkout (SAMPAPI_DIR), so it is skipped in CI;
run it before committing verification results. It takes about an hour; with SAMPMAP_JOBS=4 it
verifies four builds at once and is about four times faster (needs about 4 GB of free memory).
"""

import os
import shutil
from pathlib import Path

import pytest
from sampmap import BINARIES_DIR, MAP_DIR
from sampmap.pipeline import run

SAMPAPI = os.environ.get("SAMPAPI_DIR")
JOBS = int(os.environ.get("SAMPMAP_JOBS", "1"))


@pytest.mark.skipif(
    not (BINARIES_DIR / "0.3.7-R1" / "samp.dll").exists() or not SAMPAPI,
    reason="needs local binaries/ and SAMPAPI_DIR",
)
def test_pipeline_is_reproducible(tmp_path):
    copy = tmp_path / "map"
    shutil.copytree(MAP_DIR, copy)
    run(Path(SAMPAPI), root=copy, log=lambda _msg: None, jobs=JOBS)
    for original in MAP_DIR.rglob("*.yaml"):
        again = copy / original.relative_to(MAP_DIR)
        assert again.read_text(encoding="utf-8") == original.read_text(encoding="utf-8"), original
