"""Runs every Python test, the slow ones in groups at the same time.

    python scripts/run_tests.py [--sampapi <SAMP-API checkout>] [--parallel 3]

Plain `pytest` runs the same tests one after another (over an hour with the reproducibility test).
Here the tests that need the binaries are split into groups of three and `--parallel` groups run
at once; each needs about 1 GB of memory. With --sampapi the reproducibility test runs last, on
its own, as it uses several processes itself. Exit code 0 only if everything passed.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SLOW = "tests/python/test_crossbuild.py"
REPRODUCIBLE = "tests/python/test_verify_determinism.py"


def pytest(args: list[str], env: dict[str, str] | None = None) -> tuple[int, str]:
    with tempfile.TemporaryDirectory(prefix="sampmap-tests-") as tmp:
        r = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider"]
            + ["--basetemp", str(Path(tmp) / "t"), *args],
            cwd=REPO,
            env={**os.environ, **(env or {})},
            capture_output=True,
            text=True,
        )
    return r.returncode, r.stdout + r.stderr


def report(name: str, args: list[str], env: dict[str, str] | None = None) -> bool:
    start = time.time()
    code, out = pytest(args, env)
    lines = out.strip().splitlines() or ["no output"]
    print(f"{name}: {lines[-1]} [{time.time() - start:.0f}s]", flush=True)
    if code:
        print(out, flush=True)
    else:
        for line in lines:
            if line.startswith("SKIPPED"):
                print("  " + line, flush=True)
    return code == 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--sampapi", type=Path, help="also run the reproducibility test")
    ap.add_argument("--parallel", type=int, default=3, help="groups (and builds) at once")
    a = ap.parse_args()
    code, out = pytest(["--collect-only", SLOW])
    slow = [line for line in out.splitlines() if line.startswith(SLOW + "::")]
    if code or not slow:
        print(out)
        return 1
    groups = [("everything else", ["tests/python", "--ignore", SLOW, "--ignore", REPRODUCIBLE])]
    groups += [(f"cross-build {i // 3 + 1}", slow[i : i + 3]) for i in range(0, len(slow), 3)]
    with ThreadPoolExecutor(a.parallel) as pool:
        ok = all(list(pool.map(lambda g: report(*g), groups)))
    if a.sampapi:
        env = {"SAMPAPI_DIR": str(a.sampapi.resolve()), "SAMPMAP_JOBS": str(a.parallel)}
        ok &= report("reproducibility", [REPRODUCIBLE], env)
    else:
        print("reproducibility: not run (needs --sampapi)")
    print("all passed" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
