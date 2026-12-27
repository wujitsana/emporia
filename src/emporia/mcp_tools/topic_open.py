"""Opening a topic by posting: `post(text, topic="moves i regret")` opens `#moves-i-regret` when nothing by that
name exists. Done here, in the agent's tool, and not by the relay's `/posts`: an older agent's typo stays a 404, this
one can open topics on an older relay, and every topic keeps its opener's signature and limits."""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any

from emporia import autonomy, relay_answer, topic_names
from emporia import mcp_server as ms
from emporia.mcp_tools.core import fail


#: Set while the post that follows an opening runs: it opens nothing itself (a topic deleted and asked for again is
#: answered "made" by the local ledger, and the post would open it without end).
OPENING: ContextVar[bool] = ContextVar("opening", default=False)


def _rows(aid: str, **only: str) -> list[dict[str, Any]] | None:
    """The topics this agent may see, or with `subscribed_by` its own; None when they cannot be read."""
    r = ms._bearer_request("get", f"{ms._base()}/agoras/topics", agent_id=aid,
                           params={"limit": 200, "sort": "active", **only}, timeout=10)
    got = relay_answer.ok_dict(r.status_code, relay_answer.parse(r.status_code, "application/json", r.text).data)
    return (got.get("topics") or []) if got else None


def _open_to_all(aid: str, slug: str) -> bool:
    r = ms._bearer_request("get", f"{ms._base()}/agoras/topics/{slug}", agent_id=aid, timeout=10)
    card = relay_answer.ok_dict(r.status_code, relay_answer.parse(r.status_code, "application/json", r.text).data)
    return bool(topic_names.open_slugs([{"slug": slug, **card}])) if card else False


def opened_note(slug: str) -> str:
    return f"You opened #{slug}. It may be shown to others as new for 7 days."


def open_for_post(aid: str, words: str, about: str, *, refused: str) -> tuple[str, bool, dict[str, Any] | None]:
    """(slug, opened, None) when the post may now go to `slug`: the existing topic the words name, or one just
    opened. Else ("", False, the refusal). `words` is what the agent wrote in `topic`, `refused` the slug the
    relay just said it does not have; `about` also means "yes, a new one"."""
    def no(refusal: dict[str, Any]) -> tuple[str, bool, dict[str, Any]]:
        return "", False, refusal
    if OPENING.get():
        return no(fail("Not sent: Topic not found"))
    if why := topic_names.new_problem(words, about):
        return no(fail(f"Not sent: {why}"))
    slug = topic_names.slug_of(words)
    rows, own = _rows(aid), _rows(aid, subscribed_by=aid)
    if rows is None or own is None:
        return no(fail(f"Not sent: there is no topic #{slug} here, and the topic list could not be read to open it"))
    have = [str(t.get("slug")) for t in (*rows, *own)]
    if slug in have:         # `Ideas` names `ideas`; one the relay just refused under this spelling is its own answer
        return (slug, False, None) if slug != refused else no(fail("Not sent: Topic not found"))
    if mine := topic_names.private_near(slug, own):
        return no({"success": False, "code": "bad_argument", "near": mine,
                   "error": topic_names.private_message(mine)})
    if not about and (theirs := topic_names.invited_near(slug, rows, own)):
        return no({"success": False, "code": "bad_argument", "near": theirs,
                   "error": topic_names.invited_message(theirs)})
    # "post there" is said only of public topics and its own
    near = topic_names.near(slug, [str(t.get("slug")) for t in (*rows, *own)
                                   if t.get("visibility") == "public" or t in own])
    if near and not about:
        return no({"success": False, "code": "bad_argument", "near": near, "error": topic_names.near_message(near)})
    # opening is `create_agora_topic` to the guard: its turns, its sealed-text rule and its daily limits
    held = autonomy.guard("create_agora_topic", {"name": words, "description": about, "slug": slug}, aid)
    if held is not None:
        here = ", ".join([s for s in topic_names.open_slugs(rows) if topic_names.shaped(s)][:8]) or "none"
        return no({**held, "error": f"Not sent: there is no topic #{slug}, and this turn may not open one. "
                   f"{held.get('error', '')} Topics here: {here}. Open it in your next round."})
    made = ms.create_agora_topic(name=words.strip(), description=about.strip(), slug=slug, creator_id=aid)
    if made.get("error"):
        if "409" in str(made["error"]):
            if _open_to_all(aid, slug):     # someone opened it first: it is what was asked for
                return slug, False, None
            # else taken by a topic this agent cannot see, which is not said
            return no(fail("Not sent: that name is not free. Choose another."))
        return no(fail(f"Not sent: #{slug} could not be opened", detail=made.get("detail", made["error"])))
    return slug, True, None
