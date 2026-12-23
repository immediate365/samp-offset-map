# In-game test

Static analysis proves that each value is the item its name points to in every build. The
in-game test checks the map against a **running** client: `sampcompat-test.asi` loads into GTA
San Andreas next to SA-MP, uses the C++ library exactly as a mod would, and writes a report.

## What it checks

| Stage | When | Checks |
|---|---|---|
| static | as soon as `samp.dll` loads | the build is identified exactly; every mapped function is in executable memory and every global in data memory |
| live | once you are connected, and again on `/sctest` | ~60 cross-checks (below), a chat message and a chat command, and a sanity pass over every member of every live object |

The live cross-checks are pairs that must agree if the map is right:

- **getter vs member**: `CNetGame::Get*Pool()` vs `m_pPools->m_p*`, `GetRakClient`, `GetState`,
  `LanMode`, `CChat::GetMode`, `CGame::GetCamera` / `GetAudio`, `CPlayerPool::GetLocalPlayer`,
  `GetLocalPlayerScore` / `Ping`, `CLocalPlayer::GetPed`, `CGame::GetPlayerPed`;
  `IsConnected(id)` / `GetAt(id)` for all 1004 player slots and `CVehiclePool::Get(id)` /
  `DoesExist(id)` for all 2000 vehicle slots;
- **one object, several ways**: the local ped via `CLocalPlayer` and `CGame`, and SA-MP's ped
  wrapping GTA's own player ped; one Direct3D device seen by `CGame`, `CChat`, `CInput` and
  `CDialog`; every remote player's `CRemotePlayer::m_nId` equal to its slot;
- **SA-MP vs GTA**: money, clock, interior, pause menu, gravity (`CNetGame.Settings`), the
  game window;
- **observable effects**: a chat message (`AddMessage`) must appear in `CChat::m_entry`, and
  the `/sctest` command (`CInput::AddCommand`) must appear in the command table and run when
  typed;
- **pools and entities**: for objects and actors, `Get(id)` against the pool's own arrays;
  model, position, health and armour from SA-MP's `CEntity`, `CPed`, `CVehicle` and `CActor`
  against GTA's own entity;
- **single instances**: the scoreboard, death window, spawn screen, name tags, labels, fonts and
  others hold the same Direct3D device as `CChat`; `CConfig` holds the path of `sa-mp.cfg`.

`CPlayerPool::GetScore`, `GetPing` and `IsNPC` read player fields that move in every build, so
no static check can tell them apart (they are *likely*). The automated run checks them against
an NPC with a known score; on any other server the report lists score, ping and NPC flag for
each player to **compare with the TAB scoreboard**.

**Known values (automated run).** On the test server the game is in a state the test knows:
server name, port and settings (gravity, chat radius, name-tag distance, weather, time, a mix
of on/off switches), the player's spawn (position, angle, skin, team, weapons), score, money
and colour, the vehicle they sit in, a dialog with a known caption, an NPC with a known
name, score and colour, and one object, pickup, 3D label, gang zone, actor, text draw and menu
with known contents. Each one is checked:

- for a map item the default policy offers, a mismatch is a **FAIL**;
- for an item the map has only as *unverified*, a match is an **INFO** "this confirms it" (the
  evidence for promoting it, see [verification](verification.md#confirmed-in-game)) and a
  mismatch a **WARN** "this contradicts it".

Booleans are weak evidence on their own (a wrong offset often holds 0 or 1): the settings mix
on and off so that a whole group has to line up. Checks that a wrong function could pass too
("the player is not dead", "at least one pickup") are in the report but not in the results file.

Nothing is written to game memory except through SA-MP's own `AddMessage` and `AddCommand`, and
every check runs under structured exception handling: a wrong address shows up as a FAIL in the
report, not as a crash.

## Running it automatically (all builds, one command)

You need, once:

- GTA San Andreas 1.0 US with an **ASI loader** (many SA-MP installs already have one);
- the seven `samp.dll` files, one per build in `<folder>/<build>/samp.dll`. The open.mp launcher
  keeps them like that in `%LOCALAPPDATA%\mp.open.launcher\samp`, the default;
- the [open.mp server](https://github.com/openmultiplayer/open.mp/releases) for Windows,
  unpacked to its own folder (the test changes its `config.json`);
- a Win32 MSVC build of this repository, which builds `sampcompat-test.asi` and
  `sampcompat-launch.exe`.

Close the game, then run:

```
python tests/ingame/run_ingame.py --game "C:/Games/GTA San Andreas" --server "C:/omp/Server"
```

It compiles and starts the test server, then for each build starts `gta_sa.exe` with that
build's `samp.dll` (loaded from where it is: nothing in the game folder is replaced), connects,
waits while the server spawns the player, seats them in a vehicle and shows a dialog, runs the
checks, writes the report and closes the game. About a minute per build; at the end it prints
one line per build. Name builds to run only some (`... 0.3.7-R1 0.3.DL`); `--out <folder>` also
copies the reports. If your game allows several instances, `--parallel 7` runs all builds at once
(the test games then also check `IsNPC` on each other: 0 for a player, 1 for the NPC). Your other ASI plugins stay loaded, so a crash may come from one of them:
the report says how far the test got.

### Turning results into map entries

Next to each report the plugin writes `sampcompat-test-<build>.results`: one line per checked
map item. `sampmap ingame plan <build> <results>` lists what the build still has unverified,
grouped by how it can be confirmed, and marks what the run covered; `sampmap ingame promote
<results...>` raises the confidence of what passed (see
[verification](verification.md#confirmed-in-game)). Adding a check for an unverified member
is usually one line in the table at the top of `tests/ingame/run_ingame.py` (and, if the server
has to do something new, a few lines in `tests/ingame/server/sampcompat_test.pwn`).

## Running it by hand (any server)

You need GTA San Andreas 1.0 US with SA-MP (the open.mp launcher), and an **ASI loader** (for
example Ultimate ASI Loader; many SA-MP installs already have one).

1. Build it (`cmake --build` in a Win32 MSVC build; the output is `sampcompat-test.asi`), or take
   it from a release.
2. Copy `sampcompat-test.asi` into the GTA San Andreas folder (next to `gta_sa.exe`).
3. Start the game with the SA-MP build you want to test and join a server. A local open.mp
   server is best: anti-cheat on public servers may kick clients with extra ASI plugins. To
   cover the remote-player checks, have another player or an NPC on the server; for the vehicle
   checks, have some vehicles nearby.
4. The test runs once you are connected and prints a summary in the chat. Then **spawn**, get
   close to other players and vehicles, and type **`/sctest`** to run it again with everything
   in place (this also checks the command itself).
5. Open `sampcompat-test-<build>.txt` in the GTA folder. FAIL and WARN lines are listed first;
   compare the `COMPARE WITH THE TAB SCOREBOARD` table with the scoreboard.
6. Repeat for each build. The report is named after the build, so the seven runs do not
   overwrite each other.

Remove `sampcompat-test.asi` when you are done.

## Reading the report

- **FAIL**: the map disagrees with the running game (or a check could not run). Report it with
  the file attached: each line names the items and values it used.
- **WARN**: an implausible value (a `BOOL` that is not 0 or 1, a timestamp from the future...).
  Usually a member the game has not initialised yet, sometimes a wrong offset: worth a look.
- **SKIP**: nothing to check against (no other players, not spawned yet, item not mapped).
- **INFO**: values to look at, such as the server name and address and the scoreboard table.

If `samp.dll` is not a build the map knows exactly (for example a patched file), the plugin
writes `sampcompat-test-unknown.txt` and does nothing else.
