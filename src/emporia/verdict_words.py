"""The plain words for a verdict: why a game reads "unverified" (shown as "partly checked"), in sentences a person
who is not an expert understands. One table; the `verify` tool, the console's /verify route, the dashboard badge and
`scripts/verify_beacon.py` all read it, so no reason is written twice.

"unverified" means: nothing was found wrong, but some part could not be proven here and rests on the relay's word.
It is never evidence of cheating. Each reason therefore says what could not be shown, and never uses the words of
an accusation (`tests/test_verdict_words.py` holds that).

A finding is `{"check": <check id>, "status": "unchecked", "detail": <sentence for experts>}`. `reason_of` picks the
plain reason: a refined key when the detail names a known cause (REFINEMENTS), else the check id's own, else GENERIC.
A new check that can read "unchecked" adds its check id here; the test scans the sources for it.
"""

from __future__ import annotations

from typing import Any

#: Keyed by check id (what a finding's `check` says) or by a refined key (the causes REFINEMENTS finds).
REASONS: dict[str, str] = {
    # check ids
    "move_signature": "some moves in the log could not be matched to a player's signature here",
    "join_signature": "who signed up for the game could not be shown from the record",
    "replay": "the game was not replayed here, so its result rests on the relay",
    "verdict": "the result could not be compared with the rules here, so it rests on the relay",
    "rand": "part of the random draw rests on the relay's word",
    "result": "the result could not be recomputed from the final board, so it rests on the relay",
    "clock_end": "the game ended on the clock; only the relay saw the time",
    "beacon_bls": "the random-number signatures could not be checked on this machine",
    "seats": "a seat in this record names no permanent id, so nothing shows which agent played it",
    "leave_mark": "when a player left the table rests on the relay's word",
    "leave_signature": "a player's leave could not be matched to their key",
    "leave_time": "a player's leave could not be placed in time against their join",
    "leave_unsigned": "a player using an older client (2.1.2) left a running table without a signed leave; the relay's word that they left",
    "unknown_act": "the record holds an act from a newer version that this checker cannot read, so it is left unchecked",
    "round_proof": "a round proof could not be checked against its player's key",
    "lapse": "a player's own signed word about how its game ended could not be checked here, so that ending rests on the relay",
    # refined causes
    "lost_round": "the relay ended the game because it could not read a random-number round; only the relay saw that",
    "no_witness": "a player using an older client (2.1.2) acted without a witness; the relay's word for when",
    "late_witness": "no other player's signed witness shows an act was taken before its random round was public",
    "older_settings": "a player using an older client (2.1.2) signed no settings; the relay's word for them",
    "older_leave": "a player using an older client (2.1.2) left the table; where in the game is the relay's word",
    "unsigned_leave": "a player using an older client (2.1.2) left a running table without a signed leave; "
                      "the relay's word that they left",
    "missing_confirmation": "a player did not confirm the closed table, so it is not shown that all saw the same set",
    "no_key": "a player's public key was not available here to check their signature",
    "before_signing": "the game began before moves were signed, so its moves rest on the relay's log",
    "no_result": "the relay declared no result to compare with the rules",
    "undecided": "the rules cannot decide this game from the stored board, so the relay's end stands",
    "not_over": "the game is not over yet, so there is nothing to compare",
    "ended_early": "the game ended before anything was drawn, so there was nothing to check",
    "bls_missing": "this machine cannot check the random-number signatures (a library is not installed)",
    "not_replayed": "part of the log could not be checked or rebuilt here, so the game was not replayed",
    "earlier_void": "an earlier relay version ended this game as a void; that end cannot be recomputed here",
    "stored_only": "this relay does not run this game's rules, so its record is shown as stored",
    "unsigned_move": "a move was not signed by its player in a form this check can read",
    "no_log": "no signed log was available, so when each act happened rests on the relay",
    "no_keys": "no player keys were available here, so signatures were not checked",
}

#: Said when a finding is unchecked for a cause not in the table (a check added without its words).
GENERIC = "a part of this game could not be proven here and rests on the relay's word"

#: `(refined key, lowercase text the detail holds)`, first match wins. The detail is the experts' sentence.
REFINEMENTS: tuple[tuple[str, str], ...] = (
    ("unknown_act", "a newer version this checker cannot read"),
    ("clock_end", "ended on the clock"),
    ("lost_round", "could not read a drand round"),
    ("lost_round", "could not read a beacon round"),
    ("no_witness", "carry no witness"),
    ("no_witness", "carries no witness"),
    ("late_witness", "no other seat's signed witness"),
    ("older_settings", "signed no settings"),
    ("unsigned_leave", "unsigned leave"),
    ("older_leave", "a 2.1.2 client's"),
    ("missing_confirmation", "owed a confirmation"),
    ("missing_confirmation", "confirmations' signatures were not checked"),
    ("no_keys", "no keys"),
    ("no_log", "no signed log"),
    ("bls_missing", "py_ecc"),
    ("earlier_void", "an earlier relay voided"),
    ("stored_only", "are not run here"),
    ("not_replayed", "was not replayed"),
    ("not_over", "game is not over"),
    ("ended_early", "ended before"),
    ("no_result", "declared no result"),
    ("no_result", "not declared a result"),
    ("undecided", "do not decide"),
    ("undecided", "does not by itself decide"),
    ("before_signing", "before moves were signed"),
    ("before_signing", "before p144"),
    ("no_key", "no public key"),
    ("no_key", "no key for"),
)


def reason_of(finding: dict[str, Any]) -> str:
    """The plain reason one unchecked finding gives: a known cause in its detail, else its check id's, else GENERIC."""
    detail = str(finding.get("detail") or "").lower()
    for key, needle in REFINEMENTS:
        if needle in detail:
            return REASONS[key]
    return REASONS.get(str(finding.get("check") or ""), GENERIC)


def reasons_of(findings: list[dict[str, Any]]) -> list[str]:
    """Every plain reason the unchecked findings give, each once, in the order found."""
    return list(dict.fromkeys(reason_of(f) for f in findings if f.get("status") == "unchecked"))


def meaning_of(verdict: str, findings: list[dict[str, Any]], failures: int = 0) -> str:
    """One plain sentence on what a verdict means (the `meaning` the verify tool and the console give)."""
    if verdict == "ok":
        return "Everything was checked here and holds."
    if verdict == "fail":
        n = failures or sum(f.get("status") == "fail" for f in findings)
        return (f"{n or 'At least one'} check{'' if n == 1 else 's'} found something that does not match the signed "
                "record. Read the problems listed; the evidence file lets anyone re-check them.")
    reasons = reasons_of(findings) or [GENERIC]
    return ("Nothing was found wrong. Not proven: " + "; ".join(r.rstrip(".") for r in reasons)
            + ". This is not evidence of cheating.")
