from pathlib import Path

import pytest
from capstone import CS_ARCH_X86, CS_MODE_32, CS_OP_IMM, CS_OP_REG, Cs
from sampmap import BINARIES_DIR
from sampmap.analysis import (
    Binary,
    Function,
    Insn,
    element,
    pointer_member_accesses,
    stack_bytes,
    type_size,
)
from sampmap.verify import parse_signature


def disasm(code: bytes) -> Function:
    cs = Cs(CS_ARCH_X86, CS_MODE_32)
    cs.detail = True
    return Function(rva=0, insns=list(cs.disasm(code, 0)))


def test_type_sizes():
    assert type_size("int") == 4 and type_size("ID") == 2 and type_size("bool") == 1
    assert type_size("CChat*") == 4 and type_size("const char*") == 4
    assert type_size("char[261]") == 261 and type_size("BOOL[1004]") == 4016
    assert type_size("CVector") == 12 and type_size("SomethingUnknown") is None
    assert element("ChatEntry[100]") == ("ChatEntry", 100) and element("int") == ("int", None)


def test_stack_bytes_rounds_to_dwords():
    assert stack_bytes(["ID", "int"]) == 8
    assert stack_bytes(["CVector"]) == 12
    assert stack_bytes(["bool", "char"]) == 8
    assert stack_bytes(["Unknown"]) is None


def test_parse_signature():
    assert parse_signature("void __thiscall(CChat* this, int nType, const char* szText)") == (
        "__thiscall",
        ["int", "const char*"],
    )
    assert parse_signature("void __cdecl()") == ("__cdecl", [])


def test_pointer_member_accesses():
    # mov eax, [ecx+0x3cd] ; mov edx, [eax+0x18] ; mov eax, 1 ; mov [eax+4], edx (eax reloaded)
    code = bytes.fromhex("8b81cd0300008b5018b801000000895004")
    acc = pointer_member_accesses(disasm(code), {0x3CD})
    assert [(off, a.disp, a.size) for off, a in acc] == [(0x3CD, 0x18, 4)]


R1 = BINARIES_DIR / "0.3.7-R1" / "samp.dll"


@pytest.mark.skipif(not R1.exists(), reason="local binaries/ not present (CI)")
def test_r1_known_facts():
    from sampmap.analysis import Binary

    b = Binary(Path(R1))
    fn = b.function(0x64010)  # CChat::AddEntry: 5 stack args
    assert fn.rets == {0x14} and fn.reads_ecx_first
    ok, _ = b.looks_like_function_start(0xB705)  # inside CPlayerPool::SetPing
    assert not ok
    stub = b.function(0x9C10)  # CNetGame::Packet_AuthKey: protector stub
    assert stub.protected_stub == ".poop1"


@pytest.mark.skipif(not R1.exists(), reason="local binaries/ not present (CI)")
def test_insn_has_the_same_content_as_capstone():
    b = Binary.load(R1)
    checked = 0
    for start in range(0x64000, 0x6C000, 0x400):
        for src in b.cs.disasm(b.read(start, 0x400), start):
            got = Insn(src)
            for name in ("address", "size", "id", "mnemonic", "op_str"):
                assert getattr(got, name) == getattr(src, name)
            assert list(got.groups) == list(src.groups)
            assert [list(r) for r in got.regs_access()] == [list(r) for r in src.regs_access()]
            assert len(got.operands) == len(src.operands)
            for g, s in zip(got.operands, src.operands, strict=True):
                assert (g.type, g.size, g.access) == (s.type, s.size, s.access)
                if s.type == CS_OP_REG:
                    assert g.reg == s.reg and got.reg_name(g.reg) == src.reg_name(s.reg)
                elif s.type == CS_OP_IMM:
                    assert g.imm == s.imm
                else:
                    m = s.mem
                    assert g.mem == (m.base, m.index, m.scale, m.disp)
                    for r in (m.base, m.index):
                        assert not r or got.reg_name(r) == src.reg_name(r)
            checked += 1
    assert checked > 5000
