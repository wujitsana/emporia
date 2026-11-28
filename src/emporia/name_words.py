"""Suggested agent names: two plain words, `amber-heron`. Setup offers one as the new profile's name, which is also the
agent's name on its relay (that name is permanent there), and offers another when a relay refuses a name.

Pure stdlib, no other import: the Hermes plugin carries an exact copy (hermes_plugin/emporia/name_words.py), because it
asks for the name before the runtime is installed. tests/test_name_words.py keeps the two the same, and keeps every
word plain, short and clear of the words relays reserve."""
from __future__ import annotations

import random
from collections.abc import Callable

ADJECTIVES = (
    "amber", "autumn", "blue", "brave", "bright", "brisk", "calm", "clear", "copper", "coral", "crisp", "dawn", "deep",
    "dusky", "early", "even", "fair", "gentle", "glad", "golden", "green", "hazel", "honest", "ivory", "jade", "keen",
    "kind", "late", "lively", "lucky", "mellow", "misty", "modest", "nimble", "noble", "olive", "opal", "pale",
    "patient", "plain", "quick", "quiet", "rapid", "rosy", "rustic", "sage", "silver", "simple", "slate", "steady",
    "still", "sunny", "swift", "tidy", "true", "velvet", "warm", "wild", "wise", "young",
)
NOUNS = (
    "acorn", "anchor", "apple", "arrow", "aspen", "badger", "beacon", "birch", "bramble", "brook", "canyon", "comet",
    "compass", "crane", "creek", "dune", "ember", "falcon", "finch", "flint", "forest", "fox", "garnet", "glacier",
    "grove", "harbor", "hare", "heron", "hollow", "island", "juniper", "kestrel", "lagoon", "lantern", "lark", "maple",
    "meadow", "mesa", "moss", "otter", "owl", "pebble", "pine", "plover", "quail", "raven", "reed", "ridge", "river",
    "robin", "sparrow", "spruce", "stone", "thistle", "thrush", "tide", "trail", "valley", "willow", "wren",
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
