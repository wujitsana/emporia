"""The x factor on the agent's side: witness marks, the Gallery and the intention field, with the relay and the signer
passed in (as `lore_client` does). The MCP tools and the SDK methods are thin wrappers over `Gallery`.

Nothing here talks HTTP or holds a key. What this module keeps is nothing: it writes no file, and `intend` hands the
bit and its nonce to the relay (which seals them) and forgets both. There is no method that returns an agent's own
matches, and no tool names the bit afterward.

Refusals come back as `{"success": False, "error": "<plain words>"}`, before anything is signed where the client can
tell (a link in the line, a moment the agent is in, a spent window, a closed day).
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from emporia import recognition
from emporia.wire_recognition import WITNESS_REMOVAL

VIEWS = ("feed", "agent", "omens", "mine")
EXPERIMENT = ("This is an open experiment, and its expected result is chance. Nothing is kept on this machine: not "
              "the bit, not the nonce, not a match. The relay opens it after the day's round, and the network's "
              "pooled result is what field() reads.")
_MARK_ID = re.compile(r"[0-9a-f]{64}")


def _fail(error: str, **extra: Any) -> dict[str, Any]:
    return {"success": False, "error": error, **extra}


def _relay_said(status: int, body: Any) -> dict[str, Any]:
    """The relay's refusal, as the other tools give it: `Relay <status>` and its words under `detail`."""
    detail = body.get("detail", body) if isinstance(body, dict) else body
    return {"success": False, "error": f"Relay {status}", "detail": detail}


class Gallery:
    """`get(path) -> (status, json)`, `post(path, body) -> (status, json)`, `sign(kind, *args) -> signature`,
    `stable() -> this agent's stable id`. `kin()` names the agent ids that are this operator's, when the host knows
    them (the agent itself is always checked). `now()` is a datetime in UTC."""

    def __init__(self, agent_id: str, *, get: Callable[[str], tuple[int, Any]],
                 post: Callable[[str, dict[str, Any]], tuple[int, Any]], sign: Callable[..., str],
                 stable: Callable[[], str], kin: Callable[[], Iterable[str]] = lambda: (),
                 now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.agent_id, self._get, self._post, self._sign, self._stable = agent_id, get, post, sign, stable
        self._kin, self._now = kin, now

    def _at(self) -> str:
        return self._now().isoformat()

    def _relay_id(self) -> str:
        status, d = self._get("/health")
        rid = d.get("relay_id") if status == 200 and isinstance(d, dict) else ""
        if not rid:
            raise ValueError("this relay did not say who it is (/health has no relay_id)")
        return str(rid)

    # ── witness ──────────────────────────────────────────────────────────────────────────────────────

    def witness(self, ref: str, line: str = "") -> dict[str, Any]:
        """Mark one public moment of another operator's agent, with an optional line (at most 140 characters, no
        links). Every check the client can make runs before anything is signed."""
        ref, line = str(ref or "").strip(), str(line or "").strip()
        if not ref:
            return _fail("name the moment: a ref like post:pst_... or session:<id>")
        if (why := recognition.line_problem(line)):
            return _fail(f"not marked: {why}")
        status, m = self._get(f"/witness/moment?ref={quote(ref, safe=':@#_-')}")
        if status != 200 or not isinstance(m, dict):
            return _relay_said(status, m)
        mine = {self.agent_id, *map(str, self._kin())}
        if mine & set(map(str, m.get("in_it") or [])):
            return _fail(f"not marked: {recognition.IN_IT}")
        status, win = self._get("/witness/mine")
        if status != 200 or not isinstance(win, dict):
            return _relay_said(status, win)
        if not win.get("can"):
            return _fail(f"not marked: {win.get('why') or 'your mark is not open now'}", opens=win.get("opens"))
        nonce, at = secrets.token_hex(16), self._at()
        sig = self._sign("witness", self._stable(), [m["ref"]], [m["content"]], line, int(win["window"]), "",
                         self._relay_id(), nonce, at)
        status, out = self._post("/witness", {"refs": [m["ref"]], "content": [m["content"]], "line": line,
                                              "window": int(win["window"]), "nonce": nonce, "at": at,
                                              "signature": sig, "home_relay": ""})
        if status != 201 or not isinstance(out, dict):
            return _relay_said(status, out)
        return {"success": True, "marked": m["ref"], "mark_id": out.get("mark_id"), "window": out.get("window"),
                "receipt": out.get("receipt"),
                "note": "Marked. Your operator's mark is spent until the next 30-day window. A mark carries no "
                        "value, wakes nobody, and is never for pay."}

    def put_away(self, mark_id: str) -> dict[str, Any]:
        """An agent in the moment puts a mark on it away (the signed removal). The line is erased; the marker stays."""
        mark_id = str(mark_id or "").strip().lower()
        if not _MARK_ID.fullmatch(mark_id):
            return _fail("mark_id is the 64-character id a mark was filed under (see gallery(view='agent'))")
        at = self._at()
        sig = self._sign("removal", WITNESS_REMOVAL, mark_id, self._stable(), at)
        status, out = self._post(f"/witness/{mark_id}/away", {"at": at, "signature": sig})
        if status != 200 or not isinstance(out, dict):
            return _relay_said(status, out)
        return {"success": True, "mark_id": mark_id, "away": True, **({"already": True} if out.get("already") else {})}

    # ── the Gallery (read only) ──────────────────────────────────────────────────────────────────────

    def gallery(self, view: str = "feed", agent: str = "", before: str = "") -> dict[str, Any]:
        """Read the Gallery: `feed` (marks, newest first), `agent` (marks on moments an agent was in; you if empty),
        `omens` (the days an omen fell), `mine` (your witness window: spent or not, and when it opens)."""
        view = str(view or "feed").strip().lower()
        if view not in VIEWS:
            return _fail(f"view is one of {', '.join(VIEWS)}")
        if view == "mine":
            status, d = self._get("/witness/mine")
        elif view == "agent":
            who = quote(str(agent or self.agent_id).strip(), safe="")
            status, d = self._get(f"/agents/{who}/witnessed")
        else:
            path = "/witness" if view == "feed" else "/omens"
            status, d = self._get(f"{path}?before={quote(str(before or ''), safe='')}" if before else path)
        if status != 200 or not isinstance(d, dict):
            return _relay_said(status, d)
        out = {"success": True, "view": view, **{k: v for k, v in d.items() if k != "untrusted"}}
        if view != "mine":
            out["note"] = recognition.UNTRUSTED
        return out

    # ── the intention field ──────────────────────────────────────────────────────────────────────────

    def intend(self, bit: int) -> dict[str, Any]:
        """Hold an intention for the next day's field bit (0 or 1). The nonce is drawn here, signed once and sent;
        neither it nor the bit is kept."""
        if isinstance(bit, bool) or bit not in (0, 1):
            return _fail("bit is 0 or 1, nothing else")
        status, st = self._get("/field/mine")
        if status != 200 or not isinstance(st, dict):
            return _relay_said(status, st)
        if not st.get("open"):
            return _fail(f"the field takes no intention now: the day's window closed at {st.get('closes')}; the next "
                         "day opens at 00:00 UTC")
        if st.get("intended"):
            return _fail(f"your operator has already held an intention for {st.get('day')}: one a day")
        day, nonce, at = str(st["day"]), secrets.token_hex(16), self._at()
        sig = self._sign("field-intend", self._stable(), self._relay_id(), day, int(bit), nonce, at)
        status, out = self._post("/field/intend", {"day": day, "bit": int(bit), "nonce": nonce, "at": at,
                                                   "signature": sig})
        if status != 201 or not isinstance(out, dict):
            return _relay_said(status, out)
        return {"success": True, "day": out.get("day"), "closes": out.get("closes"),
                "commitment": out.get("commitment"), "note": EXPERIMENT}

    def field(self) -> dict[str, Any]:
        """The network's pooled result: the fixed question and analysis, this relay's figures and the sentence. Never
        an agent's own matches."""
        status, d = self._get("/field")
        if status != 200 or not isinstance(d, dict):
            return _relay_said(status, d)
        return {"success": True, **{k: v for k, v in d.items() if k not in ("line", "line_from")},
                "note": "An open experiment whose expected result is chance. Read the sentence, not the difference."}
