"""C++ table generation and `sampmap lookup`."""

from __future__ import annotations

import re

from sampmap.build import build_model, cpp_ident, render_cpp_offsets
from sampmap.lookup import describe, lookup
from sampmap.versions import version_ids


def test_cpp_ident():
    assert cpp_ident("CChat", "CChat") == "Constructor"
    assert cpp_ident("~CChat", "CChat") == "Destructor"
    assert cpp_ident("m_head.m_direction", "CLocalPlayer") == "m_head_m_direction"
    assert cpp_ident("_Alloc", "CChat") == "Alloc_"
    assert cpp_ident("Inner", "Outer.Inner") == "Constructor"


def test_cpp_tables_cover_every_item():
    model = build_model()
    text = render_cpp_offsets(model)
    wanted = sum(
        it["section"] in ("functions", "globals", "members") for it in model["items"].values()
    )
    wanted += sum("size" in t for t in model["types"].values())
    assert text.count("inline constexpr Item ") == wanted
    assert text.count("    &off::") == wanted
    # every row has one slot per version
    row = re.search(r'Item AddEntry\{"CChat::AddEntry".*\};', text).group(0)
    assert row.count("Confidence::") == len(version_ids())
    assert "{0x64010u, Confidence::Verified}" in row


def test_lookup_exact_rva_and_absolute():
    for value in (0x64010, 0x10064010):
        hits = lookup("0.3.7-R1", value)
        assert [(h.kind, h.type_name, h.item["name"]) for h in hits] == [
            ("exact", "CChat", "AddEntry")
        ]
    out = describe(hits[0], version_ids())
    assert "sampcompat::off::CChat::AddEntry" in out
    assert "0.3.7-R5    0x67BE0  verified" in out


def test_lookup_reports_samp_api_correction():
    hits = lookup("0.3.7-R1", 0x13CD0)
    kinds = {(h.kind, h.item["name"]) for h in hits}
    assert ("correction", "GetLocalPlayerName") in kinds


def test_lookup_inside_and_member():
    hits = lookup("0.3.7-R1", 0x64020)
    assert hits[0].kind == "inside" and hits[0].item["name"] == "AddEntry"
    hits = lookup("0.3.7-R1", 0x8, "CChat")
    assert hits[0].kind == "exact" and hits[0].item["name"] == "m_nMode"
