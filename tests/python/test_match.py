from pathlib import Path

import pytest
from capstone import CS_ARCH_X86, CS_MODE_32, Cs
from sampmap import BINARIES_DIR
from sampmap.analysis import Binary, Function, align, alloc_sites
from sampmap.mapimport import _merge_items
from sampmap.match import matchable, proposal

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
