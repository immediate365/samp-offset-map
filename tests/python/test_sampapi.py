from sampmap.mapimport import function_names, global_name
from sampmap.sampapi import parse_layouts, parse_source

SOURCE = """
#include "sampapi/0.3.7-R1/CChat.h"

SAMPAPI_BEGIN_V037R1

SAMPAPI_VAR CChat*& RefChat() {
    return *(CChat**)GetAddress(0x21A0E4);
}

SAMPAPI_VAR BOOL* CGame::ArrayUsedPlayerSlots() {
    return (BOOL*)GetAddress(0x13BF08);
}

CChat::CChat(IDirect3DDevice9* pDevice, CFonts* pFontRenderer, const char* pChatLogPath) {
    ((void(__thiscall*)(CChat*, IDirect3DDevice9*, CFonts*, const char*))GetAddress(0x647B0))(this, pDevice, pFontRenderer, pChatLogPath);
}

void CChat::AddEntry(int nType, const char* szText, const char* szPrefix, D3DCOLOR textColor, D3DCOLOR prefixColor) {
    ((void(__thiscall*)(CChat*, int, const char*, const char*, D3DCOLOR, D3DCOLOR))GetAddress(0x64010))(this, nType, szText, szPrefix, textColor, prefixColor);
}

int CChat::GetMode() {
    return ((int(__thiscall*)(CChat*)) GetAddress(0x5D7A0))(this);
}

void CChat::Print(D3DCOLOR dwColor, const char* pFormat, ...) {
    char buf[512];
    AddEntry(ENTRY_TYPE_DEBUG, buf, nullptr, dwColor, 0);
}

void SendSpawnRequest() {
    ((void(__cdecl*)())GetAddress(0x3A20))();
}

SAMPAPI_END
"""  # noqa: E501

DUMP = """
*** Dumping AST Record Layout
         0 | class sampapi::v037r1::CPlayerPool
         0 |   int m_nLargestId
         4 |   struct sampapi::v037r1::CPlayerPool::(unnamed at C:/x/CPlayerPool.h:26:5) m_localInfo
         4 |     ID m_nId
         6 |     class std::basic_string<char> m_szName
         6 |       class std::_Compressed_pair<class std::allocator<char>, class std::_String_val<struct std::_Simple_types<char> > > _Mypair
        30 |     _Bool m_bFlag
        31 |   struct sampapi::v037r1::CPlayerInfo *[1004] m_pObject
      4047 |   struct sampapi::CVector m_pos
           | [sizeof=4059, align=1,
           |  nvsize=4059, nvalign=1]
"""  # noqa: E501


def test_parse_source(tmp_path):
    f = tmp_path / "CChat.cpp"
    f.write_text(SOURCE)
    api = parse_source(f, "CChat")
    funcs = {fn.name: fn for fn in api.functions}
    assert set(funcs) == {"CChat", "AddEntry", "GetMode", "SendSpawnRequest"}  # no variadic
    assert funcs["AddEntry"].rva == 0x64010
    assert funcs["AddEntry"].signature == (
        "void __thiscall(CChat* this, int nType, const char* szText, const char* szPrefix, "
        "D3DCOLOR textColor, D3DCOLOR prefixColor)"
    )
    assert funcs["CChat"].ret == "void"
    assert funcs["SendSpawnRequest"].signature == "void __cdecl()"
    globs = {g.name: g for g in api.globals}
    assert globs["RefChat"].type == "CChat*" and globs["RefChat"].rva == 0x21A0E4
    assert (
        globs["ArrayUsedPlayerSlots"].cls == "CGame"
        and globs["ArrayUsedPlayerSlots"].type == "BOOL"
    )


def test_overload_and_global_names(tmp_path):
    f = tmp_path / "CVehiclePool.cpp"
    f.write_text(
        "GTAREF CVehiclePool::GetRef(int nId) {\n"
        "    return ((GTAREF(__thiscall*)(CVehiclePool*, int))GetAddress(0x1B0D0))(this, nId);\n}\n"
        "GTAREF CVehiclePool::GetRef(::CVehicle* pGameObject) {\n"
        "    return ((GTAREF(__thiscall*)(CVehiclePool*, ::CVehicle*))GetAddress(0x1B0F0))"
        "(this, pGameObject);\n}\n"
        "ID CVehiclePool::GetNearest() {\n"
        "    return ((ID(__thiscall*)(CVehiclePool*))GetAddress(0x1B110))(this);\n}\n"
    )
    api = parse_source(f, "CVehiclePool")
    assert list(function_names(api.functions).values()) == [
        "GetRef_int",
        "GetRef_CVehicle",
        "GetNearest",
    ]
    assert global_name("CChat", "RefChat", "CChat*") == "Instance"
    assert (
        global_name("CNetGame", "RefLastPlayersUpdateRequest", "TICK") == "LastPlayersUpdateRequest"
    )


def test_parse_layouts_flattens_anonymous_and_skips_library_internals():
    rec = parse_layouts(DUMP, "sampapi::v037r1::")["CPlayerPool"]
    assert rec.size == 4059
    got = [(f.path, f.type, f.offset) for f in rec.fields]
    assert got == [
        ("m_nLargestId", "int", 0),
        ("m_localInfo", "(anonymous)", 4),
        ("m_localInfo.m_nId", "ID", 4),
        ("m_localInfo.m_szName", "std::string", 6),
        ("m_localInfo.m_bFlag", "bool", 30),
        ("m_pObject", "CPlayerInfo*[1004]", 31),
        ("m_pos", "CVector", 4047),
    ]


def test_parse_layouts_leading_anonymous_union_has_no_name_prefix():
    dump = """*** Dumping AST Record Layout
         0 | struct sampapi::v037r1::CTextDraw::Transmit
         0 |   union sampapi::v037r1::CTextDraw::Transmit::(anonymous at x.h:1:1)
         0 |     unsigned char m_nFlags
         1 |   float m_fLetterWidth
           | [sizeof=5, align=1,
           |  nvsize=5, nvalign=1]
"""
    rec = parse_layouts(dump, "sampapi::v037r1::")["CTextDraw::Transmit"]
    assert [(f.path, f.offset) for f in rec.fields] == [("m_nFlags", 0), ("m_fLetterWidth", 1)]
