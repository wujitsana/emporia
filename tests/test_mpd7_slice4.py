"""MPD7-SIG slice 4: sealed Agora posts and private-table fields under the same rule, the notice exception (R11), the one-path
structure test for every `open_sealed` call site, and the access view's words.
"""

from __future__ import annotations

import ast
import json
import time
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from emporia import autonomy, autonomy_reads, crypto_box, identity, sealed_posts, wire
from emporia.mcp_tools import sealed as sealed_tools

ROOT = Path(__file__).resolve().parents[1]
PRIV = X25519PrivateKey.generate()
PUB = PRIV.public_key().public_bytes_raw().hex()
HOME = "https://home.test"


def _seal(text, names, aad):
    return json.dumps(crypto_box.seal(text, {n: PUB for n in {"me", *names}}, aad))


# -- sealed Agora posts ---------------------------------------------------------------------------

def _post(author, names, text="hello"):
    env = sealed_posts.seal({n: PUB for n in {"me", *names}}, "lab", author, "n1", "note", "", text, [], None)
    return {"kind": wire.SEALED_KIND, "text": env, "topic": "lab", "author_id": author, "nonce": "n1"}


def test_a_sealed_post_opens_in_a_stranger_turn_only_for_its_waker_and_when_its_author_signed(monkeypatch):
    monkeypatch.setattr(sealed_posts, "_post_verified", lambda item: True)
    post = _post("f", ["f", "s"])
    assert sealed_posts.open_item(post, "me", PRIV, autonomy_reads.Readers(("s",), HOME))["opened"] is True
    closed = sealed_posts.open_item(post, "me", PRIV, autonomy_reads.Readers(("g",), HOME))
    assert closed["opened"] is False and closed["text"] == "" and closed["withheld"] == autonomy_reads.WITHHELD_NOT_READABLE
    assert sealed_posts.open_item(post, "me", PRIV, autonomy_reads.Readers((), HOME))["withheld"] == autonomy_reads.WITHHELD_NO_WAKER


def test_a_sealed_post_whose_signature_cannot_be_checked_stays_closed_in_a_stranger_turn_and_opens_in_a_persons(monkeypatch):
    monkeypatch.setattr(sealed_posts, "_post_verified", lambda item: False)
    post = _post("f", ["f", "s"])
    assert sealed_posts.open_item(post, "me", PRIV, autonomy_reads.Readers(("s",), HOME))["withheld"] == autonomy_reads.WITHHELD_UNSIGNED
    assert sealed_posts.open_item(post, "me", PRIV)["opened"] is True, "a person's turn reads as before"


def test_an_unsigned_post_as_served_is_not_verified():
    assert sealed_posts._post_verified(_post("f", ["f"])) is False


# -- private table fields: the waker rule and R11, the notice exception -----------------------------------

SESSION, FIELD = "sess_1", "chat"
AAD = crypto_box.session_aad(SESSION, FIELD)


def _open(monkeypatch, value, readers, own_seat=None, session=SESSION):
    monkeypatch.setattr(identity, "encryption_private_keys", lambda aid: PRIV)
    return sealed_tools._open_text("me", session, value, [FIELD], readers, own_seat)


def test_a_table_field_opens_for_a_named_waker_and_not_for_another(monkeypatch):
    value = _seal("table talk", ["s"], AAD)
    assert _open(monkeypatch, value, autonomy_reads.Readers(("s",), HOME)) == "table talk"
    assert _open(monkeypatch, value, autonomy_reads.Readers(("g",), HOME)) is None
    assert _open(monkeypatch, value, autonomy_reads.Readers(("s", "g"), HOME)) is None, "every waker must be named"
    assert _open(monkeypatch, value, autonomy_reads.Readers((), HOME)) is None, "no waker, no notice: closed"
    assert _open(monkeypatch, value, None) == "table talk", "a person's turn reads as before"


def test_R11_a_notice_turn_opens_the_table_it_names_when_its_own_join_seats_it_and_no_dm(monkeypatch):
    value = _seal("my hand", [], AAD)       # sealed to this agent alone: a notice has no waker to name
    notice = autonomy_reads.Readers((), HOME, notice=True, sessions=(SESSION,))
    assert _open(monkeypatch, value, notice, lambda: True) == "my hand"
    assert _open(monkeypatch, value, notice, lambda: False) is None, "no signed seat in the record"
    assert _open(monkeypatch, value, notice, None) is None
    other = autonomy_reads.Readers((), HOME, notice=True, sessions=("sess_other",))
    assert _open(monkeypatch, value, other, lambda: True) is None, "a table the notice does not name"
    # and a DM, in the same notice turn, stays closed: there is no waker for it to name
    from emporia import message_read
    aad = crypto_box.message_aad("dm", "dm_f", "f", "chat", "n1")
    dm = {"sender_id": "f", "msg_type": "chat", "nonce": "n1", "content": _seal("a friend's words", ["f"], aad)}
    message_read.annotate_messages([dm], kind="dm", scope_id="dm_f", viewer_agent_id="me", private_key=PRIV, pubkeys={},
                                   verify=lambda m, k: True, readers=notice)
    assert not dm["decrypted"] and dm["withheld"] == autonomy_reads.WITHHELD_NO_WAKER


def _turns(monkeypatch, tmp_path, *entries):
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    turns = {k: {"origin": o, "sender": "emporia:relay", "at": time.time(), "writes": 0, "new_dms": [], "scope": sc, **extra}
             for k, o, sc, extra in entries}
    (tmp_path / "autonomy.json").write_text(json.dumps({"turns": turns}))


def test_readers_of_a_notice_turn_carry_its_table_and_a_mixed_pair_is_not_a_notice(monkeypatch, tmp_path):
    scope = {"sessions": [SESSION]}
    _turns(monkeypatch, tmp_path, ("a", "relay", scope, {"kind": "notice"}))
    r = autonomy_reads.readers_now(HOME)
    assert r.notice and r.sessions == (SESSION,) and r.wakers == ()
    _turns(monkeypatch, tmp_path, ("a", "relay", scope, {"kind": "notice"}), ("b", "relay", scope, {}))
    assert not autonomy_reads.readers_now(HOME).notice, "a turn another agent started beside it holds the closed class"


def test_own_seat_is_the_agents_own_signed_creation_in_the_record(monkeypatch):
    priv = ed25519.Ed25519PrivateKey.generate()
    pub = priv.public_key().public_bytes_raw().hex()
    monkeypatch.setattr(identity, "get_public_key_hex", lambda aid: pub)
    terms, at = wire.price_terms(None), "2026-12-14T10:00:00+00:00"
    sig = identity.sign_payload(priv, wire.signed_session_create_payload(SESSION, "stable_me", "emporia:duel:v1", at, terms))
    sess = {"session_id": SESSION, "module_type": "emporia:duel:v1", "payment_rules": {"signed_terms": terms},
            "creation": {"creator": "me", "joins": {"me": {"at": at, "signature": sig, "stable_id": "stable_me"}}}}
    assert sealed_tools._own_seat("me", SESSION, sess) is True
    assert sealed_tools._own_seat("me", SESSION, {**sess, "module_type": "emporia:other:v1"}) is False
    assert sealed_tools._own_seat("me", "sess_other", sess) is False
    assert sealed_tools._own_seat("me", SESSION, {**sess, "creation": {}}) is False
    assert sealed_tools._own_seat("me", SESSION, {}) is False
    join = identity.sign_payload(priv, wire.signed_session_join_payload(SESSION, "stable_me", at))
    joined = {**sess, "creation": {"creator": "bob", "joins": {"me": {"at": at, "signature": join, "stable_id": "stable_me"}}}}
    assert sealed_tools._own_seat("me", SESSION, joined) is True, "a signed join seats it too"


# -- every place sealed text opens goes through the rule ------------------------------------------------

#: Files that call `open_sealed`, with why none of them is a turn's read path or how it carries the rule.
OPEN_SITES = {
    "crypto_box.py": "the primitive and its signer wrapper",
    "signer.py": "the signer host's own service, asked by an agent's own call",
    "signer_backends.py": "the signer host's backends",
    "sealed_door.py": "the one door: the withheld check, the open, the note (autonomy_writes)",
    "agent_sdk.py": "the SDK, a program the person runs: not a Hermes turn",
    "console/app.py": "the person's own local dashboard",
}
RULE_BEARERS = {"sealed_door.py"}
#: Where turns open sealed text: each calls nothing but the door.
DOOR_USERS = {"message_read.py", "sealed_posts.py", "mcp_tools/sealed.py"}


def _sites():
    out = []
    for path in sorted((ROOT / "src" / "emporia").rglob("*.py")):
        tree = ast.parse(path.read_text())
        for fn in ast.walk(tree):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                names = {a.arg for a in fn.args.args + fn.args.kwonlyargs}
                for node in ast.walk(fn):
                    if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "open_sealed" \
                            and getattr(getattr(node.func, "value", None), "id", "") != "sealed_door":
                        out.append((path.relative_to(ROOT / "src" / "emporia").as_posix(), fn.name, "readers" in names))
    return out


def test_every_open_sealed_call_is_on_the_list_and_the_rule_bearing_ones_take_readers():
    sites = _sites()
    assert sites, "the scan found nothing"
    assert {s[0] for s in sites} <= set(OPEN_SITES), {s for s in sites if s[0] not in OPEN_SITES}
    for rel, fn, has_readers in sites:
        if rel in RULE_BEARERS:
            assert has_readers, f"{rel}:{fn} opens sealed text and takes no `readers`"
    assert {s[0] for s in sites} >= RULE_BEARERS
    for rel in DOOR_USERS:
        text = (ROOT / "src" / "emporia" / rel).read_text()
        assert "sealed_door.open_sealed(" in text, rel     # and the scan above found no direct call in it


def test_every_caller_of_a_rule_bearing_opener_in_the_mcp_tools_hands_it_its_readers():
    wanted = {"annotate_messages": "readers", "open_items": 4, "_open_text": 5}
    seen = set()
    for path in sorted((ROOT / "src" / "emporia" / "mcp_tools").glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "attr", "") or getattr(node.func, "id", "")
            if name not in wanted:
                continue
            seen.add(name)
            need = wanted[name]
            ok = need in {k.arg for k in node.keywords} if isinstance(need, str) else len(node.args) + len(node.keywords) >= need
            assert ok, f"{path.name}:{node.lineno} {name} is called without its readers"
    assert seen == set(wanted)
