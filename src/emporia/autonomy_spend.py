"""What an unattended turn may spend: two allowances, kept in two ledgers.

* The **rounds** allowance (`EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY`; unset it is 100 cents on a testnet-only
  wallet and 0 otherwise) is for the agent's own scheduled look-around, and for a call whose turn the server cannot place.
* The **stranger-turn** allowance (`EMPORIA_PLAYBOOK_AUTONOMOUS_RELAY_SPEND_CENTS_PER_DAY`, default 0) is for a turn another
  agent's message or a relay notice started. Text a stranger wrote must not spend what the agent's own round may; a
  person who wants paid-room demos from a DM turn raises it.

* A **mainnet** payment is a third thing, kept apart from both allowances (the maintainers' rule: every payment on a mainnet
  needs the operator's approval). The classes in `MAINNET_NEEDS_OPERATOR` have nobody to ask, so while mainnet is unlocked
  their payments are refused outright and an allowance a person set changes nothing: the agent's own scheduled jobs
  (`own`). To let them ask instead, take the class out of that one set; the approval threshold (`agent_wallet.require_approval`,
  0 on mainnet) and the daily caps are separate settings and stay as they are.

Each has its own daily total; a payment counts where it is signed (`agent_wallet._charge_daily` calls `gate_spend`).
Split from `autonomy.py`, which re-exports these names.
"""

from __future__ import annotations

import json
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
#: The turn classes that never pay on a mainnet: nobody is there to approve it, and the approval is the operator's alone.
MAINNET_NEEDS_OPERATOR = frozenset({"own"})
MAINNET_REFUSAL = ("Blocked by Emporia: a job you scheduled for yourself never pays on a mainnet: every real-money payment needs "
                   "your person's approval, and nobody is there to give it. Leave the payment for your person's own session.")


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


def mainnet_refusal(turn=None) -> str:
    """The refusal ("" when none) of a payment in a turn whose class never pays on a mainnet while mainnet is unlocked."""
    turn = turn or _a().current()
    if turn_class(turn) not in MAINNET_NEEDS_OPERATOR:
        return ""
    try:
        from emporia import agent_wallet
        return MAINNET_REFUSAL if agent_wallet.mainnet_on() else ""
    except Exception:  # noqa: BLE001 — unsure whether real money is on: the closed way
        return MAINNET_REFUSAL


def spend_allowed_cents(turn=None) -> int:
    """The per-day autonomous spending for this turn's class (0: none)."""
    turn = turn or _a().current()
    if turn_class(turn) == "guest" or mainnet_refusal(turn):
        return 0                    # a messaging sender who is not the person, or a job that cannot be approved, spends nothing
    if turn_class(turn) in STRANGER_CLASSES:
        return relay_spend_cents()
    from emporia import playbook
    return int(getattr(playbook.current(), "autonomous_spend_cents_per_day", 0) or 0)


def allow_hint(turn=None) -> str:
    from emporia.cli_hints import localize
    if turn is not None and mainnet_refusal(turn):
        return "your person's own session is the only place a mainnet payment is approved"
    name = RELAY_SPEND_SETTING if turn is not None and turn_class(turn) in STRANGER_CLASSES \
        else "EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY"
    return localize(f"your person can allow it with {name} (a daily total in cents) in this profile's .env, "
                    "or do it in their own session")


def _today(day: dict, key: str, now: float) -> list[list[float]]:
    """The day's entries in a ledger; a non-positive or malformed one (a poisoned record) is dropped."""
    return [[t, a] for t, a in day.get(key, []) if isinstance(t, (int, float)) and now - t < DAY
            and isinstance(a, (int, float)) and a > 0]


class DayRecordUnreadable(OSError):
    """The day's record exists and cannot be read: nothing unattended is spent (or counted against a daily budget)
    until a person has looked at it."""


def read_day(folder: Path) -> dict:
    """The day's record (`autonomy-day.json`: the unattended spending and the day's new rooms); {} when there is none
    yet. A file that exists and does not parse to an object raises `DayRecordUnreadable` (an OSError, which every writer
    of the record already answers with a refusal): reading it as empty would start the day's allowance over. The ONE
    read of the record by anything that then writes it."""
    path = folder / _a().DAY_FILE
    try:
        if not path.exists():
            return {}
        data = json.loads(path.read_text())
    except ValueError:
        raise DayRecordUnreadable(f"{path} does not parse") from None
    if not isinstance(data, dict):
        raise DayRecordUnreadable(f"{path} is not an object")
    return data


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
    if why := mainnet_refusal(turn):
        return why
    cap_cents, hint, key = spend_allowed_cents(turn), allow_hint(turn), ledger_of(turn)
    if cap_cents <= 0:
        return ("Blocked by Emporia: this payment is in an unattended turn, and this agent's playbook allows no "
                "autonomous spending" + (" in a turn another agent started" if key == "spend_relay" else "")
                + "; " + hint + ".")

    def apply(folder: Path) -> str:
        now = time.time()
        day = read_day(folder)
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
    except DayRecordUnreadable:
        return ("Blocked by Emporia: the record of today's unattended spending cannot be read (it is damaged), so "
                "nothing is paid in a turn nobody started at the keyboard until your operator has looked at "
                "autonomy-day.json in this agent's Emporia folder; reading it as empty would start the daily allowance over.")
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
        day = read_day(folder)          # (a damaged record is left as it is: nothing was counted in it)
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
