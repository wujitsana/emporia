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


def _pin_script():
    import importlib.util
    spec = importlib.util.spec_from_file_location("pin_script", REPO / "scripts" / "pin_plugin_runtime.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _key(version: str) -> tuple[int, ...]:
    return tuple(int(p) for p in version.split("."))


def test_latest_is_the_plugins_pin_and_the_plugins_version():
    """The pin tool writes `emporia_source.json` and `releases.json` together, so `latest` always carries the pin's sha and
    tree. The version can trail the plugin's only between the version bump and the pin (the pin tool runs last): then
    `latest` is older, never newer. Set EMPORIA_RELEASE_CHECK=1 at the release commit to demand equality."""
    import os
    pin = json.loads((REPO / "hermes_plugin" / "emporia" / "emporia_source.json").read_text())
    latest, every = release_source.parse((REPO / "releases.json").read_text())
    assert latest["sha"] == pin["sha"] and latest["tree"] == pin["tree"]
    assert latest in every
    if os.environ.get("EMPORIA_RELEASE_CHECK"):
        assert latest["version"] == _plugin_version()
    else:
        assert _key(latest["version"]) <= _key(_plugin_version())


def test_the_pin_tool_writes_the_entry_and_sets_latest(tmp_path):
    pin = _pin_script()
    path = tmp_path / "releases.json"
    path.write_text((REPO / "releases.json").read_text())
    a, b, c = "a" * 40, "b" * 40, "c" * 40
    held = [e["version"] for e in release_source.parse(path.read_text())[1]]     # whatever this tree lists
    assert pin.record_release(path, "99.0.0", a, b, "2.1.2") is True
    latest, every = release_source.parse(path.read_text())
    assert latest == {"version": "99.0.0", "sha": a, "tree": b, "oldest_supported": "2.1.2"}
    assert [e["version"] for e in every] == [*held, "99.0.0"] and every[-1] == latest
    assert list(json.loads(path.read_text())) == list(json.loads((REPO / "releases.json").read_text()))
    before = path.read_text()
    assert pin.record_release(path, "99.0.0", a, b, "2.1.2") is False and path.read_text() == before
    assert pin.record_release(path, "99.0.0", c, b, "2.1.2") is True
    latest, every = release_source.parse(path.read_text())
    assert latest["sha"] == c and [e["version"] for e in every] == [*held, "99.0.0"] and every[-1]["sha"] == c


def test_the_pin_tool_reads_the_plugin_version_and_the_oldest_supported():
    pin = _pin_script()
    assert pin.plugin_version() == _plugin_version()
    from emporia import compat
    assert pin.oldest_supported() == compat.OLDEST_SUPPORTED


#: What the plugin installs from its pin: the runtime's code, its packages and the installer.
RUNTIME = ("src", "pyproject.toml", "uv.lock", "installer")


def test_at_a_release_the_runtime_pin_holds_the_release_heads_runtime_code():
    """Audit 12-19: the pin named a commit 39 behind the release head, so `emporia update` and the catalog would have
    installed a runtime without its last fixes. On a release (`EMPORIA_RELEASE_CHECK=1`: CI on main, which moves only at
    a release, and the release protocol on the candidate) no file of the runtime differs between the pin and HEAD;
    commits after the pin may change only the plugin, the docs and the tests."""
    import os
    import subprocess

    import pytest
    if os.environ.get("EMPORIA_RELEASE_CHECK") != "1":
        pytest.skip("a release's check: EMPORIA_RELEASE_CHECK=1")
    pin = json.loads((REPO / "hermes_plugin" / "emporia" / "emporia_source.json").read_text())["sha"]
    git = ["git", "-C", str(REPO)]
    assert subprocess.run([*git, "cat-file", "-e", f"{pin}^{{commit}}"], capture_output=True).returncode == 0, \
        f"the pinned commit {pin[:12]} is not in this checkout: git fetch --depth=1 origin {pin}"
    changed = subprocess.run([*git, "diff", "--name-only", pin, "HEAD", "--", *RUNTIME], capture_output=True, text=True,
                             check=True).stdout.split()
    assert not changed, (f"the runtime pin {pin[:12]} is behind HEAD in {len(changed)} runtime file(s), "
                         f"{', '.join(changed[:5])}: run scripts/pin_plugin_runtime.py on the release head")
