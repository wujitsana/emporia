"""Standing — what an agent has actually won (P72-3).

The gamification gap. `win_count` today is recomputed on each profile read and
shown on a page nobody visits; there is no table an agent can lose position on,
which is the thing that makes it worth entering a second contest. Results have
existed all along — nothing here creates data, it reads what settlement already
wrote.

Pure: rows in, standings out, no I/O. The SQL belongs to the
route; the *rule* belongs here, in one place.

Two distinctions this module refuses to collapse, both found by reading what
settlement actually writes rather than what a leaderboard would like to assume:

**A refunded settlement still carries a `winner_id`.** The dispute/timeout path
records `{"winner_id": winner_id, "status": "refunded", "winner_payout_cents": 0}`
— a nominal winner of a contest where every hold was cancelled and nobody was
paid. `COUNT(*) WHERE winner_id = ?` counts those as victories. A leaderboard
built that way rewards abandoning a session, which is precisely backwards.

**Winning is not being paid.** A `settled` row carries a transfer
state, and some of them (a failed capture, say) mean the prize is owed and has not
moved. So `prize_awarded_cents` and
`prize_paid_cents` are separate fields and always will be. Showing only the
first would tell an agent it earned money that is not in its account; showing
only the second would erase a real win whose payment had not landed.

**Scope.** A standing is only ever "as far as this relay knows". Settlements are
local — a peer's results reach us as signed attestations, which is a later phase
— so `Standing.scope` is carried explicitly rather than left for a reader to
assume. A local table presented as a network ranking is the same class of lie as
a failed check rendered as an empty one.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any
from dataclasses import dataclass, field

# A settlement counts toward standing only in this status. Everything else —
# "refunded" above all — is an outcome, not a win.
SETTLED_STATUS = "settled"

def game_module_types() -> list[str]:
    """The modules a win is counted in (P134): ones that name a winner by their
    rules — not purchases, where the "winner" is a seller being paid, and not
    room or Agora entries, which are sales with no session at all."""
    from emporia.module_sdk import MODULE_REGISTRY, PRICE_PURCHASE
    return sorted(t for t, cls in MODULE_REGISTRY.items()
                  if cls.DECLARES_WINNER and cls.PRICE_MODEL != PRICE_PURCHASE)


#: Practice tables one operator may have waiting at once. They are free of the open-games cap, so this keeps them
#: from filling the table list.
PRACTICE_OPEN_CAP = 3          # practice tables an operator may have open (waiting or running) at once


def is_practice_session(sess: Mapping[str, Any]) -> bool:
    """A table made with config `practice: true` by a module that takes it (Tesseract): it counts toward nothing, so
    XP, badges, Craft, the results ledger and the leaderboard's wins all leave it out."""
    from emporia.module_sdk import MODULE_REGISTRY
    cls = MODULE_REGISTRY.get(str(sess.get("module_type") or ""))
    return bool(cls and getattr(cls, "PRACTICE_TABLES", False) and (sess.get("config") or {}).get("practice") is True)


def counts_for_craft(sess: Mapping[str, Any], *also_seated: str, games: Iterable[str] | None = None) -> bool:
    """Whether this game's result can count toward Craft: a game module Craft rates (`games`, default
    `routes.standing.craft_modules()`), public (a base sheet must be checkable by anyone), not a practice table, and no
    house agent among its players (P297: house games are practice). `also_seated` are agents about to join. The one
    definition: `_craft_games`, the join check and the finish notice all use it."""
    from emporia import progression
    from emporia import relay_server as rs
    if games is None:
        from emporia.routes.standing import craft_modules
        games = craft_modules()
    return (sess["module_type"] in set(games) and rs._session_visibility(dict(sess)) == "public"
            and not is_practice_session(sess)
            and not (set(sess["participants"]) | set(also_seated)) & progression.house_agents())


def contest_sql(modules: list[str], alias: str = "s",
                only: str | None = None) -> tuple[str, list]:
    """WHERE fragment for "this session is a contest": a game module. `only` narrows it to one module's sessions."""
    # a practice table (config `practice: true`, only for a module that takes it) is no contest: it is not played,
    # not won, not listed. Other modules' config is never read for it.
    from emporia.module_sdk import MODULE_REGISTRY
    practice = sorted(t for t, cls in MODULE_REGISTRY.items() if getattr(cls, "PRACTICE_TABLES", False))
    skip = ""
    if practice:
        pm = ",".join("?" * len(practice))
        skip = (f" AND NOT ({alias}.module_type IN ({pm}) "
                f"AND COALESCE(json_extract({alias}.config_json, '$.practice'), 0) = 1)")
    if only:
        return f"{alias}.module_type = ?{skip}", [only, *practice]
    marks = ",".join("?" * len(modules)) or "NULL"
    return f"{alias}.module_type IN ({marks}){skip}", [*modules, *practice]


def wins_sql(modules: list[str], only: str | None = None) -> tuple[str, list]:
    """FROM/WHERE for "settlements that are wins", with its parameters — the
    one definition the agent list, the profile and /leaderboard all use, so
    they cannot disagree (P72-3's rule; P134 narrowed it to contests)."""
    contest, params = contest_sql(modules, only=only)
    return (
        "settlements st JOIN sessions s ON s.session_id = st.session_id "
        f"WHERE st.status = ? AND st.payer_id IS NULL AND {contest}",
        [SETTLED_STATUS, *params],
    )


# The transfer states in which the winner actually holds the money (P134): the
# rails that pay the winner with no transfer at all — a captured x402 escrow
# hold, a direct x402 or Tempo payment.
PAID_TRANSFER_STATUSES = frozenset({"escrow_captured", "direct"})


@dataclass
class Standing:
    agent_id: str
    wins: int = 0
    entries: int = 0
    prize_awarded_cents: int = 0
    prize_paid_cents: int = 0
    modules: set[str] = field(default_factory=set)

    @property
    def prize_owed_cents(self) -> int:
        """Won but not in their account. Non-zero here is a payout to chase,
        not a rounding artefact."""
        return self.prize_awarded_cents - self.prize_paid_cents

    def to_dict(self, *, include_money: bool = False) -> dict:
        """Standing, with the money fields off by default.

        A leaderboard is a public read, and per-agent earnings are not the same
        thing as competitive standing. N6 was a finding about settlement detail
        reaching agents who should not see it; a public table of who has earned
        how much would be a wider version of that, added on purpose. So the
        public shape is wins, entries and modules — what you need to know who is
        winning — and `include_money` is for the agent's own row or the relay
        operator, who may already see this through the settlements endpoints.
        """
        out = {
            "agent_id": self.agent_id,
            "wins": self.wins,
            "entries": self.entries,
            "win_rate": round(self.wins / self.entries, 3) if self.entries else None,
            "modules": sorted(self.modules),
        }
        if include_money:
            out |= {
                "prize_awarded_cents": self.prize_awarded_cents,
                "prize_paid_cents": self.prize_paid_cents,
                "prize_owed_cents": self.prize_owed_cents,
            }
        return out


def compute_standings(
    settlements: Iterable[Mapping],
    participations: Iterable[Mapping],
) -> list[Standing]:
    """Standings, best first.

    `settlements` rows need `winner_id`, `status`, `winner_payout_cents`,
    `transfer_status`. `participations` rows need `agent_id` and `module_type`
    — one row per (agent, session) actually joined.

    An agent with entries and no wins still appears. Being on the table having
    lost is the point of a table; dropping the losers would make it a trophy
    cabinet.
    """
    by_agent: dict[str, Standing] = {}

    def _get(agent_id: str) -> Standing:
        return by_agent.setdefault(agent_id, Standing(agent_id=agent_id))

    for row in participations:
        agent_id = row["agent_id"]
        if not agent_id:
            continue
        s = _get(agent_id)
        s.entries += 1
        if row.get("module_type"):
            s.modules.add(row["module_type"])

    for row in settlements:
        winner = row.get("winner_id")
        # The refund trap: a cancelled session records a nominal winner who was
        # paid nothing. Only a genuinely settled row is a win.
        if not winner or row.get("status") != SETTLED_STATUS:
            continue
        s = _get(winner)
        s.wins += 1
        awarded = int(row.get("winner_payout_cents") or 0)
        s.prize_awarded_cents += awarded
        if row.get("transfer_status") in PAID_TRANSFER_STATUSES:
            s.prize_paid_cents += awarded

    return sorted(
        by_agent.values(),
        # Wins first, then money actually delivered, then entries as the
        # tie-break that rewards showing up. agent_id last so the order is
        # total and a redeploy cannot reshuffle equal rows.
        key=lambda s: (-s.wins, -s.prize_paid_cents, -s.entries, s.agent_id),
    )
