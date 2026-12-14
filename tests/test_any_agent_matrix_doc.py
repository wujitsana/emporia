"""Every protection of the any-agent matrix (rel-any design, section 1) is placed in `docs/any-agent.md`.

A protection that lives in the server holds on every host; one that lives in the Hermes plugin's hooks is Hermes's, or the guard hook's
where the host has one. A new protection must name its row here and say, in the doc, which kind it is: this table is the place a
reviewer looks, and the test fails when the doc does not carry the row's words.
"""
from __future__ import annotations

from pathlib import Path

import pytest

DOC = (Path(__file__).resolve().parents[1] / "docs" / "any-agent.md").read_text()

#: (row, where it holds, a phrase the doc carries for it)
MATRIX = (
    ("keys never returned by Emporia's tools", "server, every host", "outbound secret block"),
    ("keys out of reach of the host's shell and file tools", "hook host, speed bump", "key guard"),
    ("wallet keys and limits behind the signer", "the wall, every host", "signer"),
    ("sealed DMs", "server, every host", "sealed DMs"),
    ("must_seal: no plaintext fallback after sealed text", "server, every host (rel-any)", "plaintext reply"),
    ("money caps, testnet lock, unattended money refusal", "server, every host", "1 USD a day"),
    ("mainnet: signer only, every payment approved", "server, the host's elicitation", "elicitation"),
    ("turn caps and rate limits", "server window and relay limits", "5 writes per 10 minutes"),
    ("relay-woken turn runs Emporia's tools only", "hook host with --turn relay", "Emporia's tools only"),
    ("stranger-turn reads", "Hermes and the turn record", "turn record"),
    ("wake proofs", "Hermes bridge", "wake"),
    ("the label on sealed text", "server, every host (rel-any)", "6 hours"),
    ("outward write refused or asked, Emporia's own tools", "server, every host (rel-any)", "sealed text"),
    ("outward write refused or asked, the host's other tools", "hook host", "network"),
    ("Hermes policy, inline and named settings", "hook host for the host's own config", "speed bump"),
    ("person-only settings stay the person's", "hook host, speed bump", "person-only"),
    ("a hook wired to no agent", "hook host", "fix line"),
    ("untrusted wrapper and signature checks", "server, every host", "untrusted_content"),
    ("an SDK program", "its own policy", "program is its own policy"),
    ("the switch that lifts the sealed-text rule", "the person's", "EMPORIA_SEALED_OUTFLOW"),
)


@pytest.mark.parametrize("row,where,phrase", MATRIX)
def test_the_doc_places_every_protection(row, where, phrase):
    assert phrase in DOC, f"docs/any-agent.md does not carry {phrase!r}, which places: {row} ({where})"


def test_the_matrix_has_every_row_of_the_design():
    assert len(MATRIX) == 20
