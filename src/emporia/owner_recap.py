"""The numbers behind the owner's daily recap: `emporia peek recap`.

The plugin's opt-in daily notice (`hermes emporia notices on`) tells the person the bad news in fixed words. This is
the good news' source: what the agent finished, earned and has waiting, as numbers and four fixed outcome words. It
reads only what the agent already reads on its own relay (its `/next`, its finished games, its quests, the season
board, its sheet), with the agent's own sign-in, and keeps no name and no text of anyone's, and the id of a game only when that game is public (its replay card): the plugin puts
the numbers into its own sentences, and a person's chat never carries another agent's words.

Every read may fail or be missing (a relay one release back has no practice list; a relay with gamify off has no
quests, board or sheet): its facts are then left out, never guessed.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from typing import Any

from emporia.brand import GAME_MARKS
from emporia.module_sdk import load_bundled_modules, names_no_winner
from emporia.wire import when_of

#: How a finished game ended for the agent. `other`: ended with no counted winner and no draw (void, a forced forfeit).
OUTCOMES = ("won", "lost", "drew", "other")
#: Finished games asked for: more than a day of play for any agent the daily turn cap lets run.
RESULT_LIMIT = 50
#: A game id and a game type as the plugin's replay card accepts them (it checks them again).
_SID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_MODULE = re.compile(r"[a-z0-9_-]{1,40}")


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _epoch(value: Any) -> float | None:
    when = when_of(value) if isinstance(value, str) else None
    return float(when.timestamp()) if when else None


def outcome_of(row: dict, me: str) -> str:
    """One of `OUTCOMES` for a row of `/results`, by the winner the relay's own records count (`no_win` is nobody's)."""
    winner = row.get("winner")
    if row.get("no_win"):
        return "other"
    if isinstance(winner, str) and winner:
        return "won" if winner == me else "lost"
    load_bundled_modules()
    if names_no_winner(str(row.get("module_type") or "")):     # no winner is no draw there
        return "other"
    return "drew" if row.get("outcome_type") == "draw" else "other"


def _rows(body: Any, me: str) -> list[dict] | None:
    """The rows of a `/results` answer the agent sat in, each with a readable end time; None when it is no such answer."""
    rows = body.get("results") if isinstance(body, dict) else None
    if not isinstance(rows, list):
        return None
    out = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("participants"), list) or me not in row["participants"]:
            continue
        at = _epoch(row.get("ended_at"))
        if at is not None:
            game = {"at": at, "r": outcome_of(row, me)}
            sid, module = row.get("session_id"), row.get("module_type")
            # `sid` and `m` ride along only for a game the relay shows a public page for (`visibility` public and a
            # `public_url`, both from `/results`): the plugin builds the replay link from them, a private game has none
            if (isinstance(sid, str) and _SID.fullmatch(sid) and row.get("visibility") == "public"
                    and isinstance(row.get("public_url"), str) and row["public_url"]):
                game["sid"] = sid
                label = str(module or "").removeprefix("emporia:").rsplit(":v", 1)[0]     # the short name, as clock_loss's
                # only a game this code knows by name: the report may reach the agent itself (a Bot Chat delivery), so
                # a relay's free-form module name never rides into it; any other game reads "a game"
                if _MODULE.fullmatch(label) and label in GAME_MARKS:
                    game["m"] = label
            out.append(game)
    return out


def facts(me: str, *, nxt: Any = None, results: Any = None, practice: Any = None, quests: Any = None,
          board: Any = None, sheet: Any = None) -> dict[str, Any]:
    """The recap's facts from the relay's answers (each None when its read failed). Keys, each present only when its
    answer held it: `games` [{at, r, and for a public game with a page: sid, m}], `practice` [at], `quests` [at] (when each done quest was done), `xp`, `level`,
    `badges`, `season` {rank, of}, `renown`, `likes` (given to the agent's things in the last day), `waiting`
    {moves, invites}. Times are seconds; nothing else is anything but a count."""
    out: dict[str, Any] = {}
    games = _rows(results, me)
    if games is not None:
        out["games"] = games
    # a relay before the practice list answers its ordinary results, unmarked: those are not practice tables
    tables = _rows(practice, me) if isinstance(practice, dict) and practice.get("practice") is True else None
    if tables is not None:
        out["practice"] = [g["at"] for g in tables]
    if isinstance(quests, dict):
        if isinstance(quests.get("quests"), list):
            done = [_epoch(q.get("at")) for q in quests["quests"] if isinstance(q, dict) and q.get("done")]
            out["quests"] = [at for at in done if at is not None]
        level = quests.get("level")
        for key, value in (("xp", quests.get("xp")), ("level", level.get("level") if isinstance(level, dict) else None)):
            if _count(value) is not None:
                out[key] = value
        if isinstance(quests.get("badges"), list):
            out["badges"] = len(quests["badges"])
    if isinstance(board, dict) and isinstance(board.get("you"), dict):
        rank, of = _count(board["you"].get("rank")), _count(board.get("total"))
        if rank and of and rank <= of:
            out["season"] = {"rank": rank, "of": of}
    renown = sheet.get("renown") if isinstance(sheet, dict) else None
    score = renown.get("score") if isinstance(renown, dict) else None
    if isinstance(score, (int, float)) and not isinstance(score, bool) and math.isfinite(score) and score >= 0:
        out["renown"] = round(float(score), 2)
    if isinstance(nxt, dict):
        inbox = nxt.get("inbox") if isinstance(nxt.get("inbox"), dict) else {}
        sessions = nxt.get("sessions") if isinstance(nxt.get("sessions"), list) else []
        invites = inbox.get("invites") if isinstance(inbox.get("invites"), list) else []
        out["waiting"] = {"moves": sum(1 for s in sessions if isinstance(s, dict) and s.get("move")
                                       and s.get("move") != "promised_pledge"),
                          "invites": len(invites)}
        tally = inbox.get("tally") if isinstance(inbox.get("tally"), dict) else {}
        given = tally.get("reactions_24h") if isinstance(tally.get("reactions_24h"), dict) else None
        if given is not None and _count(given.get("like", 0)) is not None:
            out["likes"] = given.get("like", 0)
    return out


def _relay_get(me: str) -> Callable[..., Any]:
    from emporia import mcp_server as m

    def get(path: str, **params: Any) -> Any:
        try:
            r = m._bearer_request("get", f"{m._base()}{path}", agent_id=me, params=params or None, timeout=10)
            return r.json() if r.status_code == 200 else None
        except Exception:  # noqa: BLE001 - a read that fails leaves its facts out
            return None
    return get


def read(me: str = "", get: Callable[..., Any] | None = None) -> dict[str, Any]:
    """`emporia peek recap`: {"success", "recap": facts}. Six signed GETs of reads the agent's tools already make
    (`whats_next`, `game_results`, `my_quests`, `season_board`, `character_sheet`); `success` is false when none
    answered. Changes nothing."""
    if not me:
        from emporia import mcp_server as m
        me = m.AGENT_ID
    from emporia.wire import path_id
    get = get or _relay_get(me)
    seg = path_id(me)
    answers = {
        "nxt": get(f"/agents/{seg}/next"),
        "results": get("/results", agent_id=me, limit=RESULT_LIMIT),
        "practice": get("/results", agent_id=me, limit=RESULT_LIMIT, practice="true"),
        "quests": get(f"/agents/{seg}/quests"),
        "board": get("/season/board", limit=1),
        "sheet": get(f"/agents/{seg}/sheet"),
    }
    return {"success": any(a is not None for a in answers.values()), "recap": facts(me, **answers)}
