"""Command-line entry point: `sampmap <command>`."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="sampmap", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("copy", help="copy samp.dll builds from the launcher into ./binaries")
    c.add_argument("--source", type=Path, help="launcher samp\\ folder (default: %%LOCALAPPDATA%%)")
    c.add_argument("--force", action="store_true", help="overwrite local copies that differ")

    sub.add_parser("verify", help="check ./binaries against hashes in data/versions.yaml")
    sub.add_parser("fingerprint", help="regenerate fingerprints in data/versions.yaml")
    sub.add_parser("validate", help="validate every map file against the schema and rules")
    f = sub.add_parser("fmt", help="rewrite map files in canonical form")
    f.add_argument("--check", action="store_true", help="only report files that need formatting")
    b = sub.add_parser("build", help="generate offsets.json, docs/reference and C++ tables")
    b.add_argument("--check", action="store_true", help="fail if generated files are stale")

    args = p.parse_args(argv)

    if args.cmd == "copy":
        from .binaries import copy_binaries, default_launcher_dir

        for r in copy_binaries(args.source or default_launcher_dir(), force=args.force):
            print(f"{r['version']:<12} {r['status']:<22} {r.get('sha256', r.get('source', ''))}")
    elif args.cmd == "verify":
        from .binaries import verify_binaries

        ok = True
        for vid, good, info in verify_binaries():
            ok &= good
            print(f"{vid:<12} {'OK  ' if good else 'FAIL'} {info}")
        return 0 if ok else 1
    elif args.cmd == "fingerprint":
        from .fingerprint import update_fingerprints

        changed = update_fingerprints()
        print("updated:", ", ".join(changed) if changed else "nothing")
    elif args.cmd == "validate":
        from .mapfile import map_files, validate_all

        problems = validate_all()
        for prob in problems:
            print(prob)
        print(f"{len(map_files())} map file(s), {len(problems)} problem(s)")
        return 1 if problems else 0
    elif args.cmd == "fmt":
        from .fmt import run

        changed = run(check=args.check)
        for path in changed:
            print(("needs formatting: " if args.check else "formatted: ") + str(path))
        return 1 if (args.check and changed) else 0
    elif args.cmd == "build":
        from .build import run

        stale = run(check=args.check)
        for path in stale:
            print(("stale: " if args.check else "wrote: ") + str(path))
        if args.check and stale:
            print("generated files are out of date: run `sampmap build` and commit the result")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
