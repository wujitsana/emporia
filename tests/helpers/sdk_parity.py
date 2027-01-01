"""What the two entries answered on the same calls, and the recording of the `register(ctx)` entry's answers
(`tests/fixtures/sdk_parity.json`): a few hundred rows of the guard's corpus, in the person's turn, a relay-started one
and an unnamed stranger's. The rows are stored with the answers, so the comparison does not move when the corpus does.

Recorded once, while that entry still existed, with plain Python, `tests` on the path:
`python -c "import conftest; from tests.helpers import sdk_parity as p; p.record(FOLDER)"`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers import fake_sdk
from tests.helpers import guard_corpus as gc
from tests.helpers.sdk_entries import Legacy, Sdk
from tests.helpers.sdk_package import PLUGIN

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "sdk_parity.json"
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


def rows() -> list[dict]:
    """The calls to record, from the corpus as it is now."""
    from_corpus = [t for t in gc.all_templates() if not t["walks"]]
    picked = from_corpus[:: max(1, len(from_corpus) // EVERY)]
    return [{"id": r["id"], "world": r["world"], "tool": r["tool"], "args": r["args"]} for r in picked] + [
        {"id": f"extra|{tool}|{json.dumps(args)}", "world": "plain", "tool": tool, "args": args} for tool, args in EXTRA]


def _entry(side: str, base: Path, name: str, monkeypatch, here):
    if side == "legacy":
        return Legacy(PLUGIN, name, monkeypatch)
    return Sdk(base / name, name, monkeypatch, here.H, here.shape.W)


def call_answers(side: str, kind: str, calls: list[dict], base: Path, monkeypatch) -> list:
    """[verdict, hash of its words] or None for each call, from one entry in worlds of its own."""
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
            entries[row["world"]] = _entry(side, base, name, monkeypatch, here)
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
    entry = _entry(side, base, f"emporia_{side}_results_{kind}", monkeypatch, here)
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


def record(base) -> None:
    """Write the `register(ctx)` entry's answers, and print how the other entry differs from them."""
    calls, kinds = rows(), {}
    for kind in sorted(TURNS):
        got = {}
        for side in ("legacy", "sdk"):
            with pytest.MonkeyPatch.context() as monkeypatch:
                monkeypatch.setenv("EMPORIA_SIGNER_DIR", str(Path(base) / "signer"))     # as the suite pins it
                got[side] = (call_answers(side, kind, calls, Path(base) / kind, monkeypatch),
                             result_answers(side, kind, Path(base) / kind, monkeypatch))
        looser, other = looser_and_other(calls, got["legacy"][0], got["sdk"][0])
        print(f"{kind}: {len(calls)} calls, {sum(a is not None for a in got['legacy'][0])} refused or asked, "
              f"{len(looser)} looser, {len(other)} otherwise, results alike {got['legacy'][1] == got['sdk'][1]}")
        for line in looser + other:
            print("  ", line)
        kinds[kind] = {"calls": got["legacy"][0], "results": got["legacy"][1]}
    FIXTURE.write_text('{"rows": [\n' + ",\n".join(json.dumps(r) for r in calls) + '\n],\n"turns": {\n'
                       + ",\n".join(f"{json.dumps(k)}: {json.dumps(v)}" for k, v in kinds.items()) + "\n}}\n",
                       encoding="utf-8")
