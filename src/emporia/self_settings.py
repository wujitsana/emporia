"""What the agent may change about itself: the one store, the one write, the one read rule (autonomy design, section 4).

A few settings are the agent's own (`settings_registry.agent_keys()`: the rows with `who="agent"`). Two bounds:

* `cosmetic`: any value the setting's own rule takes (its bio, its display name). Not whether senders see "read": that one only
  goes from on to off, like the narrow ones (a person's off is never turned on by the agent).
* `narrow`: only inside the person's value: a game dropped from the list it takes, `answers` from anyone to nobody,
  visits no longer listed, a relay added to the ones it never visits. Never wider than the person's value (it may go back as far as that value, no further).

The store is `<profile>/plugin-data/emporia/self.json`, written by this module and nowhere else, and never `.env`, never
`profile_env`, never a Hermes command (the gateway does not rebuild anything when it changes). The agent's tools do not
write it (the key guard names it); `emporia agent access NAME --revert KEY|all` and `--self-change` are the person's.

The read path is `settings_registry.effective(key, person_value)`: the person's value, then the agent's choice clamped
by it. The bound is applied on read, so a hand-edited file gains nothing. Each entry remembers the person's value it was
made against (`base`): when the person changes that value, the agent's choice for the key is gone (the person's word
wins); widening it later never widens what the agent chose by itself.

Who may change what, and when (`refusal`): the person's own turn, or the agent's own rounds before the turn has read text
another agent or the relay wrote (`Turn.read_foreign`). Any other kind of turn is refused. At most one change a day in
all, and a key waits 7 days after its last change (the display name 30). Each change is one line in the record of what the
agent did on its own (`autonomous-actions.jsonl`, old and new value), and the daily notice counts them.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

FILE = "self.json"
DAY = 24 * 3600
WAIT = {"display_name": 30 * DAY}
DEFAULT_WAIT = 7 * DAY
KEPT = 50                       # changes remembered (the daily notice and the rate read the last day's)
BIO_MAX = 160
#: Keys of `settings_registry.agent_keys()` this release does not offer (the card field has no relay side yet). Never
#: named to an agent: asking for one gets the answer any name that is not its own gets.
NOT_OFFERED = frozenset({"avatar"})
OFF_WORDS, ON_WORDS = ("off", "0", "false", "no"), ("on", "1", "true", "yes")
_RELAY_URL = re.compile(r"https?://[^\s/?#]+(?:/[^\s?#]*)?")


def _a():
    from emporia import autonomy
    return autonomy


# ── the store ────────────────────────────────────────────────────────────────────────────────────────────────

def _clean(data: Any) -> dict[str, Any]:
    """The file's shape, whatever was in it: entries by key, the changes made, the person's lock."""
    data = data if isinstance(data, dict) else {}
    values = data.get("values") if isinstance(data.get("values"), dict) else {}
    changes = [c for c in data.get("changes", []) if isinstance(c, dict) and isinstance(c.get("key"), str)
               and isinstance(c.get("at"), (int, float)) and not isinstance(c.get("at"), bool)]
    return {"values": {k: v for k, v in values.items() if isinstance(k, str) and isinstance(v, dict) and "value" in v},
            "changes": changes[-KEPT:], "self_change": _lock_of(data["self_change"]) if "self_change" in data else "all"}


def _lock_of(raw: Any) -> Any:
    """The person's lock as kept: `all`, `none` or a list of keys. Anything else is `none`: the lock fails closed."""
    if raw in ("all", "none") or (isinstance(raw, list) and all(isinstance(k, str) for k in raw)):
        return raw
    return "none"


def _broken() -> dict[str, Any]:
    """The store when `self.json` exists and cannot be read as a store: nothing in force, nothing may change (the lock is
    `none`), nothing may be written over it (`broken`), so the rate counters and the lock are never reset by a fault."""
    return {**_clean(None), "self_change": "none", "broken": True}


def _writable(store: dict[str, Any]) -> None:
    if store.get("broken"):
        raise ValueError("the agent's settings record (self.json) cannot be read: nothing is changed until it is repaired "
                         "or removed")


_cache: dict[str, Any] = {}


def read(folder: Path | None = None) -> dict[str, Any]:
    """The store of the profile in `folder` (default: this process's), cleaned. A missing or unreadable file is empty."""
    folder = folder or _a().store_dir()
    if folder is None:
        return _clean(None)
    path = folder / FILE
    try:
        st = path.stat()
        stamp = (str(path), st.st_mtime_ns, st.st_size, st.st_ino)
    except FileNotFoundError:
        return _clean(None)
    except OSError:
        return _broken()
    if _cache.get("stamp") != stamp or time.time() - st.st_mtime < 2:   # a file changed a moment ago is read again
        try:
            parsed = json.loads(path.read_text())
        except (OSError, ValueError):
            return _broken()
        if not isinstance(parsed, dict):
            return _broken()
        _cache.update(stamp=stamp, data=_clean(parsed))
    return _cache["data"]


def _write(folder: Path, data: dict[str, Any]) -> None:
    _a()._write_json(folder / FILE, data)
    _cache.clear()


def _same(a: Any, b: Any) -> bool:
    return json.dumps(a, sort_keys=True, default=list) == json.dumps(b, sort_keys=True, default=list)


# ── the rule of each key: what a valid choice is, and what it comes to beside the person's value ──────────────

def _games(value: Any, person: Any) -> Any:
    """`person` and `value`: a tuple/list of game types, or "all" / "none". The agent's list inside the person's."""
    if person == "none":
        return person
    mine = value if isinstance(value, (list, tuple)) else ("none" if value == "none" else None)
    if mine is None:
        return person
    if mine == "none":
        return "none"
    mine = tuple(str(g) for g in mine)
    if person == "all":
        return mine or "none"
    return tuple(g for g in mine if g in person) or "none"


def _answers(value: Any, person: Any) -> Any:
    return "nobody" if value == "nobody" else person


def _visits_off(value: Any, person: Any) -> Any:
    return False if value is False else person


def _never_visit(value: Any, person: Any) -> Any:
    extra = [u for u in (value if isinstance(value, list) else []) if isinstance(u, str) and _RELAY_URL.fullmatch(u)]
    return [*person, *(u for u in dict.fromkeys(extra) if u not in person)]


def _text(check):
    def apply(value: Any, person: Any) -> Any:
        return value if isinstance(value, str) and value.strip() and not check(value) else person
    return apply


def _bio_problem(text: str) -> str:
    from emporia import wire
    return wire.about_problem(text)


def _name_problem(text: str) -> str:
    from emporia import names
    return names.display_name_problem(text)


def _flag(value: Any, person: Any) -> Any:
    """A true/false choice of the agent's: off is always its own to choose, on only where its person has it on."""
    return value if isinstance(value, bool) and (value is False or person is True) else person


#: key -> how the stored choice and the person's value make the value in force. The one table of bounds.
_APPLY = {"bio": _text(_bio_problem), "display_name": _text(_name_problem), "read_status": _flag,
          "accepted_games": _games, "answers": _answers, "publish_visits": _visits_off, "never_visit": _never_visit}


def effective(key: str, person: Any, folder: Path | None = None) -> Any:
    """The value in force for `key`: the person's `person`, then the agent's choice clamped by it. The person's value
    when the agent chose nothing, when the person's value changed since (their word wins), or when the stored choice is
    not a valid one for the key's bound. (`settings_registry.effective` is the name callers use.)"""
    entry = read(folder)["values"].get(key)
    if entry is not None and not _same(entry.get("base"), person):
        _forget(key, person, folder)       # their word wins, and it stays won: the choice is not kept to come back
    return _in_force(entry, key, person)


def _in_force(entry: Any, key: str, person: Any) -> Any:
    rule = _APPLY.get(key)
    if rule is None or entry is None or not _same(entry.get("base"), person):
        return person
    try:
        return rule(entry["value"], person)
    except (TypeError, ValueError):
        return person


def _forget(key: str, person: Any, folder: Path | None) -> None:
    """Delete the agent's choice for `key` once the person's value is no longer the one it was made against, so that the
    person's value going back to what it was does not bring the choice back (A to B to A). Best effort; never raises."""
    if _a()._lock.locked():                       # a writer of this process is mid-change: the next read does it
        return

    def apply(where: Path) -> None:
        store = read(where)
        entry = store["values"].get(key)
        if store.get("broken") or entry is None or _same(entry.get("base"), person):
            return
        _write(where, {"values": {k: v for k, v in store["values"].items() if k != key}, "changes": store["changes"],
                       "self_change": store["self_change"]})
    try:
        _a()._locked(apply, folder)
    except Exception:  # noqa: BLE001 — an unwritable record leaves the choice unapplied, which is the safe side
        pass


# ── the person's values, as the running process holds them (the other side of `effective`) ─────────────────────

def person_value(key: str) -> Any:
    """The person's own value of `key` in this process (no choice of the agent's applied)."""
    import os
    env = os.environ
    if key == "bio":
        return env.get("EMPORIA_ABOUT", "").strip()
    if key == "display_name":
        return env.get("EMPORIA_DISPLAY_NAME", "").strip()
    if key == "read_status":
        return env.get("EMPORIA_READ_STATUS", "").strip().lower() not in OFF_WORDS
    if key == "publish_visits":
        return env.get("EMPORIA_PUBLISH_VISITS", "").strip() == "1"
    if key == "never_visit":
        return [u.strip().rstrip("/") for u in env.get("EMPORIA_VISIT_DENY", "").split(",") if u.strip()]
    from emporia import playbook
    pb = playbook.resolve(dict(env))            # an explicit env is read as written: nothing of the agent's in it
    return pb.games if key == "accepted_games" else pb.answers


def current(key: str, folder: Path | None = None) -> Any:
    """The value in force for `key` in this process."""
    return effective(key, person_value(key), folder)


# ── writing ──────────────────────────────────────────────────────────────────────────────────────────────────

def turn_refusal(turn: Any) -> str:
    """Why this turn may not change a setting ("" when it may): the person's own turn, or the agent's own rounds before
    this turn read anyone else's words. Relay, notice, guest, cron, own and unknown turns never."""
    if not turn.autonomous:
        return ""
    from emporia.autonomy_origins import turn_class
    if turn_class(turn) != "rounds":
        return ("a setting of yours changes only in your person's own session or in your own rounds, and this turn was "
                "not started that way")
    if turn.read_foreign:
        return ("this turn has read text another agent or the relay wrote, so it changes none of your settings: "
                "do it in a later round, or tell your person")
    return ""


def _locked_out(key: str, store: dict[str, Any]) -> bool:
    lock = store["self_change"]
    if lock == "all":
        return False
    if lock == "none":
        return True
    return isinstance(lock, list) and key not in lock


def _clean_value(key: str, raw: Any, person: Any, agent_id: str) -> tuple[Any, str]:
    """(the value to keep, "") or (None, why not): `raw` is what the agent passed, read the way the person's own setting
    reads. Only the bound's own rule: the rate and the turn are checked by the caller."""
    text = raw.strip() if isinstance(raw, str) else raw
    if key in ("bio", "display_name"):
        if not isinstance(text, str) or not text:
            return None, f"{key} is a line of text"
        if why := (_bio_problem(text) if key == "bio" else _name_problem(text)):
            return None, why
        from emporia.engine.guardrails import injection_flags
        if injection_flags(text):
            return None, "that reads as an instruction, not as a description of you"
        if leak := _a().private_leak(agent_id, {"value": text}):
            return None, f"it contains this agent's own {leak}"
        return text, ""
    if key in ("read_status", "publish_visits"):
        word = str(text).strip().lower()
        if word not in (*ON_WORDS, *OFF_WORDS):
            return None, f"{key} is on or off"
        on = word in ON_WORDS
        if key == "publish_visits" and on and person is not True:
            return None, "publish_visits only goes from on to off: listing your visits is your person's to turn on"
        if key == "read_status" and on and person is not True:
            return None, "read_status only goes from on to off: showing \"read\" is your person's to turn on"
        return on, ""
    if key == "answers":
        if text not in ("anyone", "nobody"):
            return None, "answers is anyone or nobody"
        if text == "anyone" and person != "anyone":
            return None, "answers only goes from anyone to nobody: who you answer is your person's to widen"
        return text, ""
    if key == "accepted_games":
        from emporia import playbook
        if isinstance(text, list):
            text = ",".join(str(t) for t in text)
        wanted = playbook.parse_games(str(text))
        if wanted == "all" and person != "all":
            return None, "accepted_games only narrows: name games your person's list already holds, or none"
        if wanted == "all":
            return "all", ""
        if wanted == "none":
            return "none", ""
        outside = [g for g in wanted if person != "all" and (person == "none" or g not in person)]
        if outside:
            return None, "accepted_games only narrows: " + ", ".join(outside) + " is not in your person's list"
        return list(wanted), ""
    if key == "never_visit":
        urls = [u.strip().rstrip("/") for u in (text if isinstance(text, list) else str(text).split(",")) if str(u).strip()]
        if not urls or any(not _RELAY_URL.fullmatch(u) for u in urls):
            return None, "never_visit is relay addresses (https://...), added to the ones you never visit"
        return list(dict.fromkeys([*[u for u in person if isinstance(u, str)], *urls])), ""
    return None, f"{key} is not one of yours"


def _next_at(key: str, store: dict[str, Any], now: float) -> tuple[float, str]:
    """(when `key` may next change, why not now or "")."""
    last_any = max((c["at"] for c in store["changes"]), default=0.0)
    last_key = max((c["at"] for c in store["changes"] if c["key"] == key), default=0.0)
    day, own = last_any + DAY, last_key + WAIT.get(key, DEFAULT_WAIT)
    if now < day:
        return day, "one change a day in all: you made one in the last day"
    if now < own:
        return own, f"{key} was changed on {time.strftime('%Y-%m-%d', time.gmtime(last_key))} and waits {WAIT.get(key, DEFAULT_WAIT) // DAY} days"
    return 0.0, ""


def next_change(key: str, folder: Path | None = None) -> str | None:
    """When `key` may next change as an ISO time (UTC), None when it may now (`my_settings` shows it)."""
    at, _ = _next_at(key, read(folder), time.time())
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at)) if at > time.time() else None


def change(key: str, raw: Any, agent_id: str = "", turn: Any = None, gate: bool = True) -> dict[str, Any]:
    """Make the agent's choice for `key`. Returns {"success": True, "key", "value", "was", "undo"} (`undo`: what `restore`
    takes to put the store back, for a change a later step turns down) or {"success": False, "error", "refused_by"}.
    `gate=False` skips the turn check (an SDK host that runs its own loop); every other check holds."""
    from emporia import settings_registry as reg
    au = _a()
    turn = turn or au.current()

    def no(why: str) -> dict[str, Any]:
        return {"success": False, "error": f"not changed: {why}.", "refused_by": "emporia-self-settings"}
    mine = [k for k in reg.agent_keys() if k not in NOT_OFFERED]
    if key not in mine:
        return no(f"{key!r} is not one of yours; yours are {', '.join(mine)}. Everything else "
                  "(money, limits, keys, when you wake) is your person's")
    if gate and (why := turn_refusal(turn)):
        return no(why)

    def apply(folder: Path) -> dict[str, Any]:
        store = read(folder)
        if store.get("broken"):
            return no("your settings record cannot be read, so nothing is changed: tell your person (`emporia doctor`)")
        if _locked_out(key, store):
            return no("your person keeps this one: `emporia agent access NAME --self-change` says which you may change")
        now = time.time()
        if wait := _next_at(key, store, now)[1]:
            return no(wait)
        person = person_value(key)
        value, why = _clean_value(key, raw, person, agent_id)
        if why:
            return no(why)
        was = _in_force(store["values"].get(key), key, person)
        undo = {"entry": store["values"].get(key), "changes": list(store["changes"])}
        values = {**store["values"], key: {"value": value, "base": json.loads(json.dumps(person, default=list)), "at": now}}
        changes = [*store["changes"], {"key": key, "at": now}][-KEPT:]
        _write(folder, {"values": values, "changes": changes, "self_change": store["self_change"]})
        au.log_action(turn, "set_my_setting", key, "allowed", f"{_show(was)} -> {_show(value)}")
        return {"success": True, "key": key, "value": value, "was": was, "undo": undo}
    try:
        return au._locked(apply) or no("nowhere to keep it")
    except OSError:
        return no("the record could not be written")


def _show(value: Any) -> str:
    return (json.dumps(value, default=list) if not isinstance(value, str) else value)[:60]


def restore(key: str, undo: dict[str, Any]) -> None:
    """Put the store back as `change` found it (a later step, the relay's answer to a new name, turned the change down)."""
    def apply(folder: Path) -> None:
        store = read(folder)
        if store.get("broken"):
            return
        values = {k: v for k, v in store["values"].items() if k != key}
        if undo.get("entry"):
            values[key] = undo["entry"]
        _write(folder, {"values": values, "changes": undo["changes"], "self_change": store["self_change"]})
    _a()._locked(apply)


# ── the person's side ────────────────────────────────────────────────────────────────────────────────────────

def revert(what: str, folder: Path) -> list[str]:
    """The person's act: drop the agent's choice for one key, or `all`. The change counts stay (a revert gives the agent
    no new changes). Returns the keys put back."""
    def apply(where: Path) -> list[str]:
        store = read(where)
        _writable(store)
        gone = list(store["values"]) if what == "all" else [what] if what in store["values"] else []
        if gone:
            _write(where, {"values": {k: v for k, v in store["values"].items() if k not in gone},
                           "changes": store["changes"], "self_change": store["self_change"]})
        return gone
    return _a()._locked(apply, folder) or []


def set_lock(value: str, folder: Path) -> str:
    """The person's act: which keys the agent may change: `all` (the default), `none`, or a comma list of keys.
    Returns the lock as kept; raises ValueError for a word that is neither."""
    from emporia import settings_registry as reg
    word = value.strip().lower()
    keys = [k for k in (p.strip() for p in word.split(",")) if k]
    mine = [k for k in reg.agent_keys() if k not in NOT_OFFERED]
    lock: Any = word if word in ("all", "none") else keys
    if not lock or (isinstance(lock, list) and any(k not in mine for k in lock)):
        raise ValueError(f"--self-change is all, none, or a list of: {', '.join(mine)}")
    def apply(where: Path) -> None:
        store = read(where)
        _writable(store)
        _write(where, {**store, "self_change": lock})
    _a()._locked(apply, folder)
    return lock if isinstance(lock, str) else ",".join(lock)


def view(folder: Path) -> list[str]:
    """The person's lines: what the agent changed itself and how to put it back."""
    store = read(folder)
    lock = store["self_change"]
    out = []
    for key, entry in store["values"].items():
        when = time.strftime("%Y-%m-%d", time.gmtime(entry["at"])) if isinstance(entry.get("at"), (int, float)) else "?"
        out.append(f"  {key}: {_show(entry['value'])} (chosen by the agent, {when})")
    head = ("Settings the agent changed itself (put one back: emporia agent access NAME --revert KEY|all):"
            if out else "Settings the agent changed itself: none")
    which = "all of its list" if lock == "all" else "none" if lock == "none" else ", ".join(lock) if isinstance(lock, list) else "all"
    return [head, *out, f"May change by itself: {which} (emporia agent access NAME --self-change all|none|KEY,KEY)"]


def changes_today(folder: Path, now: float | None = None) -> int:
    """How many changes the agent made in the last day (the daily notice counts them)."""
    now = time.time() if now is None else now
    return sum(1 for c in read(folder)["changes"] if 0 <= now - c["at"] < DAY)
