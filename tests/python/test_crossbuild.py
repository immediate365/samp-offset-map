from collections import Counter
from types import SimpleNamespace

import pytest
from sampmap import BINARIES_DIR, crossbuild
from sampmap.versions import version_ids

# ------------------------------------------------------------------ pure helpers


def test_verdict_thresholds():
    assert crossbuild.verdict(Counter(), Counter()) == "none"
    assert crossbuild.verdict(Counter(a=17), Counter(b=3)) == "agree"  # 85%
    assert crossbuild.verdict(Counter(a=16), Counter(b=4)) == "mixed"  # 80%
    assert crossbuild.verdict(Counter(a=1), Counter(b=2)) == "disagree"
    assert crossbuild.verdict(Counter(a=1), Counter(b=1)) == "mixed"


def test_describe_names_agreeing_builds_and_what_the_others_use():
    text = crossbuild.describe(Counter({"R3": 2}), Counter({"R5": 1}), Counter({("R5", 0x14): 1}))
    assert "same instruction uses it in R3 (2)" in text
    assert "R5 0x14" in text


def test_member_names_by_offset():
    table = [(0x0, 4, "m_a"), (0x4, 8, "m_arr"), (0x10, 1, "m_b")]
    assert crossbuild._name(table, 0x0) == "m_a"
    assert crossbuild._name(table, 0x4) == "m_arr"
    assert crossbuild._name(table, 0x8) == "m_arr+4"  # inside an array or sub-field
    assert crossbuild._name(table, 0xC) is None  # padding: not a known member
    assert crossbuild._name(table, 0x40) is None


@pytest.mark.parametrize(
    "tok, want",
    [
        ("mov eax [ecx+-*1+2e]4", "mov eax [ecx+-*1+?]4"),  # struct offset: unknown
        ("mov ax [esp+-*1+4]2", "mov ax [esp+-*1+4]2"),  # stack slot: kept
        ("mov eax [-+-*1+A]4", "mov eax [-+-*1+A]4"),  # absolute address: kept
        ("mov eax [ecx+eax*4+2e]4", "mov eax [ecx+eax*4+?]4"),
    ],
)
def test_unnamed_struct_offsets_are_not_compared_literally(tok, want):
    assert crossbuild.mask(tok, None) == want


def test_named_struct_offsets_compare_by_member_name():
    tok = "mov edi [eax+-*1+14]4"
    assert crossbuild.mask(tok, "Pools.m_pMenu") == "mov edi [eax+-*1+Pools.m_pMenu]4"


# ------------------------------------------------- against the real builds (local)

VIDS = version_ids()
HAVE_ALL = all((BINARIES_DIR / v / "samp.dll").exists() for v in VIDS)
needs_binaries = pytest.mark.skipif(not HAVE_ALL, reason="needs ./binaries (sampmap copy)")


@pytest.fixture(scope="module")
def r1():
    from sampmap.mapfile import load, map_files
    from sampmap.verify import _build_context

    docs = [(p, load(p)) for p in map_files()]
    return _build_context("0.3.7-R1", docs, None)


@needs_binaries
def test_reordered_layout_does_not_make_a_look_alike_win(r1):
    # R1 reorders CNetGame.Pools: ResetMenuPool reads m_pMenu at +0x14 (+0x0 in R3), and
    # ResetActorPool reads m_pActor at +0x0. Compared by number, ResetActorPool looked like
    # R3's ResetMenuPool; compared by member name, only the real one does.
    reset_menu, reset_actor, r3_reset_menu = 0x8E60, 0x8FA0, 0x8FF0
    assert crossbuild.distinct_match(r1, reset_menu, "0.3.7-R3", r3_reset_menu, "CNetGame") is None
    assert crossbuild.distinct_match(r1, reset_actor, "0.3.7-R3", r3_reset_menu, "CNetGame")


@needs_binaries
def test_getters_reading_moved_fields_are_ambiguous_not_distinct(r1):
    # GetScore / GetPing / IsNPC differ only in which player field they read, and those
    # fields move in every build: none of them can be told apart by code alone.
    r2_get_ping = 0x6A280
    get_score = 0x6A190
    assert crossbuild.distinct_match(r1, get_score, "0.3.7-R2", r2_get_ping, "CPlayerPool")


@needs_binaries
@pytest.mark.parametrize("vid", VIDS)
def test_no_planted_wrong_value_comes_out_verified(vid):
    from sampmap.selftest import mutations

    muts = mutations(vid, None)
    assert len(muts) > 500
    survivors = [f"{m.kind} {m.item}: 0x{m.true:X} -> 0x{m.wrong:X}" for m in muts if m.survived]
    assert survivors == []


SAMPAPI_BUILDS = ["0.3.7-R1", "0.3.7-R3-1", "0.3.7-R5", "0.3.DL"]  # verified from SAMP-API


@needs_binaries
@pytest.mark.parametrize(
    "src, dst", [(s, d) for s in SAMPAPI_BUILDS for d in SAMPAPI_BUILDS if s != d]
)
def test_matcher_gets_no_verified_value_wrong(src, dst):
    from sampmap.match import evaluate

    result = evaluate(src, dst)
    assert dict(result.get("wrong", {})) == {}
    assert sum(result["functions"].values()) > 200


def test_a_wrong_value_does_not_predict_its_own_place():
    # Everything moved by 0x10 except the item at 0x5000, whose value here (0x100) is wrong.
    def fn(name, there, here):
        return {"name": name, "versions": {"other": {"rva": there}, "this": {"rva": here}}}

    items = [fn("A", 0x4000, 0x4010), fn("Wrong", 0x5000, 0x100), fn("B", 0x5400, 0x5410)]
    ctx = SimpleNamespace(vid="this", memo={}, docs=[(None, {"name": "C", "functions": items})])
    assert crossbuild._predict(ctx, "other", 0x5000) == 0x5010
