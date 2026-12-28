#!/usr/bin/env python3
"""Record the command tree of an installed Hermes into the plugin (`hermes_plugin/emporia/hermes_tree.json`).

    HERMES_HOME=<a throwaway folder> /opt/hermes/.venv/bin/python scripts/record_hermes_tree.py [HERMES_CHECKOUT]
    ... --check      # exit 1 when the recorded file differs from what this Hermes builds
    ... --diff       # print the commands and options this Hermes adds or drops against the recorded file; writes nothing

After a Hermes update (the one-liner the person or the lead runs from the repo, with the NEW Hermes's own interpreter and a
throwaway home, never the live one):

    mkdir -p /tmp/h-tree && HERMES_HOME=/tmp/h-tree/home <NEW Hermes>/.venv/bin/python scripts/record_hermes_tree.py <NEW Hermes checkout> --diff
    HERMES_HOME=/tmp/h-tree/home <NEW Hermes>/.venv/bin/python scripts/record_hermes_tree.py <NEW Hermes checkout>

then `tests/test_hermes_policy_tree.py` names each command that has no row yet. A tree recorded from a newer Hermes stays right
for an operator on an older one: a command it has and theirs lacks only makes the reader stricter (an unknown command asks).

Building the tree writes folders into HERMES_HOME: always give it a throwaway one. The recorded tree is the only one the guard
reads (`hermes_tree.installed`; this script is the one place that builds Hermes's parser); `tests/test_hermes_policy_tree.py` holds
it against the policy table, so a command a newer Hermes adds is seen by the next Emporia release.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "hermes_plugin" / "emporia" / "hermes_tree.json"


def _tree_module():
    spec = importlib.util.spec_from_file_location("emporia_hermes_tree", ROOT / "hermes_plugin" / "emporia" / "hermes_tree.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["emporia_hermes_tree"] = mod
    spec.loader.exec_module(mod)
    return mod


def hermes_version() -> str:
    """The version of the Hermes on `sys.path`, as Hermes works it out: the install stamp (a packaged build), else its git
    release tags (a source checkout). Its `__version__` reads the stamp alone and says "0.0.0" without one. A version nobody
    can tell stops the recording."""
    try:
        from hermes_cli.version_info import get_version_info
    except ImportError:                                  # an older Hermes: `__version__` is all it has
        import hermes_cli
        version = str(getattr(hermes_cli, "__version__", ""))
    else:
        version = str(get_version_info().base_version)
    if version in ("", "unknown", "0.0.0"):
        raise SystemExit("this Hermes does not say its version (no install stamp, no release tag in its git history): "
                         "fetch its tags, or record from an installed Hermes")
    return version


def build(checkout: str) -> dict:
    sys.path.insert(0, checkout)
    from hermes_cli.main import _build_cli_parser
    tree = _tree_module()
    parser, _subparsers = _build_cli_parser()
    root = tree.from_parser(parser)
    if not tree.plausible(root):
        raise SystemExit("the tree built here is not a Hermes command tree")
    return {"hermes": hermes_version(), "tree": root}


def _nodes(root: dict) -> dict:
    """{command path: its node} for the root (the empty path) and every command under it, aliases left out."""
    tree = _tree_module()
    nodes = {(): root}
    for path in tree.paths(root):
        node = root
        for word in path:
            node = node["s"][word]
        nodes[path] = node
    return nodes


def diff_trees(old: dict, new: dict) -> dict:
    """What `new` adds to and drops from `old`: command paths, and per command the options (a flag and its arity)."""
    a, b = _nodes(old), _nodes(new)
    out = {"commands_added": sorted(set(b) - set(a)), "commands_dropped": sorted(set(a) - set(b)), "options_added": {},
           "options_dropped": {}, "arity_changed": {}}
    for path in sorted(set(a) & set(b)):
        before, after = a[path].get("o", {}), b[path].get("o", {})
        if added := sorted(set(after) - set(before)):
            out["options_added"][path] = added
        if dropped := sorted(set(before) - set(after)):
            out["options_dropped"][path] = dropped
        if changed := sorted(f for f in set(before) & set(after) if before[f] != after[f]):
            out["arity_changed"][path] = changed
    return out


def _show(diff: dict) -> None:
    for key in ("commands_added", "commands_dropped"):
        for path in diff[key]:
            print(f"{key.split('_')[1]:8} command  hermes {' '.join(path) or '(root)'}")
    for key in ("options_added", "options_dropped", "arity_changed"):
        for path, flags in diff[key].items():
            print(f"{key.split('_')[1]:8} options  hermes {' '.join(path) or '(root)'}: {' '.join(flags)}")
    if not any(diff[k] for k in diff):
        print("no difference in commands or options")


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    data = build(args[0] if args else "/opt/hermes")
    if "--diff" in sys.argv:
        recorded = json.loads(TARGET.read_text(encoding="utf-8")) if TARGET.exists() else {"tree": {"o": {}}}
        print(f"recorded: Hermes {recorded.get('hermes', '?')}   this one: Hermes {data['hermes']}")
        _show(diff_trees(recorded["tree"], data["tree"]))
        return 0
    text = json.dumps(data, ensure_ascii=True, separators=(",", ":")) + "\n"
    if "--check" in sys.argv:
        same = TARGET.exists() and TARGET.read_text(encoding="utf-8") == text
        print("the recorded tree is current" if same else "the recorded tree differs from this Hermes")
        return 0 if same else 1
    TARGET.write_text(text, encoding="utf-8")
    print(f"{TARGET.name}: Hermes {data['hermes']}, {sum(1 for _ in _tree_module().paths(data['tree']))} commands")
    return 0


if __name__ == "__main__":
    sys.exit(main())
