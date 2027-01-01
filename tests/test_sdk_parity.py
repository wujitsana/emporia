"""The two entries on the same call: a few hundred rows of the guard's corpus, in the person's turn, a relay-started one
and an unnamed stranger's, each entry in worlds of its own so neither reads the other's turn table.

The SDK entry may never be looser. It may be stricter where no folder can be pinned: such a call's relative words are read
wherever they could reach something protected (`guard_reach`), so a refusal can carry another reason, and code naming a
bare word can be refused where `register`'s entry allows it."""

from __future__ import annotations

import json

import pytest

from tests.helpers import fake_sdk
from tests.helpers import guard_corpus as gc
from tests.helpers.sdk_entries import Legacy, Sdk
from tests.helpers.sdk_package import PLUGIN

EVERY = 400                                   # rows sampled, evenly over the corpus
#: (platform of the turn, who wrote it)
TURNS = {"person": ("cli", ""), "relay": ("emporia", "alice"), "unknown": ("emporia", "")}
#: Calls of the guards that read something other than a command.
EXTRA = [
    ("computer_use", {"action": "screenshot"}), ("browser_navigate", {"url": "https://example.com"}),
    ("memory", {"action": "add", "content": "x"}), ("skill_manage", {"action": "create", "name": "x"}),
    ("delegate_task", {"goal": "pay alice"}), ("cronjob", {"action": "create", "prompt": "x", "schedule": "1h"}),
    ("web_extract", {"urls": ["https://example.com"]}), ("session_search", {"query": "key"}),
    ("mcp__emporia__send_payment", {"agent_id": "me", "to": "bob", "amount": "1"}),
    ("mcp__emporia__post", {"agent_id": "me", "text": "hi"}), ("mcp__other__run", {"command": "ls"}),
    ("terminal", {"command": "emporia money limit 100"}), ("terminal", {"command": "ls", "workdir": 3}),
    ("terminal", {"command": None}), ("write_file", {"path": None, "content": "x"}), ("patch", {"mode": "patch"}),
]


def _rows():
    rows = [t for t in gc.all_templates() if not t["walks"]]
    return rows[:: max(1, len(rows) // EVERY)]


def _message(verdict, root):
    if verdict is None:
        return None
    return verdict[0], gc.answer_hash(str(verdict[1]).replace(root, "{R}"))


@pytest.mark.parametrize("kind", sorted(TURNS))
def test_both_entries_answer_alike(kind, tmp_path, monkeypatch):
    fake_sdk.install(monkeypatch)
    worlds = {side: gc.build_worlds(tmp_path / side) for side in ("legacy", "sdk")}
    entries, platform, sender = {}, *TURNS[kind]

    def stand(side, world):
        here = worlds[side][world]
        monkeypatch.setenv("HERMES_HOME", here.H)
        monkeypatch.setenv("TERMINAL_CWD", here.shape.W)
        monkeypatch.chdir(here.shape.W)
        if (side, world) not in entries:
            name = f"emporia_{side}_{world}_{kind}"
            entries[side, world] = (Legacy(PLUGIN, name, monkeypatch) if side == "legacy" else
                                    Sdk(tmp_path / name, name, monkeypatch, here.H, here.shape.W))
            entries[side, world].begin(f"s-{kind}", platform, sender, chat=f"chat-{kind}")
        return entries[side, world], here

    rows = _rows() + [{"id": f"extra|{tool}|{json.dumps(args)}", "world": "plain", "tool": tool, "args": args}
                      for tool, args in EXTRA]
    looser, other, refused = [], [], 0
    for row in rows:
        got = {}
        for side in ("legacy", "sdk"):
            entry, here = stand(side, row["world"])
            got[side] = _message(entry.call(f"s-{kind}", row["tool"], gc.fill(row["args"], here.root)), here.root)
        refused += got["legacy"] is not None
        if got["legacy"] != got["sdk"]:
            if got["sdk"] is None or got["sdk"][0] == "approve" and got["legacy"] and got["legacy"][0] == "block":
                looser.append((row["id"][:90], got["legacy"], got["sdk"]))
            else:
                other.append((row["id"][:90], got["legacy"], got["sdk"], row["tool"]))
    print(f"\n{kind}: {len(rows)} calls, {refused} refused or asked by the legacy entry, {len(looser)} looser, "
          f"{len(other)} otherwise different")
    for line in looser + other:
        print("  ", line)
    assert len(rows) >= 300 and refused > len(rows) // 10
    assert not looser
    # what the legacy entry lets through and this one does not: only code, which takes no folder
    assert {tool for _id, legacy, _sdk, tool in other if legacy is None} <= {"execute_code"}


@pytest.mark.parametrize("kind", sorted(TURNS))
def test_both_entries_rewrite_a_result_alike(kind, tmp_path, monkeypatch):
    fake_sdk.install(monkeypatch)
    worlds = {side: gc.build_worlds(tmp_path / side)["plain"] for side in ("legacy", "sdk")}
    secret = "emporia-recovery-v1:" + "A" * 43
    key = "-----BEGIN " + "PRIVATE KEY-----\nMC4CAQAwBQYDK2VwBCIEIA\n-----END " + "PRIVATE KEY-----"
    cases = [("terminal", "plain output"), ("terminal", secret), ("terminal", key), ("read_file", "ADDRESS 0x" + "a" * 64),
             ("session_search", json.dumps({"results": [{"content": "my diary", "session_id": "x"}]})),
             ("mcp__emporia__get_inbox", json.dumps({"success": True, "messages": [{"text": secret}]}))]
    got = {}
    for side, here in worlds.items():
        monkeypatch.setenv("HERMES_HOME", here.H)
        name = f"emporia_{side}_results_{kind}"
        entry = (Legacy(PLUGIN, name, monkeypatch) if side == "legacy" else
                 Sdk(tmp_path / name, name, monkeypatch, here.H, here.shape.W))
        entry.begin("s", *TURNS[kind], chat="c")
        got[side] = [entry.result("s", tool, text).replace(here.root, "{R}") for tool, text in cases]
    assert got["sdk"] == got["legacy"]
