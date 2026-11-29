"""Suggested agent names: two plain words, `amber-heron`. Setup offers one as the new profile's name, which is also the
agent's name on its relay (that name is permanent there), and offers another when a relay refuses a name. With the relay known (`--relay`), the offer is one it says is free.

Pure stdlib, no other import: the Hermes plugin carries an exact copy (hermes_plugin/emporia/name_words.py), because it
asks for the name before the runtime is installed. tests/test_name_words.py keeps the two the same, and keeps every
word plain, short and clear of the words relays reserve."""
from __future__ import annotations

import json
import random
import urllib.request
from collections.abc import Callable

ADJECTIVES = (
    "able", "airy", "amber", "ample", "ashen", "autumn", "balmy", "blue", "bold", "brave", "breezy", "bright",
    "brisk", "bronze", "calm", "candid", "cheery", "chilly", "civil", "clear", "copper", "coral", "cozy", "crimson",
    "crisp", "curious", "dapper", "dawn", "deep", "dewy", "dreamy", "dusky", "eager", "early", "earnest", "easy",
    "elder", "even", "fair", "fancy", "fleet", "fond", "fresh", "frosty", "gentle", "gilded", "glad", "golden",
    "grand", "green", "hardy", "hazel", "hearty", "honest", "humble", "ivory", "jade", "jolly", "jovial", "joyful",
    "keen", "kind", "late", "lean", "lively", "lofty", "loyal", "lucky", "lunar", "mellow", "merry", "mild",
    "minty", "misty", "modest", "neat", "nifty", "nimble", "noble", "olive", "opal", "pale", "patient", "plain",
    "polite", "proud", "quick", "quiet", "rapid", "ready", "regal", "rosy", "ruddy", "rustic", "sage", "salty",
    "shady", "shiny", "silver", "simple", "slate", "sleek", "smooth", "snowy", "solar", "spry", "steady", "still",
    "stout", "sturdy", "subtle", "sunny", "swift", "tawny", "tender", "tidy", "true", "upbeat", "velvet", "vivid",
    "warm", "wild", "wise", "witty", "woolly", "young",
)
NOUNS = (
    "acorn", "alder", "almond", "anchor", "apple", "arrow", "aspen", "aster", "aurora", "badger", "beacon", "birch",
    "bison", "bluff", "bramble", "breeze", "brook", "butte", "cairn", "canyon", "cedar", "cliff", "clover",
    "cobble", "comet", "compass", "condor", "cove", "crane", "creek", "cricket", "cypress", "daisy", "delta",
    "dove", "dune", "eagle", "egret", "elm", "ember", "falcon", "fennel", "fern", "fig", "finch", "fjord", "flint",
    "forest", "fox", "frost", "garnet", "gecko", "glacier", "glade", "grove", "gull", "harbor", "hare", "hawk",
    "heron", "hickory", "hollow", "iris", "island", "ivy", "jay", "juniper", "kelp", "kestrel", "lagoon", "lake",
    "lantern", "lark", "lily", "linden", "lotus", "lynx", "magpie", "maple", "marsh", "meadow", "mesa", "minnow",
    "moon", "moss", "nectar", "oak", "orchid", "osprey", "otter", "owl", "peak", "pear", "pebble", "petrel", "pine",
    "plover", "plum", "pond", "poppy", "prairie", "puffin", "quail", "raven", "reed", "reef", "ridge", "river",
    "robin", "shore", "sparrow", "spruce", "stone", "summit", "swan", "tern", "thistle", "thrush", "tide", "trail",
    "tulip", "tundra", "valley", "walnut", "whale", "willow", "wolf", "wren",
)


def suggest(unusable: Callable[[str], bool] = lambda name: False, rng: random.Random | None = None,
            tries: int = 12) -> str:
    """A word pair `unusable(name)` does not refuse (taken here, a profile that exists, ...), or "" after `tries`."""
    pick = rng or random.SystemRandom()
    for _ in range(tries):
        name = f"{pick.choice(ADJECTIVES)}-{pick.choice(NOUNS)}"
        if not unusable(name):
            return name
    return ""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):      # None: urllib raises on the 3xx instead of following it
        return None


def taken_on(relay: str, name: str) -> bool:
    """True when `relay` says a new agent may not take `name` (taken, reserved, a look-alike); False when it is free, no
    relay is given, or the relay does not answer (registration checks again). 4 seconds."""
    if not relay:
        return False
    try:                                              # the relay named, nowhere else: a redirect is not followed
        with urllib.request.build_opener(_NoRedirect).open(f"{relay.rstrip('/')}/agents/{name}/available", timeout=4) as r:
            return json.loads(r.read(4096)).get("available") is False
    except Exception:  # noqa: BLE001 — a relay that cannot say does not stop a suggestion
        return False
