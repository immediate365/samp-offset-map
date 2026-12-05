import pytest
from sampmap.versions import version_ids


@pytest.fixture
def versions():
    return version_ids()


@pytest.fixture
def sample_doc(versions):
    """A small, valid map document covering every feature of the format."""
    per = {v: {"status": "unknown"} for v in versions}
    per[versions[0]] = {
        "rva": 0x64010,
        "confidence": "likely",
        "method": "reference",
        "source": "sampapi",
    }
    per[versions[1]] = {
        "rva": 0x67460,
        "confidence": "verified",
        "method": "signature",
        "source": "analysis",
        "evidence": "55 8B EC 83 E4 F8 ...",
        "name": "AddEntryRenamed",
    }
    absent = {v: {"status": "absent", "note": "not in this build"} for v in versions}
    absent[versions[0]] = {"offset": 0x10, "confidence": "unverified", "method": "manual"}
    return {
        "name": "CExample",
        "kind": "class",
        "description": "Example class used by the tests.",
        "sources": ["sampapi"],
        "size": {v: {"status": "unknown"} for v in versions},
        "functions": [
            {
                "name": "AddEntry",
                "description": "Adds an entry, with a: colon and, comma.",
                "signature": "void __thiscall(CExample* this, int nType, const char* szText)",
                "versions": per,
            }
        ],
        "members": [
            {
                "name": "m_nOld",
                "type": "int",
                "description": "Only exists in the first version.",
                "versions": absent,
            }
        ],
    }
