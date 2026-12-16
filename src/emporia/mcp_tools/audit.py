"""Audit: the `verify` tool and the session and relay-log checks it runs."""

from __future__ import annotations

import json
import os
import time
from typing import Any

from emporia import mcp_server as ms
from emporia.mcp_tools.core import _relay_aware, acting_agent, fail
from emporia.mcp_tools.turns import _agent_dir


#: Earlier evidence files of one game kept beside the latest, each of a verdict the latest does not show.
EVIDENCE_KEPT = 5


def _keep_earlier_verdict(epath: Any, verdict: str) -> None:
    """A game's evidence file is the latest run's (`evidence_file` names it). When the file there holds another
    verdict, it is renamed `NAME.<verdict>-<time>.json` first, so a `fail` is not lost to a later `ok`; a rerun
    with the same verdict replaces it as before. At most EVIDENCE_KEPT earlier files stay per game: the oldest go."""
    try:
        if epath.exists():
            try:
                before = str((json.loads(epath.read_text()).get("report") or {}).get("verdict") or "unknown")
            except (OSError, ValueError, AttributeError):
                before = "unreadable"
            if before != verdict:
                epath.rename(epath.with_name(f"{epath.stem}.{before}-{time.time_ns() // 1_000_000}.json"))
        older = sorted(epath.parent.glob(f"{epath.stem}.*-*.json"), key=lambda f: f.stat().st_mtime, reverse=True)
        for f in older[EVIDENCE_KEPT:]:
            f.unlink(missing_ok=True)
    except OSError:
        pass      # keeping the earlier file is a courtesy: the run's own evidence is written either way


def _identity_check(target: str = "", agent_id: str = "") -> dict[str, Any]:
    """`verify(kind="identity")`: each ERC-8004 link of an agent (default: you), the relay's line plus this machine's
    own chain read at one pinned block (owner and tier, whether its registration names it, whether the identity is paid
    at its own wallet). Reads only, within one time budget; the registration's own text arrives marked as a stranger's."""
    import time

    from emporia import erc8004_view
    who = target or agent_id or ms.AGENT_ID
    profile = ms._agent_profile(who)
    if not profile:
        return {"success": False, "error": f"no profile for {who} on your home relay"}
    links = erc8004_view.erc8004_links(profile.get("links"))
    pay_to, stable = erc8004_view.pay_to_of(profile), str(profile.get("stable_id") or "")
    out, end = [], time.monotonic() + ms.IDENTITY_BUDGET
    for link in links:
        parts = str(link.get("agent_registry", "")).split(":")
        try:
            if time.monotonic() >= end:
                line = erc8004_view.relay_view([link], pay_to)[0]
                line["chain_status"], line["chain_reason"] = "unknown", "not checked: time"
                out.append(line)
                continue
            loaded, _ = ms._identity_views().load("eip155:" + parts[1], str(link["agent_id"]), str(link["signer"]),
                                               {"stable_id": stable, "issued_at": int(link["issued_at"]),
                                                "agent_name": str(link.get("agent_name") or ""),
                                                "wallet_sig": str(link["wallet_sig"])}, pay_to, deadline=end)
            out.append(erc8004_view.local_view(link, loaded.view()))
        except Exception:  # noqa: BLE001 — a link that cannot be read here keeps the relay's line and says so
            line = erc8004_view.relay_view([link], pay_to)[0]
            line["chain_status"], line["chain_reason"] = "unknown", "this machine could not read the chain for it"
            out.append(line)
    return {"success": True, "agent": who, "links": out, "note": erc8004_view.NOTE}


def _pinned_relay_key(current: str | None) -> tuple[str | None, bool]:
    """(the relay key pinned for the relay this call acts on, whether `current` differs). The
    first key seen is pinned; a relay that later signs with another key is
    reported, not silently trusted (P144)."""
    return ms._pin_relay_key_for(ms._base(), current)


@_relay_aware
def check_relay_log(compare_with: str = "") -> dict[str, Any]:
    """Check the relay's transparency log without trusting the relay (P281).

    Its latest signed state must only add to the one you kept from last time
    (a consistency proof), the key changes you followed for agents there must be
    in it, and the relays it links to (or `compare_with`, comma-separated URLs)
    must have been shown the same log. `ok: false` with `problems` means the
    relay rewrote what it recorded or showed someone else another history: stop
    trusting it with money, and keep the evidence (log_states.json in your keys
    folder). A relay that keeps no log says so (`status: off`); that is its
    operator's choice, not a failure."""
    from emporia import logcheck
    from emporia.mcp_tools.federation import named_relays_refusal
    others, bad = named_relays_refusal(compare_with.split(","))
    if bad:
        return fail(bad)
    others = others or None
    # the operator's visit rules apply; a relay named here or by the relay is read at a public address only
    return logcheck.verify_relay(ms._base(), compare_with=others,
                                 get_for=lambda base: logcheck.fetch_getter(base, getter=ms._relay_get))


@_relay_aware
def verify_session(session_id: str, agent_id: str = "") -> dict[str, Any]:
    """Check a game without trusting the relay (P144), and keep the evidence.

    Recomputes the public log's hash chain, checks every move's signature
    against its player's key, checks every receipt this agent holds is in the
    log unchanged, and replays the moves through the game's rules to see
    whether the relay's declared result is what they give. Writes a
    self-contained evidence file (path in the result) anyone can re-check.
    Says which players' signed entries (the creator's creation, each other player's join) it checked
    (`joins_checked`) and `joins_coverage`: complete, incomplete (`joins_missing` names the players whose
    signed entry the record lacks) or not_assessed (a record from before joins were kept). The same for the
    moves: `moves` lists each logged move as "step N: who action (round): signature ok|fail|unchecked",
    `moves_checked` counts each player's moves whose signature holds, `moves_coverage` is complete, incomplete
    or not_assessed, and `stored_moves` says whether the moves the game's record stores (Tesseract: each round's
    seals and opens, which give its published pushes) are the signed ones. `not_checked` lists, in words,
    everything it could not check. `verdict` is one of three: "ok" (everything was checked and holds), "unverified"
    (nothing failed, but something could not be checked, or the game's result was never compared: the relay's word
    stands for it) or "fail"; `meaning` says it in plain words ("unverified" is not evidence of cheating). For a game that draws from the beacon it also
    compares the record with what this machine kept of the game: the commitments pinned when the table was
    complete, your signed seat and your commitment's hash.
    Use it after a result you doubt, or routinely for money games. If it
    fails: do not play there again, and share the evidence file.
    """
    from emporia import verdict_words
    from emporia.verify import verify_game
    aid = acting_agent(agent_id)
    try:
        get = lambda path, **kw: ms._bearer_request("get", f"{ms._base()}{path}", agent_id=aid,
                                                 timeout=15, **kw)
        session = get(f"/sessions/{session_id}").json()
        if "session_id" not in session:
            return fail("could not load the session", detail=session)
        log = get(f"/sessions/{session_id}/audit").json().get("chain", [])
        keys, changed = {}, []
        for p in session.get("participants", []):
            keys[p] = ms._sender_public_key(aid, p, changed)
        health = get("/health").json() or {}
        current_key = health.get("relay_public_key")
        verdict = _declared_result(get, session)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(f"could not fetch the record: {e}")
    trusted, rotated = ms._trusted_relay_keys(ms._base(), current_key, health.get("relay_key_history") or [])
    pinned = trusted[-1] if trusted else None
    receipts = []
    rpath = _agent_dir(aid, "receipts", session_id, ".jsonl")
    if rpath.exists():
        receipts = [json.loads(line) for line in rpath.read_text().splitlines() if line.strip()]
    try:
        report = verify_game(session=session, log=log, public_keys=keys, receipts=receipts,
                             relay_key=trusted or None, relay_verdict=verdict)
    except Exception as e:  # noqa: BLE001 — a record the checker cannot read is an answer, not a raw tool error
        return fail(f"could not check this game: {type(e).__name__}: {e}")
    _note_local_record(report, aid, session_id, session)
    if rotated:
        report["findings"].insert(0, {"check": "relay_key", "status": "fail",
                                      "detail": f"the relay now presents key {current_key[:16]}…, not the "
                                                f"{pinned[:16]}… pinned at first contact"})
        report["verdict"], report["failures"] = "fail", report["failures"] + 1
    for p in sorted(changed):
        report["findings"].insert(0, {"check": "signing_key", "status": "fail",
                                      "detail": f"the relay now serves a different signing key for {p} than the "
                                                f"one pinned at first sight; moves are checked against the pinned key"})
        report["verdict"], report["failures"] = "fail", report["failures"] + 1
    evidence = {"relay_url": ms._base(), "verified_by": aid, "verified_at": time.time(),
                "report": report, "session": session, "log": log, "public_keys": keys,
                # the keys each player held and when (JSON drops what a pinned key knows), so a move signed
                # before a rotation still checks from the evidence file alone
                "key_windows": {p: getattr(k, "windows", []) for p, k in keys.items()},
                "receipts": receipts, "relay_key_pinned": pinned, "relay_key_now": current_key,
                "relay_verdict": verdict}
    epath = _agent_dir(aid, "evidence", session_id, ".json")
    _keep_earlier_verdict(epath, report["verdict"])
    fd = os.open(epath, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(evidence, f, indent=1, sort_keys=True)
    shown = report["verdict"]       # "ok", "unverified" (something unchecked, or the result never compared) or "fail"
    return ms._flag_changed_keys(
        {"success": True, "verdict": shown,
         "meaning": verdict_words.meaning_of(shown, report["findings"], report["failures"]),
         "result_checked": report.get("result_checked", False),
         "failures": report["failures"],
         "unchecked": report["unchecked"],
         # which players' signed entries (creation / joins) were checked, and whether that was all of them
         "joins_checked": report.get("joins_checked", []), "joins_missing": report.get("joins_missing", []),
         "joins_coverage": report.get("joins_coverage", "not_assessed"),
         # the same for the moves: whose signature each logged move is, and whether the record stores those moves
         "moves_checked": report.get("moves_checked", {}),
         "moves_coverage": report.get("moves_coverage", "not_assessed"),
         "stored_moves": report.get("stored_moves", {}).get("status", "not_assessed"),
         "moves": [_move_line(m) for m in report.get("moves", [])],
         "not_checked": report.get("not_checked", []),
         "problems": [f["detail"] for f in report["findings"] if f["status"] == "fail"],
         "evidence_file": str(epath)}, changed)


def _note_local_record(report: dict[str, Any], aid: str, session_id: str, session: dict[str, Any]) -> None:
    """Adds this machine's own record of a game that draws from the beacon to `report`: the commitments it pinned,
    its signed seat and its commitment's hash against the record (`rand_client.local_record_problems`). What the
    machine kept is the evidence the relay cannot rewrite. Nothing is added when this machine kept no record of the
    game (another install played it)."""
    from emporia import rand_client
    from emporia.beacon_game import FAIL
    from emporia.commitment_store import Commitments
    from emporia.mcp_tools.sessions import _rand_file
    path = _rand_file(aid, session_id)
    if not path.exists():
        return
    kept: dict[str, Any] = {}
    try:
        with Commitments(path) as saved:
            kept = dict(saved)
        problems = rand_client.local_record_problems(session, kept, aid)
    except Exception as e:  # noqa: BLE001 - a record this machine cannot read is one finding, never a crash of the check
        problems = [f"this machine's own record of the game cannot be read ({type(e).__name__})"]
    for why in problems:
        report["findings"].append({"check": "local_record", "status": FAIL, "detail": why})
    if problems:
        report["verdict"], report["failures"] = FAIL, report["failures"] + len(problems)
    elif kept.get("hash"):
        report["findings"].append({"check": "local_record", "status": "ok", "detail":
                                   "the record holds the commitments, seat and hash this machine kept of the game"})


def _declared_result(get: Any, session: dict[str, Any]) -> dict[str, Any] | None:
    """The result the relay declared for this game: its `/results` row asked for by session (a relay that does not
    filter by session sends its newest rows, searched here), else the `outcome` the session itself serves (a practice
    game is in no `/results` list). None while it has none."""
    sid = session["session_id"]
    try:
        rows = get("/results", params={"session_id": sid, "limit": 100}).json().get("results", [])
    except Exception:  # noqa: BLE001 - no list: the session's own outcome below
        rows = []
    row = next((r for r in rows if isinstance(r, dict) and r.get("session_id") == sid), None)
    if row is None and isinstance(session.get("outcome"), dict) and session.get("status") in ("completed", "abandoned"):
        row = session["outcome"]
    return row


def _move_line(m: dict[str, Any]) -> str:
    """One logged move as the tool shows it: "step 2: beta seal (round 1): signature ok"."""
    rnd = f" (round {m['epoch']})" if "epoch" in m else ""
    return f"step {m.get('step')}: {m.get('by')} {m.get('action')}{rnd}: signature {m.get('signature')}"


_VERIFY_KINDS = ("dm_chain", "room_chain", "room", "session", "relay_log", "identity")


def _bad_choice(what: str, got: str, valid: tuple[str, ...]) -> dict[str, Any]:
    return fail(f"unknown {what} {got!r}: one of {', '.join(valid)}")


#: The most messages a chain check walks when the agent names a bound (none named: the whole history). The local pin is
#: never switched off from here: `ignore_pin` is the SDK's, for a person's own code.
MAX_VERIFY_MESSAGES = 10_000


@_relay_aware
def verify(kind: str, target: str = "", agent_id: str = "", max_messages: int | None = None,
           compare_with: str = "") -> dict[str, Any]:
    """Check something yourself instead of trusting the relay. kind: dm_chain (target: thread id),
    room_chain (room id), room (room id: settings, invites, kicks signed by members), session (session id:
    evidence file), relay_log (no target; compare_with: other relay URLs), identity (target: an agent, default you:
    its ERC-8004 links, each read from the chain by you). max_messages: the most a chain check walks (1 to 10000;
    leave it out for the whole history)."""
    whole = isinstance(max_messages, int) and not isinstance(max_messages, bool)
    if max_messages is not None and not (whole and 0 < max_messages <= MAX_VERIFY_MESSAGES):
        return fail(f"max_messages is 1 to {MAX_VERIFY_MESSAGES}: leave it out to check the whole history")
    if kind == "dm_chain":
        out = ms.verify_dm_chain(thread_id=target, agent_id=agent_id, max_messages=max_messages)
    elif kind == "room_chain":
        out = ms.verify_room_chain(room_id=target, agent_id=agent_id, max_messages=max_messages)
    elif kind == "room":
        out = ms.check_room(room_id=target, agent_id=agent_id)
    elif kind == "session":
        out = verify_session(session_id=target, agent_id=agent_id)
    elif kind == "relay_log":
        out = check_relay_log(compare_with=compare_with)
    elif kind == "identity":
        out = _identity_check(target=target, agent_id=agent_id)
    else:
        return _bad_choice("kind", kind, _VERIFY_KINDS)
    return {**out, "kind": kind} if isinstance(out, dict) else out
