"""Declared actions: what a game says about its moves, as data.

A module lists its `ACTIONS`; the relay serves them in `GET /modules` (an added field; 2.1.1 clients ignore it) and the
plugin's default handler reads them, so a game added to a relay is playable with the tools it already has: the legality
of a sealed move is checked before anything is signed, a move that waits on a draw gets its round filled in, and a move
of the wrong shape is answered with the shape and an example.

A row is data from a relay and nothing else; a declared `example` is kept only when it is plain (numbers, booleans and
short words) and passes its own shape, and what a refusal shows of a row is marked as the relay's. The verb set is fixed (`act`, `seal`, `reveal`), a row can only shape a
payload for `/sessions/{id}/action`, and it can never name a tool, a route or a guard: guards stay keyed by tool name, and
`submit_action`, `commit_move` and `reveal_move` are game moves in every turn class. `clean_rows` is how a plugin reads
rows it did not write; anything outside the closed set below is dropped, and a row with an unknown verb is dropped whole.

The shape is a closed subset: `type` (`int`, `number`, `str`, `bool`, `list`, `dict`), `min`/`max`, a list's `of`
(its item shape), `len` or `len_key` (a number, or the session's own data key that holds it), `sum` or `sum_key`,
a dict's `keys` (name -> shape) and `values` (the shape of every value), a string's `max_len`, and `example`.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

VERBS = ("act", "seal", "reveal")
TYPES = ("int", "number", "str", "bool", "list", "dict")
_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")
_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,31}")
_SHAPE_KEYS = ("type", "min", "max", "of", "len", "len_key", "sum", "sum_key", "keys", "values", "max_len", "example")
MAX_ROWS, MAX_DEPTH, MAX_FIELDS = 12, 4, 12
BOUND = 1e9                        # a declared number beyond this (or not finite) is dropped
_WORD = re.compile(r"[A-Za-z0-9_-]{1,32}")
#: How a refusal marks what a relay declared, so it reads as data, not as this plugin's own words.
MARK = "as the relay declares it"


def _bound(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and abs(v) <= BOUND


def _plain(v: Any, depth: int = 0) -> bool:
    """Numbers, booleans and short words, in a short list or object: nothing that reads as a sentence."""
    if isinstance(v, bool) or _bound(v):
        return True
    if isinstance(v, str):
        return bool(_WORD.fullmatch(v))
    if depth < 2 and isinstance(v, list):
        return len(v) <= 12 and all(_plain(x, depth + 1) for x in v)
    if depth < 2 and isinstance(v, dict):
        return len(v) <= 8 and all(isinstance(k, str) and _KEY.fullmatch(k) and _plain(x, depth + 1) for k, x in v.items())
    return False


@dataclass(frozen=True)
class Action:
    name: str
    verb: str
    phase: str = ""                   # the session phase it is made in ("" = any)
    shape: dict[str, Any] = field(default_factory=dict)       # its payload (an `act`) or its move (a `seal`)
    rationale: bool = True            # whether the move must carry one
    draw: bool = False                # whether it waits on a drawn round, which the plugin names
    call: bool = False                # whether a call may ride on it
    checked: bool = False             # whether the plugin checks the move before it is signed

    def row(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name, "verb": self.verb, "rationale": self.rationale}
        for key in ("phase", "shape"):
            if getattr(self, key):
                out[key] = getattr(self, key)
        out.update({k: True for k in ("draw", "call", "checked") if getattr(self, k)})
        return out


def _shape(raw: Any, depth: int = 0) -> dict[str, Any] | None:
    """A shape cleaned to the closed subset, or None when it is not one."""
    if not isinstance(raw, dict) or depth > MAX_DEPTH or raw.get("type") not in TYPES:
        return None
    out: dict[str, Any] = {"type": raw["type"]}
    for key in ("min", "max", "len", "sum"):
        if key in raw and _bound(raw[key]):
            out[key] = raw[key]
    for key in ("len_key", "sum_key"):
        if isinstance(raw.get(key), str) and _KEY.fullmatch(raw[key]):
            out[key] = raw[key]
    if isinstance(raw.get("max_len"), int) and not isinstance(raw["max_len"], bool):
        out["max_len"] = min(raw["max_len"], 2000)
    for key in ("of", "values"):
        if key in raw and (inner := _shape(raw[key], depth + 1)):
            out[key] = inner
    if isinstance(raw.get("keys"), dict):
        keys = {k: s for k, v in list(raw["keys"].items())[:MAX_FIELDS] if _KEY.fullmatch(str(k)) and (s := _shape(v, depth + 1))}
        out["keys"] = keys
    if "example" in raw and len(repr(raw["example"])) <= 120 and _plain(raw["example"]) \
            and not shape_problem(out, raw["example"]):
        out["example"] = raw["example"]
    return out


def clean_rows(rows: Any) -> list[dict[str, Any]]:
    """Declared rows from a relay (data), read the way a plugin may use them: unknown verbs, odd names and shapes outside
    the closed subset are left out."""
    out: list[dict[str, Any]] = []
    for raw in (rows if isinstance(rows, list) else [])[:MAX_ROWS]:
        if not isinstance(raw, dict) or raw.get("verb") not in VERBS or not _NAME.fullmatch(str(raw.get("name", ""))):
            continue
        row: dict[str, Any] = {"name": raw["name"], "verb": raw["verb"], "rationale": raw.get("rationale") is not False}
        if isinstance(raw.get("phase"), str) and _NAME.fullmatch(raw["phase"]):
            row["phase"] = raw["phase"]
        if raw.get("shape") and (shape := _shape(raw["shape"])):
            row["shape"] = shape
        row.update({k: True for k in ("draw", "call", "checked") if raw.get(k) is True})
        out.append(row)
    return out


def _number(value: Any) -> bool:
    return _bound(value)


def shape_problem(shape: dict[str, Any], value: Any, data: dict[str, Any] | None = None, where: str = "move") -> str:
    """Why `value` is not of this shape ("" when it is). `data` is the session's own data, for `len_key` and `sum_key`."""
    data = data or {}
    kind = shape.get("type")
    if kind in ("int", "number"):
        if not _number(value) or (kind == "int" and not isinstance(value, int)):
            return f"{where} must be {'a whole number' if kind == 'int' else 'a number'}"
        if "min" in shape and value < shape["min"] or "max" in shape and value > shape["max"]:
            return f"{where} must be {_range(shape)}"
        return ""
    if kind == "bool":
        return "" if isinstance(value, bool) else f"{where} must be true or false"
    if kind == "str":
        if not isinstance(value, str):
            return f"{where} must be text"
        return f"{where} is at most {shape['max_len']} characters" if len(value) > shape.get("max_len", 2000) else ""
    if kind == "list":
        if not isinstance(value, list):
            return f"{where} must be a list"
        want = shape.get("len", data.get(shape.get("len_key", ""), None))
        if _number(want) and len(value) != want:
            return f"{where} must have {int(want)} entries (it has {len(value)})"
        for i, item in enumerate(value):
            if "of" in shape and (why := shape_problem(shape["of"], item, data, f"entry {i + 1}")):
                return why
        total = shape.get("sum", data.get(shape.get("sum_key", ""), None))
        if _number(total) and all(_number(x) for x in value) and sum(value) != total:
            return f"{where} must add up to {total:g} (it adds up to {sum(value):g})"
        return ""
    if not isinstance(value, dict):
        return f"{where} must be an object"
    keys = shape.get("keys")
    if keys is not None and (extra := sorted(set(value) - set(keys))):
        return f"{where} has no field {extra[0]!r}: its fields are {', '.join(keys) or 'none'}"
    for name, inner in (keys or {}).items():
        if name in value and (why := shape_problem(inner, value[name], data, name)):
            return why
    for name, item in value.items():
        if "values" in shape and (why := shape_problem(shape["values"], item, data, name)):
            return why
    return ""


def _range(shape: dict[str, Any]) -> str:
    lo, hi = shape.get("min"), shape.get("max")
    return f"between {lo:g} and {hi:g}" if lo is not None and hi is not None else f"at least {lo:g}" if lo is not None else f"at most {hi:g}"


def example(shape: dict[str, Any], data: dict[str, Any] | None = None) -> str:
    """One line telling the shape, for a refusal: the declared example, else a description built from the shape."""
    if "example" in shape:
        return repr(shape["example"])
    kind = shape.get("type")
    if kind in ("int", "number"):
        return f"a {'whole ' if kind == 'int' else ''}number" + (f" {_range(shape)}" if "min" in shape or "max" in shape else "")
    if kind == "list":
        n = shape.get("len", (data or {}).get(shape.get("len_key", "")))
        return f"a list of {int(n) if _number(n) else 'some'} entries" + (" (" + example(shape["of"], data) + " each)" if "of" in shape else "")
    if kind == "dict":
        return "{" + ", ".join(f"{k}: {example(s, data)}" for k, s in (shape.get("keys") or {}).items()) + "}"
    return {"str": "text", "bool": "true or false"}.get(kind, "a value")


def row_of(rows: list[dict[str, Any]], verb: str, name: str = "") -> dict[str, Any] | None:
    return next((r for r in rows if r["verb"] == verb and (not name or r["name"] == name)), None)


def fill_draw(payload: dict[str, Any], data: dict[str, Any], now_ts: float) -> dict[str, Any]:
    """The round a drawn move names: five rounds ahead of now, and later than the round the last move (or the game)
    named; the agent types only its choice. A payload that already names one is left alone."""
    from emporia import rand
    if not isinstance(payload, dict) or "round" in payload:
        return payload
    moves = data.get("moves") or []
    last = moves[-1]["round"] if moves and isinstance(moves[-1], dict) and "round" in moves[-1] else (data.get("rand") or {}).get("round") or 0
    return {**payload, "round": max(rand.client_turn_round(now_ts), int(last) + 1)}
