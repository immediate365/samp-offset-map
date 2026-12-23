# SPDX-License-Identifier: MIT
"""Automated in-game test: every SA-MP build against a local test server, one command.

For each build this starts gta_sa.exe with that build's samp.dll (sampcompat-launch.exe),
connected to a local open.mp server running tests/ingame/server/sampcompat_test.pwn. The
server puts the game into a known state (spawn, score, colour, money, vehicle, dialog, an NPC,
server settings); the test plugin (sampcompat-test.asi, automatic mode) checks the map against
those known values, writes its report and closes the game. Nothing in the game folder is
replaced: samp.dll is loaded from the launcher's folder, only the plugin and its settings file
(sampcompat-test.ini, removed at the end) are put next to gta_sa.exe.

    python tests/ingame/run_ingame.py --game "C:/Games/GTA San Andreas" --server "C:/omp/Server"

See docs/ingame-test.md. Windows only; standard library only.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
BUILDS = ["0.3.7-R1", "0.3.7-R2", "0.3.7-R3", "0.3.7-R3-1", "0.3.7-R4", "0.3.7-R5", "0.3.DL"]
PORT = 7790

# --------------------------------------------------------------------------- known values
# One table for both sides: the server script gets it as Pawn defines, the plugin as
# "member:<id> = value" lines to check. Values are unlike any default, so a wrong offset is
# very unlikely to hold them by chance (booleans are the weak spot: mixed on purpose).
SPAWN = (1642.25, -2335.5, 13.5)
SERVER_NAME = "sampcompat-test-server"
NPC_NAME = "sctest_npc"
DIALOG = {"id": 4242, "caption": "sampcompat dialog caption", "text": "sampcompat dialog text"}

PAWN = {  # Pawn defines for sampcompat_expect.inc
    "SCT_SPAWN_X": SPAWN[0],
    "SCT_SPAWN_Y": SPAWN[1],
    "SCT_SPAWN_Z": SPAWN[2],
    "SCT_SPAWN_ANGLE": 123.0,
    "SCT_SKIN": 101,
    "SCT_TEAM": 7,
    "SCT_WEAPON1": 24,
    "SCT_AMMO1": 50,
    "SCT_WEAPON2": 31,
    "SCT_AMMO2": 300,
    "SCT_LOCAL_SCORE": 1234,
    "SCT_LOCAL_MONEY": 5678,
    "SCT_LOCAL_RGBA": 0x11AA33FF,
    "SCT_NPC_NAME": NPC_NAME,
    "SCT_NPC_SCORE": 4321,
    "SCT_NPC_RGBA": 0x3366CCFF,
    "SCT_VEHICLE_MODEL": 411,
    "SCT_VEHICLE_COUNT": 5,
    "SCT_VEHICLE_COLOR1": 3,
    "SCT_VEHICLE_COLOR2": 6,
    "SCT_VEHICLE_PLATE": "SCTEST",
    "SCT_ARMOUR": 55.0,
    "SCT_OBJECT_MODEL": 1225,
    "SCT_OBJECT_X": SPAWN[0] - 12.0,
    "SCT_OBJECT_Y": SPAWN[1] + 14.0,
    "SCT_OBJECT_Z": SPAWN[2] + 3.0,
    "SCT_OBJECT_RX": 10.0,
    "SCT_OBJECT_RY": 20.0,
    "SCT_OBJECT_RZ": 30.0,
    "SCT_OBJECT_DRAW": 123.0,
    "SCT_PICKUP_MODEL": 1240,
    "SCT_LABEL_TEXT": "sampcompat label text",
    "SCT_ZONE_MINX": 1500.25,
    "SCT_ZONE_MINY": -2450.5,
    "SCT_ZONE_MAXX": 1750.75,
    "SCT_ZONE_MAXY": -2250.125,
    "SCT_ACTOR_SKIN": 102,
    "SCT_ACTOR_HEALTH": 77.0,
    "SCT_TD_TEXT": "sampcompat textdraw",
    "SCT_TD_X": 123.0,
    "SCT_TD_Y": 234.0,
    "SCT_TD_LETTER_X": 0.41,
    "SCT_TD_LETTER_Y": 1.73,
    "SCT_TD_BOX_X": 321.0,
    "SCT_TD_BOX_Y": 45.0,
    "SCT_TD_STYLE": 2,
    "SCT_TD_SHADOW": 3,
    "SCT_MENU_TITLE": "sctest menu",
    "SCT_MENU_HEADER": "sctest header",
    "SCT_MENU_ITEM": "sctest item",
    "SCT_MENU_X": 211.0,
    "SCT_MENU_Y": 112.0,
    "SCT_MENU_WIDTH1": 151.0,
    "SCT_MENU_WIDTH2": 52.0,
    "SCT_WORLD_HOUR": 13,
    "SCT_WEATHER": 17,
    "SCT_DIALOG_ID": DIALOG["id"],
    "SCT_DIALOG_CAPTION": DIALOG["caption"],
    "SCT_DIALOG_TEXT": DIALOG["text"],
}

SERVER_CONFIG = {  # merged into the server's config.json
    "name": SERVER_NAME,
    "announce": False,
    "max_players": 50,
    "max_bots": 4,
    "artwork": {"enable": False},
    "network": {"port": PORT, "on_foot_sync_rate": 40, "in_vehicle_sync_rate": 50},
    "pawn": {"main_scripts": ["sampcompat_test 1"], "side_scripts": [], "legacy_plugins": []},
    "game": {
        "gravity": 0.0123,
        "nametag_draw_radius": 44.5,
        "chat_radius": 33.0,
        "use_chat_radius": True,
        "weather": PAWN["SCT_WEATHER"],
        "time": PAWN["SCT_WORLD_HOUR"],
        "death_drop_amount": 77,
        "player_marker_mode": 2,
        "use_zone_names": True,
        "use_nametags": True,
        "use_nametag_los": False,
        "use_entry_exit_markers": False,
        "use_manual_engine_and_lights": True,
        "use_vehicle_friendly_fire": True,
        "allow_interior_weapons": False,
        "use_player_ped_anims": True,
    },
}


def plugin_expectations(player: str | None) -> dict[str, str]:
    """What the plugin checks: map items by id, plus a few getter checks by name."""
    sp = "CLocalPlayer.SpawnInfo::"
    st = "CNetGame.Settings::"
    g = SERVER_CONFIG["game"]
    nick = {"local.name": player, "member:Settings::m_szNick": f'"{player}"'} if player else {}
    return (
        nick
        | object_expectations()
        | {
            "local.score": str(PAWN["SCT_LOCAL_SCORE"]),
            "local.money": str(PAWN["SCT_LOCAL_MONEY"]),
            "local.rgba": hex(PAWN["SCT_LOCAL_RGBA"]),
            "remote.name": NPC_NAME,
            "remote.humans": "sctest_",  # other test games, when run in parallel: IsNPC must be 0
            "remote.score": str(PAWN["SCT_NPC_SCORE"]),
            "remote.npc": "1",
            "remote.rgba": hex(PAWN["SCT_NPC_RGBA"]),
            "vehicles.min": str(PAWN["SCT_VEHICLE_COUNT"]),
            "member:CNetGame::m_szHostAddress": '"127.0.0.1"',
            "member:CNetGame::m_nPort": str(PORT),
            "member:CNetGame::m_szHostname": f'"{SERVER_NAME}"',
            f"member:{st}m_fGravity": str(g["gravity"]),
            f"member:{st}m_fNameTagsDrawDist": str(g["nametag_draw_radius"]),
            f"member:{st}m_fChatRadius": str(g["chat_radius"]),
            f"member:{st}m_bLtdChatRadius": "1",
            f"member:{st}m_nWeather": str(PAWN["SCT_WEATHER"]),
            f"member:{st}m_nWorldTimeHour": str(PAWN["SCT_WORLD_HOUR"]),
            f"member:{st}m_nDeadDropsMoney": str(g["death_drop_amount"]),
            f"member:{st}m_nPlayerMarkersMode": str(g["player_marker_mode"]),
            f"member:{st}m_bZoneNames": "1",
            f"member:{st}m_bNameTags": "1",
            # These two hold the server's "disable" flags (open.mp's InitGame packet sends
            # DisableNameTagLOS and DisableInteriorEnterExits): both features are off, so 1.
            f"member:{st}m_bNoNametagsBehindWalls": "1",
            f"member:{st}m_bEnterExit": "1",
            f"member:{st}m_bManualVehicleEngineAndLight": "1",
            f"member:{st}m_bVehicleFriendlyFire": "1",
            f"member:{st}m_bAllowWeapons": "0",
            f"member:{st}m_bUseCJWalk": "1",
            f"member:{sp}m_position": ", ".join(str(v) for v in SPAWN),
            f"member:{sp}m_fRotation": str(PAWN["SCT_SPAWN_ANGLE"]),
            f"member:{sp}m_nSkin": str(PAWN["SCT_SKIN"]),
            f"member:{sp}m_nTeam": str(PAWN["SCT_TEAM"]),
            f"member:{sp}m_aWeapon": f"{PAWN['SCT_WEAPON1']}, {PAWN['SCT_WEAPON2']}, 0",
            f"member:{sp}m_aAmmo": f"{PAWN['SCT_AMMO1']}, {PAWN['SCT_AMMO2']}, 0",
            "member:CLocalPlayer::m_nTeam": str(PAWN["SCT_TEAM"]),
            "member:CDialog::m_szCaption": f'"{DIALOG["caption"]}"',
            "member:CDialog::m_nId": str(DIALOG["id"]),
            "member:CDialog::m_nType": "1",  # DIALOG_STYLE_INPUT
            "member:CDialog::m_bServerside": "1",
        }
    )


def object_expectations() -> dict[str, str]:
    """The things the server creates (object, actor, text draw, menu, ...) and the settings the
    client was started with."""
    p = PAWN
    td = "member:CTextDraw.Data::"
    return {
        "object.model": str(p["SCT_OBJECT_MODEL"]),
        "pickup.model": str(p["SCT_PICKUP_MODEL"]),
        "label.text": p["SCT_LABEL_TEXT"],
        "zone.rect": ", ".join(str(p[f"SCT_ZONE_{k}"]) for k in ("MINX", "MINY", "MAXX", "MAXY")),
        "actor.model": str(p["SCT_ACTOR_SKIN"]),
        "actor.health": str(p["SCT_ACTOR_HEALTH"]),
        "textdraw.text": p["SCT_TD_TEXT"],
        "menu.title": p["SCT_MENU_TITLE"],
        "menu.item": p["SCT_MENU_ITEM"],
        "local.armour": str(p["SCT_ARMOUR"]),
        "vehicle.model": str(p["SCT_VEHICLE_MODEL"]),
        "member:Settings::m_szHost": '"127.0.0.1"',
        "member:Settings::m_szPort": f'"{PORT}"',
        "member:Settings::m_bOnlineGame": "1",
        "member:CObject::m_nModel": str(p["SCT_OBJECT_MODEL"]),
        "member:CObject::m_position": ", ".join(str(p[f"SCT_OBJECT_{k}"]) for k in "XYZ"),
        "member:CObject::m_rotation": ", ".join(str(p[f"SCT_OBJECT_R{k}"]) for k in "XYZ"),
        "member:CObject::m_fDrawDistance": str(p["SCT_OBJECT_DRAW"]),
        "member:CVehicle::m_nPrimaryColor": str(p["SCT_VEHICLE_COLOR1"]),
        "member:CVehicle::m_nSecondaryColor": str(p["SCT_VEHICLE_COLOR2"]),
        "member:CVehicle::m_szLicensePlateText": f'"{p["SCT_VEHICLE_PLATE"]}"',
        "member:CPlayerInfo::m_nScore": str(p["SCT_NPC_SCORE"]),
        "member:CPlayerInfo::m_bIsNPC": "1",
        "member:CTextDraw::m_szText": f'"{p["SCT_TD_TEXT"]}"',
        f"{td}m_fX": str(p["SCT_TD_X"]),
        f"{td}m_fY": str(p["SCT_TD_Y"]),
        f"{td}m_fLetterWidth": str(p["SCT_TD_LETTER_X"]),
        f"{td}m_fLetterHeight": str(p["SCT_TD_LETTER_Y"]),
        f"{td}m_fBoxSizeX": str(p["SCT_TD_BOX_X"]),
        f"{td}m_fBoxSizeY": str(p["SCT_TD_BOX_Y"]),
        f"{td}m_nStyle": str(p["SCT_TD_STYLE"]),
        f"{td}m_nShadow": str(p["SCT_TD_SHADOW"]),
        f"{td}m_bBox": "1",
        "member:CMenu::m_szTitle": f'"{p["SCT_MENU_TITLE"]}"',
        "member:CMenu::m_fPosX": str(p["SCT_MENU_X"]),
        "member:CMenu::m_fPosY": str(p["SCT_MENU_Y"]),
        "member:CMenu::m_fFirstColumnWidth": str(p["SCT_MENU_WIDTH1"]),
        "member:CMenu::m_fSecondColumnWidth": str(p["SCT_MENU_WIDTH2"]),
    }


def pawn_include() -> str:
    lines = ["// Generated by tests/ingame/run_ingame.py: do not edit.", ""]
    for k, v in PAWN.items():
        if isinstance(v, str):
            lines.append(f'#define {k} "{v}"')
        elif isinstance(v, float):
            lines.append(f"#define {k} ({v!r})")
        elif k.endswith("_RGBA"):
            lines.append(f"#define {k} (0x{v:08X})")
        else:
            lines.append(f"#define {k} ({v})")
    return "\n".join(lines) + "\n"


def merge(dst: dict, src: dict) -> None:
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            merge(dst[k], v)
        else:
            dst[k] = v


# --------------------------------------------------------------------------- processes
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True) if os.name == "nt" else None
SYNCHRONIZE, PROCESS_TERMINATE, WAIT_TIMEOUT = 0x00100000, 0x0001, 0x102


def wait_or_kill(pid: int, seconds: float) -> bool:
    """Waits for the process to exit; kills it (only this one) after `seconds`.

    True if it exited on its own.
    """
    h = kernel32.OpenProcess(SYNCHRONIZE | PROCESS_TERMINATE, False, pid)
    if not h:
        return True
    try:
        if kernel32.WaitForSingleObject(h, int(seconds * 1000)) == WAIT_TIMEOUT:
            kernel32.TerminateProcess(h, 1)
            kernel32.WaitForSingleObject(h, 10000)
            return False
        return True
    finally:
        kernel32.CloseHandle(h)


def start_server(server: Path, include: Path) -> subprocess.Popen:
    (server / "gamemodes" / "sampcompat_test.pwn").write_bytes(
        (HERE / "server" / "sampcompat_test.pwn").read_bytes()
    )
    (server / "gamemodes" / "sampcompat_expect.inc").write_text(pawn_include(), encoding="utf-8")
    qawno = server / "qawno"
    r = subprocess.run(
        [
            str(qawno / "pawncc.exe"),
            "sampcompat_test.pwn",
            f"-i{qawno / 'include'}",
            "-;+",
            "-(+",
            "-osampcompat_test.amx",
        ],
        cwd=server / "gamemodes",
        capture_output=True,
        text=True,
    )
    if r.returncode != 0 or not (server / "gamemodes" / "sampcompat_test.amx").exists():
        sys.exit(f"the test gamemode did not compile:\n{r.stdout}{r.stderr}")
    cfg_path = server / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    merge(cfg, SERVER_CONFIG)
    cfg_path.write_text(json.dumps(cfg, indent=4), encoding="utf-8")
    log = open(server / "sampcompat-server-output.txt", "w", encoding="utf-8")
    proc = subprocess.Popen(
        [str(server / "omp-server.exe")],
        cwd=server,
        stdout=log,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
    )
    time.sleep(5)
    if proc.poll() is not None:
        sys.exit(f"the server stopped at once; see {server / 'sampcompat-server-output.txt'}")
    return proc


def install_plugin(asi: Path, game: Path) -> None:
    """Puts the built plugin next to gta_sa.exe, unless the same file is already there."""
    dst = game / "sampcompat-test.asi"
    if dst.exists() and dst.read_bytes() == asi.read_bytes():
        return
    try:
        shutil.copy2(asi, dst)
    except PermissionError:
        sys.exit(f"cannot update {dst}: the game is running with an older plugin; close it first")


# --------------------------------------------------------------------------- you play
def serve(args) -> int:
    """--manual: run the server and wait for reports; the player starts the game themselves."""
    ini = [
        "# Written by tests/ingame/run_ingame.py --manual; removed when it stops.",
        "auto = 1",
        "quit = 0",
        f"wait = {args.wait}",
    ]
    ini += [f"{k} = {v}" for k, v in plugin_expectations(None).items()]
    (args.game / "sampcompat-test.ini").write_text("\n".join(ini) + "\n", encoding="utf-8")
    server = start_server(args.server, args.game)
    seen = {b: _stamp(args.game / f"sampcompat-test-{b}.txt") for b in BUILDS}
    print(
        f"Test server running. In the launcher, connect to 127.0.0.1:{PORT} with any build;\n"
        "the server spawns you, seats you in a car and shows a dialog, then the test runs\n"
        "on its own (do not close the dialog). Ctrl+C here to stop.",
        flush=True,
    )
    try:
        while True:
            time.sleep(2)
            for b in BUILDS:
                report = args.game / f"sampcompat-test-{b}.txt"
                st = _stamp(report)
                if st == seen[b]:
                    continue
                time.sleep(1)  # let the plugin finish writing
                seen[b] = _stamp(report)
                text = report.read_text(encoding="utf-8", errors="replace")
                m = RESULT.search(text)
                if "static checks only" in text or not m:
                    continue
                if args.out:
                    keep(report, args.out)
                p, f, w, sk, _ = map(int, m.groups())
                print(f"{b}: {p} PASS, {f} FAIL, {w} WARN, {sk} SKIP  ({report})", flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        (args.game / "sampcompat-test.ini").unlink(missing_ok=True)
        server.terminate()
        try:
            server.wait(10)
        except subprocess.TimeoutExpired:
            server.kill()
    return 0


def keep(report: Path, out: Path) -> None:
    """Copies a report and its results file (if any) to `out`."""
    out.mkdir(parents=True, exist_ok=True)
    for f in (report, report.with_suffix(".results")):
        if f.exists():
            shutil.copy2(f, out / f.name)


def _stamp(p: Path) -> float:
    return p.stat().st_mtime if p.exists() else 0.0


# --------------------------------------------------------------------------- one build
RESULT = re.compile(r"^result\s+(\d+) PASS, (\d+) FAIL, (\d+) WARN, (\d+) SKIP, (\d+) INFO", re.M)


def run_build(args, version: str, dll: Path) -> dict:
    game: Path = args.game
    short = version.replace("0.3.7-", "").replace("0.3.", "").replace("-", "_")
    player = f"sctest_{short}"
    report = game / f"sampcompat-test-{version}.txt"
    report.unlink(missing_ok=True)
    report.with_suffix(".results").unlink(missing_ok=True)
    ini = [
        "# Written by tests/ingame/run_ingame.py; removed when the run ends.",
        "auto = 1",
        "quit = 1",
        f"wait = {args.wait}",
    ]
    ini += [f"{k} = {v}" for k, v in plugin_expectations(player).items()]
    (game / f"sampcompat-test-{version}.ini").write_text("\n".join(ini) + "\n", encoding="utf-8")

    out = subprocess.run(
        [
            str(args.launcher),
            str(game),
            str(dll),
            "-c",
            "-h",
            "127.0.0.1",
            "-p",
            str(PORT),
            "-n",
            player,
        ],
        capture_output=True,
        text=True,
    )
    if out.returncode != 0:
        return {"version": version, "status": "not started: " + out.stderr.strip()}
    pid = int(out.stdout.strip())
    exited = wait_or_kill(pid, args.timeout)
    time.sleep(2)
    if not report.exists():
        return {"version": version, "status": "no report" + ("" if exited else " (timed out)")}
    text = report.read_text(encoding="utf-8", errors="replace")
    if args.out:
        keep(report, args.out)
    m = RESULT.search(text)
    if not m:
        return {"version": version, "status": "unreadable report"}
    p, f, w, s, i = map(int, m.groups())
    status = (
        "complete"
        if exited and "automatic, test server" in text
        else ("timed out: static checks only" if not exited else "incomplete")
    )
    return {
        "version": version,
        "status": status,
        "pass": p,
        "fail": f,
        "warn": w,
        "skip": s,
        "info": i,
        "report": report,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--game", type=Path, required=True, help="GTA San Andreas folder (gta_sa.exe)")
    ap.add_argument(
        "--server",
        type=Path,
        required=True,
        help="open.mp server folder (omp-server.exe); its config.json is changed",
    )
    ap.add_argument(
        "--clients",
        type=Path,
        default=Path(os.environ.get("LOCALAPPDATA", "")) / "mp.open.launcher" / "samp",
        help="folder with one <build>/samp.dll per build (default: the open.mp launcher's)",
    )
    ap.add_argument(
        "--build-dir",
        type=Path,
        default=REPO / "build-x86",
        help="where sampcompat-test.asi and sampcompat-launch.exe were built",
    )
    ap.add_argument("--out", type=Path, help="also copy every report here")
    ap.add_argument("--timeout", type=float, default=240, help="seconds per build before giving up")
    ap.add_argument(
        "--wait",
        type=int,
        default=90,
        help="seconds the plugin waits for spawn, vehicle and dialog",
    )
    ap.add_argument(
        "--manual",
        action="store_true",
        help="only run the test server; you start the game and connect yourself",
    )
    ap.add_argument(
        "--parallel",
        type=int,
        default=1,
        help="games to run at once (needs a game that allows several instances)",
    )
    ap.add_argument(
        "--multi-instance",
        type=Path,
        metavar="ASI",
        help="a plugin that lets several games run at once (e.g. mpgtasa.asi): put next to "
        "gta_sa.exe for the run and removed after it, unless it was there already",
    )
    ap.add_argument("builds", nargs="*", default=BUILDS)
    args = ap.parse_args()
    if os.name != "nt":
        sys.exit("Windows only")
    args.launcher = args.build_dir / "sampcompat-launch.exe"
    asi = args.build_dir / "sampcompat-test.asi"
    needs = [args.game / "gta_sa.exe", args.server / "omp-server.exe", asi]
    for need in needs + ([] if args.manual else [args.launcher]):
        if not need.exists():
            sys.exit(f"missing: {need}")
    if args.manual:
        install_plugin(asi, args.game)
        return serve(args)
    unknown = [b for b in args.builds if b not in BUILDS]
    if unknown:
        sys.exit(f"unknown build(s): {', '.join(unknown)}; known: {', '.join(BUILDS)}")

    install_plugin(asi, args.game)
    added: Path | None = None
    if args.multi_instance:
        dst = args.game / args.multi_instance.name
        if not dst.exists():
            shutil.copy2(args.multi_instance, dst)
            added = dst
    elif args.parallel > 1:
        print("note: without a multi-instance plugin the game quits when another one is running")
    server = start_server(args.server, args.game)

    def one(v: str) -> dict:
        dll = args.clients / v / "samp.dll"
        if not dll.exists():
            return {"version": v, "status": f"no samp.dll at {dll}"}
        time.sleep(5 * (args.builds.index(v) % max(1, args.parallel)))  # stagger the starts
        print(f"{v}: running ...", flush=True)
        r = run_build(args, v, dll)
        counts = f", {r['pass']} PASS, {r['fail']} FAIL, {r['warn']} WARN" if "pass" in r else ""
        print(f"{v}: {r['status']}{counts}", flush=True)
        return r

    try:
        # Several games at once if the game allows it: they also see each other as players.
        with ThreadPoolExecutor(max_workers=max(1, args.parallel)) as pool:
            results = list(pool.map(one, args.builds))
    finally:
        for v in BUILDS:
            (args.game / f"sampcompat-test-{v}.ini").unlink(missing_ok=True)
        if added:
            added.unlink(missing_ok=True)
        server.terminate()
        try:
            server.wait(10)
        except subprocess.TimeoutExpired:
            server.kill()

    print()
    print(f"{'build':<12} {'status':<30} PASS FAIL WARN SKIP")
    bad = 0
    for r in results:
        if "pass" in r:
            print(
                f"{r['version']:<12} {r['status']:<30} {r['pass']:>4} {r['fail']:>4} "
                f"{r['warn']:>4} {r['skip']:>4}"
            )
        else:
            print(f"{r['version']:<12} {r['status']}")
        bad += r.get("fail", 1) > 0 or r["status"] != "complete"
    print(f"\nreports: {args.game}\\sampcompat-test-<build>.txt")
    print("to promote what passed: sampmap ingame promote <the .results files>")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
