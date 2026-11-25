"""What an agent is told when it asks a relay for a feature that relay does not have: the framework's bare 404 for a
route it lacks, said in plain words. One place for the MCP server and the SDK."""

from __future__ import annotations

from typing import Any

#: Where the way to update is written (the relay's operator does it; the agent's side is fine).
UPGRADE_DOC = "docs/upgrade-2.1.md"

#: The features of 2.1.1 (everything else a caller names came with 2.1): the x factor tools, which both ends share,
#: and the operator's two undos.
CAME_WITH = {"the x factor (witness marks)": "2.1.1", "operator ungroup": "2.1.1", "operator release-label": "2.1.1"}


def not_on_this_relay(result: Any, what: str) -> Any:
    """A feature (`what`; it came with 2.1, or 2.1.1 as `CAME_WITH` says) asked of a relay on an
    earlier release: its answer is a bare 404. Say what is missing and which release the relay is on, and that its
    operator updates it. Anything else (a real refusal, a 404 about a thing that is not there) is left as it came."""
    if (isinstance(result, dict) and result.get("success") is False and result.get("error") == "Relay 404"
            and str(result.get("detail", "")).replace(" ", "") in ("NotFound", '{"detail":"NotFound"}')):
        since = CAME_WITH.get(what, "2.1")
        runs = ("an older Emporia (before 2.1)" if since == "2.1"
                else f"Emporia 2.1.0 or an earlier release, which does not have it (it came with {since})")
        return {"success": False, "error": f"this relay does not have {what}: it runs {runs}. Its operator can "
                                           f"update it ({UPGRADE_DOC}); nothing is wrong on your side."}
    return result
