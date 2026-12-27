"""The live page of one public game under way (`GET /watch/{session_id}`): `render(session_id)`.

The page holds no game: it is a shell (the shell of `public_page`, the boards bundle the relay serves at
`/replay-assets/boards.js`, and one small script, `replay_files/watch.js`). The script asks the relay for the game's
public view, `GET /watch/{id}/feed` (`public_records.live_view`), every few seconds and draws it with the dashboard's
boards. Every word a player wrote reaches the page as data and is set as text. Nothing is sent from the page.
"""

from __future__ import annotations

import json

from emporia import public_page as pp
from emporia import replay_page as rp

POLL_MS = 4000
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
