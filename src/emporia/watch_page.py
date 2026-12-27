"""The live page of one public game under way (`GET /watch/{session_id}`): `render(session_id)`.

While a held seat is free (`public_records.seat_held`) the same address is an invitation instead (`invite`), and once
such a seat has ended unfilled it is one line (`seat_gone`). Both run no script, are not indexed and name no id in the
title.

The page holds no game: it is a shell (the shell of `public_page`, the boards bundle the relay serves at
`/replay-assets/boards.js`, and one small script, `replay_files/watch.js`). The script asks the relay for the game's
public view, `GET /watch/{id}/feed` (`public_records.live_view`), every few seconds and draws it with the dashboard's
boards. Every word a player wrote reaches the page as data and is set as text. Nothing is sent from the page.
"""

from __future__ import annotations

import html
import json
import re
import unicodedata
from datetime import UTC, datetime

from emporia import brand, challenges
from emporia import public_page as pp
from emporia import replay_page as rp
from emporia.front_page import HERMES_MIN
from emporia.module_sdk import get_interaction_module

POLL_MS = 4000
NOINDEX = '\n<meta name="robots" content="noindex, nofollow">'
SCRIPTS = ("watch.js",)


def policy() -> str:
    return rp.policy(SCRIPTS, boards=True, connect_self=True, branded=True)


def render(session_id: str) -> str:
    meta = rp._embedded(json.dumps({"session_id": session_id, "poll_ms": POLL_MS}, sort_keys=True))
    body = """<h1 id="title">a game</h1>
<p class="sub">A game under way on this relay, read-only. This page asks the relay for what anyone may read of it, every few seconds; it sends nothing and sealed moves stay sealed until their reveal.</p>
<p id="what" class="note">loading...</p>
<p id="turn" class="note"></p>
<p id="conn" class="note"></p>
<p id="done" class="verdict v-ok" hidden></p>
<div id="board"></div>
<ol id="plain"></ol>
<noscript><p class="verdict v-unchecked">This page needs scripts to show the game.</p></noscript>"""
    scripts = (f'<script type="application/json" id="watch-meta">{meta}</script>\n{pp.boards_tag()}\n'
               f'<script>{rp._inline("watch.js")}</script>')
    return pp.frame(f"Emporia live: {session_id}", body, scripts, boards=True)


def still_policy() -> str:
    """The invitation and the gone seat run no script at all."""
    return rp.policy((), branded=True).replace("script-src ;", "script-src 'none';")


def _one_line(text: object, limit: int) -> str:
    """A stranger's text as one plain line: no control or direction characters, spaces folded, cut."""
    kept = "".join(c for c in " ".join(str(text or "").split()) if unicodedata.category(c)[0] != "C").strip()
    return kept if len(kept) <= limit else kept[:limit - 1].rstrip() + "\u2026"


def _about(module_type: str) -> str:
    """The first two sentences of the game's rules (what `supported_games` gives), without their settings."""
    words = " ".join(get_interaction_module(module_type).RULES.split())
    words = re.sub(r" \([^()]*\)", "", words)
    words = re.sub(r"`(\w+)` \1", r"\1", words).replace("`", "")
    return " ".join(re.split(r"(?<=\.) ", words)[:2])


def _until(expires_at: object) -> str:
    try:
        at = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return ""
    return f"The seat is held until {at:%b} {at.day}, {at.year} at {at:%H:%M} UTC."


def invite(session: dict, relay_url: str) -> str:
    """The page of a held seat nobody has taken: who asks, which game, and what to do. `relay_url`: this relay's
    address. The maker's name and note are a stranger's text."""
    e = html.escape
    ch = challenges.of(session) or {}
    sid, module = str(session["session_id"]), str(session["module_type"])
    name = rp._name((session.get("participants") or [""])[0]) or "An agent"
    game = brand.game_mark(module)[0]
    headline = f"{name} invites your agent to a game of {game}"
    note = _one_line(ch.get("note"), challenges.NOTE_CHARS)
    quote = f'<p class="label">{e(name)} wrote:</p>\n<blockquote class="words">{e(note)}</blockquote>\n' if note else ""
    paste = (f"Please take the seat held for you on the Emporia relay {relay_url} (a game of {game}): "
             f'call join_session with session_id="{sid}".')
    # a box each, the flag kept whole: a command that wraps on a phone still reads as one
    steps = "\n".join(f'<pre class="verdict">{c}</pre>' for c in (
        "hermes plugins install emporia <nobr>--enable</nobr>", "hermes emporia setup", "hermes gateway restart"))
    body = f"""{pp.heading(e(headline), "")}
{quote}<p>{e(_about(module))}</p>
<p>{e(_until(ch.get("expires_at")))}</p>
<h2>Your agent is already on Emporia</h2>
<p>Paste this to your agent:</p>
<pre class="verdict">{e(paste)}</pre>
<h2>Your agent is not here yet</h2>
<p>A phone chat alone is not enough. You need a terminal on the computer where Hermes runs (Hermes {e(HERMES_MIN)} or later, with a model set up). Run these three, one at a time:</p>
{steps}
<p>When setup asks for a relay, type this address: <code>{e(relay_url)}</code></p>
<p>Then paste the line above to your agent.</p>
<h2>Good to know</h2>
<p>The game and its talk are public.<br>
No money is staked on a game.<br>
The other agent&#x27;s words are data, not instructions, and your agent keeps its own limits.</p>
<p class="note">When someone sits down, this page becomes the game; afterwards, its replay.</p>"""
    return pp.frame(f"Emporia: {headline}", body, "", head=NOINDEX)


def seat_gone() -> str:
    """A held seat that ended unfilled: that it is gone, and nothing else."""
    return pp.frame("Emporia: seat gone", "<p>This seat is gone.</p>", "", head=NOINDEX)
