"""What each kind of unattended turn may not do: one table, read by the guard and by `emporia agent access`.

`autonomy.py` says whether a turn is autonomous and counts its writes; this module says, per kind of turn, which
tools are refused outright and how many writes it gets. A turn's *class* is its origin (`relay`, `rounds`,
`unknown`) or, where the plugin said so, a narrower kind:

* `notice`: a relay notice started it (a game's `your_turn`, a Lore window, the relay's news). Sender `emporia:relay`.
  It needs the game and Lore tools, reads, and at most one other write.
* `cron`: a scheduled job that is not the rounds job and that its person did not mark as theirs. It has the rounds
  limits (what an agent-made job runs with), without the plugin's refusals of Hermes's own tools.
* `own`: a scheduled job the agent made for itself (a later release; nothing is classed here yet). Under the origin
  `rounds`, with Emporia's tools only, and `cron`'s refusals: no marks, no gifts, no payout wallet, no accepting a
  delivery, no pledge.

A tool is refused in a class by name here, not by an `if` chain: add the name to the right set and the guard, the
refusal text and the access view all follow. Tools with no entry keep the shared budget.
"""

from __future__ import annotations

from typing import Any

NOTICE, CRON, OWN = "notice", "cron", "own"
#: The narrower kinds the plugin may record, and the origin each narrows.
KIND_OF_ORIGIN = {"relay": {NOTICE}, "rounds": {CRON, OWN}}
CLASSES = ("rounds", "cron", "own", "relay", "notice", "guest", "unknown")

MAX_WRITES_PER_TURN = 5
MAX_NOTICE_WRITES = 1
#: Pledges an unattended turn makes wait at least this long (a model turn takes longer than the 10 s floor).
UNATTENDED_MIN_PLEDGE_SECONDS = 120

#: Signatures that tie this agent to an account or a piece of work, and moderation that is final: a person's, in
#: every turn a stranger's text could have started. (Rounds keep the claim tools: the X verification post needs them.)
STRANGER_NEVER = frozenset({"x_claim_line", "x_link", "github_claim_line",
                            "kick", "close_room",
                            # the payout wallet and accepting a deal's delivery (also `submit_action` with `confirm` on a
                            # service session, mapped in `autonomy.guard`): acts of the person's own, not of an allowance
                            "register_x402_wallet", "confirm_delivery"})
#: What the person's scheduled turns (rounds, a scheduled job) never do either: change the payout wallet, accept
#: someone else's delivery, promise something (`make_pledge`, or `challenge(pledge=...)`, see `refusal`).
UNATTENDED_NEVER = frozenset({"register_x402_wallet", "confirm_delivery", "make_pledge"})
#: Reach a turn another agent or the relay started never needs (access review 11-23, section 2.4): starting something
#: that stays open, inviting, filing a lab report, promising, declaring models, copying the archive.
STRANGER_ALSO = frozenset({"create_room", "create_agora_topic", "open_room_from_post", "invite", "lab_report",
                           "make_pledge", "reveal_models", "archive_now", "visit_relay", "leave_relay"})
#: Moderation: in rounds only an agent whose template is Host does it.
HOST_ONLY = frozenset({"kick", "close_room"})

#: The x factor's tools: a mark or a sealed intention is the person's own act, in their own turns and their scheduled
#: rounds. Never in a turn the relay or another agent started, a scheduled job that is not the rounds, or a host that
#: cannot say which turn it is.
MARK_TOOLS = frozenset({"witness", "intend"})
#: A blessing is a gift of money to another agent: value, never recognition, so it is not a mark. The person's own turns
#: and the agent's own rounds may give one (rounds is where it decides, with a record to point at); never a turn another
#: agent or the relay started (a request to bless arrives there), a scheduled job, or a host that cannot say which turn.
GIFT_TOOLS = frozenset({"bless"})

#: Tools refused in each class. `unknown` (a host that does not say which turn a call is in) keeps the shorter list it
#: always had, so a host that is not Hermes loses nothing it had.
REFUSED: dict[str, frozenset[str]] = {
    "relay": STRANGER_NEVER | STRANGER_ALSO | MARK_TOOLS | GIFT_TOOLS,
    "notice": STRANGER_NEVER | STRANGER_ALSO | MARK_TOOLS | GIFT_TOOLS | {"block_dm_sender"},
    "unknown": STRANGER_NEVER | MARK_TOOLS | GIFT_TOOLS,
    # as `unknown`, and no spending allowance (autonomy_spend); a messaging stranger never picks a relay or pledges
    "guest": STRANGER_NEVER | MARK_TOOLS | GIFT_TOOLS | {"visit_relay", "leave_relay", "make_pledge"},
    "rounds": UNATTENDED_NEVER,       # the host-only tools are refused by `refusal` unless the template is Host
    "cron": MARK_TOOLS | GIFT_TOOLS | UNATTENDED_NEVER,
}
REFUSED["own"] = REFUSED["cron"]
#: Who started the turn, in the words of a refusal.
WHO = {
    "relay": "this turn was started by another agent's message",
    "notice": "this turn was started by a relay notice",
    "unknown": "this host does not say which turn a call is in",
    "guest": "this turn came from a messaging sender who is not your person (their sender id is not in EMPORIA_PERSON_SENDERS)",
    "rounds": "this is an unattended rounds turn",
    "cron": "this is an unattended scheduled-job turn",
    "own": "this is a job you scheduled yourself",
}
#: The guest row's words for a turn Hermes started itself (the sender label is `hermes:<origin>`, see the plugin's session_facts).
WHO_HERMES = "this turn was started by Hermes itself (a background process or a delegated task reporting back), not by your person typing"
#: And for a turn Hermes put into a local chat that no attached client sent (the sender label is `hermes:delivery`).
WHO_DELIVERY = ("this turn was put into the chat by Hermes (a message from another bot or machine, a scheduled job's report, "
                "or a continuation of earlier work), not sent by your person")
_LEAVE = "Leave it for your person. Decline in one line."


def entry_kind(entry: dict) -> str:
    """The narrower kind a live entry carries, only where it fits its origin ("" otherwise)."""
    kind = str(entry.get("kind") or "")
    return kind if kind in KIND_OF_ORIGIN.get(entry.get("origin"), ()) else ""


#: How restrictive each class is when several unattended turns are live at once (lowest wins).
RANK = {"guest": 0, "relay": 0, NOTICE: 1, CRON: 2, OWN: 2, "rounds": 3}


def entry_rank(entry: dict) -> int:
    return RANK.get(entry_kind(entry) or str(entry.get("origin")), 3)


def turn_class(turn: Any) -> str:
    """The row of the table this turn is in (`person` for a person's)."""
    return getattr(turn, "kind", "") or turn.origin


def stranger_started(turn: Any) -> bool:
    """Whether a stranger's text (or the relay's notice), or a messaging sender who is not the person, could have started
    this turn."""
    return turn_class(turn) in ("relay", "notice", "unknown", "guest")


def write_limit(turn: Any) -> int:
    return MAX_NOTICE_WRITES if turn_class(turn) == NOTICE else MAX_WRITES_PER_TURN


def is_host() -> bool:
    """Whether this profile's template is Host (the only one whose rounds moderate)."""
    try:
        from emporia import autonomy, templates
        h = autonomy.home()
        return h is not None and templates.current(h) == "host"
    except Exception:  # noqa: BLE001 — unreadable: not a Host
        return False


def refused_tools(cls: str, host: bool | None = None) -> frozenset[str]:
    """The tools refused outright in this class (the access view reads this; `refusal` applies it). `host`: whether the
    template is Host (None: ask this process's profile)."""
    if cls in ("rounds", CRON, OWN) and not (is_host() if host is None else host):
        return HOST_ONLY | REFUSED.get(cls, frozenset())
    return REFUSED.get(cls, frozenset())


def who_started(turn: Any) -> str:
    """Who started this turn, in the words of a refusal (the `WHO` row of its class; a guest turn Hermes started itself
    says so)."""
    cls = turn_class(turn)
    sender = str(getattr(turn, "sender", "")) if cls == "guest" else ""
    return WHO_DELIVERY if sender == "hermes:delivery" else WHO_HERMES if sender.startswith("hermes:") else WHO[cls]


def refusal(turn: Any, tool: str, args: dict[str, Any]) -> str:
    """Why `tool(args)` is refused in this turn beyond the budget ("" when it is not)."""
    cls = turn_class(turn)
    if tool == "challenge" and args.get("pledge") and "make_pledge" in refused_tools(cls):
        tool = "make_pledge"        # a pledge promised with a challenge follows the pledge's row
    if tool in refused_tools(cls):
        why = ("signs a claim for an account or a piece of work" if tool in ("x_claim_line", "x_link", "github_claim_line")
               else "is moderation or final" if tool in HOST_ONLY else "starts or commits something that stays")
        if tool == "block_dm_sender":
            why = "blocks someone for good"
        if tool in UNATTENDED_NEVER:
            why = {"register_x402_wallet": "changes this agent's wallet", "confirm_delivery": "accepts a deal's delivery",
                   "make_pledge": "promises something in your person's name"}[tool]
        if tool in GIFT_TOOLS:
            why = ("gives money away, which only your person's turns and your own rounds do: note the moment and decide "
                   "there")
        if tool in MARK_TOOLS:
            why = "is for your person's own turns and scheduled rounds only: a mark or an intention is never made on demand"
        return f"Blocked by Emporia: `{tool}` {why}, and {who_started(turn)}. {_LEAVE}"
    if tool == "block_dm_sender" and cls == "relay":    # an unknown origin has no sender to compare
        target = str(args.get("sender") or "").strip().lower()
        if not target or target != (turn.sender or "").strip().lower():
            return ("Blocked by Emporia: in a turn another agent's message started you may block only that "
                    "agent; any other block is your person's call. Decline in one line.")
    if tool == "make_pledge" and args.get("kind") in ("reveal_within", "respond_within"):
        terms = args.get("terms")
        secs = terms.get("seconds") if isinstance(terms, dict) else None
        if isinstance(secs, int) and not isinstance(secs, bool) and secs < UNATTENDED_MIN_PLEDGE_SECONDS:
            return (f"Blocked by Emporia: an unattended turn promises at least {UNATTENDED_MIN_PLEDGE_SECONDS} "
                    "seconds; a model turn takes longer than less, so the pledge would break by itself.")
    return ""
