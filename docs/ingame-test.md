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
  typed.

`CPlayerPool::GetScore`, `GetPing` and `IsNPC` read player fields that move in every build, so
no static check can tell them apart (they are *likely*). The report lists score, ping and NPC
flag for each player: **compare them with the TAB scoreboard**.

Nothing is written to game memory except through SA-MP's own `AddMessage` and `AddCommand`, and
every check runs under structured exception handling: a wrong address shows up as a FAIL in the
report, not as a crash.

## Running it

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
