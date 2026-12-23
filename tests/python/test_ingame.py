"""sampmap ingame: reading the plugin's results file, planning and promoting.

Runs against a small map written for the test, not the real one (which the promotion itself
and the pipeline change).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sampmap.ingame import parse_results, plan, promote, weak
from sampmap.mapfile import load

R1 = "0.3.7-R1"

MAP = """\
name: CTest
kind: class
description: A class for the in-game evidence tests.
sources: [sampapi]
functions:
- name: IsNPC
  description: Is the player an NPC?
  versions:
    0.3.7-R1: {rva: 0x1000, confidence: likely, method: call-pattern, evidence: "auto: x"}
members:
- name: m_nPort
  type: int
  versions:
    0.3.7-R1: {offset: 0x10, confidence: verified, method: struct-access, evidence: "auto: x"}
- name: m_fRadius
  type: float
  versions:
    0.3.7-R1: {offset: 0x14, confidence: unverified, method: reference, source: sampapi}
- name: m_bFlag
  type: bool
  versions:
    0.3.7-R1: {offset: 0x18, confidence: unverified, method: reference, source: sampapi}
- name: m_nWeather
  type: int
  versions:
    0.3.7-R1: {offset: 0x1C, confidence: verified, method: struct-access, evidence: "auto: x"}
- name: pad_20
  type: char[4]
  versions:
    0.3.7-R1: {offset: 0x20, confidence: unverified, method: reference, source: sampapi}
"""


@pytest.fixture
def mapdir(tmp_path: Path) -> Path:
    d = tmp_path / "map" / "classes"
    d.mkdir(parents=True)
    (d / "CTest.yaml").write_text(MAP, encoding="utf-8")
    return tmp_path / "map"


def results(tmp: Path, lines: list[str]):
    p = tmp / f"sampcompat-test-{R1}.results"
    head = [
        "# sampcompat in-game results 1",
        "test\t1.4",
        f"build\t{R1}",
        "date\t2026-12-10",
        "trigger\tautomatic, test server",
    ]
    p.write_text("\n".join(head + lines) + "\n", encoding="utf-8")
    return parse_results(p)


def r1(mapdir: Path, name: str) -> dict:
    doc = load(mapdir / "classes" / "CTest.yaml")
    for section in ("members", "functions"):
        for item in doc.get(section) or []:
            if item["name"] == name:
                return item["versions"][R1]
    raise KeyError(name)


def test_weak() -> None:
    assert weak("1") and weak("0") and weak("0, 1, 1")
    assert not weak("13") and not weak("0, 2") and not weak('"127.0.0.1"')
    assert not weak("0x11aa33ff")


def test_promote_decisions(tmp_path: Path, mapdir: Path) -> None:
    res = results(
        tmp_path,
        [
            "CTest::m_nPort\t0x10\tpass\t7790\t7790",
            "CTest::m_fRadius\t0x14\tpass\t33\t33.0",
            "CTest::m_bFlag\t0x18\tpass\t1\t1",
            "CTest::m_nWeather\t0x99\tpass\t17\t17",  # not the map's offset
            "CTest::IsNPC\t0x1000\tfail\t0\t1",
            "CNoSuch::m_thing\t0x4\tpass\t1\t1",
        ],
    )
    log = promote([res], dry_run=True, root=mapdir)
    by = {line.split()[2].rstrip(":"): line for line in log}
    assert by["CTest::m_nPort"].startswith("ok")
    assert by["CTest::m_fRadius"].startswith("promoted")
    assert by["CTest::m_fRadius"].endswith("unverified -> verified")
    assert by["CTest::m_bFlag"].endswith("unverified -> likely")
    assert by["CTest::m_nWeather"].startswith("skipped")
    assert by["CTest::IsNPC"].startswith("FAIL")
    assert by["CNoSuch::m_thing"].startswith("unknown")
    assert r1(mapdir, "m_fRadius")["confidence"] == "unverified"  # dry run

    promote([res], root=mapdir)
    e = r1(mapdir, "m_fRadius")
    assert e["confidence"] == "verified" and e["method"] == "manual"
    assert e["evidence"].startswith("in-game:") and "read 33, expected 33.0" in e["evidence"]
    assert r1(mapdir, "IsNPC")["confidence"] == "likely"  # a failure changes nothing


def test_promote_mixed_values_are_strong(tmp_path: Path, mapdir: Path) -> None:
    # IsNPC read 1 for the NPC and 0 for a player: no longer a lucky constant.
    one = "CTest::IsNPC\t0x1000\tpass\t1\t1"
    zero = 'CTest::IsNPC\t0x1000\tpass\t0 for player "sctest_R2"\t0'
    alone = promote([results(tmp_path, [one])], dry_run=True, root=mapdir)
    both = promote([results(tmp_path, [one, zero])], dry_run=True, root=mapdir)
    assert any(line.startswith("ok") for line in alone)  # already likely
    assert any(line.endswith("likely -> verified") for line in both)


def test_plan(tmp_path: Path, mapdir: Path) -> None:
    res = results(tmp_path, ["CTest::m_fRadius\t0x14\tpass\t33\t33"])
    todo = plan(R1, [res], root=mapdir)
    rows = {ident: (cat, cov) for cat, rs in todo.items() for ident, _c, cov in rs}
    assert rows["CTest::m_fRadius"][1] == "pass"
    assert rows["CTest::pad_20"][0].startswith("padding")
    assert rows["CTest::IsNPC"][0].startswith("function")
    assert "CTest::m_nPort" not in rows  # verified
