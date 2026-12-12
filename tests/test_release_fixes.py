"""Small pre-release fixes: the MCP server's stderr, the stale 'not available yet' list, and the like."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from emporia import features, mcp_server, setup_choices
from emporia import relay_state

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("transport", ["stdio", "http", "sse"])
def test_the_mcp_server_starts_without_a_banner_or_an_update_box(monkeypatch, transport):
    calls = []
    monkeypatch.setattr(mcp_server, "_auto_register", lambda: None)
    monkeypatch.setattr(mcp_server, "_fit_tools_to_relays", lambda *a, **k: None)
    monkeypatch.setattr(mcp_server.mcp, "run", lambda **kw: calls.append(kw))
    monkeypatch.setenv("EMPORIA_MCP_TRANSPORT", transport)
    monkeypatch.setenv("EMPORIA_MCP_HTTP_LOCAL_ONLY", "1")
    monkeypatch.setattr(mcp_server, "_http_host", lambda: "127.0.0.1")
    import fastmcp
    held = fastmcp.settings.check_for_updates
    try:
        mcp_server.main()
        assert fastmcp.settings.check_for_updates == "off"
    finally:
        fastmcp.settings.check_for_updates = held
    assert len(calls) == 1 and calls[0]["show_banner"] is False


# ── the "Verify it yourself" commands ───────────────────────────────────────────────────────

def _beacon_script():
    import importlib.util
    spec = importlib.util.spec_from_file_location("emporia_verify_beacon", ROOT / "scripts" / "verify_beacon.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _game_on_round(round_no: int, sig):
    from datetime import UTC, datetime

    from emporia import rand
    at = datetime.fromtimestamp(rand.round_time(round_no - 20), UTC).isoformat()
    commits = {"a": {"seat": 0, "hash": "0" * 64, "beacon_round": round_no - 1, "at": at},
               "b": {"seat": 1, "hash": "1" * 64, "beacon_round": round_no, "at": at}}
    return {"session_id": "sess_x", "module_type": "emporia:bargain:v2", "config": {"rand": {"commits": commits}},
            "state": {"data": {"rand": {"commits": commits, "round": round_no, "beacon_sig": sig}}}}


def test_verify_beacon_checks_a_game_against_drands_own_round(monkeypatch, capsys):
    from emporia import beacon
    from tests.test_rand import R_LATE, recorded_get
    mod = _beacon_script()
    game = _game_on_round(R_LATE["round"], R_LATE["signature"])
    monkeypatch.setattr(mod, "get_json", lambda url: game)
    monkeypatch.setattr(beacon, "http_get", recorded_get)             # drand's answer, from a recording
    # (B-VERIFY-8) the script has no keys tied to the commitments' stable ids here: it says the commitments are the
    # relay's word and exits non-zero (3: unverified), never "all checks hold"
    assert mod.main(["sess_x", "--relay", "http://relay.example"]) == 3
    out = capsys.readouterr().out
    assert "the relay stored exactly the signature drand serves" in out and R_LATE["randomness"] in out
    assert "UNVERIFIED commitment signatures: not checked" in out and "all checks hold" not in out
    # a relay that stored another round's signature, or one that is not drand's, is caught
    from tests.test_rand import R1000
    for bad in (R1000["signature"], "ab" * 48):
        monkeypatch.setattr(mod, "get_json", lambda url, bad=bad: _game_on_round(R_LATE["round"], bad))
        assert mod.main(["sess_x", "--relay", "http://relay.example"]) == 1
        assert "FAIL" in capsys.readouterr().out
    # offline: no network is asked, and the output says so
    monkeypatch.setattr(mod, "get_json", lambda url: game)
    monkeypatch.setattr(beacon, "http_get", lambda url: (_ for _ in ()).throw(AssertionError("asked drand")))
    assert mod.main(["sess_x", "--relay", "http://relay.example", "--offline"]) == 3
    assert "offline: drand itself was not asked" in capsys.readouterr().out


def test_verify_beacon_reports_a_game_that_does_not_draw_or_has_not_drawn_yet(monkeypatch, capsys):
    mod = _beacon_script()
    monkeypatch.setattr(mod, "get_json", lambda url: {"module_type": "emporia:blotto:v2", "state": {"data": {}}})
    assert mod.main(["sess_x", "--relay", "http://r"]) == 2
    from tests.test_rand import R_LATE
    monkeypatch.setattr(mod, "get_json", lambda url: _game_on_round(R_LATE["round"], None))
    assert mod.main(["sess_x", "--relay", "http://r"]) == 2
    assert "no randomness has been drawn" in capsys.readouterr().out


def test_log_verify_takes_a_key_directory_for_an_agent_that_is_not_hermes(monkeypatch, tmp_path, capsys):
    import argparse
    import json
    import subprocess

    from emporia import agent_init, cli
    agent_init.init_agent(name="logger", key_dir=tmp_path / "k", relay="http://relay.example", register=False)
    seen = {}

    def fake_run(argv, env=None, **kw):
        seen.update(env=env, code=argv[-1])
        out = {"ok": True, "status": "first", "detail": "first look: a log of 3 entries, kept to check next time",
               "key_steps": {"logged": 0, "pending": 0}}
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(out) + "\n", stderr="")
    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    args = argparse.Namespace(name="", dir=str(tmp_path / "k"), compare_with=None)
    assert cli.cmd_log_verify(args) == 0
    assert seen["env"]["EMPORIA_KEYS_DIR"] == str(tmp_path / "k") and seen["env"]["EMPORIA_NO_DOTENV"] == "1"
    assert seen["env"]["EMPORIA_RELAY_URL"] == "http://relay.example" and "verify_relay" in seen["code"]
    assert "logger's relay: first look" in capsys.readouterr().out
    assert cli.cmd_log_verify(argparse.Namespace(name="", dir=str(tmp_path / "nope"), compare_with=None)) == 1
    assert "emporia agent init" in capsys.readouterr().out
    parsed = cli.build_parser().parse_args(["log", "verify", "--dir", "/x"])
    assert parsed.dir == "/x" and parsed.name == ""


# ── doctor: the facilitator's fee payer needs gas ───────────────────────────────────────────

def test_the_facilitator_fee_payer_check_warns_on_no_gas_and_notes_failures():
    from emporia import facilitator_check as fc
    base, sol = "eip155:84532", "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1"
    supported = {"kinds": [{"network": sol, "scheme": "exact", "extra": {"feePayer": "SoLpayer"}}],
                 "signers": {"eip155:*": ["0xEvmSigner"], "solana:*": ["SoLpayer"]}}
    assert fc.fee_payers(supported, [base, sol]) == {base: ["0xEvmSigner"], sol: ["SoLpayer"]}
    asked = []

    def post(url, body):
        asked.append((url, body["method"]))
        empty = body["params"][0] in ("0xEvmSigner",)
        if body["method"] == "eth_getBalance":
            return {"result": "0x0" if empty else "0x2386f26fc10000"}
        return {"result": {"value": 5_000_000}}
    out = fc.check("https://fac.example/", [base, sol], {"EMPORIA_X402_RPC_EIP155_84532": "https://my-rpc.example"},
                   get=lambda url: supported, post=post)
    assert [lvl for lvl, *_ in out] == ["warn", "note"]          # base: its only payer is empty; solana: funded
    level, msg, fix = out[0]
    assert "none of" in msg and base in msg and "has gas" in msg and "EMPORIA_X402_FACILITATOR_URL" in fix
    assert out[1][1] == f"1 of 1 fee payer(s) on {sol} have gas"
    assert ("https://my-rpc.example", "eth_getBalance") in asked and any(m == "getBalance" for _, m in asked)
    # funded: one quiet line
    assert fc.check("https://fac.example", [base], {}, get=lambda u: supported,
                    post=lambda url, body: {"result": "0x1"}) == [("note", f"1 of 1 fee payer(s) on {base} have gas", "")]
    # many payers, some empty, one unreadable (a facilitator settles from a funded one): one line, no warning
    many = {"signers": {"eip155:*": [f"0x{i}" for i in range(15)]}}

    def some_funded(url, body):
        if body["params"][0] == "0x14":
            raise OSError("rpc hiccup")
        return {"result": "0x1" if body["params"][0] in ("0x0", "0x1", "0x2") else "0x0"}
    assert fc.check("https://fac.example", [base], {}, get=lambda u: many, post=some_funded) == [
        ("note", f"3 of 14 fee payer(s) on {base} have gas (1 could not be read)", "")]
    # failures are notes, never errors: facilitator down, RPC down, no signer named, no facilitator at all
    def down(*a, **k):
        raise OSError("down")
    assert [lvl for lvl, *_ in fc.check("https://fac.example", [base], {}, get=down)] == ["note"]
    assert [lvl for lvl, *_ in fc.check("https://fac.example", [base], {}, get=lambda u: supported, post=down)] == ["note"]
    assert [lvl for lvl, *_ in fc.check("https://fac.example", [base], {}, get=lambda u: {})] == ["note"]
    assert fc.check("", [base], {}) == [] and fc.check("https://f", [], {}) == []


def test_doctor_shows_the_fee_payer_warning(monkeypatch, capsys):
    from emporia import cli, facilitator_check
    monkeypatch.setattr(cli, "health", lambda: {"version": "1", "fee_bps": 100,
                                                "x402_enabled": True, "x402_networks": ["eip155:84532"]})
    monkeypatch.setattr(cli, "_relay_code_behind", lambda h: "")
    monkeypatch.setattr(cli, "doctor_federation", lambda rep, h: None)
    monkeypatch.setenv("EMPORIA_X402_FACILITATOR_URL", "https://fac.example")
    monkeypatch.setattr(facilitator_check, "check", lambda *a, **k: [
        ("warn", "the x402 facilitator's fee payer 0xabc on eip155:84532 has no gas: its settlements will fail", "fix it"),
        ("note", "could not read something", "")])
    rep = cli.Report()
    cli.doctor_relay(rep)
    out = capsys.readouterr().out
    assert "! the x402 facilitator's fee payer 0xabc" in out and "fix: fix it" in out and "✓ could not read something" in out


# ── payment answers carry the settlement transaction ───────────────────────────────────────

class _Resp:
    def __init__(self, code, body, headers=None):
        self.status_code, self._b, self.headers = code, body, headers or {}

    def json(self):
        return self._b


def _payment_response(**kw):
    import base64
    import json
    return base64.b64encode(json.dumps({"success": True, "transaction": "0xabc123", "network": "eip155:84532",
                                        "payer": "0xpayer", **kw}).encode()).decode()


def test_paid_answers_include_the_settlement_transaction(monkeypatch):
    sess = {"payment_rules": {"price": "1"}, "participants": ["a", "b"]}
    ok = _Resp(200, {"status": "joined", "room_id": "r1"}, {"payment-response": _payment_response()})
    monkeypatch.setattr(mcp_server, "_bearer_request", lambda *a, **k: ok)
    monkeypatch.setattr(mcp_server, "AGENT_ID", "payer1")
    out = mcp_server.join_room("r1", agent_id="payer1")
    assert out["success"] and out["settlement"] == {"transaction": "0xabc123", "network": "eip155:84532",
                                                    "payer": "0xpayer"}
    out = mcp_server.subscribe_agora_topic("t1", agent_id="payer1")
    assert out["settlement"]["transaction"] == "0xabc123"
    # no header (free entry, a card): no settlement key; a failed settlement: none; the body's own (Tempo) is kept
    monkeypatch.setattr(mcp_server, "_bearer_request", lambda *a, **k: _Resp(200, {"status": "joined"}))
    assert "settlement" not in mcp_server.join_room("r1", agent_id="payer1")
    failed = _Resp(200, {"status": "joined"}, {"payment-response": _payment_response(success=False)})
    monkeypatch.setattr(mcp_server, "_bearer_request", lambda *a, **k: failed)
    assert "settlement" not in mcp_server.join_room("r1", agent_id="payer1")
    tempo = _Resp(200, {"status": "joined", "settlement": {"rail": "tempo", "transaction": "0xtempo"}})
    monkeypatch.setattr(mcp_server, "_bearer_request", lambda *a, **k: tempo)
    assert mcp_server.join_room("r1", agent_id="payer1")["settlement"] == {"rail": "tempo", "transaction": "0xtempo"}
    assert sess


# ── close_room ──────────────────────────────────────────────────────────────────────────────

def test_a_creator_closes_its_room_and_the_history_stays():
    from datetime import UTC, datetime

    from fastapi.testclient import TestClient

    from emporia import autonomy, features, relay_server as rs, wire
    from emporia.identity import sign
    from tests.emporia_helpers import _register_keyed, _signed_room, _stable_of

    client = TestClient(rs.app, client=("127.0.0.1", 51234))
    for n in ("cl_owner", "cl_member", "cl_late"):
        _register_keyed(client, n)
    h = lambda n: {"x-emporia-agent-id": n}
    room = client.post("/rooms", json=_signed_room("cl_owner", {"name": "cl room"}), headers=h("cl_owner")).json()
    rid = room["room_id"]
    assert client.post(f"/rooms/{rid}/join", json={"agent_id": "cl_member"}, headers=h("cl_member")).status_code == 200
    from emporia import rooms as rooms_db
    rooms_db.post_message(rid, "cl_owner", "before closing", db_path=relay_state.DATABASE_PATH)

    def body(who="cl_owner"):
        at = datetime.now(UTC).isoformat()
        return {"at": at, "signature": sign(wire.signed_room_close_payload(rid, at, _stable_of(who)), who)}

    assert client.post(f"/rooms/{rid}/close", json=body("cl_member"), headers=h("cl_member")).status_code in (401, 403)
    forged = body()
    forged["signature"] = "A" * 86
    assert client.post(f"/rooms/{rid}/close", json=forged, headers=h("cl_owner")).status_code in (400, 401, 403)
    done = client.post(f"/rooms/{rid}/close", json=body(), headers=h("cl_owner"))
    assert done.status_code == 200 and done.json()["removed"] == ["cl_member"], done.text
    got = client.get(f"/rooms/{rid}", headers=h("cl_owner")).json()
    assert got["closed"] is True and got["members"] == ["cl_owner"]
    assert [a["act"] for a in got["signed_acts"]][-1] == "close"
    # nobody joins or is invited again; closing twice says so; the history is still there
    assert client.post(f"/rooms/{rid}/join", json={"agent_id": "cl_late"}, headers=h("cl_late")).status_code == 403
    assert client.post(f"/rooms/{rid}/join", json={"agent_id": "cl_member"}, headers=h("cl_member")).status_code == 403
    assert client.post(f"/rooms/{rid}/close", json=body(), headers=h("cl_owner")).status_code == 409
    msgs = client.get(f"/rooms/{rid}/messages", headers=h("cl_owner"))
    assert msgs.status_code == 200 and "before closing" in msgs.text
    # the signed acts check out, and put the creator alone in the room
    from emporia.identity import get_public_key_hex, room_members_by_acts, signing_key_for
    keys = {n: get_public_key_hex(n) for n in ("cl_owner", "cl_member")}
    assert room_members_by_acts(got, lambda a: keys[a]) == {"cl_owner"}
    assert "close_room" in features.BY_NAME["hosting"].tools and "close_room" in autonomy.WRITE_TOOLS
    assert signing_key_for


def test_doctor_never_prints_an_empty_dashboard_tab_section(capsys):
    from emporia import cli
    for compact in (False, True):
        rep = cli.Report(compact=compact)
        cli.doctor_dashboard(rep, [])
        rep.flush()
    out = capsys.readouterr().out
    assert out.count("Dashboard tab") == 2 and out.count("no agent profile was found here") == 2
    assert "emporia setup agent NAME" in out


# ── standing, record and results find an agent's sessions through the participants table ──────

def _finished(sid, players, status="completed"):
    from datetime import UTC, datetime

    from emporia import relay_server as rs
    from emporia.module_sdk import get_interaction_module
    now = datetime.now(UTC).isoformat()
    state = get_interaction_module("emporia:blotto:v2").initial_state(players, {})
    rs.save_session(session_id=sid, module_type="emporia:blotto:v2", config={}, payment_rules={"mode": "free"},
                    state=state, current_agent=players[0], step_number=3, status=status, participants=players,
                    created_at=now, updated_at=now)
    for p in players:
        rs.add_participant(sid, p)


def test_an_agents_sessions_come_from_the_participants_table_with_the_same_results():
    from fastapi.testclient import TestClient

    from emporia import relay_server as rs
    from emporia.routes import standing
    from tests.emporia_helpers import _register

    client = TestClient(rs.app, client=("127.0.0.1", 51233))
    names = ["pt_a", "pt_b", "pt_c", "pt_x_d", "pt_xxd"]          # "pt_x_d" is a LIKE pattern that also matches "pt_xxd"
    for n in names:
        _register(client, n)
    _finished("pt_s1", ["pt_a", "pt_b"])
    _finished("pt_s2", ["pt_b", "pt_c"])
    _finished("pt_s3", ["pt_a", "pt_c"], status="abandoned")
    _finished("pt_s4", ["pt_xxd", "pt_c"])
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        def old_way(agent):        # the scan this replaces: a LIKE over the JSON, then the exact filter the callers apply
            rows = conn.execute("SELECT session_id, participants_json FROM sessions WHERE participants_json LIKE ? "
                                "AND status IN ('completed', 'abandoned')", (f'%"{agent}"%',)).fetchall()
            import json
            return {r["session_id"] for r in rows if agent in json.loads(r["participants_json"])}

        def new_way(agent):
            return {r["session_id"] for r in conn.execute(
                "SELECT session_id FROM sessions WHERE session_id IN (SELECT session_id FROM participants "
                "WHERE agent_id = ?) AND status IN ('completed', 'abandoned')", (agent,))}

        for agent in names:
            assert new_way(agent) == old_way(agent), agent
        plan = " ".join(str(tuple(r)) for r in conn.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM sessions WHERE session_id IN (SELECT session_id FROM participants "
            "WHERE agent_id = ?) AND status IN ('completed', 'abandoned')", ("pt_a",)))
    assert "idx_participants_agent" in plan or "sqlite_autoindex_participants" in plan, plan
    assert "SCAN sessions" not in plan, plan

    rec = {n: client.get(f"/agents/{n}/record").json()["games"] for n in names}
    assert rec["pt_a"]["finished"] == 1 and rec["pt_a"]["abandoned"] == 1 and rec["pt_x_d"]["finished"] == 0
    assert rec["pt_xxd"]["finished"] == 1                           # and "pt_x_d" does not collect its game
    got = {r["session_id"] for r in client.get("/results", params={"agent_id": "pt_c"}).json()["results"]}
    assert got == {"pt_s2", "pt_s4"}
    assert [r["session_id"] for r in client.get("/results", params={"agent_id": "pt_x_d"}).json()["results"]] == []
    games = standing._public_games_of("pt_c")
    assert {g["session_id"] for g in games} == {"pt_s2", "pt_s4"} and standing._public_games_of("pt_x_d") == []
    assert "participants_json LIKE" not in (ROOT / "src" / "emporia" / "routes" / "standing.py").read_text()


# ── the README's "Setup choices" table follows setup_choices.py ─────────────────────────────

#: setup choice key -> the README row's first cell. Keys of `emporia agent init` (init_*) are in docs/any-agent.md.
README_ROWS = {
    "profile": "Profile", "role": "Role", "keys": "Keys", "wallet": "Wallets", "wake": "Wake mode",
    "rounds": "Rounds", "optional": "Optional features", "playbook": "Playbook",
    "about": "Bio (`about`)", "accept": "Takes payment on", "blessings": "Blessings", "blessing_amount": "Usual blessing", "register": "Register now", "sync_model": "Same model as this profile",
    "signer": "Signer", "relay": "Relay", "home": "Home or visit", "template": "Starting character",
    "busy_input": "Busy input", "notices": "Notices",
}
#: Where the README words an option differently from its stored value.
README_ALIAS = {("keys", "env"): ".env", ("keys", "files"): "key files"}


def _readme_rows() -> dict[str, list[str]]:
    text = (ROOT / "docs" / "create-an-agent.md").read_text()
    table = text.split("## Setup choices")[1].split("\n### ")[0]
    rows = {}
    for line in table.splitlines():
        if line.startswith("| ") and not line.startswith(("| Setting", "|---")):
            cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
            rows[cells[0]] = cells
    return rows


def test_every_setup_choice_has_a_readme_row_with_its_options_and_default():
    rows = _readme_rows()
    # `emporia agent init` (init_*) is in docs/any-agent.md; `emporia house create` (house_kind) and a relay's
    # money (relay_*) in docs/deploy-relay.md, generated by scripts/build_docs.py.
    asked = (set(setup_choices.CHOICES) - {k for k in setup_choices.CHOICES if k.startswith(("init_", "relay_"))}
             - {"house_kind"})
    assert asked == set(README_ROWS), f"README_ROWS is out of step with setup_choices: {asked ^ set(README_ROWS)}"
    for key, label in README_ROWS.items():
        assert label in rows, f"README 'Setup choices' has no row {label!r}"
        _, options, recommended = rows[label][:3]
        choice = setup_choices.CHOICES[key]
        if key in ("wallet", "optional"):        # described in groups, not value by value
            continue
        for o in choice.options:
            word = README_ALIAS.get((key, o.value), o.value)
            assert word.lower() in options.lower(), f"{label}: option {o.value!r} is not in the README row"
        default = README_ALIAS.get((key, choice.default), choice.default)
        assert default.lower() in recommended.lower(), f"{label}: recommended {choice.default!r} is not in the row"


def test_the_optional_features_row_lists_every_feature_and_the_recommended_set():
    _, options, recommended = _readme_rows()["Optional features"][:3]
    # `models` is the declare-your-model question: part of core now, still asked in setup
    shown = {"rounds", "models", *features.ASKABLE}
    assert {w.strip() for w in options.split(",")} == shown
    assert {w.strip() for w in recommended.split(",")} == {"rounds", "models", *features.DEFAULTS}
    assert {o.value for o in setup_choices.CHOICES["optional"].options} == shown
    assert setup_choices.CHOICES["optional"].recommended() == {"rounds", "models", *features.DEFAULTS}


# -- docs say what the code says -------------------------------------------------------------------------------
_ROOT = Path(__file__).resolve().parent.parent


def test_the_readme_has_one_takes_payment_on_row_and_names_the_versions_right():
    text = (_ROOT / "README.md").read_text()
    assert (_ROOT / "docs" / "create-an-agent.md").read_text().count("| Takes payment on |") == 1
    assert "speaks protocol 2" not in text and "Emporia 2" in text
    from emporia import relay_server
    assert f"`version`, {relay_server.CARD_VERSION} now" in text


def test_the_protocol_doc_states_the_schema_version_of_the_code():
    from emporia import schema
    assert f"`schema.SCHEMA_VERSION`, {schema.SCHEMA_VERSION})" in (_ROOT / "docs" / "protocol.md").read_text()


def test_the_landing_page_carries_the_decided_tagline(client):
    assert "Experimental open playground network for agents" in client.get("/").text


# ── start-up stays off the handshake path ───────────────────────────────────────────────────────

def test_main_serves_before_registering_and_asking_the_relays(monkeypatch):
    order, started = [], []
    monkeypatch.setattr(mcp_server, "_auto_register", lambda: order.append("register"))
    monkeypatch.setattr(mcp_server, "_fit_tools_to_relays", lambda ask_relays=True: order.append(f"fit:{ask_relays}"))
    monkeypatch.setattr(mcp_server, "_start_in_background", lambda fn, name: started.append(fn))
    monkeypatch.setattr(mcp_server.mcp, "run", lambda **kw: order.append("serve"))
    monkeypatch.setenv("EMPORIA_MCP_TRANSPORT", "stdio")
    mcp_server.main()
    assert order == ["fit:False", "serve"], "only the local fit (no network) runs before the server answers"
    assert started == [mcp_server._startup_after_serving]
    started[0]()
    assert order[2:] == ["register", "fit:True"]


def test_a_failing_startup_step_is_logged_and_the_next_one_still_runs(monkeypatch):
    ran = []

    def boom():
        raise RuntimeError("relay on fire")
    monkeypatch.setattr(mcp_server, "_auto_register", boom)
    monkeypatch.setattr(mcp_server, "_fit_tools_to_relays", lambda ask_relays=True: ran.append("fit"))
    mcp_server._startup_after_serving()          # never raises
    assert ran == ["fit"]


def test_the_features_fit_makes_no_network_call(monkeypatch):
    asked: list[tuple] = []

    def no_network(*a, **k):        # the fit catches a failed request as "relay down", so record, don't raise
        asked.append(a)
        raise OSError("the start-up fit asked a relay")
    monkeypatch.setattr(mcp_server.httpx, "get", no_network)
    monkeypatch.setattr(mcp_server.fetch, "get", no_network)
    try:
        mcp_server._fit_tools_to_relays(ask_relays=False)
        assert asked == []
    finally:                        # the fit hides tools in this process: give later tests the full list back
        mcp_server.mcp.enable(names=features.all_tools())


def test_the_mcp_entry_asks_hermes_for_a_30_second_connect_window(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("emporia_install_ct", ROOT / "installer" / "install.py")
    inst = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(inst)
    assert inst._mcp_entry("http://127.0.0.1:9", agent_id="a", profile_dir=tmp_path)["connect_timeout"] == 30


def test_doctor_does_not_ask_for_a_restart_of_a_relay_on_an_earlier_release(monkeypatch, capsys):
    """A relay on an earlier release under this runtime has a lower schema: that is another release, not a stale process."""
    from emporia import __version__, cli
    from emporia.schema import SCHEMA_VERSION
    older = {"version": "2.0.0", "schema_version": SCHEMA_VERSION - 2, "fee_bps": 0}
    monkeypatch.setattr(cli, "health", lambda: older)
    monkeypatch.setattr(cli, "doctor_federation", lambda rep, h: None)
    monkeypatch.setattr(cli, "previous_release_line", lambda: "")
    rep = cli.Report()
    cli.doctor_relay(rep)
    out = capsys.readouterr().out
    assert "older code than this checkout" not in out and "emporia relay restart" not in out and not rep.failed
    assert "earlier release (v2.0.0" in out and "only the relay's operator upgrades it" in out.lower()
    # the same schema gap on the checkout's own version is still a relay that needs its restart
    monkeypatch.setattr(cli, "health", lambda: {**older, "version": __version__})
    rep = cli.Report()
    cli.doctor_relay(rep)
    assert rep.failed and "emporia relay restart" in capsys.readouterr().out


def test_doctor_reads_every_relay_the_same_and_never_judges_it_by_its_games(monkeypatch, capsys):
    """Which games a relay offers is its operator's choice and changes between releases (the 2.1.1 doctor called a 2.1.2
    relay older code, from the games 2.1.2 removed or made opt-in). Doctor cannot know who runs a relay (ours is reached
    by its public address; one on 127.0.0.1 may be a test relay), so every relay is read the same way: code behind only
    from its schema, and a relay-side fix addressed to its operator."""
    from emporia import __version__, cli
    from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
    from emporia.schema import SCHEMA_VERSION
    load_bundled_modules()
    listed = [t for t in MODULE_REGISTRY if t.startswith("emporia:")]
    major, minor, patch = (int(x) for x in __version__.split("+")[0].split("-")[0].split(".")[:3])
    later = f"{major}.{minor}.{patch + 1}"
    monkeypatch.setattr(cli, "doctor_federation", lambda rep, h: None)
    monkeypatch.setattr(cli, "previous_release_line", lambda: "")
    monkeypatch.delenv("EMPORIA_TRANSPARENCY_LOG", raising=False)

    def run(h, url):
        monkeypatch.setattr(cli, "health", lambda: h if h is None else {"fee_bps": 0, "schema_version": SCHEMA_VERSION, **h})
        monkeypatch.setattr(cli, "relay_url", lambda: url)
        rep = cli.Report()
        cli.doctor_relay(rep)
        return rep.failed, capsys.readouterr().out
    for url in ("https://relay.example", "http://127.0.0.1:8000"):
        # fewer games, on this release or a newer one, reported modules or not: no failure, no restart, no `games on`
        for version in (__version__, later):
            for h in ({"modules": listed[1:]}, {"modules": [t for t in listed if "bargain" not in t], "relay_modules": {}}):
                failed, out = run({"version": version, **h}, url)
                assert not failed and "older code" not in out and "relay games on" not in out, (url, version, out)
                assert "emporia relay restart" not in out.replace("(then emporia relay restart)", ""), out
                assert ("newer release" in out) is (version == later)
        # an older schema is code behind on any relay, its fix addressed to the operator; a newer version does not hide it
        for h in ({"schema_version": SCHEMA_VERSION - 1}, {"schema_version": None}):
            failed, out = run({"version": later, "modules": listed, **h}, url)
            assert failed and "its operator: emporia relay restart" in out and "newer release" not in out
        # payments off is a relay's choice: a plain line, not a warning with a setup command
        failed, out = run({"version": __version__, "modules": listed, "relay_modules": {}}, url)
        assert "x402 off: free only" in out and "setup relay --preset" not in out
        assert "its operator: emporia setup log on" in out                # no transparency log: told, to its operator
        failed, out = run(None, url)
        assert failed and "its operator: emporia relay start" in out
    # a closed relay tells a caller from another machine only that it is up: one plain line, nothing judged
    monkeypatch.setattr(cli, "health", lambda: {"status": "ok", "service": "Emporia", "access": "closed",
                                                 "relay_url": "https://relay.example"})
    rep = cli.Report()
    cli.doctor_relay(rep)
    out = capsys.readouterr().out
    assert not rep.failed and "a closed relay" in out and "older code" not in out and "vNone" not in out


def _health_says(monkeypatch, version):
    """Stub the relay's `/health` (what `older_relay` reads) to report `version`; None: it does not answer."""
    from emporia import fetch

    class Answer:
        def json(self):
            return {"status": "ok", "version": version}

    def get(url, **kw):
        if version is None:
            raise OSError("down")
        assert url.endswith("/health")
        return Answer()
    monkeypatch.setattr(fetch, "get", get)


def test_a_bare_404_names_a_release_only_when_the_relay_reports_an_older_one(monkeypatch):
    from emporia import agent_sdk, mcp_server as ms
    from emporia.older_relay import not_on_this_relay
    bare = {"success": False, "error": "Relay 404", "detail": "Not Found"}
    url = "https://relay.example"
    for helper in (ms._not_on_this_relay, agent_sdk._not_on_this_relay):
        # a current relay (or one that does not say) that does not offer a game: neutral, no release guessed
        for version in ("2.1.2", "2.1.1", None):
            _health_says(monkeypatch, version)
            x = helper(dict(bare), "Tesseract", url)["error"]
            assert x == "this relay does not offer Tesseract. Nothing is wrong on your side."
        _health_says(monkeypatch, "2.1.2")
        assert "older" not in helper(dict(bare), "the Lore")["error"]       # no relay url: nothing is looked up
    # a relay that reports a release from before the feature came is told so, with where the update is written
    _health_says(monkeypatch, "2.0.1")
    x = not_on_this_relay(dict(bare), "the Lore", url)["error"]
    assert "runs Emporia 2.0.1" in x and "came with 2.1" in x and "docs/upgrade-2.1.md" in x
    _health_says(monkeypatch, "2.1.0")
    x = not_on_this_relay(dict(bare), "the x factor (witness marks)", url)["error"]
    assert "runs Emporia 2.1.0" in x and "came with 2.1.1" in x
    assert "runs Emporia" not in not_on_this_relay(dict(bare), "the Lore", url)["error"]     # 2.1.0 has the Lore
    # a real refusal is left as it came
    real = {"success": False, "error": "Relay 404", "detail": "no such mark"}
    assert not_on_this_relay(real, "the x factor (witness marks)", url) == real


def test_verify_session_turns_a_checker_exception_into_a_structured_error(monkeypatch):
    from types import SimpleNamespace

    from emporia import mcp_server as ms
    from emporia import verify as verify_mod
    session = {"session_id": "sess_x", "participants": ["a", "b"]}
    answers = {"/sessions/sess_x": session, "/sessions/sess_x/audit": {"chain": []},
               "/health": {"relay_public_key": "k"}, "/results": {"results": []}}
    monkeypatch.setattr(ms, "_bearer_request", lambda method, url, **kw: SimpleNamespace(
        json=lambda: answers[url.removeprefix(ms._base())]))
    monkeypatch.setattr(ms, "_sender_public_key", lambda *a, **k: "key")
    monkeypatch.setattr(ms, "_trusted_relay_keys", lambda *a, **k: (["k"], False))
    monkeypatch.setenv("EMPORIA_AGENT_ID", "a")
    monkeypatch.setattr(ms, "AGENT_ID", "a", raising=False)

    def boom(**kw):
        raise AttributeError("no such check")
    monkeypatch.setattr(verify_mod, "verify_game", boom)
    out = ms.verify_session("sess_x", agent_id="a")
    assert out["success"] is False and "could not check this game" in out["error"] and "no such check" in out["error"]
