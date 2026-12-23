// SPDX-License-Identifier: MIT
// Test gamemode for the automated in-game test (tests/ingame/run_ingame.py).
//
// It puts the client into a known state so the test plugin can assert values instead of
// asking a person: the local player gets a known score, colour, team, money and spawn, is put
// into a vehicle and shown a dialog; an NPC with a known name, score and colour stands next to
// them. Every value comes from sampcompat_expect.inc, which run_ingame.py writes from the same
// table it gives the plugin, so the two cannot disagree.
#include <open.mp>
#include "sampcompat_expect.inc"

new g_vehicle[MAX_PLAYERS] = {INVALID_VEHICLE_ID, ...};
new g_npc = INVALID_PLAYER_ID;
new Text:g_textdraw;
new Menu:g_menu;
new g_zone;

main() {}

public OnGameModeInit()
{
    SetGameModeText("sampcompat-test");
    SetWorldTime(SCT_WORLD_HOUR);
    SetWeather(SCT_WEATHER);
    AddPlayerClass(SCT_SKIN, SCT_SPAWN_X, SCT_SPAWN_Y, SCT_SPAWN_Z, SCT_SPAWN_ANGLE,
        WEAPON:SCT_WEAPON1, SCT_AMMO1, WEAPON:SCT_WEAPON2, SCT_AMMO2);
    // A few vehicles around the spawn; each player gets one more of their own (several test
    // games can be connected at once).
    for (new i = 0; i < SCT_VEHICLE_COUNT; i++)
        CreateVehicle(SCT_VEHICLE_MODEL, SCT_SPAWN_X + 4.0 + 5.0 * i, SCT_SPAWN_Y + 6.0, SCT_SPAWN_Z, 90.0, 2, 2, -1);
    // One of each thing the client keeps in a pool, with known values.
    CreateObject(SCT_OBJECT_MODEL, SCT_OBJECT_X, SCT_OBJECT_Y, SCT_OBJECT_Z,
        SCT_OBJECT_RX, SCT_OBJECT_RY, SCT_OBJECT_RZ, SCT_OBJECT_DRAW);
    CreatePickup(SCT_PICKUP_MODEL, 1, SCT_SPAWN_X - 12.0, SCT_SPAWN_Y - 14.0, SCT_SPAWN_Z, -1);
    Create3DTextLabel(SCT_LABEL_TEXT, 0xFFFFFFFF, SCT_SPAWN_X - 6.0, SCT_SPAWN_Y, SCT_SPAWN_Z, 100.0, 0, false);
    g_zone = GangZoneCreate(SCT_ZONE_MINX, SCT_ZONE_MINY, SCT_ZONE_MAXX, SCT_ZONE_MAXY);
    new actor = CreateActor(SCT_ACTOR_SKIN, SCT_SPAWN_X - 9.0, SCT_SPAWN_Y + 5.0, SCT_SPAWN_Z, 0.0);
    SetActorHealth(actor, SCT_ACTOR_HEALTH);
    g_textdraw = TextDrawCreate(SCT_TD_X, SCT_TD_Y, SCT_TD_TEXT);
    TextDrawLetterSize(g_textdraw, SCT_TD_LETTER_X, SCT_TD_LETTER_Y);
    TextDrawTextSize(g_textdraw, SCT_TD_BOX_X, SCT_TD_BOX_Y);
    TextDrawFont(g_textdraw, TEXT_DRAW_FONT:SCT_TD_STYLE);
    TextDrawSetShadow(g_textdraw, SCT_TD_SHADOW);
    TextDrawUseBox(g_textdraw, true);
    g_menu = CreateMenu(SCT_MENU_TITLE, 2, SCT_MENU_X, SCT_MENU_Y, SCT_MENU_WIDTH1, SCT_MENU_WIDTH2);
    SetMenuColumnHeader(g_menu, 0, SCT_MENU_HEADER);
    AddMenuItem(g_menu, 0, SCT_MENU_ITEM);
    AddMenuItem(g_menu, 1, SCT_MENU_ITEM);
    new npc = NPC_Create(SCT_NPC_NAME);
    if (npc != INVALID_NPC_ID) {
        NPC_Spawn(npc);
        NPC_SetPos(npc, SCT_SPAWN_X - 3.0, SCT_SPAWN_Y, SCT_SPAWN_Z);
    }
    SetTimer("SetUpNpc", 1000, false);
    return 1;
}

// The NPC is a player: find it by name and give it its known score and colour.
forward SetUpNpc();
public SetUpNpc()
{
    new name[MAX_PLAYER_NAME];
    for (new i = 0; i < MAX_PLAYERS; i++) {
        if (!IsPlayerConnected(i) || !IsPlayerNPC(i)) continue;
        GetPlayerName(i, name, sizeof name);
        if (strcmp(name, SCT_NPC_NAME) == 0) {
            g_npc = i;
            SetPlayerScore(i, SCT_NPC_SCORE);
            SetPlayerColor(i, SCT_NPC_RGBA);
        }
    }
    return 1;
}

public OnPlayerDisconnect(playerid, reason)
{
    if (g_vehicle[playerid] != INVALID_VEHICLE_ID) DestroyVehicle(g_vehicle[playerid]);
    g_vehicle[playerid] = INVALID_VEHICLE_ID;
    return 1;
}

public OnPlayerConnect(playerid)
{
    if (IsPlayerNPC(playerid)) return 1;
    SetPlayerColor(playerid, SCT_LOCAL_RGBA);
    return 1;
}

public OnPlayerRequestClass(playerid, classid)
{
    if (IsPlayerNPC(playerid)) return 1;
    SetSpawnInfo(playerid, SCT_TEAM, SCT_SKIN, SCT_SPAWN_X, SCT_SPAWN_Y, SCT_SPAWN_Z, SCT_SPAWN_ANGLE,
        WEAPON:SCT_WEAPON1, SCT_AMMO1, WEAPON:SCT_WEAPON2, SCT_AMMO2);
    SetTimerEx("DoSpawn", 500, false, "i", playerid);
    return 1;
}

forward DoSpawn(playerid);
public DoSpawn(playerid)
{
    SpawnPlayer(playerid);
    SetTimerEx("SpawnFallback", 3000, false, "i", playerid);
    return 1;
}

// If SpawnPlayer did not leave class selection, spectating on and off spawns the player with
// the spawn info set above.
forward SpawnFallback(playerid);
public SpawnFallback(playerid)
{
    if (GetPlayerState(playerid) == PLAYER_STATE_NONE || GetPlayerState(playerid) == PLAYER_STATE_WASTED) {
        TogglePlayerSpectating(playerid, true);
        SetTimerEx("StopSpectating", 500, false, "i", playerid);
    }
    return 1;
}

forward StopSpectating(playerid);
public StopSpectating(playerid)
{
    TogglePlayerSpectating(playerid, false);
    return 1;
}

public OnPlayerSpawn(playerid)
{
    if (IsPlayerNPC(playerid)) return 1;
    SetPlayerTeam(playerid, SCT_TEAM);
    SetPlayerScore(playerid, SCT_LOCAL_SCORE);
    ResetPlayerMoney(playerid);
    GivePlayerMoney(playerid, SCT_LOCAL_MONEY);
    SetPlayerColor(playerid, SCT_LOCAL_RGBA);
    SetPlayerArmour(playerid, SCT_ARMOUR);
    TextDrawShowForPlayer(playerid, g_textdraw);
    GangZoneShowForPlayer(playerid, g_zone, 0xFF000080);
    SetTimerEx("EnterVehicle", 1500, false, "i", playerid);
    return 1;
}

forward EnterVehicle(playerid);
public EnterVehicle(playerid)
{
    if (g_vehicle[playerid] == INVALID_VEHICLE_ID)
        g_vehicle[playerid] = CreateVehicle(SCT_VEHICLE_MODEL, SCT_SPAWN_X + 4.0 + 6.0 * (playerid % 10),
            SCT_SPAWN_Y - 8.0 - 6.0 * (playerid / 10), SCT_SPAWN_Z, 0.0, SCT_VEHICLE_COLOR1, SCT_VEHICLE_COLOR2, -1);
    if (g_vehicle[playerid] != INVALID_VEHICLE_ID) {
        SetVehicleNumberPlate(g_vehicle[playerid], SCT_VEHICLE_PLATE);
        PutPlayerInVehicle(playerid, g_vehicle[playerid], 0);
    }
    SetTimerEx("ShowTestDialog", 1500, false, "i", playerid);
    return 1;
}

forward ShowTestDialog(playerid);
public ShowTestDialog(playerid)
{
    ShowMenuForPlayer(g_menu, playerid);
    ShowPlayerDialog(playerid, SCT_DIALOG_ID, DIALOG_STYLE_INPUT, SCT_DIALOG_CAPTION, SCT_DIALOG_TEXT, "OK", "Cancel");
    return 1;
}
