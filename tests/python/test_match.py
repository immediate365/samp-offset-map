from pathlib import Path

import pytest
from capstone import CS_ARCH_X86, CS_MODE_32, Cs
from sampmap import BINARIES_DIR
from sampmap.analysis import Binary, Function, align, alloc_sites
from sampmap.mapimport import _merge_items, apply_corrections
from sampmap.match import embedded_room, matchable, proposal
from sampmap.verify import independent

VERSIONS = ["A", "B"]


def disasm(code: bytes, base: int = 0) -> Function:
    cs = Cs(CS_ARCH_X86, CS_MODE_32)
    cs.detail = True
    return Function(rva=base, insns=list(cs.disasm(code, base)))


def test_align_maps_equal_blocks_across_builds():
    # mov eax,[ecx+4]; inc eax; ret   vs   nop; mov eax,[ecx+8]; inc eax; ret
    a = disasm(bytes.fromhex("8b410440c3"), 0x1000)
    b = disasm(bytes.fromhex("908b410840c3"), 0x2000)
    m = align(a, b)
    assert m[0x1000] == 0x2001  # the access lines up although its offset changed
    assert m[0x1004] == 0x2005


def test_matchable_only_unknown_or_own_proposals():
    assert matchable({"status": "unknown"}, "A")
    assert matchable({"rva": 1, "evidence": "auto: matched from A 0x1 (similarity 1.00)"}, "A")
    assert not matchable({"rva": 1, "evidence": "auto: matched from B 0x1"}, "A")
    assert not matchable({"rva": 1, "method": "reference", "source": "sampapi"}, "A")
    assert not matchable({"status": "absent"}, "A")


def test_proposal_carries_per_version_overrides():
    p = proposal("rva", 0x10, "A", "0x20", "call-pattern", {"rva": 0x20, "name": "Old"})
    assert p["rva"] == 0x10 and p["name"] == "Old"
    assert p["confidence"] == "unverified" and p["evidence"].startswith("auto: matched from A ")


def test_merge_is_case_insensitive_and_records_name():
    doc = {"members": [{"name": "m_pGameUi", "type": "int", "versions": {
        "A": {"offset": 4, "confidence": "verified", "method": "struct-access",
              "source": "analysis", "evidence": "auto: x"},
        "B": {"status": "unknown"}}}]}  # fmt: skip
    new = [{"name": "m_pGameUI", "type": "char", "versions": {"B": {"offset": 8}}}]
    _merge_items(doc, "members", new, "B", VERSIONS)
    assert len(doc["members"]) == 1
    entry = doc["members"][0]["versions"]["B"]
    assert entry == {"offset": 8, "name": "m_pGameUI", "type": "char"}


R31 = BINARIES_DIR / "0.3.7-R3-1" / "samp.dll"


@pytest.mark.skipif(not R31.exists(), reason="needs ./binaries (sampmap copy)")
def test_alloc_sites_new_and_calloc():
    b = Binary.load(Path(R31))
    assert alloc_sites(b, 0x67C00) == [(0xC5168, 0x63EA)]  # new CChat (operator new)
    assert alloc_sites(b, 0xB5F0) == [(0xC57D4, 0x3E2)]  # new CNetGame, unrelated pushes between


def test_merge_finds_items_by_unique_alias():
    unknown = {"A": {"status": "unknown"}, "B": {"status": "unknown"}}
    doc = {"functions": [
        {"name": "Surfing", "aliases": ["SurfingOnVehicle"], "versions": dict(unknown)},
        {"name": "Get_int", "aliases": ["Get"], "versions": dict(unknown)},
        {"name": "Get_ptr", "aliases": ["Get"], "versions": dict(unknown)},
    ]}  # fmt: skip
    new = [
        {"name": "SurfingOnVehicle", "versions": {"B": {"rva": 1}}},
        {"name": "Get", "versions": {"B": {"rva": 2}}},
    ]
    _merge_items(doc, "functions", new, "B", VERSIONS)
    names = [f["name"] for f in doc["functions"]]
    assert names == ["Surfing", "Get_int", "Get_ptr", "Get"]  # ambiguous alias: new item
    assert doc["functions"][0]["versions"]["B"] == {"rva": 1, "name": "SurfingOnVehicle"}


def test_corrections_drop_source_fields():
    per = {"A": {"rva": 1, "name": "G", "signature": "BOOL()"}, "B": {"status": "unknown"}}
    doc = {"name": "T", "functions": [{"name": "F", "versions": per}]}
    rule = {"type": "T", "section": "functions", "item": "F", "source": "s", "drop": ["name"]}
    apply_corrections(doc, "s", [rule])
    assert doc["functions"][0]["versions"]["A"] == {"rva": 1, "signature": "BOOL()"}


def test_challenge_only_imported_values():
    from sampmap.match import challengeable

    assert challengeable({"offset": 4, "method": "reference", "source": "sampapi"})
    assert challengeable({"offset": 4, "source": "sampapi", "evidence": "auto: 2 access(es)"})
    assert not challengeable({"offset": 4, "source": "analysis", "evidence": "by hand"})
    assert not challengeable({"offset": 4, "source": "sampapi", "evidence": "checked by hand"})


def test_verification_keeps_the_bitfield_note():
    from sampmap.verify import Result

    entry = {"offset": 0, "confidence": "unverified", "note": "bitfield bits 1-1"}
    once = Result("unverified", "reference", "no access", "why").apply(entry)
    assert once["note"] == "bitfield bits 1-1; why"
    assert Result("likely", "struct-access", "x").apply(once)["note"] == "bitfield bits 1-1"
    assert "note" not in Result("likely", "xref", "x").apply({"offset": 0, "note": "old"})


def test_embedded_room_shows_that_a_nested_struct_grew():
    # As CLocalPlayer::m_spawnInfo in 0.3.DL: the owner's next member is 4 bytes further away.
    def member(name, type_, a, b):
        return {"name": name, "type": type_, "versions": {"A": {"offset": a}, "B": b}}

    owner = {"name": "C", "members": [
        member("m_flag", "BOOL", 0x136, {"offset": 0x181}),
        member("m_info", "C::Info", 0x108, {"offset": 0x14F}),
        member("m_unknown", "int", 0x110, {"status": "unknown"}),
        member("m_ptr", "C::Other*", 0x140, {"offset": 0x190}),
    ]}  # fmt: skip
    docs = [(None, owner)]
    assert embedded_room(docs, "C.Info", "A", "B") == (0x2E, 0x32)
    assert embedded_room(docs, "C.Other", "A", "B") is None  # a pointer, not embedded
    assert embedded_room(docs, "C", "A", "B") is None  # not nested


def test_matched_copies_are_not_independent_confirmation():
    # CPed::GetAim: SAMP-API's wrong R5 value and the R4 entry matched from it had made the
    # wrong DL value verified.
    entries = {
        "R5": {"rva": 1, "source": "sampapi", "evidence": "auto: start"},
        "R4": {"rva": 2, "source": "analysis", "evidence": "auto: matched from R5 0x1 (x)"},
        "R3": {"rva": 3, "source": "analysis", "evidence": "auto: matched from R4 0x2 (x)"},
        "R1": {"rva": 4, "source": "sampapi", "evidence": "auto: start"},
    }
    assert independent(entries, ["R5", "R4", "R3"]) == {"R5"}
    assert independent(entries, ["R4", "R1"]) == {"R5", "R1"}
