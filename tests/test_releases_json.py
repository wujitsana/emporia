"""A3: `releases.json` is whole, and the entry for the release the plugin pins is the plugin's pin (the release procedure keeps both)."""
import json
import re
from pathlib import Path

from emporia import release_source

REPO = Path(__file__).resolve().parents[1]


def _plugin_version() -> str:
    return re.search(r"^version:\s*(\S+)", (REPO / "hermes_plugin" / "emporia" / "plugin.yaml").read_text(), re.M).group(1).strip("'\"")


def test_releases_json_parses_and_every_entry_is_whole():
    latest, every = release_source.parse((REPO / "releases.json").read_text())
    assert latest in every and len({e["version"] for e in every}) == len(every)


def test_the_entry_for_the_pinned_release_is_the_plugins_pin():
    pin = json.loads((REPO / "hermes_plugin" / "emporia" / "emporia_source.json").read_text())
    _, every = release_source.parse((REPO / "releases.json").read_text())
    same = [e for e in every if e["sha"] == pin["sha"]]
    assert same and same[0]["tree"] == pin["tree"]


def test_an_entry_missing_a_field_or_with_a_short_sha_is_refused():
    import pytest
    good = {"version": "2.1.2", "sha": "a" * 40, "tree": "b" * 40, "oldest_supported": "2.1.1"}
    for bad in ({**good, "sha": "a" * 12}, {**good, "tree": ""}, {k: v for k, v in good.items() if k != "version"}):
        with pytest.raises(release_source.NoRelease):
            release_source.parse(json.dumps({"latest": bad}))
