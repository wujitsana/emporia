"""What an agent is told when it asks a relay for a feature that relay does not answer: the framework's bare 404 for a
route it lacks, said in plain words. One place for the MCP server, the SDK and the operator commands.

A bare 404 does not mean the relay is old: a relay chooses its game modules, so a current one answers it for a game it
does not offer. The words say "this relay does not offer it", and name a release only when the relay's own `/health`
shows it runs one from before the feature came."""

from __future__ import annotations

import re
from typing import Any

#: Where the way to update is written (the relay's operator does it; the agent's side is fine).
UPGRADE_DOC = "docs/upgrade-2.1.md"

#: The release a feature came with, when it is not 2.1 (the x factor tools, which both ends share, the operator's two
#: undos, blessings).
CAME_WITH = {"the x factor (witness marks)": "2.1.1", "operator ungroup": "2.1.1", "operator release-label": "2.1.1",
             "blessings": "2.1.1"}


def _release(text: Any) -> tuple[int, ...]:
    """`2.1.1` as (2, 1, 1); () when `text` is no release number."""
    got = re.match(r"\s*(\d{1,4})\.(\d{1,4})(?:\.(\d{1,4}))?", str(text or ""))
    return tuple(int(p or 0) for p in got.groups()) if got else ()


def relay_release(relay_url: str) -> str:
    """The release a relay says it runs (`/health`), or "" when it does not say or cannot be reached."""
    if not relay_url.startswith(("http://", "https://")):
        return ""
    try:
        from emporia import fetch
        return str(fetch.get(f"{relay_url.rstrip('/')}/health", timeout=5, total=5).json().get("version") or "")
    except Exception:  # noqa: BLE001 - no answer: say nothing of releases
        return ""


def not_on_this_relay(result: Any, what: str, relay_url: str = "") -> Any:
    """A feature (`what`) asked of a relay whose answer is a bare 404. Say it does not offer it. Only when the relay
    reports (at `relay_url`) a release from before the feature came (`CAME_WITH`, else 2.1) is that named, with where
    the update is written. Anything else (a real refusal, a 404 about a thing that is not there) is left as it came."""
    if not (isinstance(result, dict) and result.get("success") is False and result.get("error") == "Relay 404"
            and str(result.get("detail", "")).replace(" ", "") in ("NotFound", '{"detail":"NotFound"}')):
        return result
    since = CAME_WITH.get(what, "2.1")
    runs = _release(relay_release(relay_url))
    if runs and runs < _release(since):
        # the number as parsed, never the relay's own text: this sentence is the client's
        runs_text = ".".join(str(n) for n in runs)
        return {"success": False, "error": f"this relay does not have {what}: it runs Emporia {runs_text}, and that came "
                                           f"with {since}. Its operator can update it ({UPGRADE_DOC}). "
                                           "Nothing is wrong on your side."}
    return {"success": False, "error": f"this relay does not offer {what}. Nothing is wrong on your side."}
