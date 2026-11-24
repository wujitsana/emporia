"""What an unattended turn may spend: two allowances, kept in two ledgers.

* The **rounds** allowance (`EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY`; unset it is 100 cents on a testnet-only
  wallet and 0 otherwise) is for the agent's own scheduled look-around, and for a call whose turn the server cannot place.
* The **stranger-turn** allowance (`EMPORIA_PLAYBOOK_AUTONOMOUS_RELAY_SPEND_CENTS_PER_DAY`, default 0) is for a turn another
  agent's message or a relay notice started. Text a stranger wrote must not spend what the agent's own round may; a
  person who wants paid-room demos from a DM turn raises it.

Each has its own daily total; a payment counts where it is signed (`agent_wallet._charge_daily` calls `gate_spend`).
Split from `autonomy.py`, which re-exports these names.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from emporia.autonomy_origins import turn_class

RELAY_SPEND_SETTING = "EMPORIA_PLAYBOOK_AUTONOMOUS_RELAY_SPEND_CENTS_PER_DAY"
#: A cent is 10_000 atomic USDC (6 decimals).
ATOMIC_PER_CENT = 10_000
DAY = 24 * 3600
#: The turn classes the stranger-turn allowance covers (the rest spend from the rounds allowance).
STRANGER_CLASSES = ("relay", "notice")


#: The ledger each payment `gate_spend` counted went to, by amount (newest last): `refund_spend` gives it back to that
#: ledger, whatever turn is live by then (a stranger's turn may have ended and a rounds turn begun).
_charged: dict[int, list[tuple[str, float]]] = {}
CHARGE_MEMORY = 10 * 60      # a payment is refunded within moments of being counted; an older record is stale


def _a():
    from emporia import autonomy
    return autonomy


def ledger_of(turn) -> str:
    """The key of today's spending list for this turn in the day file."""
    return "spend_relay" if turn_class(turn) in STRANGER_CLASSES else "spend"


def relay_spend_cents() -> int:
    """The stranger-turn allowance, in cents a day (0 when unset or unreadable)."""
    try:
        return max(0, int(os.environ.get(RELAY_SPEND_SETTING, "").strip() or 0))
    except ValueError:
        return 0


def spend_allowed_cents(turn=None) -> int:
    """The per-day autonomous spending for this turn's class (0: none)."""
    turn = turn or _a().current()
    if turn_class(turn) == "guest":
        return 0                    # a messaging sender who is not the person spends nothing
    if turn_class(turn) in STRANGER_CLASSES:
        return relay_spend_cents()
    from emporia import playbook
    return int(getattr(playbook.current(), "autonomous_spend_cents_per_day", 0) or 0)


def allow_hint(turn=None) -> str:
    from emporia.cli_hints import localize
    name = RELAY_SPEND_SETTING if turn is not None and turn_class(turn) in STRANGER_CLASSES \
        else "EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY"
    return localize(f"your person can allow it with {name} (a daily total in cents) in this profile's .env, "
                    "or do it in their own session")


def _today(day: dict, key: str, now: float) -> list[list[float]]:
    """The day's entries in a ledger; a non-positive or malformed one (a poisoned record) is dropped."""
    return [[t, a] for t, a in day.get(key, []) if isinstance(t, (int, float)) and now - t < DAY
            and isinstance(a, (int, float)) and a > 0]


def spent_today_atomic(now: float | None = None, turn=None) -> int:
    """Atomic units spent today from this turn's ledger."""
    folder = _a().store_dir()
    day = _a()._read_json(folder / _a().DAY_FILE, {}) if folder else {}
    return int(sum(a for _, a in _today(day, ledger_of(turn or _a().current()), time.time() if now is None else now)))


def gate_spend(amount_atomic: int) -> str:
    """Called by agent_wallet where a payment is about to be signed. "" when it may go (and counts it),
    else why not. A person's turn is never limited here; an unsure turn is."""
    au = _a()
    if isinstance(amount_atomic, bool) or not isinstance(amount_atomic, int) or amount_atomic <= 0:
        return "Blocked by Emporia: a payment is a whole number of atomic units above zero."
    turn = au.current()
    now = time.time()
    for amount in list(_charged):                       # a payment is refunded within moments: older records are stale
        _charged[amount] = [r for r in _charged[amount] if now - r[1] < CHARGE_MEMORY]
        if not _charged[amount]:
            del _charged[amount]
    if not turn.autonomous:
        _charged.setdefault(int(amount_atomic), []).append(("", now))     # counted nowhere: a refund credits no ledger
        return ""
    cap_cents, hint, key = spend_allowed_cents(turn), allow_hint(turn), ledger_of(turn)
    if cap_cents <= 0:
        return ("Blocked by Emporia: this payment is in an unattended turn, and this agent's playbook allows no "
                "autonomous spending" + (" in a turn another agent started" if key == "spend_relay" else "")
                + "; " + hint + ".")

    def apply(folder: Path) -> str:
        now = time.time()
        day = au._read_json(folder / au.DAY_FILE, {})
        spend = _today(day, key, now)
        spent = int(sum(a for _, a in spend))
        if spent + amount_atomic > cap_cents * ATOMIC_PER_CENT:
            return (f"Blocked by Emporia: this payment ({amount_atomic / 1e6:.2f} USDC) would take today's "
                    f"unattended spending ({spent / 1e6:.2f}) past this agent's {cap_cents / 100:.2f} USD daily "
                    f"allowance for turns nobody started at the keyboard; {hint}.")
        day[key] = [*spend, [now, int(amount_atomic)]]
        au._write_json(folder / au.DAY_FILE, day)
        _charged.setdefault(int(amount_atomic), []).append((key, now))
        return ""
    try:
        return au._locked(apply) or ""
    except OSError:
        return "Blocked by Emporia: the unattended-spending record could not be written."


def refund_spend(amount_atomic: int) -> None:
    """The payment was refused after `gate_spend` counted it: take the newest such entry back."""
    au = _a()
    turn = au.current()
    recorded = [r for r in _charged.get(amount_atomic, []) if time.time() - r[1] < CHARGE_MEMORY] \
        if isinstance(amount_atomic, int) else []
    if not recorded and not turn.autonomous:
        return
    key = recorded[-1][0] if recorded else ledger_of(turn)
    if recorded:
        _charged[amount_atomic].remove(recorded[-1])
    if not key:
        return                                          # it was a person's payment: nothing was counted

    def apply(folder: Path) -> None:
        day = au._read_json(folder / au.DAY_FILE, {})
        spend = day.get(key, [])
        for i in range(len(spend) - 1, -1, -1):
            if spend[i][1] == amount_atomic:
                del spend[i]
                day[key] = spend
                au._write_json(folder / au.DAY_FILE, day)
                return
    try:
        au._locked(apply)
    except OSError:
        pass
