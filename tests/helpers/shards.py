"""Which part of the suite a test file runs in (`EMPORIA_TEST_SHARD=k/n`, tests/conftest.py)."""
from __future__ import annotations

#: The slowest test files, in seconds of the timed run of 12-21 (`pytest --durations`). Dealt by place in the sorted list alone,
#: all of them had come to sit in one part, which ran 87 of CI's 90 minutes. A file that grows slow gets a row here.
HEAVY = {
    "tests/test_silent_seat_contract.py": 1500,
    "tests/test_beacon_contract.py": 1140,
    "tests/test_lore_relay.py": 1110,
    "tests/test_key_guard_matrix.py": 1090,
    "tests/test_beacon_properties.py": 540,
    "tests/test_tesseract_relay.py": 280,
    "tests/test_guard_conformance.py": 240,
    "tests/test_quest_fixes.py": 190,
    "tests/test_federated_dms.py": 190,
    "tests/test_beacon_resettle.py": 180,
}


def deal(files: list[str], n: int) -> dict[str, int]:
    """Each file's part, 0 to n-1: the heavy ones first, slowest first, each to the part with the least heavy time so far; every
    other file by its place in the sorted list, mod n. A file with no row here is still in exactly one part."""
    load, part = [0] * n, {}
    for f in sorted((f for f in set(files) if f in HEAVY), key=lambda f: (-HEAVY[f], f)):
        part[f] = load.index(min(load))
        load[part[f]] += HEAVY[f]
    part.update({f: i % n for i, f in enumerate(sorted(set(files))) if f not in HEAVY})
    return part
