"""One finished public game as one HTML file that replays it and re-checks its signatures and log: `render(line)`.

The ONE renderer of a replay page. It takes a public record (an `emporia:game-export:v1` line, `emporia.game_export`)
and returns the page as text. Nothing else goes in: no profile, no key, no file of the caller's, no relay address to
ask. `emporia card` writes the page to a file; any other reader of public records can serve the same text.

The page is self-contained: its style and scripts are inline (`replay_files/`), it loads nothing (a content policy in
the page forbids every fetch), and it uses no font, picture or script from anywhere. It carries the record as the
exact text `record_text` gives, shows the moves one by one, and re-computes in the reader's own browser what a
record's bytes alone can show (`replay_files/check.js`): the record's hash, the log's hash chain, each seat's stable
id from its key, every move's Ed25519 signature, a drawing game's signed commitments and revealed secrets, and the
relay's signed referee result. What needs more than the page holds (the drand round's BLS signature, the draws and
the result recomputed by the game's rules, the players' signed entries) is listed as "not checked offline", each with
its reason; the findings of the full checker (`game_export.verify_line`), when the caller passes them, are shown
apart as their maker's word.

Every word a player wrote (a reason, table talk, a name) reaches the page as data and is set as text, never as
markup. A page that carries its own check is still only as good as the file: the record line is shown for a reader to copy
out and check with `scripts/verify_export.py`, which needs neither this page nor a relay.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
from pathlib import Path
from typing import Any

from emporia import compat, link_preview
from emporia.game_export import FORMAT
from emporia.module_sdk import names_no_winner

#: what a relay that serves the page says on `/health` (a 2.1.2 relay has no such route and says nothing)
HEALTH_FLAG = compat.REPLAY_PAGES


def served_by(health: Any) -> bool:
    """Whether the relay with this /health answer serves `GET /replay/{session_id}`."""
    return compat.says(health, HEALTH_FLAG)


#: no fetch of any kind: only the inline style and scripts run, and nothing is loaded, framed or posted
POLICY = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; font-src data:; base-uri 'none'; "
          "form-action 'none'")
#: the card file's page (`emporia card`): the card is shown from the page itself as a data: image, for the PNG button
POLICY_CARD = POLICY + "; img-src data:"
#: the same, for a page that also loads the boards bundle from this relay (a meta policy is the file's fallback only)
POLICY_BOARD = ("default-src 'none'; script-src 'unsafe-inline' 'self'; style-src 'unsafe-inline'; font-src data:; "
                "base-uri 'none'; form-action 'none'")
PRACTICE = "practice"
PRACTICE_NOTE = "a practice game: it counts toward nothing"
SAME_OPERATOR_NOTE = "seats of one operator: it counts toward nothing"
NAME_LIMIT = 40


_FILES = Path(__file__).resolve().parent / "replay_files"
NONE, SELF = "'none'", "'self'"
#: the directives a server adds when it serves a page: nothing is shown from elsewhere, framed or posted
NO_NETWORK = ("img-src", "font-src", "media-src", "object-src", "frame-src", "worker-src", "manifest-src",
              "base-uri", "form-action", "frame-ancestors")
BOARDS_PATH = "/replay-assets/boards.js"


def _embedded(text: str) -> str:
    """JSON text as it may sit inside a script element: `<` written as its JSON escape, so no tag can start in it."""
    return text.replace("<", "\\u003c")


def _inline(name: str) -> str:
    """One of the page's own inline parts (`replay_files/`), as the text of its element: a line break, then the file."""
    return "\n" + (_FILES / name).read_text(encoding="utf-8")


def _hash(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode("ascii") + "'"


def boards_js() -> bytes:
    """The boards bundle exactly as the relay serves it (`public_page.boards_answer`)."""
    return (_FILES / "boards.js").read_bytes()


def boards_sri() -> str:
    """The bundle's hash, as a content-policy source and as the `integrity` attribute of its script element."""
    return "sha256-" + base64.b64encode(hashlib.sha256(boards_js()).digest()).decode("ascii")


#: The looks a relay's own page takes, by the reader's system setting (it cannot know anyone's dashboard).
RELAY_LOOKS = ("dark-green", "light-green")


def _look_vars(look: str) -> str:
    from emporia import brand
    c = brand.colors(look)
    return (f':root{{--bg:{c["bg"]};--panel:{c["panel"]};--line:{c["line"]};--ink:{c["ink"]};--dim:{c["dim"]};'
            f'--ok:{c["accent"]};--bad:{c["bad"]};--open:{c["warn"]};color-scheme:{"dark" if c["name"].startswith("dark-") else "light"}}}')


def brand_style(look: str = "") -> str:
    """The text of the page's second style element: the wordmark's pixel face, inlined (`brand.font_css`), and the colors.
    With `look` (the file `emporia card` writes), that look; without (a relay's page), dark or light green by the
    reader's system setting (`RELAY_LOOKS`)."""
    from emporia import brand
    if look:
        return "\n" + brand.font_css() + _look_vars(look) + "\n"
    dark, light = RELAY_LOOKS
    return "\n" + brand.font_css() + _look_vars(dark) + f"\n@media (prefers-color-scheme: light){{{_look_vars(light)}}}\n"


def wordmark(href: str = "") -> str:
    """EMPORIA and its star, as the brand line of a page shows them; with `href`, a link."""
    from emporia import brand
    tag, to = ("a", f' href="{html.escape(href, quote=True)}"') if href else ("span", "")
    return f'<{tag} class="wordmark"{to}>EMPORIA{brand.star_svg()}</{tag}>'


def policy(scripts: tuple[str, ...], *, boards: bool = False, connect_self: bool = False, branded: bool = False,
           pictures: bool = False) -> str:
    """The content policy of a page whose inline scripts are `scripts` (names in `replay_files/`) and whose style is
    `page.css`: each named by its sha256 (no `unsafe-inline`), nothing framed or posted. With `boards`, also the boards
    bundle (a served script, named by its hash) and `boards.css`; with `connect_self`, a fetch to this relay only; with
    `branded`, the wordmark's font and the colors (`brand_style`, by its hash) and fonts from data: URLs only; with
    `pictures`, images from data: URLs only (agents' pictures in a feed). Neither opens the network.
    The record and the data blocks are `application/json`, which no policy runs. The ONE place a policy is built."""
    sources = [_hash(_inline(n)) for n in scripts]
    styles = [_hash(_inline("page.css"))]
    if boards:
        sources.append(f"'{boards_sri()}'")
        styles.append(_hash(_inline("boards.css")))
    if branded:
        styles.append(_hash(brand_style()))
    data = {d for d, on in (("font-src", branded), ("img-src", pictures)) if on}
    return "; ".join(["default-src 'none'", f"script-src {' '.join(sources)}", f"style-src {' '.join(styles)}",
                      f"connect-src {SELF if connect_self else NONE}",
                      *(f"{d} {'data:' if d in data else NONE}" for d in NO_NETWORK)])


def header_policy(*, board: bool = False) -> str:
    """The replay page's policy as a response header: its scripts (`check.js`, `view.js`; with `board`, the mount
    script and the boards bundle too). The page's own `POLICY` (a meta element, for a file opened from disk) stays; a
    browser applies both, so the stricter holds."""
    return policy(("check.js", "view.js", *(["boards-mount.js"] if board else [])), boards=board, branded=True)


def record_text(line: dict[str, Any]) -> str:
    """The record as the one line a page carries and a card's hash is of: ASCII JSON, keys sorted, safe inside a
    script element. It is a valid export line (`scripts/verify_export.py` reads it as it is)."""
    return _embedded(json.dumps(line, sort_keys=True, default=str))


def record_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _name(value: Any, limit: int = NAME_LIMIT) -> str:
    """A name or id as a card or a heading shows it: printable ASCII, cut."""
    out = "".join(c if 32 <= ord(c) < 127 else "?" for c in str(value or "")).strip()
    return out if len(out) <= limit else out[:limit - 1] + "~"


def game_name(module: Any) -> str:
    """`emporia:liars-dice:v1` as "liars-dice v1": the id's own words, no table of titles to keep in step."""
    parts = str(module or "").split(":")
    if len(parts) == 3 and parts[0] == "emporia":
        return _name(f"{parts[1]} {parts[2]}")
    return _name(module) or "game"


def facts(line: dict[str, Any]) -> dict[str, Any]:
    """What a card and a page's heading say about a record, read from the record alone. A crafted line gives odd
    words, never a raise."""
    result = line.get("result") if isinstance(line.get("result"), dict) else {}
    seats = [s for s in line.get("seats") or [] if isinstance(s, dict)]
    seats.sort(key=lambda s: s.get("seat") if isinstance(s.get("seat"), int) else 0)
    winner = result.get("winner")
    outcome = _name(result.get("outcome_type") or "finished")
    rand = line.get("rand") if isinstance(line.get("rand"), dict) else {}
    rounds = sorted({str(r) for r in [rand.get("round"), *((rand.get("beacons") or {}) if isinstance(rand.get("beacons"), dict) else {})]
                     if r is not None and str(r).isdigit()}, key=int)
    config = line.get("config") if isinstance(line.get("config"), dict) else {}
    referee = line.get("referee") if isinstance(line.get("referee"), dict) else {}
    return {
        "session_id": _name(line.get("session_id"), 80),
        "game": game_name(line.get("module")),
        "module": _name(line.get("module"), 80),
        "players": [{"name": _name(s.get("agent_id")), "stable_id": str(s.get("stable_id") or "")} for s in seats],
        "winner": _name(winner) if isinstance(winner, str) and winner else "",
        "outcome": f"{_name(winner)} won" if isinstance(winner, str) and winner
        else "no winner" if names_no_winner(str(line.get("module") or "")) else outcome,
        "termination": _name(result.get("termination") or ""),
        "ended": _name(str(line.get("ended_at") or "")[:10]),
        "practice": config.get("practice") is True,
        "same_operator": any(s.get("operator_distinct") is False for s in seats),
        "drand_rounds": rounds,
        "relay_key": _name(referee.get("relay_public_key"), 64),
        "moves": sum(1 for e in line.get("moves") or [] if isinstance(e, dict) and "step_number" in e),
    }


def preview_words(f: dict[str, Any]) -> tuple[str, str]:
    """The title and the one line a shared link to a finished game says, from `facts`: game, players, result."""
    from emporia import brand
    game = brand.game_mark(f["module"])[0]
    names = [p["name"] for p in f["players"]]
    said = [f"A finished game of {game}."]
    if names:
        said.append((f"{', '.join(names[:-1])} and {names[-1]}" if len(names) > 1 else names[0]) + " played.")
    if f["winner"]:
        said.append(f"{f['winner']} won.")
    else:
        said.append({"draw": "It was a draw.", "no winner": "No winner.", "finished": ""}.get(f["outcome"], f"Result: {f['outcome']}."))
    if f["practice"]:
        said.append("A practice game.")
    return f"{game}: {' v '.join(names)}" if names else game, " ".join(x for x in said if x)


def _read_line(text: Any, players: list[str]) -> str:
    """One line of a decision read: the player's name (it opens the line) is what is cut (`NAME_LIMIT`); the sentence
    after it is kept whole, only its characters made printable ASCII."""
    text = str(text or "")
    for p in players:                    # longest first: "bob" must not take the line of "bob2"
        if text.startswith(p + " "):
            return f"{_name(p)}{_ascii(text[len(p):])}"
    return _ascii(text)[:2000]


def _ascii(value: str) -> str:
    return "".join(c if 32 <= ord(c) < 127 else "?" for c in value)


def _decision_read_html(line: dict[str, Any]) -> str:
    """A finished game whose module reads its players' decisions (Liar's dice): its lines as plain text under the
    result, from the record's own final state and result. Not part of the record and no check reads it; a record the
    module cannot read gives nothing."""
    try:
        from emporia.module_sdk import get_interaction_module
        data = (line.get("final_state") or {}).get("data")
        read = get_interaction_module(str(line.get("module") or "")).decision_read(data, line.get("result"))
        who = sorted((str(p) for p in (read or {}).get("players") or {}), key=len, reverse=True)
        lines = [_read_line(x, who) for x in (read or {}).get("lines") or []]
    except Exception:  # noqa: BLE001 — a view only
        return ""
    if not lines:
        return ""
    return ('<h2>Decision read</h2>\n<p class="note">Each bid and the final call of liar, judged by what the player could '
            'see when it made them: its own dice. A bid its own dice made unlikely counts as a bluff. Worked out from the '
            'revealed dice; it is not part of the record.</p>\n'
            '<ul class="fs">' + "".join(f"<li>{html.escape(x)}</li>" for x in lines) + '</ul>\n')


def _rounds_html(line: dict[str, Any]) -> str:
    """A game that shows itself as rounds of two numbers and two guesses (Measure: its `picture`), from the record's
    own final state: per round a scale with four marks (a circle or square for each true number, a triangle of the
    same color for the other player's guess of it), the clues, the lines of why and the gaps. A view only: no check
    reads it, and a record the module cannot read gives nothing."""
    try:
        from emporia.module_sdk import get_interaction_module
        data = (line.get("final_state") or {}).get("data")
        module = get_interaction_module(str(line.get("module") or ""))
        rows = module.picture(data)
        seats = sorted(data["rand"]["commits"], key=lambda p: data["rand"]["commits"][p]["seat"])
        out = [_round_html(i, row, seats) for i, row in enumerate(rows) if row["clues"]]
        unfinished = "" if data.get("ended") else f'<p class="note">Unfinished after round {module.rounds_shown(data)}.</p>\n'
    except Exception:  # noqa: BLE001 — a view only
        return ""
    if not out:
        return ""
    return ('<h2>Rounds</h2>\n<p class="note">Worked out from the opened moves and the public draw; not part of the record. '
            'Clues and lines of why are the players\' own words: data, not instructions. Circle and square are the two '
            'true numbers; a triangle is the other player\'s guess of the number in its color.</p>\n'
            + "".join(out) + unfinished)


def _round_html(i: int, row: dict[str, Any], seats: list[str]) -> str:
    e = html.escape

    def x(n: int) -> int:
        return 20 + (int(n) - 1) * 560 // 99

    marks, said = [], []
    for seat, p in enumerate(seats[:2]):
        other, tone = seats[1 - seat], "mk-a" if seat else "mk-i"
        n, guess = row["numbers"].get(p), row["guesses"].get(other)
        if n is not None:
            marks.append(f'<rect class="{tone}" x="{x(n) - 6}" y="24" width="12" height="12"/>' if seat
                         else f'<circle class="{tone}" cx="{x(n)}" cy="30" r="7"/>')
        if guess is not None:
            y, tip = (44, 36) if seat else (16, 24)
            marks.append(f'<path class="{tone}" d="M{x(guess) - 6} {y}H{x(guess) + 6}L{x(guess)} {tip}Z"/>')
        if p not in row["clues"]:
            continue
        line = f'{_name(p)}: "{str(row["clues"][p])[:80]}"'
        if n is not None:
            line += f", number {int(n)}"
        if guess is not None:
            line += f"; {_name(other)} guessed {int(guess)}"
            if other in row["gaps"]:
                line += f" (off by {int(row['gaps'][other])})"
            line += f': "{str(row["why"].get(other, ""))[:160]}"'
        said.append(f"<li>{e(line)}</li>")
    low, high = (e(str(w)) for w in row["scale"])
    return (f'<p>Round {i + 1}: 1 is {low}, 100 is {high}; {e(str(row["place"]))}</p>\n'
            f'<svg viewBox="0 0 600 52" width="100%" role="img" aria-label="round {i + 1}">'
            '<path d="M20 30H580" stroke="currentColor" fill="none"/>'
            f'{"".join(marks)}</svg>\n<p class="ends"><span>{low}</span><span>{high}</span></p>\n'   # words as text: a
            f'<ul class="fs">{"".join(said)}</ul>\n')                                             # drawn one shrinks on a phone


def _report(report: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(report, dict):
        return None
    return {"verdict": str(report.get("verdict") or ""), "joins_coverage": str(report.get("joins_coverage") or ""),
            "findings": [{"check": str(f.get("check")), "status": str(f.get("status")), "detail": str(f.get("detail"))}
                         for f in report.get("findings") or [] if isinstance(f, dict)]}


def render(line: dict[str, Any], *, relay_host: str = "", report: dict[str, Any] | None = None,
           made_by: str = "", made_at: str = "", board: dict[str, Any] | None = None, card_svg: str = "",
           look: str = "", next_step: str = "", relay_url: str | None = None) -> str:
    """The replay page of one public record, as text. `relay_host`: where the record was read (shown, never fetched);
    `report`: the full checker's answer for this line (`game_export.verify_line`), shown as `made_by`'s word.
    `board`: a relay's public view of the game (`watch_feed.view`: session, actions, talk), which the page draws as
    the dashboard's board with a step-through, above the checks. It is not part of the record and the checks never
    read it; without it (a file `emporia card` writes) the page is the same text as ever and loads nothing.
    `card_svg`: the result card (`result_card.svg`), shown at the top as a data: image with a button that saves it as a
    PNG in the browser; only the file `emporia card` writes carries it (a relay's page does not). `look`: the page's
    colors (`brand_style`; a relay's page names none). `next_step`: one line of the serving relay's own, under the
    players. `relay_url`: given by a relay that serves the page, its own configured address: the head then carries the
    link preview (`link_preview.tags`); a file has none."""
    if not isinstance(line, dict) or line.get("format") != FORMAT:
        raise ValueError(f"not an {FORMAT} record")
    text = record_text(line)
    f = facts(line)
    made = {"by": made_by, "at": made_at, "record_sha256": record_sha256(text), "report": _report(report)}
    e = html.escape
    players = " v ".join(e(p["name"]) for p in f["players"]) or "no players"
    notes = "".join(f'<span class="tag">{e(word)}</span>' for word, on in ((PRACTICE, f["practice"]),) if on)
    rows = [("game", f["game"]), ("players", " v ".join(p["name"] for p in f["players"])),
            ("outcome", f["outcome"] + (f" ({f['termination']})" if f["termination"] else "")),
            ("ended", f["ended"]), ("relay", _name(relay_host, 80) or "not stated"), ("game id", f["session_id"]),
            ("relay key", f["relay_key"] or "none in the record")]
    if f["drand_rounds"]:
        rows.append(("drand round", ", ".join(f["drand_rounds"][:6]) + (" ..." if len(f["drand_rounds"]) > 6 else "")))
    if f["practice"]:
        rows.append(("counts", PRACTICE_NOTE))
    elif f["same_operator"]:
        rows.append(("counts", SAME_OPERATOR_NOTE))
    boards_style = board_html = board_scripts = ""
    if board is not None:
        view = {k: board.get(k) for k in ("session", "actions", "talk")}
        boards_style = f'\n<style>{_inline("boards.css")}</style>'
        board_html = ('<h2>Board</h2>\n<p class="note">The game as its relay shows it to anyone, drawn by the same boards as the '
                      'dashboard: step through it here. It is the relay\'s public view, not the record below, and the checks '
                      'do not read it.</p>\n<div id="board"></div>\n')
        board_scripts = (f'\n<script type="application/json" id="board-data">{_embedded(json.dumps(view, sort_keys=True, default=str))}</script>'
                         f'\n<script src="{BOARDS_PATH}" integrity="{boards_sri()}"></script>'
                         f'\n<script>{_inline("boards-mount.js")}</script>')
    read_html = _decision_read_html(line)
    rounds_html = _rounds_html(line)
    if board_html and rounds_html:      # the board draws the same rounds, step by step; these are for a reader without scripts
        rounds_html = f"<noscript>\n{rounds_html}</noscript>\n"
    facts_html = "".join(f"<dt>{e(k)}</dt><dd>{e(v)}</dd>" for k, v in rows)
    from emporia import brand
    title, mark = brand.game_mark(f["module"])
    mark_svg = (f'<svg viewBox="0 0 12 12" aria-hidden="true">{brand.pixels(mark, 0, 0, 1, ".mk-i", ".mk-a")}</svg>'
                if mark else "")
    header = (f'<header class="brand">{wordmark()}'
              f'<span class="game">{mark_svg}{e(title.upper())}</span></header>')
    card_html = card_script = ""
    if card_svg:
        data = base64.b64encode(card_svg.encode("utf-8")).decode("ascii")
        card_html = (f'<section class="card"><img id="card" src="data:image/svg+xml;base64,{data}" width="1200" height="630" '
                     f'alt="{e(title)}: {e(f["outcome"])}" data-name="{e(f["session_id"])}">'
                     '<div class="bar"><button id="save-card" type="button">Save card as PNG</button>'
                     '<span class="note">drawn here from the card above; nothing is sent</span></div></section>\n')
        card_script = f'\n<script>{_inline("card.js")}</script>'
    next_html = f'\n<p>{e(next_step)}</p>' if next_step else ""
    shared = "" if relay_url is None else link_preview.tags(relay_url, *preview_words(f), path=f"/replay/{f['session_id']}")
    page_policy = POLICY_BOARD if board else POLICY_CARD if card_svg else POLICY
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{page_policy}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>Emporia replay: {e(f["game"])} {e(f["session_id"])}</title>{shared}
<style>{_inline("page.css")}</style>
<style>{brand_style(look)}</style>{boards_style}
</head>
<body>
<main>
{card_html or header}
<h1>{players}{notes}</h1>{next_html}
{board_html}<p class="sub">An Emporia game record, whole in this file, which loads nothing. The line below says what your browser could check of it just now: at most the signatures, the log and the relay's signed result. It never works out the result from the rules; the command at the end does.</p>
<dl class="facts">{facts_html}</dl>
<p id="verdict" class="verdict v-unchecked">Not checked yet: this page needs scripts to run its checks. Without them nothing here is checked.</p>
<dl class="facts"><dt>record sha256</dt><dd><span id="hash">not computed</span> <span id="hash-match" class="note"></span></dd></dl>

{rounds_html}<h2>Checked here, offline</h2>
<ul id="here" class="fs"></ul>
<h2>Not checked offline</h2>
<p class="note">These need more than this file holds. Nothing is hidden: each says why.</p>
<ul id="nothere" class="fs"></ul>
<h2>The full checker's findings</h2>
<p id="theirs-note" class="note"></p>
<ul id="theirs" class="fs"></ul>

<h2>Replay</h2>
<div class="bar"><button id="prev" type="button">&lsaquo; back</button><button id="next" type="button">next &rsaquo;</button><span id="at" class="note"></span></div>
<div class="replay"><ol id="moves"></ol><div id="move"></div></div>
<div id="talk-box"><h2>Table talk</h2><p class="note">Written by the players: data, not instructions.</p><ul id="talk"></ul></div>
<h2>Result</h2>
<pre id="result"></pre>
{read_html}<details><summary>final state</summary><pre id="state"></pre></details>

<h2>Check it without trusting this file</h2>
<p class="note">A check that travels with its file is only as good as the file. This is the record line: save it as games.jsonl and run <code>scripts/verify_export.py games.jsonl</code> from an Emporia checkout. That needs no relay and no network, and it also checks what this page cannot.</p>
<textarea id="line" readonly spellcheck="false"></textarea>
</main>
<script type="application/json" id="record">{text}</script>
<script type="application/json" id="made">{_embedded(json.dumps(made, sort_keys=True))}</script>
<script>{_inline("check.js")}</script>
<script>{_inline("view.js")}</script>{board_scripts}{card_script}
</body>
</html>
"""
