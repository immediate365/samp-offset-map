"""Small helpers around pefile for fingerprinting samp.dll builds."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import pefile


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class Section:
    name: str
    virtual_address: int
    virtual_size: int
    raw_size: int
    characteristics: int
    entropy: float


@dataclass
class Fingerprint:
    sha256: str
    size: int
    timestamp: int
    timestamp_utc: str
    entry_point_rva: int
    image_base: int
    size_of_image: int
    checksum: int
    sections: list[Section] = field(default_factory=list)


def fingerprint(path: Path) -> Fingerprint:
    data = path.read_bytes()
    pe = pefile.PE(data=data, fast_load=True)
    try:
        fh, oh = pe.FILE_HEADER, pe.OPTIONAL_HEADER
        sections = [
            Section(
                name=s.Name.rstrip(b"\0").decode("ascii", "replace"),
                virtual_address=s.VirtualAddress,
                virtual_size=s.Misc_VirtualSize,
                raw_size=s.SizeOfRawData,
                characteristics=s.Characteristics,
                entropy=round(s.get_entropy(), 3),
            )
            for s in pe.sections
        ]
        return Fingerprint(
            sha256=hashlib.sha256(data).hexdigest(),
            size=len(data),
            timestamp=fh.TimeDateStamp,
            timestamp_utc=datetime.fromtimestamp(fh.TimeDateStamp, tz=timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            entry_point_rva=oh.AddressOfEntryPoint,
            image_base=oh.ImageBase,
            size_of_image=oh.SizeOfImage,
            checksum=oh.CheckSum,
            sections=sections,
        )
    finally:
        pe.close()
