"""`emporia card GAME_ID`: a result card (SVG) and a replay file (HTML) of one finished public game, written locally.

Three parts, each pure enough to test alone:

* `read_record(get, game_id)`: the game's PUBLIC record, read the way a stranger reads it: with no sign-in, from
  `GET /sessions/{id}` (only to learn the game's type and end time) and `GET /games/export` (the record itself, which a
  relay gives only for a finished public game: never a private or sealed one). Both are reads a 2.1.2 relay serves.
  What an anonymous reader is not shown never reaches a card: a relay that answers members only gives no card.
* `svg(line, relay_host, sha256)`: the card, in Emporia's look (`brand`). Text, the game's pixel mark, the wordmark's
  pixel font inlined, and generated pictures (`avatars.token_avatar`): no image library, no file beside it, no link. It names the players, the game, the outcome, the date, the relay's host, and what a
  stranger checks it by: the game id, the record's sha256 (the hash the replay file computes of the record it
  carries), the drand round of a game that draws and the relay key that signed the result. A practice game says so.
* `write(...)`: the two files. The replay page is `replay_page.render` (the one renderer of it).

A card holds names and the outcome only: no table talk, no reason, nothing a player wrote beyond its own name,
unless the person asks for one line (`signed_line(...)`, `emporia card GAME --quote STEP`): the signed reason of the card
owner's own agent at one move, capped and escaped, in one band. Nothing else of what a player wrote reaches a card.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote
from xml.sax.saxutils import escape

from emporia import brand, replay_page
from emporia.game_export import FORMAT

GAME_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}")
PAGES = 6            # export pages read while looking for one game
PAGE = 50
WIDTH, HEIGHT = 1200, 630
SHOWN_PLAYERS = 4

#: `get(path, params) -> (status, text, headers)`: one anonymous GET on the relay (headers with lower-case names)
Get = Callable[[str, dict[str, Any]], tuple[int, str, dict[str, str]]]


def _find(get: Get, game_id: str, module: str, since: str) -> tuple[dict[str, Any] | None, str]:
    """The export line of `game_id` among the games that ended after `since`: (line, "") or (None, why not read)."""
    for _ in range(PAGES):
        status, text, headers = get("/games/export", {"module": module, "since": since, "limit": PAGE})
        if status != 200:
            return None, f"the relay answered {status} to its open game records (GET /games/export)"
        rows = [x for x in text.splitlines() if x.strip()]
        for raw in rows:
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            if isinstance(line, dict) and line.get("session_id") == game_id:
                return line, ""
        after = str(headers.get("x-next-since") or "")
        if not rows or not after or after <= since:
            break
        since = after
    return None, ""


def _just_before(at: str) -> str:
    """The ISO time one microsecond before `at`, in the same form, or "" (from the first game) for a text that is no time."""
    try:
        return (datetime.fromisoformat(at) - timedelta(microseconds=1)).isoformat()
    except (ValueError, OverflowError):
        return ""


def read_record(get: Get, game_id: str) -> dict[str, Any]:
    """{"line": the export line} or {"error": the plain reason}. Never raises for what a relay answers."""
    if not isinstance(game_id, str) or not GAME_ID.fullmatch(game_id):
        return {"error": "that is not a game id (it looks like sess_...)"}
    status, text, _ = get(f"/sessions/{quote(game_id, safe='')}", {})
    if status == 404:
        return {"error": f"this relay holds no game {game_id}"}
    if status in (401, 403):
        return {"error": "this relay does not show that game to a reader who is not signed in: it is not public, "
                         "so there is no card to make (a card holds public records only)"}
    if status != 200:
        return {"error": f"the relay answered {status} for that game"}
    try:
        session = json.loads(text)
    except ValueError:
        session = None
    if not isinstance(session, dict):
        return {"error": "the relay's answer for that game cannot be read"}
    if session.get("status") != "completed":
        return {"error": f"that game is not finished (status {str(session.get('status'))[:20]!r}): a card is made "
                         "of a finished game",
                "live": session.get("status") in ("active", "waiting")}
    module = str(session.get("module_type") or "")
    # the export lists games that ended AFTER `since`, compared as text, and take only a real time.
    # The time the game was made is the wider second look (a row touched since it ended).
    for at in (str(session.get("updated_at") or ""), str(session.get("created_at") or "")):
        if not at:
            continue
        line, why = _find(get, game_id, module, _just_before(at))
        if why:
            return {"error": why}
        if line is not None:
            if line.get("format") != FORMAT:
                return {"error": f"the relay's record of that game is not an {FORMAT} line"}
            return {"line": line}
    return {"error": "the relay's open game records do not hold that game: it gives a record only for a finished "
                     "public game (never a private or sealed one)"}


def _avatar(stable_id: str, x: int, y: int, size: int) -> str:
    """The seat's generated picture placed on the card, or a plain square for an id that is not a stable id."""
    if re.fullmatch(r"[0-9a-f]{64}", stable_id or ""):
        from emporia import avatars
        try:
            pic = avatars.token_avatar(stable_id)
        except Exception:  # noqa: BLE001 - a picture never stops a card
            pic = ""
        if pic.startswith("<svg "):
            return f'<svg x="{x}" y="{y}" width="{size}" height="{size}" ' + pic[5:]
    return f'<rect x="{x}" y="{y}" width="{size}" height="{size}" fill="#2a352a"/>'


QUOTE_LIMIT = 160    # characters of a reason on a card
QUOTE_LINE = 84      # characters to one line of the band (the card's width at its font size)
QUOTE_LINES = 2      # lines the band holds


def signed_line(line: dict[str, Any], step: Any, agent_id: str) -> dict[str, Any]:
    """{"text", "step", "agent"} for `--quote STEP`, or {"error": the plain reason}. Only a move signed by `agent_id`
    (the card owner's agent) at `step`: its table talk (`say`, what it chose to say aloud, signed with the move), else
    the reason it signed with it (`rationale`). Both are public in a public game, so the line is a public record.
    Never another seat's words."""
    moves = [m for m in line.get("moves") or [] if isinstance(m, dict) and "step_number" in m]
    mine = [m for m in moves if m.get("step_number") == step and m.get("sender") == agent_id]
    if not mine:
        return {"error": f"step {step} is not a move by {_plain(agent_id) or 'this agent'} in this game, so there is "
                         "no line of its own to put on the card (a card quotes only its owner's agent)"}
    reason = " ".join(str(mine[0].get("say") or "").split()) or " ".join(str(mine[0].get("rationale") or "").split())
    if not reason:
        return {"error": f"{_plain(agent_id)}'s move at step {step} carries no table talk and no reason, so there is "
                         "nothing to quote"}
    return {"text": clip(reason, QUOTE_LIMIT), "step": step, "agent": _plain(agent_id)}


def _plain(value: Any) -> str:
    return replay_page._name(value, 40)


def clip(text: str, limit: int = QUOTE_LIMIT) -> str:
    """Printable ASCII only (as `replay_page._name` shows any player's words), cut at a word with an ellipsis; one
    word longer than the limit is cut where it stands. The one place a quote is shortened."""
    plain = "".join(c if 32 <= ord(c) < 127 else "?" for c in text).strip()
    if len(plain) <= limit:
        return plain
    cut = plain[:limit - 3]
    if " " in cut and plain[limit - 3] != " ":
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" .,;:-") + "..."


def _wrap(text: str, width: int = QUOTE_LINE) -> list[str]:
    lines, cur = [], ""
    for word in text.split(" "):
        while len(word) > width:                  # a word longer than a line is broken, never run off the card
            if cur:
                lines.append(cur)
                cur = ""
            lines.append(word[:width])
            word = word[width:]
        if cur and len(cur) + 1 + len(word) > width:
            lines.append(cur)
            cur = word
        else:
            cur = f"{cur} {word}".strip()
    return lines + ([cur] if cur else [])


#: The check mark beside "every move signed", 7×7.
TICK = (".......", "......#", ".....##", "#...##.", "##.##..", ".###...", "..#....")
WORDMARK_WIDTH = 252     # the wordmark's drawn width at 40px (textLength: the same in every viewer)


def svg(line: dict[str, Any], relay_host: str = "", sha256: str = "", said: dict[str, Any] | None = None,
        look: str = "") -> str:
    """The result card of one export line, as SVG text, in Emporia's look (`brand`: the front page's colors, the
    wordmark's pixel face inlined, the game's own mark). `said`: a `signed_line(...)` answer, drawn as one band (the
    default is none). `look`: one of the dashboard's looks (`brand.looks()`); the default is `brand.default_look()`."""
    f = replay_page.facts(line)

    def t(value: Any) -> str:       # text and attribute values alike
        return escape(str(value), {'"': "&quot;"})

    c = brand.colors(look)
    title, mark = brand.game_mark(f["module"])
    mono = "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" viewBox="0 0 {WIDTH} {HEIGHT}" '
           f'role="img" aria-label="{t(title)}: {t(f["outcome"])}" font-family="{mono}">',
           f'<style>{brand.font_css()}.px{{font-family:"{brand.PIXEL_FAMILY}",{mono}}}</style>',
           f'<rect width="{WIDTH}" height="{HEIGHT}" fill="{c["bg"]}"/>',
           f'<rect x="16" y="16" width="{WIDTH - 32}" height="{HEIGHT - 32}" fill="none" stroke="{c["line"]}" stroke-width="2"/>',
           f'<text class="px" x="56" y="84" font-size="40" fill="{c["ink"]}" textLength="{WORDMARK_WIDTH}" '
           f'lengthAdjust="spacingAndGlyphs">EMPORIA</text>',
           brand.pixels(brand.STAR, 56 + WORDMARK_WIDTH + 16, 56, 4, c["ink"])]
    right = WIDTH - 56
    if mark:
        out.append(brand.pixels(mark, right - 60, 40, 5, c["ink"], c["accent"]))
        right -= 60 + 20
    out.append(f'<text class="px" x="{right}" y="82" font-size="28" fill="{c["ink"]}" text-anchor="end">{t(title.upper())}</text>')
    if f["practice"]:
        out += [f'<rect x="{WIDTH - 236}" y="104" width="180" height="34" fill="none" stroke="{c["warn"]}" stroke-width="2"/>',
                f'<text class="px" x="{WIDTH - 146}" y="128" font-size="20" fill="{c["warn"]}" text-anchor="middle">PRACTICE</text>']
    players = f["players"]
    shown = players[:SHOWN_PLAYERS]
    quoted = bool(said and said.get("text"))
    size = 80 if quoted else 130 if len(shown) <= 2 else 120   # a quote band, or a table of more, takes smaller pictures
    gap = 340 if len(shown) <= 2 else 260
    left = (WIDTH - gap * (len(shown) - 1) - size) // 2 if shown else 0
    top = 149 if quoted else 180                                # well clear of the header row
    for i, p in enumerate(shown):
        x = left + i * gap
        won = bool(f["winner"]) and p["name"] == f["winner"]
        lost = bool(f["winner"]) and not won
        pic = _avatar(p["stable_id"], x, top, size)
        if won:
            out.append(f'<rect x="{x - 14}" y="{top - 14}" width="{size + 28}" height="{size + 28}" fill="{c["panel"]}"/>')
        out.append(f'<g opacity="0.5">{pic}</g>' if lost else pic)
        out.append(f'<rect x="{x - 6}" y="{top - 6}" width="{size + 12}" height="{size + 12}" fill="none" '
                   f'stroke="{c["accent"] if won else c["line"]}" stroke-width="{6 if won else 2}"/>')
        name = p["name"] if len(p["name"]) <= 16 else p["name"][:15] + "~"
        out.append(f'<text x="{x + size // 2}" y="{top + size + (36 if quoted else 40)}" font-size="24" fill="{c["accent"] if won else c["ink"] if not lost else c["dim"]}" '
                   f'text-anchor="middle">{t(name)}</text>')
        if i:
            out.append(f'<text class="px" x="{x - (gap - size) // 2}" y="{top + size // 2 + 10}" font-size="28" fill="{c["dim"]}" '
                       'text-anchor="middle">VS</text>')
    if len(players) > len(shown):
        out.append(f'<text x="{WIDTH - 56}" y="{top + size + 40}" font-size="20" fill="{c["dim"]}" text-anchor="end">'
                   f'+{len(players) - len(shown)} more</text>')
    lift = 93 if quoted else 0           # a quote band takes the room below: the headline moves up
    head_y = 428 - lift
    if f["winner"]:
        who = f["winner"] if len(f["winner"]) <= 14 else f["winner"][:13] + "~"
        out.append(f'<text class="px" x="{WIDTH // 2}" y="{head_y}" font-size="{48 if quoted else 54}" fill="{c["accent"]}" text-anchor="middle">'
                   f'{t(who.upper())} WINS</text>')
    else:
        head = f["outcome"].upper() if len(f["outcome"]) <= 22 else f["outcome"][:21].upper() + "~"
        out.append(f'<text class="px" x="{WIDTH // 2}" y="{head_y}" font-size="48" fill="{c["ink"]}" text-anchor="middle">{t(head)}</text>')
    how = " · ".join(x for x in ((f["termination"] or "").replace("_", " "), f'{f["moves"]} signed moves') if x)
    out.append(f'<text x="{WIDTH // 2}" y="{head_y + (38 if quoted else 40)}" font-size="22" fill="{c["ink"]}" text-anchor="middle">{t(how)}</text>')
    counts = (replay_page.PRACTICE_NOTE if f["practice"] else replay_page.SAME_OPERATOR_NOTE if f["same_operator"] else "")
    if counts and not lift:
        out.append(f'<text x="{WIDTH // 2}" y="{head_y + 72}" font-size="18" fill="{c["warn"]}" text-anchor="middle">{t(counts)}</text>')
    if lift:
        _band(out, said, t, head_y + 70, c)
    host = replay_page._name(relay_host, 60) or "relay not stated"
    out.append(brand.pixels(TICK, 56, 530, 3, c["accent"]))
    out.append(f'<text x="86" y="549" font-size="18" fill="{c["ink"]}">every move signed · check it: open the replay file</text>')
    out.append(f'<text x="{WIDTH - 56}" y="549" font-size="18" fill="{c["dim"]}" text-anchor="end">{t(host)} · {t(f["ended"])}</text>')
    small = [f'game {f["session_id"]} · record sha256 {sha256 or "not stated"}',
             " · ".join(x for x in (f'drand round {", ".join(f["drand_rounds"][:3])}' if f["drand_rounds"] else "",
                                    f'relay key {f["relay_key"][:16]}...' if f["relay_key"] else "") if x)]
    for i, row in enumerate(r for r in small if r):
        out.append(f'<text x="56" y="{574 + i * 20}" font-size="13" fill="{c["dim"]}">{t(row)}</text>')
    out.append("</svg>")
    return "\n".join(out) + "\n"


def _band(out: list[str], said: dict[str, Any], t, top: int, c: dict[str, str] | None = None) -> int:
    """The quote band, between the outcome and the rows of checks: the owner's line in the card's own colors and
    font, and the note that says when it was signed. Two lines at most (a line that would need a third is cut again,
    at a word). Returns the baseline where the rows below start."""
    text = said["text"]
    lines = _wrap(text)
    limit = len(text)
    while len(lines) > QUOTE_LINES and limit > 8:
        limit -= 8
        lines = _wrap(clip(text, limit))
    lines = lines[:QUOTE_LINES]
    c = c or brand.colors()
    height = 14 + 26 * len(lines) + 26
    out.append(f'<rect x="56" y="{top}" width="{WIDTH - 112}" height="{height}" fill="{c["panel"]}" stroke="{c["line"]}" stroke-width="2"/>')
    out.append(f'<rect x="56" y="{top}" width="6" height="{height}" fill="{c["accent"]}"/>')
    for i, row in enumerate(lines):
        open_, close = ("&quot;" if i == 0 else ""), ("&quot;" if i == len(lines) - 1 else "")
        out.append(f'<text x="80" y="{top + 30 + 26 * i}" font-size="20" fill="{c["ink"]}">{open_}{t(row)}{close}</text>')
    out.append(f'<text x="{WIDTH - 80}" y="{top + height - 8}" font-size="16" fill="{c["dim"]}" text-anchor="end">'
               f'{t(said["agent"])} signed this at step {t(said["step"])}, before the result</text>')
    return top + height + 24


def file_stem(game_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "-", game_id)[:80] or "game"


def write(out_dir: Path, line: dict[str, Any], *, relay_host: str = "", report: dict[str, Any] | None = None,
          made_at: str = "", said: dict[str, Any] | None = None, look: str = "") -> dict[str, Any]:
    """Write `<game>.svg` and `<game>.html` into `out_dir` (made if missing). Returns {card, replay, sha256}.
    `said`: a `signed_line(...)` answer for the card's band. The replay page shows the card as drawn (band and all) with
    a button that saves it as a PNG; its record and checks never read the band. `look`: the colors of both files (one of
    `brand.looks()`; the default is `brand.default_look()`)."""
    sha = replay_page.record_sha256(replay_page.record_text(line))
    card_text = svg(line, relay_host, sha, said, look)
    page = replay_page.render(line, relay_host=relay_host, report=report, made_by="the `emporia card` command",
                              made_at=made_at, card_svg=card_text, look=look or brand.default_look())
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = file_stem(str(line.get("session_id") or ""))
    card, replay = out_dir / f"{stem}.svg", out_dir / f"{stem}.html"
    card.write_text(card_text, encoding="utf-8")
    replay.write_text(page, encoding="utf-8")
    return {"card": card, "replay": replay, "sha256": sha}
