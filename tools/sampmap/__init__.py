"""Tooling for the cross-version SA-MP offset map."""

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
BINARIES_DIR = REPO_ROOT / "binaries"
DATA_DIR = REPO_ROOT / "data"
MAP_DIR = REPO_ROOT / "map"
SCHEMA_DIR = REPO_ROOT / "schema"
VERSIONS_FILE = DATA_DIR / "versions.yaml"
