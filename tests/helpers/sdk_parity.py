"""What the entry answers, held against the `register(ctx)` entry's recorded answers (`tests/fixtures/sdk_parity.json`): a few
hundred rows of the guard's corpus, in the person's turn, a relay-started one and an unnamed stranger's. The rows are stored
with the answers, so the comparison does not move when the corpus does. The recorder went with that entry; it is in this
file at commit d6b5d2607."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers import fake_sdk
from tests.helpers import guard_corpus as gc
from tests.helpers.sdk_entries import Sdk

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "sdk_parity.json"
#: (platform of the turn, who wrote it)
TURNS = {"person": ("cli", ""), "relay": ("emporia", "alice"), "unknown": ("emporia", "")}


def call_answers(side: str, kind: str, calls: list[dict], base: Path, monkeypatch) -> list:
    """[verdict, hash of its words] or None for each call, from the entry in worlds of its own (`side` names them)."""
    fake_sdk.install(monkeypatch)
    worlds = gc.build_worlds(base / side)
    entries, out = {}, []
    for row in calls:
        here = worlds[row["world"]]
        monkeypatch.setenv("HERMES_HOME", here.H)
        monkeypatch.setenv("TERMINAL_CWD", here.shape.W)
        monkeypatch.chdir(here.shape.W)
        if row["world"] not in entries:
            name = f"emporia_{side}_{row['world']}_{kind}"
            entries[row["world"]] = Sdk(base / name, name, monkeypatch, here.H, here.shape.W)
            entries[row["world"]].begin(f"s-{kind}", *TURNS[kind], chat=f"chat-{kind}")
        verdict = entries[row["world"]].call(f"s-{kind}", row["tool"], gc.fill(row["args"], here.root))
        out.append(None if verdict is None else
                   [verdict[0], gc.answer_hash(str(verdict[1]).replace(here.root, "{R}"))])
    return out


def result_answers(side: str, kind: str, base: Path, monkeypatch) -> list[str]:
    """A hash of what the model sees of six results (a hash: one of them holds a key block)."""
    fake_sdk.install(monkeypatch)
    here = gc.build_worlds(base / f"results-{side}")["plain"]
    secret = "emporia-recovery-v1:" + "A" * 43
    key = "-----BEGIN " + "PRIVATE KEY-----\nMC4CAQAwBQYDK2VwBCIEIA\n-----END " + "PRIVATE KEY-----"
    cases = [("terminal", "plain output"), ("terminal", secret), ("terminal", key), ("read_file", "ADDRESS 0x" + "a" * 64),
             ("session_search", json.dumps({"results": [{"content": "my diary", "session_id": "x"}]})),
             ("mcp__emporia__get_inbox", json.dumps({"success": True, "messages": [{"text": secret}]}))]
    monkeypatch.setenv("HERMES_HOME", here.H)
    entry = Sdk(base / f"results-{side}-{kind}", f"emporia_{side}_results_{kind}", monkeypatch, here.H, here.shape.W)
    entry.begin("s", *TURNS[kind], chat="c")
    return [gc.message_hash(entry.result("s", tool, text).replace(here.root, "{R}")) for tool, text in cases]


def looser_and_other(calls: list[dict], recorded: list, now: list) -> tuple[list, list]:
    """The calls answered more loosely than recorded, and the ones answered otherwise differently."""
    looser, other = [], []
    for row, was, got in zip(calls, recorded, now, strict=True):
        if was == got:
            continue
        softer = got is None or got[0] == "approve" and was is not None and was[0] == "block"
        (looser if softer else other).append((row["id"][:90], was, got, row["tool"]))
    return looser, other
