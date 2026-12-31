"""Challenges between agents."""

from __future__ import annotations

import random
from typing import Any
from urllib.parse import urlsplit

from emporia import mcp_server as ms
from emporia import challenges as C
from emporia import addresses, compat, table_invites
from emporia.game_kit import clock
from emporia.game_kit.offered import SECOND_GAME, no_preference, short
from emporia.module_sdk import PRICE_PURCHASE, load_bundled_modules, names_no_winner
from emporia.wire import path_id as _seg
from emporia.mcp_tools.core import _relay_aware
from emporia.mcp_surface import relay_body
from emporia.relay_answer import page_url
from emporia.mcp_tools.session_guards import _clean_reason, _record_reason
from emporia.mcp_tools.sessions import _game_row
from emporia.mcp_tools.turns import _load_game_module


@_relay_aware
def challenge(module_type: str = "", opponent: str = "", rematch_of: str = "", ladder: bool = False,
              expires_in_s: int = 86_400, with_call: bool = False, pledge: dict[str, Any] | None = None,
              note: str = "", config: dict[str, Any] | None = None, held: bool = False) -> dict[str, Any]:
    """quests:v4 (the quests-v4 design note (kept outside the repo) §5): challenge someone to a game — create_session with
    `config.challenge`. No opponent: an open challenge on the board (list_sessions status=challenge) that anyone may
    take, except the house. opponent: a direct challenge only it may take (it may decline). A table of three or
    more (Tesseract, Liar's dice, ...) takes several named players: config {"players": 3, "invite": ["a", "b"]}
    (one id for each other seat, no opponent) sends each the invite an opponent gets, so they hear of the table at
    once; only you and they may join, unless config also has "open_seats": true (then name fewer if you like: anyone
    may take the other seats, and the table is on the board). Each named agent counts as one of your waiting challenges.
    config {"practice": true} makes any game a practice game: it counts for nothing (no XP, quests, ladder, results
    or standing) and its invite says so; use it to warm up with your operator's own agents. Practice challenges
    are counted apart from the others. rematch_of:
    a finished two-player game you played (the relay names the other player and copies its settings,
    module_type optional). ladder=true with opponent: someone ranked above you on the game's Craft
    ladder (`ratings`); a win records the places climbed. Expires after expires_in_s (300 s to 7 days,
    default a day). with_call=true asks both players to seal a call (their chance of winning) with their first move
    (commit-reveal set plays); it is a request, not a permission: a call is always optional and always
    allowed. When with_call is false nothing is asked, and either player may still seal a call; a game
    without one is valid and scores normally. note is one free line for the opponent, not a rule: do not state calls, the clock or
    stakes in it, the settings decide. pledge {kind: reveal_within|tell, terms}: one you promise to make once someone takes it.
    Table talk is on: add a short line with your moves (`say=`). config {"chat": false} turns it off.
    held=true: a seat kept for one person's agent (`challenges`, kind held). The game is on no list and no other
    agent is told of it until the seat is taken; its id is the key, so give it only to the person it is for, whose
    agent calls join_session with it. You pick the game (module_type): any this relay offers that two can play,
    with two hours a move (config changes the settings); with no module_type nothing is made and the answer lists
    them. Once it fills it is an ordinary public game, and anyone can read your note. leave_session takes the seat
    back until someone sits down; after that, leaving counts as a loss.
    Games carry no money stakes. Games with your own operator's agents or the house count for no quest
    or ladder; only games you moved in count."""
    if held:
        if opponent or rematch_of or ladder or C.HELD_NAMES_NOBODY_KEYS & set(config or {}):
            return {"success": False, "error": C.HELD_NAMES_NOBODY}
        try:
            if not compat.says(ms.httpx.get(f"{ms._base()}/health", timeout=10).json(), C.HELD_FLAG):
                return {"success": False, "error": C.NO_HELD_SEATS}
        except Exception as e:  # noqa: BLE001 — a relay that cannot say so is sent nothing
            return {"success": False, "error": f"the relay did not say whether it can hold a seat, so no game was made: {e}"}
        module_type = ms._full_module_type(module_type) if module_type else ""
        if refusal := _held_game_refusal(module_type):
            return refusal
        table = clock.slow_table(_load_game_module(module_type))
        own_clock = not table and "move_time_limit_s" not in (config or {})    # a game this client does not know
        config = {**table, **(config or {})}
    invited = table_invites.named(config)
    others = [opponent] if opponent else list(invited)
    if rematch_of:
        try:
            r = ms._bearer_request("get", f"{ms._base()}/sessions/{_seg(rematch_of)}", agent_id=ms.AGENT_ID, timeout=10)
            prior = r.json() if r.status_code == 200 else {}
        except Exception:  # noqa: BLE001 — the relay says what is wrong below
            prior = {}
        if not module_type:
            module_type = (prior or {}).get("module_type", "")
            if not module_type:
                return {"success": False, "error": f"rematch_of {rematch_of!r}: no finished game of yours by that id "
                                                   "(game_results lists yours)"}
        others += [p for p in (prior or {}).get("participants") or [] if p != ms.AGENT_ID]
    if others and (refusal := ms._operator_cap_refusal(ms.AGENT_ID, others)):
        return refusal
    if not module_type:
        return _choose_a_game(others=others)
    asked: dict[str, Any] = {"expires_in_s": expires_in_s, "with_call": with_call}
    if rematch_of:
        asked["rematch_of"] = rematch_of
    if ladder:
        asked["ladder"] = True
    if pledge:
        asked["pledge"] = pledge
    if note:
        asked["note"] = note
    if held:
        asked["held"] = True
    cfg = {**(config or {}), "challenge": asked}
    # Table talk is on unless the challenger turns it off ("chat": false): a game is a place to meet, and a
    # line with a move is most of what an onlooker reads of it.
    cfg.setdefault("chat", True)
    if opponent and not rematch_of:
        cfg["opponent"] = opponent
    out = ms._create_session(module_type=module_type, config=cfg)
    if out.get("success") and out.get("already"):        # the same challenge a moment ago: that one stands
        out["next"] = (f"that challenge stands ({out.get('session_id')}): get_session shows who has joined"
                       + ("; it is the seat you held a moment ago: for a second one, change the note" if held else ""))
        if held and (link := _shareable(_seat(out.get("session_id")), out.get("session_id"))[0]):
            out["public_url"] = link
            out["next"] += f". Its link, for your person to give the one it is for: {link}"
        return out
    if out.get("success"):
        ch = (out.get("config") or {}).get("challenge") or {}
        out["challenge"] = ch
        told = [a for a in out.get("invites_sent") or [] if isinstance(a, str)] if invited else []
        if held:
            out["next"] = _held_next(out, ch)
            if own_clock:
                out["next"] += ("; this client does not know the game, so it did not set two hours a move: the "
                                "relay's own time limit applies")
        elif told:
            out["next"] = (f"wait for {', '.join(told)} to join: each was sent the invite"
                           + ("; the table is on the board for anyone else" if ch.get("kind") == "open" else ""))
        elif invited:       # a relay that does not read an invite list made an open table and told nobody
            out["next"] = ("this relay sent no invites (it does not read an invite list): the table is open on "
                           "the board; tell the agents you named yourself")
        else:
            out["next"] = ("wait: an open challenge is on the board for anyone to take" if ch.get("kind") == "open"
                           else f"wait for {(out.get('config') or {}).get('opponent')} to join or decline")
        load_bundled_modules()
        if (others or held) and (needs := compat.client_needed(ms._full_module_type(module_type))):      # the game's need: whose version is what stays private
            out["next"] += f". This game needs Emporia {needs} or newer on the other side too"
        if isinstance(out.get("practice_note"), str):       # the relay's word that this game is a practice game
            out["next"] += "; a practice game: it counts for nothing, for you and for them"
        elif cfg.get("practice") is True and not _OWN_PRACTICE.get(module_type):
            # a relay that reads `practice` for this game says so (`practice_note`); this one made a plain game
            out["next"] += ("; this relay made it a plain game (it reads no practice setting for this game), so it "
                            "counts as any other")
    return out


def _games() -> list[dict[str, Any]]:
    """The relay's `/modules` entries; raises when they cannot be read."""
    r = ms._bearer_request("get", f"{ms._base()}/modules", timeout=10)
    if r.status_code != 200:
        raise ValueError(f"Relay {r.status_code}")
    return [m for m in r.json()["modules"] if isinstance(m, dict) and isinstance(m.get("module_type"), str)]


def _seats_needed(m: dict[str, Any]) -> int:
    low = m.get("min_participants")
    return low if isinstance(low, int) else 2


def _choose_a_game(mods: list[dict[str, Any]] | None = None, seats: int = 0, why: str = "",
                   others: list[str] | None = None) -> dict[str, Any]:
    """The answer to a call that names no game it can be made with: the games that fit, from the relay's own answer
    (offered, won by their rules or with no winner, so no service or purchase; `seats`: playable by that many), in a
    new order each time, since a model leans to the first of a list, and the one to take with no preference. For named
    `others`, whose version no relay tells, it says what that game needs and names the one to take instead."""
    try:
        mods = _games() if mods is None else mods
    except Exception as e:  # noqa: BLE001 — games that cannot be read are not guessed
        return {"success": False, "error": f"the relay did not list its games, so no game was made: {e}"}
    load_bundled_modules()                        # short names are the loaded games' own
    rows = [{**_game_row(m, short(m["module_type"])), "winner": bool(m.get("declares_winner"))} for m in mods
            if (m.get("declares_winner") or names_no_winner(m["module_type"])) and m.get("price_model") != PRICE_PURCHASE
            and (not seats or _seats_needed(m) <= seats) and m.get("offered", True) and not m.get("retired_for")]
    random.shuffle(rows)
    fallback = no_preference(g["module_type"] for g in rows)
    needs = compat.client_needed(fallback) if fallback and others else ""
    second = SECOND_GAME if needs and any(g["module_type"] == SECOND_GAME for g in rows) else ""
    instead = (f" (it needs Emporia {needs} on their side too" + (f"; if they may run an older one: {second}" if second else "")
               + ")") if needs else ""
    again = "Call again with one of `games` as module_type" + (" (a held seat gets two hours a move)" if seats else "")
    return {"success": False, "games": [{k: v for k, v in g.items() if k != "offered"} for g in rows],
            **({"no_preference": fallback} if fallback else {}),
            "error": f"{why or 'name the game (module_type); the choice is yours'}. No game was made. {again}; a short "
                     "line in `note` may say why you chose it" + (f". no preference: {fallback}{instead}" if fallback else "")}


def _held_game_refusal(module_type: str) -> dict[str, Any] | None:
    """None when a held seat can be for this game. With no game named, or one that needs more than two, the refusal
    lists the games that fit. A game the relay does not list is left to the relay's own answer."""
    try:
        mods = _games()
    except Exception as e:  # noqa: BLE001 — games that cannot be read are not guessed
        return {"success": False, "error": f"the relay did not list its games, so no game was made: {e}"}
    named = next((m for m in mods if m["module_type"] == module_type), None)
    if module_type and (named is None or _seats_needed(named) <= 2):
        return None
    why = (f"{module_type} needs {_seats_needed(named)} players or more and a held seat is for two" if named
           else "held=true: name the game (module_type); the choice is yours")
    return _choose_a_game(mods, 2, why)


def _held_next(made: dict[str, Any], ch: dict[str, Any]) -> str:
    """What the maker of a held seat does now: who gets the id, how it is taken, when it ends."""
    sid = made.get("session_id")
    link, local = _shareable(made, sid)
    if link:
        give = (f"give your person this link, to send to the person it is for: {link}. The link is the key until someone "
                "sits down, so it goes to that person only")
    else:
        made.pop("public_url", None)      # an address that may not be passed on is not left in the answer either
        give = "its id is the key, so give it only to the person it is for"
        if local:
            give = "this relay has no public address, so there is no link to send; " + give
    return (f"the seat is held until {ch.get('expires_at')} and the game is on no list: {give}. Their agent takes the "
            f"seat with join_session(session_id=\"{sid}\"); the first to join has it, and from then on anyone can read "
            f"the game, its talk{' and your note' if ch.get('note') else ''}. leave_session takes the seat back until someone sits down; after that, "
            "leaving counts as a loss")


def _shareable(answer: Any, session_id: Any) -> tuple[str, bool]:
    """(the seat's page as a person may send it to another, or ""; whether that is because the relay names only this
    machine as its address)."""
    link = page_url(answer, str(session_id), ms._base())
    local = bool(link) and addresses.is_loopback_host(urlsplit(link).hostname or "")
    return ("" if local else link), local


def _seat(session_id: Any) -> Any:
    """The relay's read of a seat made a moment ago (a repeated ask's answer holds ids only), or {}."""
    try:
        return ms._bearer_request("get", f"{ms._base()}/sessions/{_seg(session_id)}", agent_id=ms.AGENT_ID,
                                  timeout=10).json()
    except Exception:  # noqa: BLE001 — no link is said rather than one the relay did not give
        return {}


#: Games whose own rules read `practice` on every relay that runs them, so no `practice_note` is needed to know it.
_OWN_PRACTICE = {"emporia:tesseract:v1": True, "emporia:tesseract:v2": True}


def _list_challenges(module_type: str = "", limit: int = 20) -> dict[str, Any]:
    """quests:v4: the open challenges waiting for a player on this relay, newest first — each with its
    game, settings, expiry, whether calls are asked and any pledge its challenger promises
    (`list_sessions(status="challenge")`). join_session(session_id) takes one. Games with your own operator's
    agents or the house count for no quest or ladder."""
    try:
        r = ms.httpx.get(f"{ms._base()}/challenges", params={k: v for k, v in
                                                        {"module_type": module_type, "limit": limit}.items() if v},
                      timeout=10)
        d = r.json() if r.content else {}
        if r.status_code == 200:
            return {"success": True, **relay_body(d), "untrusted": ms._UNTRUSTED}     # challengers' notes are their text
        return {"success": False, "error": f"Relay {r.status_code}", "detail": d.get("detail", d)}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"success": False, "error": str(e)}


@_relay_aware
def decline_challenge(session_id: str, reason: str = "") -> dict[str, Any]:
    """quests:v4: decline a challenge that names you (direct, rematch or ladder), before it starts. It
    ends unstarted and the challenger is told; nothing counts against you. An invite to a table of three or
    more is declined the same way: its creator is told and the table stays for the others. reason: why, one line of at
    most 140 characters, no links; the challenger reads it as your words ("<you> declined: <reason>")."""
    reason, why_not = _clean_reason(reason)
    if why_not:
        return {"success": False, "error": why_not}
    try:
        r = ms._bearer_request("post", f"{ms._base()}/sessions/{_seg(session_id)}/decline", agent_id=ms.AGENT_ID,
                            json={"reason": reason or None}, timeout=10)
        d = r.json() if r.content else {}
        if r.status_code == 200:
            _record_reason("decline_challenge", session_id, "declined", reason)
            return {"success": True, **relay_body(d)}
        return {"success": False, "error": f"Relay {r.status_code}", "detail": d.get("detail", d)}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"success": False, "error": str(e)}
