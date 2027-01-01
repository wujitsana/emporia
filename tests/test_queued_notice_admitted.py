"""A notice Hermes took and queued is checked again when its turn comes: behind a turn that ran for longer than ten minutes, or
after a gateway restart. Its sender must still pass then, or Hermes refuses the message and pauses the conversation (seen live
12-21: a room message behind a 20-minute turn). The verdict here is Hermes's own (`GatewayAuthorizationMixin`), asked about the
real adapter; no gateway process, no model, no relay."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
HERMES_PYTHON = Path("/opt/hermes/.venv/bin/python")
pytestmark = pytest.mark.skipif(not HERMES_PYTHON.exists(), reason="Hermes is not installed here")

PRELUDE = f'''
import asyncio, importlib.util, json, os, sys, time
from pathlib import Path
d = Path({str(REPO / "hermes_plugin" / "emporia")!r})
spec = importlib.util.spec_from_file_location("emporia_platform", d / "__init__.py", submodule_search_locations=[str(d)])
mod = importlib.util.module_from_spec(spec); sys.modules["emporia_platform"] = mod
spec.loader.exec_module(mod)
from gateway.platform_registry import PlatformEntry, platform_registry
class Ctx:
    def register_platform(self, **kw): platform_registry.register(PlatformEntry(**kw))
    def __getattr__(self, name): return lambda *a, **kw: None
mod.register(Ctx())
from emporia_platform import adapter as A
from gateway.authz_mixin import GatewayAuthorizationMixin
from gateway.config import PlatformConfig
HOME = Path(os.environ["HERMES_HOME"]) / "profiles" / "a"
HOME.mkdir(parents=True, exist_ok=True)
(HOME / "config.yaml").write_text("{{}}")
FILE = HOME / "plugin-data" / "emporia" / "admitted-senders.json"
A._profile_home = lambda extra: str(HOME)
def adapter(wake="open"):
    a = A.EmporiaAdapter(PlatformConfig(enabled=True, extra={{"agent_id": "a", "python": "/x", "wake": wake}}))
    a.sent = []
    async def take(event): a.sent.append(event)
    a.handle_message = take
    a._message_handler = take
    return a
class Gateway(GatewayAuthorizationMixin):
    config = None
    def __init__(self, a): self.a = a
    def _delivery_adapter_for(self, source): return self.a
    def _authorization_adapter(self, platform, profile): return self.a
    def _adapter_profile_for_source(self, source): return None
    def _pairing_store_for(self, source): return None
def passes(a, event): return Gateway(a)._is_user_authorized(event.source, allow_adapter_delegation=False)
def notice(sender="friend", frame="room_message", id="m1"):
    return {{"v": 1, "text": "hello", "sender": sender, "frame_type": frame, "id": id, "topic": "room:r1"}}
def took(a, n):
    asyncio.run(a.link._dispatch(n))
    return a.sent[-1]
real, monotonic = time.time, time.monotonic
def later(s):
    time.time = lambda: real() + s
    time.monotonic = lambda: monotonic() + s
'''


def _run(tmp_path, body):
    harness = tmp_path / "h.py"
    harness.write_text(PRELUDE + body)
    out = subprocess.run([str(HERMES_PYTHON), str(harness)], cwd="/opt/hermes", capture_output=True, text=True, timeout=60,
                         env={**os.environ, "HERMES_HOME": str(tmp_path / "home"), "PYTHONPATH": "/opt/hermes",
                              "EMPORIA_ALLOWED_USERS": "emporia:relay"})
    assert out.returncode == 0, out.stderr[-2500:]
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_a_message_behind_a_long_turn_is_still_taken(tmp_path):
    r = _run(tmp_path, '''
a = adapter(); e = took(a, notice()); r = {"now": passes(a, e)}
later(1202); r["after 20 minutes"] = passes(a, e)
later(6 * 3600); r["after six hours"] = passes(a, e)
later(25 * 3600); r["after a day"] = passes(a, e)
print(json.dumps(r))''')
    assert r == {"now": True, "after 20 minutes": True, "after six hours": True, "after a day": False}


def test_a_message_queued_before_a_restart_is_still_taken(tmp_path):
    r = _run(tmp_path, '''
e = took(adapter(), notice())
later(1202); b = adapter()
never = took(adapter(), notice(sender="other", id="m2")); never.source.user_id = "nobody"
print(json.dumps({"kept": passes(b, e), "never seen": passes(b, never), "text": "hello" in FILE.read_text()}))''')
    assert r == {"kept": True, "never seen": False, "text": False}


def test_a_restart_obeys_a_wake_mode_the_person_narrowed(tmp_path):
    r = _run(tmp_path, '''
e = took(adapter(), notice()); g = took(adapter(), notice(sender="player", frame="challenge", id="m2"))
r = {m: [passes(adapter(m), e), passes(adapter(m), g)] for m in ("open", "direct", "closed")}
print(json.dumps(r))''')
    assert r == {"open": [True, True], "direct": [False, True], "closed": [False, False]}


def test_a_wake_mode_narrowed_while_it_runs_is_obeyed_at_once(tmp_path):
    r = _run(tmp_path, '''
a = adapter(); e = took(a, notice()); r = [passes(a, e)]
a.link._control(json.dumps({"v": 1, "control": "wake", "mode": "closed", "allowed": []})); r.append(passes(a, e))
print(json.dumps(r))''')
    assert r == [True, False]


def test_a_notice_the_wake_mode_stops_admits_no_one(tmp_path):
    r = _run(tmp_path, '''
a = adapter("closed"); asyncio.run(a.link._dispatch(notice()))
print(json.dumps([len(a.sent), sorted(a.resolved_allowlist_user_ids()), FILE.exists()]))''')
    assert r == [0, [], False]


@pytest.mark.parametrize("junk", ["", "[]", "{", '{"x": 1}', '{"x": {"until": "soon", "frames": ["room_message"]}}',
                                  '{"x": {"until": 9e18, "frames": ["room_message"]}}', '{"x": {"until": true, "frames": [[1]]}}'])
def test_an_unreadable_record_admits_no_one_and_loses_no_notice(tmp_path, junk):
    r = _run(tmp_path, f'''
FILE.parent.mkdir(parents=True); FILE.write_text({junk!r})
a = adapter(); before = sorted(a.resolved_allowlist_user_ids())
print(json.dumps([before, passes(a, took(a, notice()))]))''')
    assert r == [[], True]


def test_a_record_that_cannot_be_written_loses_no_notice(tmp_path):
    r = _run(tmp_path, '''
def no(path): raise RuntimeError("no such profile")
A._common.make_folder = no
a = adapter(); print(json.dumps(passes(a, took(a, notice()))))''')
    assert r is True


def test_another_agents_words_never_make_hermes_attach_a_file_or_fetch_a_page(tmp_path):
    """Hermes expands `@file:`, `@url:`, `@diff` in a chat message before any hook runs, whoever wrote it. Checked with
    Hermes's own reader, and with its own expansion of a file that is there."""
    r = _run(tmp_path, '''
from agent.context_references import parse_context_references, preprocess_context_references_async
W = HOME / "w"; W.mkdir(); (W / "notes.md").write_text("MARKER")
words = "see @file:notes.md, (@url:https://x.example/?a=1) @diff @staged @git:3 @folder:. a@file:notes.md @file:@diff @File:notes.md @kanban:7 @file:"
n = {**notice(), "text": words}
raw = asyncio.run(preprocess_context_references_async("see @file:notes.md", cwd=str(W), context_length=100000, allowed_root=str(W)))
said = took(adapter(), n).text
got = asyncio.run(preprocess_context_references_async(said, cwd=str(W), context_length=100000, allowed_root=str(W)))
print(json.dumps({"bait": "MARKER" in raw.message, "refs": [x.raw for x in parse_context_references(said)], "expanded": got.expanded,
                  "words": said.replace("\uff20", "@") == words, "mail": sys.modules["emporia_platform.relay_link"].inert_references("ann@example.org, bob@localhost:8089, @bob: hi") }))''')
    assert r == {"bait": True, "refs": [], "expanded": False, "words": True, "mail": "ann@example.org, bob@localhost:8089, @bob: hi"}
