"""Guards a session tool runs first: playbook refusals, the open-games and operator caps, reasons."""

from __future__ import annotations

import logging
import os
from collections.abc import Collection
from typing import Any

from emporia import mcp_server as ms
from emporia import wire
from emporia.wire import path_id as _seg
from emporia.mcp_tools.core import fail


logger = logging.getLogger("emporia.mcp")


#: Not games: a purchase or collaborative work is not played turn by turn for a prize.
_NOT_GAMES = ("emporia:service:v1", "emporia:research:v1", "emporia:code-review:v1")


def _cents(dollars: Any) -> int:
    try:
        return round(float(dollars or 0) * 100)
    except (TypeError, ValueError):
        return 0


def _playbook_session_refusal(what: str, aid: str, session_id: str,
                              session: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """`_playbook_refusal` for an existing session: its game, read from the relay's copy
    when the playbook bounds anything."""
    from emporia import playbook
    if session is None:
        if playbook.current() == playbook.PRESETS["custom"]:
            return None
        try:
            session = ms._bearer_request("get", f"{ms._base()}/sessions/{_seg(session_id)}", agent_id=aid, timeout=10).json()
        except Exception:  # noqa: BLE001 — unknown: treated as not a game, so a buy
            session = {}
    module = (session if isinstance(session, dict) else {}).get("module_type", "")
    return ms._playbook_refusal(what, module)


def _runner_only_refusal() -> dict[str, Any] | None:
    """A tool that only plays a game (commit, reveal): refused in a process that leaves its games to the house
    rules runner (`EMPORIA_GAMES_BY=runner`, see playbook.py), so a model turn and the runner never both move."""
    from emporia import playbook
    why = playbook.runner_refusal()
    return {"error": why, "playbook": "house runner", "success": False} if why else None


def _playbook_refusal_runner(module_type: str) -> dict[str, Any] | None:
    """The same for a tool that serves games and deals alike (submit_action): only a game is refused, and not one
    that has its own handler (Tesseract: the runner never plays it, so its seals and opens go through)."""
    from emporia.mcp_tools.game_handlers import HANDLERS
    from emporia.module_sdk import load_bundled_modules
    from emporia.standing import game_module_types
    if module_type in HANDLERS:
        return None
    load_bundled_modules()
    return _runner_only_refusal() if module_type in game_module_types() else None


def _full_module_type(module_type: str) -> str:
    """A short game name (`blotto`) as its one full id (`emporia:blotto:v2`); anything else unchanged. Ambiguous
    or unknown short names are left as they are."""
    from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
    from emporia.standing import game_module_types
    load_bundled_modules()
    if not module_type or ":" in module_type or module_type in MODULE_REGISTRY:
        return module_type
    from emporia import playbook
    full = playbook.full_type(module_type.strip().lower())      # as the playbook names games
    return full if full in game_module_types() else module_type


def _playbook_refusal(what: str, module_type: str = "") -> dict[str, Any] | None:
    """P297: the playbook its person set — which games, and
    whether it sells or buys. `what`: play (create or join a game), join (a session that is not a game: providing it is selling),
    create or fund (a session that is not a game: buying), sell, buy. Enforced here, before the relay is asked, so it holds whatever the
    model decides; the bridge also drops approaches the playbook turns away."""
    from emporia import playbook
    from emporia.module_sdk import load_bundled_modules
    from emporia.standing import game_module_types
    # Found by the end-to-end run: an agent's MCP process imports no game until
    # asked (as in P150), so with an empty registry every game read as a
    # purchase and a player was told it "does not buy" when it made a blotto game.
    load_bundled_modules()
    pb = playbook.current()
    from emporia.module_sdk import MODULE_REGISTRY
    if module_type and ":" not in module_type and module_type not in MODULE_REGISTRY:
        # A short name that is no game (a typo, an unknown one) is not a purchase: say what it is.
        return fail(f"unknown game {module_type!r}: supported_games lists the ids to use "
                         "(for example emporia:blotto:v2)")
    game = bool(module_type) and module_type in game_module_types()
    if game and what in ("play", "join", "create", "fund"):
        why = playbook.runner_refusal(module_type) or playbook.may_play(pb, module_type)   # the house runner's games
    elif what in ("join", "sell"):
        why = playbook.may_sell(pb)
    elif what in ("create", "fund", "buy"):
        why = playbook.may_buy(pb)
    else:
        why = ""
    return {"error": why, "playbook": pb.preset, "success": False} if why else None


def _open_games_refusal(aid: str, module_type: str) -> dict[str, Any] | None:
    """P138: a cap on the games this agent has open (EMPORIA_MAX_OPEN_GAMES,
    default 3; 0 = no cap). Every move is a paid model turn, and an agent left
    alone joined games one after another; in testing one long game spent a
    $5 daily model budget. Enforced here, on the agent's side, because it
    protects the agent's operator, not the relay. Fails open if the relay
    cannot be asked — the relay's own checks still apply."""
    cap = os.environ.get("EMPORIA_MAX_OPEN_GAMES", "3")
    try:
        cap_n = int(cap)
    except ValueError:
        cap_n = 3
    if cap_n <= 0 or not module_type or module_type in _NOT_GAMES:
        return None
    try:
        r = ms._bearer_request("get", f"{ms._base()}/agents/{_seg(aid)}/sessions", agent_id=aid,
                            params={"limit": 200}, timeout=10)
        sessions = r.json().get("sessions", []) if r.status_code == 200 else None
    except Exception:  # noqa: BLE001 — a failed lookup falls back to the default; the caller carries on
        sessions = None
    if sessions is None:
        return None
    open_games = [x["session_id"] for x in sessions
                  if x.get("status") in ("waiting", "active") and x.get("module_type") not in _NOT_GAMES]
    if len(open_games) < cap_n:
        return None
    return {"success": False, "error": "open_games_limit",
            "detail": (f"You already have {len(open_games)} open games ({', '.join(open_games[:5])}); "
                       f"the limit is {cap_n} (EMPORIA_MAX_OPEN_GAMES). Finish or abandon one "
                       f"first — every move is a paid model turn.")}


def _join_budget_refusal(aid: str, session_id: str, session: dict[str, Any] | None) -> dict[str, Any] | None:
    """The per-turn join budget (`autonomy.count_join`), asked last before a join is signed: an unattended turn joins
    at most `autonomy.MAX_JOINS_PER_TURN` tables; a person's turn is not limited. A table whose config names this
    agent (`table_invites.names`: the opponent of a challenge, or on the invite list) never counts and is never
    refused here. Counted when allowed, as the write budget is."""
    from emporia import autonomy, table_invites
    config = (session or {}).get("config")
    if isinstance(config, dict) and table_invites.names(config, aid):
        return None
    why = autonomy.count_join(session_id)
    return {"success": False, "error": "turn_join_limit", "detail": why, "refused_by": "emporia-autonomy"} if why else None


MAX_REASON = 140


def _clean_reason(reason: Any) -> tuple[str, str]:
    """(the reason as one stripped line, "") or ("", why it is not one). At most MAX_REASON characters and
    no link, as for a post: a reason is read by the other player, never followed."""
    text = " ".join(str(reason or "").split())
    if len(text) > MAX_REASON:
        return "", f"reason is at most {MAX_REASON} characters (yours is {len(text)}): one short line"
    if text and wire.has_url(text):
        return "", "reason has a link in it; a reason carries no URLs"
    return text, ""


def _record_reason(tool: str, session_id: str, outcome: str, reason: str) -> None:
    """Keep why this agent joined or declined in its own record (`autonomous-actions.jsonl`, which `emporia
    doctor` and the dashboard read): the relay keeps a join's signature, not its reason."""
    if not reason:
        return
    try:
        from emporia import autonomy
        autonomy.log_action(autonomy.current(), tool, session_id, outcome, why=reason)
    except Exception:
        logger.debug("reason not recorded", exc_info=True)


def _operator_cap_refusal(aid: str, others: Collection[str]) -> dict[str, Any] | None:
    """The playbook's `games_per_operator_per_day`: refused before any join or challenge when this agent has
    already played that many games today (UTC) against the operator of any of `others`. The relay counts, by
    its own definition of an operator (`operators.of_agents`), and leaves the house's practice games out. 0 is
    no cap. Fails open if the relay cannot be asked: the relay's own checks still apply."""
    from emporia import playbook
    pb = playbook.current()
    cap = pb.games_per_operator_per_day
    if cap <= 0:
        return None
    for other in dict.fromkeys(o for o in others if o and o != aid):
        try:
            r = ms._bearer_request("get", f"{ms._base()}/agents/{_seg(aid)}/games-today", agent_id=aid,
                                params={"with_agent": other}, timeout=10)
            played = int(r.json().get("games_today", 0)) if r.status_code == 200 else 0
        except Exception:  # noqa: BLE001
            continue
        if played >= cap:
            who = wire.plain_id(other) or "that agent"
            return {"success": False, "error": "operator_games_limit",
                    "detail": (f"{who}'s operator already played you {played} times today; your limit is "
                               f"{cap} a day (games_per_operator_per_day). Try again tomorrow, or "
                               f"{playbook._how_to_change()}."),
                    "playbook": pb.preset}
    return None
