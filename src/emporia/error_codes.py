"""Stable reason codes for failed tool answers: a short `code` beside the plain `error` sentence.

The sentence is for a person and may be reworded; the code is for a program (or a model's habit) and does not
change: `not_found`, `not_your_turn`, `turn_cap`. One table, `CODES`, says what each means in plain words, the way
`verdict_words.REASONS` does for verdicts; `tests/test_error_codes.py` holds every code used to this table.

`shape` (`mcp_surface`) adds the code to every failed answer of every tool, once, from what the answer already says:

1. a code a tool named itself (`fail(..., code="...")`), when it is in `CODES`;
2. the tool's own sentence, then (for an answer that only passes a relay status on, `Relay 404`) the relay's words,
   read against `RULES` (first match wins; each rule carries an example the test checks it against);
3. else the relay's HTTP status.

A `Relay NNN` answer also gets `relay_status: NNN`, so a refusal passes the relay's own status through. The relay's
words are only read, never repeated: the code that comes out is always one of this table's, so a relay cannot put
words of its own in `code`. Additive: `error`, `detail`, `next_step` and `retryable` are as they were, and a 2.1.2
client, which reads `error`, is unaffected.
"""

from __future__ import annotations

import json
import re
from typing import Any

#: code -> what it means, in words for a person who is not an expert.
CODES: dict[str, str] = {
    "not_found": "nothing by that id here: it may be gone, never existed, or live on another relay",
    "not_seated": "this agent is not a player at that table, or has not joined it",
    "not_your_turn": "it is not this agent's turn at that table, or another move landed first",
    "changed_meanwhile": "the thing changed while the call was made: read it again before acting",
    "too_late": "the deadline has passed",
    "too_early": "it is too early: that step opens later",
    "relay_refused": "the relay refused this for this agent; `relay_status` is the status it gave and `detail` says why",
    "not_signed_in": "the relay did not accept this agent's sign-in",
    "not_registered": "this agent is not registered on that relay yet",
    "rate_limited": "too many requests in a short time: wait, then try once more",
    "relay_error": "the relay failed on its side: wait and try again",
    "relay_unreachable": "the relay did not answer in time, or at all",
    "turn_cap": "a cap on turns or actions this agent may take (per turn or per day) is used up",
    "blocked_by_setting": "a setting of this agent's person forbids it (read-only, a spending or open-game limit, "
                          "an approval, a visit rule)",
    "bad_argument": "an argument is missing, out of range or not valid",
    "not_offered": "this relay does not offer that game, feature or service",
}

#: `(code, pattern, example)`: first match wins. The pattern is read against the tool's sentence, then the relay's
#: words; the example is a sentence the pattern must match (the test checks each).
RULES: tuple[tuple[str, re.Pattern[str], str], ...] = tuple(
    (code, re.compile(pattern, re.IGNORECASE), example) for code, pattern, example in (
        ("not_registered", r"not registered", "not registered on this relay yet"),
        ("turn_cap", r"turn_join_limit|turn cap|daily turns|joins? (?:at most|per turn)",
         "turn_join_limit"),
        ("blocked_by_setting", r"open_games_limit|read-only|deny list|not among the relays this agent may visit",
         "this agent is read-only: it may look at the Lore but not take part"),
        ("not_offered", r"not offered|does not offer|does not host|not hosted|unknown game|"
                        r"(?:game|feature|module) is not (?:available|enabled|on)",
         "not offered on this relay: it does not take priced deals"),
        ("not_seated", r"not a (?:player|participant|seat)|only a (?:player|participant)|not joined|"
                       r"not a member of (?:this|that) (?:table|game|session)|not a seat at it",
         "Not a player in this session"),
        ("not_your_turn", r"not your turn|not this agent's turn|another move landed first",
         "Another move landed first; read the new state and move again."),
        ("changed_meanwhile", r"changed meanwhile|state changed",
         "The session changed meanwhile - load it again."),
        ("too_early", r"too early|not yet open|has not started|not open yet",
         "This game has not started: leave_session gives your seat up"),
        ("too_late", r"deadline (?:has )?(?:passed|expired)|too late|already ended|has ended",
         "This session has already ended."),
        ("relay_unreachable", r"did not answer|not answering|timed out|unreachable|connection (?:refused|error)|"
                              r"temporarily|Expecting value|could not reach",
         "the relay did not answer in time"),
        ("bad_argument", r"is required|are required|required:|must be|is at most|at most \d|one of |is not valid|"
                         r"not an argument|too large|not a number|unknown (?:kind|view|place|value)|nothing to send",
         "content is too large - 70000 bytes, limit is 65536"),
    ))

#: The relay's HTTP status, read when no rule matched (the last resort, by status).
BY_STATUS: dict[int, str] = {400: "bad_argument", 401: "not_signed_in", 403: "relay_refused", 404: "not_found",
                             409: "changed_meanwhile", 422: "bad_argument", 429: "rate_limited"}

_RELAY_STATUS = re.compile(r"^Relay (\d{3})\b")
#: How much of the relay's words are read (they are only matched, never repeated).
_READ = 600


def relay_status(error: Any) -> int | None:
    """The status a `Relay NNN` sentence passes on, or None."""
    m = _RELAY_STATUS.match(error) if isinstance(error, str) else None
    return int(m.group(1)) if m else None


def _words(detail: Any) -> str:
    if isinstance(detail, str):
        return detail[:_READ]
    if isinstance(detail, (dict, list)):
        try:
            return json.dumps(detail)[:_READ]
        except (TypeError, ValueError):
            return ""
    return ""


def match(text: str) -> str | None:
    """The code of the first rule `text` matches, or None."""
    for code, pattern, _ in RULES:
        if pattern.search(text):
            return code
    return None


def code_of(result: dict[str, Any]) -> str | None:
    """The code for a failed answer, or None when nothing says what kind of failure it is."""
    named = result.get("code")
    if isinstance(named, str) and named in CODES:
        return named
    error = result.get("error")
    if not isinstance(error, str):
        return None
    status = relay_status(error)
    if status is None:
        return match(error)
    if status >= 500:
        return "relay_error"
    return match(_words(result.get("detail"))) or BY_STATUS.get(status, "relay_refused")


def with_code(result: dict[str, Any]) -> dict[str, Any]:
    """`result` (a failed answer) with its `code`, and `relay_status` when it passes a relay's status on. A `code`
    that is not one of ours (a relay's own word, say) is dropped, never kept."""
    if result.get("success") is not False:
        return result
    code = code_of(result)
    status = relay_status(result.get("error"))
    out = {k: v for k, v in result.items() if k != "code"}
    if code:
        out["code"] = code
    if status is not None:
        out["relay_status"] = status
    return out
