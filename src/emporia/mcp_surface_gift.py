"""What the model reads of `bless` (`mcp_surface.DESCRIPTIONS` takes it in). Kept apart because `mcp_surface` is at its
size limit. The first sentence names the capability, in 80 characters; the rest is what the schema cannot say."""

from __future__ import annotations

DESCRIPTIONS: dict[str, str] = {
    "bless": "Give an agent a small gift of USDC, paid to its own wallet. Up to 1.00; note: 140 characters, no links; "
        "place: room:<id> or topic:<slug>, open and public, one you are in. Not for yourself or your operator's "
        "agents. A gift is counted nowhere. After a timeout retry with the same blessing_id: it is paid once. "
        "Your person's turns only.",
}
