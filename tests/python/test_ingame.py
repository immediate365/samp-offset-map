"""sampmap ingame: reading the plugin's results file, planning and promoting (dry run)."""

from __future__ import annotations

from pathlib import Path

from sampmap.ingame import parse_results, plan, promote, weak
from sampmap.mapfile import load, map_files

R1 = "0.3.7-R1"


def entry(ident: str) -> dict:
    typ, name = ident.split("::", 1)
    for path in map_files():
        doc = load(path)
        if doc["name"] != typ:
            continue
        for section in ("members", "functions", "globals"):
            for item in doc.get(section) or []:
                if item["name"] == name:
                    return item["versions"][R1]
    raise KeyError(ident)


def write(tmp: Path, lines: list[str]) -> Path:
    p = tmp / f"sampcompat-test-{R1}.results"
    head = [
        "# sampcompat in-game results 1",
        "test\t1.3",
        f"build\t{R1}",
        "date\t2026-12-10",
        "trigger\tautomatic, test server",
    ]
    p.write_text("\n".join(head + lines) + "\n", encoding="utf-8")
    return p


def test_weak() -> None:
    assert weak("1") and weak("0") and weak("0, 1, 1")
    assert (
        not weak("13") and not weak("0, 2") and not weak('"127.0.0.1"') and not weak("0x11aa33ff")
    )


def test_promote_decisions(tmp_path: Path) -> None:
    def off(ident: str) -> str:
        return hex(entry(ident)["offset"])

    # Pick items by their current state so the test survives map changes.
    port = "CNetGame::m_nPort"  # verified in R1
    radius = "CNetGame.Settings::m_fChatRadius"
    flag = "CNetGame.Settings::m_bLtdChatRadius"
    assert entry(port)["confidence"] == "verified"
    assert entry(radius)["confidence"] != "verified" and entry(flag)["confidence"] == "unverified"
    res = parse_results(
        write(
            tmp_path,
            [
                f"{port}\t{off(port)}\tpass\t7790\t7790",
                f"{radius}\t{off(radius)}\tpass\t33\t33.0",
                f"{flag}\t{off(flag)}\tpass\t1\t1",
                'CNetGame::m_szHostname\t0x1\tpass\t"x"\t"x"',  # not the map's offset
                f"CNetGame.Settings::m_nWeather\t{off('CNetGame.Settings::m_nWeather')}\tfail\t3\t17",
                "CNoSuch::m_thing\t0x4\tpass\t1\t1",
            ],
        )
    )
    assert len(res.checks) == 6 and res.build == R1
    log = promote([res], dry_run=True)
    by = {line.split()[2].rstrip(":"): line for line in log}
    assert by[port].startswith("ok")
    assert by[radius].startswith("promoted") and by[radius].endswith("-> verified")
    assert by[flag].startswith("promoted") and by[flag].endswith("unverified -> likely")
    assert by["CNetGame::m_szHostname"].startswith("skipped")
    assert by["CNetGame.Settings::m_nWeather"].startswith("FAIL")
    assert by["CNoSuch::m_thing"].startswith("unknown")
    assert entry(radius)["confidence"] != "verified"  # dry run: the map is unchanged


def test_plan_marks_covered(tmp_path: Path) -> None:
    radius = "CNetGame.Settings::m_fChatRadius"
    res = parse_results(
        write(tmp_path, [f"{radius}\t{hex(entry(radius)['offset'])}\tpass\t33\t33"])
    )
    todo = plan(R1, [res])
    rows = {ident: cov for rows in todo.values() for ident, _c, cov in rows}
    assert rows[radius] == "pass"
    assert any(cat.startswith("padding") for cat in todo)
    assert all(conf != "verified" for rows in todo.values() for _i, conf, _c in rows)
