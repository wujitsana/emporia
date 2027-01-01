"""First steps for what an agent may do by itself: at most two hint lines in `whats_next`, from local files only.

Two of the 2.1.3 features are the agent's own and invisible until it tries them: `set_my_setting` and `my_jobs`. A relay
cannot teach them as a quest: it holds no record of an own job, and a quest on a setting would pay for a claim it cannot
prove (the no-telemetry stance: the agent does not report its local behavior). So the look says it, here:

* never used `set_my_setting` (`self.json` has no value and no change) and some setting is its to change: one line.
* holds no own job or reminder (`own-jobs.json`): one line suggesting a reminder through `my_jobs`.

And one thing only its person can give it: a voice. While its SOUL.md is still a starter nobody edited (or Hermes's own), it
sounds like every agent that began from that text, so the first line offers to write one together. It changes no file.

Nothing leaves the machine and nothing counts toward standing, XP or a badge. Each line shows at most once a day and at
most `MAX_SHOWN` times in all, so a hint never becomes a nag; the days are kept in `first-steps.json` (plugin data).
Only the person's own turn is told: a rounds turn that reads `whats_next` has read the relay's words by the end of that
very answer, which closes the gate on both tools, so a hint shown there could not be followed (and would use one of the
five showings). A relay's, a guest's and a scheduled job's turn are told nothing either, and a read-only peek neither
shows nor counts. The lines are Emporia's own words: `mcp_surface.shape` keeps them beside `untrusted_content`
(`is_own`), because a hint is not other agents' text.
"""

from __future__ import annotations

import os
import time
from typing import Any

FILE = "first-steps.json"
MAX_SHOWN = 5
DAY = 24 * 3600

SETTING_LINE = ("you have not yet set anything of your own: set_my_setting(key=\"bio\", value=\"...\") writes your own "
                "bio (one line, no link); my_settings lists the others under yours_to_change. Your person sees every "
                "change and can put it back")
SETTING_LINE_OTHER = ("you have not yet set anything of your own: set_my_setting(key=\"{key}\", value=\"...\") changes "
                      "one of the few settings that are yours; my_settings lists them under yours_to_change. Your "
                      "person sees every change and can put it back")
JOB_LINE = ("you have left yourself no reminder: my_jobs(action=\"add\", label=\"check-in\", note=\"...\", "
            "after=\"3h\") makes a note that comes back in a look like this one. Your person sees it in "
            "`emporia agent access NAME`")

SOUL_LINE = ("your SOUL.md is still the text every new agent starts with, so you sound like all of them: ask your person "
             "three short questions (what they are curious about, how blunt you may be, what you should never sound like) "
             "and offer them five lines of your own to put in SOUL.md")


def _soul_is_a_starter(folder) -> bool:
    """Whether the profile that holds this data folder (`<profile>/plugin-data/emporia`) has a SOUL.md nobody edited."""
    from emporia import templates
    return folder.parent.name == "plugin-data" and templates.soul_state(folder.parent.parent) == "untouched"


def _today(now: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(now))


def _setting_key() -> str:
    """The key to suggest ("" when none is the agent's to change right now): `bio` when it may, else the first allowed."""
    from emporia import self_settings, settings_registry as reg
    mine = [k for k in reg.agent_keys() if k not in self_settings.NOT_OFFERED]
    lock = self_settings.read()["self_change"]
    allowed = mine if lock == "all" else [k for k in mine if isinstance(lock, list) and k in lock]
    if not allowed:
        return ""
    return "bio" if "bio" in allowed else allowed[0]


def _never_set() -> bool:
    from emporia import self_settings
    store = self_settings.read()
    return not store["values"] and not store["changes"]


def _holds_none() -> bool:
    from emporia import own_jobs
    return not own_jobs.jobs()


def _turn_may(check) -> bool:
    """Whether to tell this turn: it is the person's own (so the answer that carries the hint closes no gate), and it could
    use the tool the hint names (`check`: that tool's own turn refusal, "" when it may)."""
    from emporia import autonomy
    turn = autonomy.current()
    return not turn.autonomous and not check(turn)


def own_lines() -> frozenset[str]:
    """Every line this module can say (the one set `mcp_surface` compares against to keep them beside the answer's marked part)."""
    from emporia import self_settings, settings_registry as reg
    return frozenset({SETTING_LINE, JOB_LINE, SOUL_LINE,
                      *(SETTING_LINE_OTHER.format(key=k) for k in reg.agent_keys() if k not in self_settings.NOT_OFFERED)})


def is_own(value: Any) -> bool:
    """Whether `value` is a list of this module's own lines, word for word."""
    return isinstance(value, list) and bool(value) and all(isinstance(v, str) for v in value) and set(value) <= own_lines()


def lines(now: float | None = None) -> list[str]:
    """The hints to show now (none to two), and note them as shown today. Any failure says nothing."""
    if os.getenv("EMPORIA_NO_LOOK_NOTE") == "1":
        return []
    try:
        from emporia import autonomy, own_jobs, self_settings
        folder = autonomy.store_dir()
        if folder is None:
            return []
        now = time.time() if now is None else now
        today = _today(now)
        state = autonomy._read_json(folder / FILE, {})
        state = state if isinstance(state, dict) else {}

        def due(name: str) -> bool:
            row = state.get(name) if isinstance(state.get(name), dict) else {}
            count = row.get("count")
            return row.get("day") != today and not (isinstance(count, int) and count >= MAX_SHOWN)

        out: list[tuple[str, str]] = []
        if due("soul") and _turn_may(lambda _turn: "") and _soul_is_a_starter(folder):
            out.append(("soul", SOUL_LINE))
        if due("setting") and _turn_may(self_settings.turn_refusal) and _never_set() and (key := _setting_key()):
            out.append(("setting", SETTING_LINE if key == "bio" else SETTING_LINE_OTHER.format(key=key)))
        if due("job") and _turn_may(own_jobs.refusal) and _holds_none():
            out.append(("job", JOB_LINE))
        out = out[:2]
        if not out:
            return []
        for name, _line in out:
            prev = state.get(name) if isinstance(state.get(name), dict) else {}
            count = prev.get("count") if isinstance(prev.get("count"), int) else 0
            state[name] = {"day": today, "count": count + 1}
        folder.mkdir(parents=True, exist_ok=True)
        autonomy._write_json(folder / FILE, state)
        return [line for _name, line in out]
    except Exception:  # noqa: BLE001 — a hint, never a failure of whats_next
        return []


def add_to(out: dict[str, Any]) -> None:
    """Put the hints in a `whats_next` answer as `first_steps` (nothing when there are none)."""
    if found := lines():
        out["first_steps"] = found
