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

    sub.add_parser("verify-binaries", help="check ./binaries against data/versions.yaml hashes")
    sub.add_parser("fingerprint", help="regenerate fingerprints in data/versions.yaml")
    i = sub.add_parser("import-sampapi", help="merge SAMP-API data for one build into map/")
    i.add_argument("--sampapi", type=Path, required=True, help="local SAMP-API checkout")
    i.add_argument("--api-version", required=True, help="SAMP-API folder, e.g. 0.3.7-R1")
    i.add_argument("classes", nargs="+", help="class names, e.g. CChat CNetGame")
    i.add_argument("--no-layouts", action="store_true", help="skip clang member layouts")
    v = sub.add_parser("verify", help="check map values against a build's samp.dll")
    v.add_argument("version", help="version id, e.g. 0.3.7-R1")
    v.add_argument("--sampapi", type=Path, help="SAMP-API checkout, for cross-build matching")
    mt = sub.add_parser("match", help="carry entries from one build to another by code matching")
    mt.add_argument("src", help="version that has the values, e.g. 0.3.7-R3-1")
    mt.add_argument("dst", help="version to fill, e.g. 0.3.7-R3")
    mt.add_argument(
        "--challenge", action="store_true",
        help="also overrule SAMP-API member offsets/sizes in DST that the code contradicts",
    )  # fmt: skip
    mt.add_argument(
        "--evaluate", action="store_true",
        help="change nothing: re-derive DST's verified values from SRC and report accuracy",
    )  # fmt: skip
    pl = sub.add_parser("pipeline", help="run data/pipeline.yaml (match + verify to fixpoint)")
    pl.add_argument("--sampapi", type=Path, help="SAMP-API checkout, for cross-build matching")
    pl.add_argument("--jobs", type=int, default=1, help="builds to verify at once (try 4)")
    sub.add_parser("validate", help="validate every map file against the schema and rules")
    f = sub.add_parser("fmt", help="rewrite map files in canonical form")
    f.add_argument("--check", action="store_true", help="only report files that need formatting")
    lk = sub.add_parser("lookup", help="what is at a samp.dll address (or member offset)?")
    lk.add_argument("version", help="the build the number is for, e.g. 0.3.7-R1")
    lk.add_argument("value", help="address (RVA or absolute, e.g. 0x10064010) or offset")
    lk.add_argument("--type", help="look up a member offset in this type, e.g. CChat")
    st = sub.add_parser(
        "selftest", help="check the checks: plant wrong values, re-derive known builds (local)"
    )
    st.add_argument("versions", nargs="*", help="builds to plant wrong values in (default: all)")
    st.add_argument("--no-evaluate", action="store_true", help="skip the matcher evaluation")
    ig = sub.add_parser("ingame", help="in-game evidence: what is left, and promoting results")
    igs = ig.add_subparsers(dest="ingame_cmd", required=True)
    ip = igs.add_parser("plan", help="list a build's items that are not verified yet")
    ip.add_argument("version", help="the build, e.g. 0.3.7-R1")
    ip.add_argument("results", nargs="*", type=Path, help="sampcompat-test-*.results files")
    ip.add_argument("--all", action="store_true", help="list every item, not only counts")
    ipr = igs.add_parser("promote", help="raise the confidence of items the in-game test confirmed")
    ipr.add_argument("results", nargs="+", type=Path, help="sampcompat-test-*.results files")
    ipr.add_argument("--dry-run", action="store_true", help="only print what would change")
    b = sub.add_parser("build", help="generate offsets.json, docs/reference and C++ tables")
    b.add_argument("--check", action="store_true", help="fail if generated files are stale")

    args = p.parse_args(argv)

    if args.cmd == "copy":
        from .binaries import copy_binaries, default_launcher_dir

        for r in copy_binaries(args.source or default_launcher_dir(), force=args.force):
            print(f"{r['version']:<12} {r['status']:<22} {r.get('sha256', r.get('source', ''))}")
    elif args.cmd == "lookup":
        from .lookup import describe, lookup
        from .versions import version_ids

        hits = lookup(args.version, int(args.value, 0), args.type)
        if not hits:
            print("nothing in the map at that value")
            return 1
        for h in hits:
            print(describe(h, version_ids()))
    elif args.cmd == "verify-binaries":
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
    elif args.cmd == "import-sampapi":
        from .mapimport import import_sampapi
        from .sampapi import find_clang, revision

        if not (args.sampapi / "src" / "sampapi" / args.api_version).is_dir():
            print(f"not a SAMP-API checkout with {args.api_version}: {args.sampapi}")
            return 2
        rev = revision(args.sampapi)
        print(f"SAMP-API revision: {rev or 'unknown'}")
        clang = None if args.no_layouts else find_clang()
        if not args.no_layouts and clang is None:
            print("clang++ not found: member layouts skipped (use --no-layouts to silence)")
        for path in import_sampapi(args.sampapi, args.api_version, args.classes, clang):
            print("wrote:", path)
    elif args.cmd == "verify":
        from .verify import verify

        for kind, counts in verify(args.version, args.sampapi).items():
            print(f"{kind:<10} " + ", ".join(f"{k}: {n}" for k, n in sorted(counts.items())))
    elif args.cmd == "match":
        from .match import evaluate, match

        if args.evaluate:
            result = evaluate(args.src, args.dst)
        else:
            result = match(args.src, args.dst, challenge=args.challenge)
        for kind, counts in result.items():
            if kind in ("merged", "wrong"):
                for what in counts:
                    print(f"{kind:<10} {what}")
            else:
                print(f"{kind:<10} " + ", ".join(f"{k}: {n}" for k, n in sorted(counts.items())))
    elif args.cmd == "pipeline":
        from .pipeline import run

        run(args.sampapi, jobs=args.jobs)
    elif args.cmd == "validate":
        from .mapfile import map_files, validate_all

        problems = validate_all()
        for prob in problems:
            print(prob)
        print(f"{len(map_files())} map file(s), {len(problems)} problem(s)")
        return 1 if problems else 0
    elif args.cmd == "ingame":
        from .ingame import parse_results, plan, promote

        results = [parse_results(r) for r in args.results]
        if args.ingame_cmd == "plan":
            todo = plan(args.version, results)
            total = sum(len(v) for v in todo.values())
            print(f"{args.version}: {total} item(s) not verified")
            for cat, rows in sorted(todo.items(), key=lambda kv: -len(kv[1])):
                done = sum(1 for r in rows if r[2] == "pass")
                fails = sum(1 for r in rows if r[2] == "FAIL")
                print(
                    f"\n{len(rows):>4}  {cat}"
                    + (f"  [{done} pass, {fails} FAIL in the results]" if results else "")
                )
                if args.all or results:
                    for ident, conf, cov in rows:
                        print(f"      {cov or '-':<5} {conf:<11} {ident}")
            return 0
        log = promote(results, dry_run=args.dry_run)
        for line in log:
            print(line)
        n = sum(line.startswith("promoted") for line in log)
        print(
            f"\n{n} item(s) {'would be ' if args.dry_run else ''}promoted"
            + ("; now run `sampmap build`" if n and not args.dry_run else "")
        )
        return 1 if any(line.startswith("FAIL") for line in log) else 0
    elif args.cmd == "fmt":
        from .fmt import run

        changed = run(check=args.check)
        for path in changed:
            print(("needs formatting: " if args.check else "formatted: ") + str(path))
        return 1 if (args.check and changed) else 0
    elif args.cmd == "selftest":
        from .binaries import verify_binaries
        from .selftest import run

        missing = [vid for vid, good, _ in verify_binaries() if not good]
        if missing:
            print("selftest needs every build in ./binaries (sampmap copy); bad:", *missing)
            return 2
        return 1 if run(args.versions or None, not args.no_evaluate) else 0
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
