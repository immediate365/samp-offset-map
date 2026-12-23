"""In-game evidence: what is left to confirm in a build, and promoting what the test confirmed.

The in-game test plugin (tests/ingame) writes `sampcompat-test-<build>.results` next to the
report: one line per check of a map item against a value the test server set, with the value
(RVA or offset) the map gave at the time.

- `sampmap ingame plan <build> [results...]` lists every item of the build that is not
  verified, sorted by how it can be confirmed, and marks those a results file covers.
- `sampmap ingame promote <results...>` raises the confidence of items with a passing check:
  `verified`, or only `likely` when the expected value is 0 or 1 (a wrong offset often holds
  one of those by chance). Method `manual`, evidence saying what the test read; the pipeline
  never rewrites such entries. A failing check never changes the map: it is printed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from . import MAP_DIR
from .fmt import format_doc, schema_ref_for
from .mapfile import SECTIONS, load, map_files
from .versions import version_ids

RANK = {"unverified": 0, "likely": 1, "verified": 2}
PADDING = re.compile(r"(^|\.)(pad_|__align|field_|unused)")
# Run before the plugin is loaded or connected, or only on the way out: nothing in a running
# game to observe them by.
UNOBSERVABLE = {"CNetGame::CNetGame", "CNetGame::Connect", "CChat::~CChat"}


@dataclass
class Check:
    item: str
    value: int
    ok: bool
    got: str
    want: str


@dataclass
class Results:
    path: Path
    build: str
    test: str
    date: str
    checks: list[Check] = field(default_factory=list)


def parse_results(path: Path) -> Results:
    head: dict[str, str] = {}
    checks: list[Check] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line or line.startswith("#"):
            continue
        cols = line.split("\t")
        if len(cols) == 2:
            head[cols[0]] = cols[1]
        elif len(cols) == 5:
            checks.append(Check(cols[0], int(cols[1], 16), cols[2] == "pass", cols[3], cols[4]))
        else:
            raise ValueError(f"{path}: unreadable line: {line!r}")
    if "build" not in head:
        raise ValueError(f"{path}: no build line")
    return Results(path, head["build"], head.get("test", "?"), head.get("date", "?"), checks)


def weak(want: str) -> bool:
    """A check whose expected values are all 0 or 1 says little about the offset."""
    nums = [w.strip() for w in want.split(",")]
    try:
        return all(float(n) in (0.0, 1.0) for n in nums)
    except ValueError:
        return False


def _items(root: Path):
    """(path, doc, section, item, ident) for every map item."""
    for path in map_files(root):
        doc = load(path)
        for section in SECTIONS:
            for item in doc.get(section) or []:
                yield path, doc, section, item, f"{doc['name']}::{item['name']}"
        if "size" in doc:
            yield (
                path,
                doc,
                "size",
                {"name": "sizeof", "versions": doc["size"]},
                f"{doc['name']}::sizeof",
            )


def how(ident: str, section: str) -> str:
    """How an item can be confirmed in a running game."""
    name = ident.split("::", 1)[1]
    if PADDING.search(name):
        return "padding (nothing to confirm)"
    if ident in UNOBSERVABLE:
        return "not observable in-game"
    return {
        "members": "member: the server sets a value, the plugin reads it",
        "functions": "function: the plugin calls it (or watches it run) and checks the effect",
        "globals": "global: the plugin reads it",
        "values": "value: compare with the game",
        "size": "size: not checked in-game",
    }.get(section, section)


def plan(
    vid: str, results: list[Results], root: Path = MAP_DIR
) -> dict[str, list[tuple[str, str, str]]]:
    """Category -> [(ident, confidence, covered)] for items not verified in `vid`."""
    covered: dict[str, str] = {}
    for r in results:
        if r.build != vid:
            continue
        for c in r.checks:
            covered[c.item] = "pass" if c.ok else "FAIL"
    out: dict[str, list[tuple[str, str, str]]] = {}
    for _path, _doc, section, item, ident in _items(root):
        e = item["versions"].get(vid) or {}
        conf = e.get("confidence") or e.get("status", "unknown")
        if conf == "verified" or conf == "absent":
            continue
        out.setdefault(how(ident, section), []).append((ident, conf, covered.get(ident, "")))
    return out


def promote(results: list[Results], dry_run: bool = False, root: Path = MAP_DIR) -> list[str]:
    """Applies passing checks to the map. Returns one line per decision."""
    versions = version_ids()
    by_build: dict[str, dict[str, list[tuple[Check, Results]]]] = {}
    for r in results:
        if r.build not in versions:
            raise ValueError(f"{r.path}: unknown build {r.build}")
        for c in r.checks:
            by_build.setdefault(r.build, {}).setdefault(c.item, []).append((c, r))

    log: list[str] = []
    seen: set[tuple[str, str]] = set()
    for path in map_files(root):
        doc = load(path)
        changed = False
        for section, key in list(SECTIONS.items()):
            for item in doc.get(section) or []:
                ident = f"{doc['name']}::{item['name']}"
                for vid, checks in by_build.items():
                    if ident not in checks:
                        continue
                    seen.add((vid, ident))
                    runs = checks[ident]
                    # A failure in any check outweighs passes in others.
                    c, r = next(((c, r) for c, r in runs if not c.ok), runs[0])
                    e = item["versions"].get(vid) or {}
                    where = f"{vid} {ident}"
                    if any(e.get(key) != x.value for x, _ in runs):
                        log.append(
                            f"skipped  {where}: tested 0x{c.value:X}, the map now has "
                            f"{hex(e[key]) if key in e else 'nothing'}: run the test again"
                        )
                        continue
                    if not c.ok:
                        log.append(
                            f"FAIL     {where} ({e.get('confidence')}): read {c.got}, "
                            f"expected {c.want}"
                        )
                        continue
                    # Weak only if every check expected the same 0 or 1: a function that read 1
                    # for an NPC and 0 for a player has been told apart from a constant.
                    wants = {x.want.strip() for x, _ in runs}
                    target = "likely" if len(wants) == 1 and weak(c.want) else "verified"
                    have = e.get("confidence", "unverified")
                    if RANK.get(have, 0) >= RANK[target]:
                        log.append(f"ok       {where}: already {have}")
                        continue
                    e.update(
                        {
                            "confidence": target,
                            "method": "manual",
                            "evidence": f"in-game: sampcompat-test {r.test} on {vid} against the "
                            f"test server ({r.date}) read {c.got}, expected {c.want}"
                            + "".join(
                                f"; read {x.got}, expected {x.want}"
                                for x, _ in runs[1:]
                                if x.want.strip() != c.want.strip()
                            )[:200],
                        }
                    )
                    item["versions"][vid] = e
                    changed = True
                    log.append(f"promoted {where}: {have} -> {target}")
        if changed and not dry_run:
            path.write_text(
                format_doc(doc, versions, schema_ref_for(path)), encoding="utf-8", newline="\n"
            )
    for vid, checks in by_build.items():
        for ident in checks:
            if (vid, ident) not in seen:
                log.append(f"unknown  {vid} {ident}: not an item in the map")
    return log
