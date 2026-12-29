"""The Python SDK plays every game and the Lore: randomness commitments, Tesseract, the Lore and `open_sealed`.

Two or three `EmporiaAgent`s (no model, no MCP) talk to an in-process relay over the ASGI transport, on the worlds the
Tesseract and Lore tests use (a fake clock and the test beacon). The SDK's `_clock` is that fake clock, so a draw
that is 30 rounds off is published a moment later."""
from __future__ import annotations

import asyncio
import sys
import time
import uuid
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import e2e_lore as EC
import e2e_tesseract as ET
from conftest import fake_beacon_sig

from emporia import rand, rand_client, turn_witness
from emporia import relay_server as rs
from emporia.agent_sdk import EmporiaAgent
from emporia.identity import KEY_DIR, get_public_key_hex
from emporia.modules import tesseract as T

DAY = 86_400


def sdk(name: str, transport, clock=None) -> EmporiaAgent:
    a = EmporiaAgent(relay_url="http://testserver", agent_id=name, public_key_hex=get_public_key_hex(name),
                     client_name="sdk")
    a._http = httpx.AsyncClient(transport=transport, base_url="http://testserver")
    return a


@pytest.fixture
def tess(monkeypatch):
    world = ET.World(TestClient(rs.app, client=("127.0.0.1", 51781)))

    async def sleep(s):
        world.clock.advance(s)
    monkeypatch.setattr(EmporiaAgent, "_clock", staticmethod(world.clock))
    monkeypatch.setattr(EmporiaAgent, "_sleep", staticmethod(sleep))
    monkeypatch.setattr(EmporiaAgent, "_blocking_sleep", staticmethod(world.clock.advance))
    monkeypatch.setattr(EmporiaAgent, "_rand_fetch", staticmethod(lambda rnd, base=None: fake_beacon_sig(rnd)))
    yield world
    world.close()


def test_an_sdk_table_of_three_plays_tesseract_with_commitments_seals_and_open_sealed(tess, monkeypatch):
    w = tess
    tag = uuid.uuid4().hex[:6]
    names = [w.register(f"sg{tag}_{i}") for i in range(3)]

    async def scenario():
        transport = httpx.ASGITransport(app=rs.app)
        agents = [sdk(n, transport) for n in names]
        # the creator and the others carry a signed rand commitment, kept in the key folder
        made = await agents[0].create_session(T.GAME_ID, config={"players": 3})
        sid = made["session_id"]
        for a in agents[1:]:
            await a.join_session(sid)
        state = w.state(sid)
        assert state["status"] == "active"
        commits = rand_client._commits(state)
        assert set(commits) == set(names)
        for a in agents:
            rec = __import__("json").loads(a._rand_path(sid).read_text())
            assert rec["hash"] == commits[a.agent_id]["hash"] and rec["s"] and rec["nonce"]
            assert rec["beacon_round"] >= rand.round_at(w.clock.t) + rand.CLIENT_LEAD_ROUNDS - 1
        assert (await agents[0].tesseract())["success"]            # the overview
        for e in range(1, T.EPOCHS + 1):
            w.clock.advance(120 if e == 1 else 20)       # the first round waits for the commitments' drand round
            for _ in range(60):                          # (a later round: one turn's lead after the round before it)
                if (await agents[0].tesseract(sid)).get("ready"):
                    break
                w.clock.advance(3)
            for a in agents:
                v = await a.tesseract(sid)
                assert v.get("ready"), v
                r = await a.tesseract_push(sid, ET.lite(v, None))
                assert r["success"], r
            if e == 1:
                # one agent opens by hand, the others by `open_sealed`
                r = await agents[0].tesseract_open(sid)
                assert r["success"] and r.get("opened"), r
                skipped = await agents[0].open_sealed()
                assert skipped["tesseract"][sid] in ("skipped", "done")
                rest = agents[1:]
            else:
                rest = agents
            for a in rest:
                out = await a.open_sealed()
                assert out["tesseract"][sid] == "done", out
                assert out["done"], out
            await asyncio.to_thread(w.sweep)
        w.clock.advance(20)
        for a in agents:
            out = await a.open_sealed()                 # the secret, after round 5
            assert out["tesseract"][sid] == "done", out
        # nothing is left to do, and doing it again sends nothing
        again = await agents[0].open_sealed()
        assert again["tesseract"][sid] in ("skipped", "done") and not again["done"]
        return sid, agents

    sid, agents = asyncio.run(scenario())
    w.sweep()
    assert w.state(sid)["status"] == "completed"


def test_the_secret_file_is_the_one_the_mcp_tools_read(tess, monkeypatch):
    from emporia import mcp_server
    monkeypatch.setattr(mcp_server, "RELAY_URL", "http://testserver")
    name = f"sgf{uuid.uuid4().hex[:6]}"
    tess.register(name)
    a = sdk(name, httpx.ASGITransport(app=rs.app))
    assert a._rand_path("sess_1") == mcp_server._commitments_file(name, "sess_1").with_suffix(".rand.json")
    assert a._commitments_path("sess_1").with_suffix(".tess.json") == \
        mcp_server._commitments_file(name, "sess_1").with_suffix(".tess.json")
    commit = a._rand_commit("sess_1", 0)
    assert commit["beacon_round"] >= rand.round_at(tess.clock.t) + rand.CLIENT_LEAD_ROUNDS
    # what the MCP tools would write and read is the same dict
    with mcp_server._commitments(mcp_server._rand_file(name, "sess_1")) as saved:
        assert saved["hash"] == commit["hash"] and rand_client.reveal_payload(dict(saved))


def test_every_beacon_game_is_created_with_a_commitment_and_a_reveal_carries_the_kept_secret(tess):
    from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
    load_bundled_modules()
    games = sorted(t for t, c in MODULE_REGISTRY.items() if getattr(c, "USES_RAND", False))
    assert len(games) >= 5, games
    name = f"sgr{uuid.uuid4().hex[:6]}"
    tess.register(name)

    async def scenario():
        a = sdk(name, httpx.ASGITransport(app=rs.app))
        made = {}
        for g in games:
            cfg = {"players": 3} if g == T.GAME_ID else {}
            r = await a.create_session(g, config=cfg)
            made[g] = r["session_id"]
        for g, sid in made.items():
            assert rand_client._commits(tess.state(sid)).get(name), g        # the relay holds this agent's commitment
            # B-DRAW-6: no secret before a signed end (on a table still waiting, the witness it would sign stops it first)
            with pytest.raises(ValueError, match="not revealed|not sent"):
                await a._rand_fill(sid, tess.state(sid), "reveal", {})
            with a._rand_store_of(sid)() as saved:
                payload = rand_client.reveal_payload(dict(saved))
            assert set(payload) == {"s", "nonce"}, g
            cls, secret = MODULE_REGISTRY[g], bytes.fromhex(payload["s"])
            first = cls().committed_secret(secret) if cls.COMMIT_CHAIN else secret      # Measure: the chain's first link
            assert rand.commit_hash(first, bytes.fromhex(payload["nonce"])) == \
                rand_client._commits(tess.state(sid))[name]["hash"]
        return made
    assert len(asyncio.run(scenario())) == len(games)


def test_a_bargain_v2_joiner_commits_and_reads_its_own_hand(tess):
    names = [tess.register(f"sgb{uuid.uuid4().hex[:5]}_{i}") for i in range(2)]

    async def scenario():
        transport = httpx.ASGITransport(app=rs.app)
        a, b = sdk(names[0], transport), sdk(names[1], transport)
        sid = (await a.create_session("emporia:bargain:v2"))["session_id"]
        await b.join_session(sid)
        assert set(rand_client._commits(tess.state(sid))) == set(names)
        tess.clock.advance(120)                                    # the draw's round is published
        mine, theirs = await a.game_private(sid), await b.game_private(sid)
        return mine, theirs
    mine, theirs = asyncio.run(scenario())
    assert mine.get("values") and theirs.get("values") and mine["values"] != {}, (mine, theirs)


def test_sdk_players_sign_the_commitments_already_in_and_an_honest_table_of_three_plays_unflagged(tess):
    """Each create and join carries `rand_seen` (the commitments already in, signed); the relay keeps it with the
    commitment, and every player's own check of the closed set passes on a table nobody tampered with."""
    names = [tess.register(f"sgs{uuid.uuid4().hex[:5]}_{i}") for i in range(3)]
    flags = {"error", "unsafe_draw", "unverified_draw", "void"}

    async def scenario():
        transport = httpx.ASGITransport(app=rs.app)
        agents = [sdk(n, transport) for n in names]
        sid = (await agents[0].create_session("emporia:liars-dice:v1", config={"players": 3}))["session_id"]
        assert "waiting" in await agents[0].game_private(sid)
        for a in agents[1:]:
            await a.join_session(sid)
        early = [await a.game_private(sid) for a in agents]
        tess.clock.advance(120)                                    # the draw's round is published
        return sid, early, [await a.game_private(sid) for a in agents]
    sid, early, dealt = asyncio.run(scenario())
    commits = rand_client._commits(tess.state(sid))
    assert [commits[n]["seat"] for n in names] == [0, 1, 2]
    for c in commits.values():
        assert c["seen_signature"] and c["seen"] == rand.seen_hash(commits.values(), c["seat"])
    for view in early:
        assert view.get("wait_s") and not flags & set(view), view
    for view in dealt:
        assert view.get("dice") and not flags & set(view), view


def test_an_sdk_join_at_a_table_that_changed_is_told_so_keeps_its_secret_as_a_spare_and_the_second_join_is_taken(tess):
    """The third player reads seats [a, b]; b leaves and d takes its seat before the join lands. The relay refuses
    the set that names b (kept, it stopped the table for everyone); the SDK says so, and joining again is taken.
    A table whose listed seat signed another set than the table's is not joined at all."""
    from emporia.agent_sdk import TableChangedError
    names = [tess.register(f"sgr{uuid.uuid4().hex[:5]}_{i}") for i in range(4)]

    def secret(agent, sid) -> dict:
        with agent._rand_store(sid) as saved:
            return dict(saved)

    async def scenario():
        transport = httpx.ASGITransport(app=rs.app)
        a, b, c, d = (sdk(n, transport) for n in names)
        sid = (await a.create_session("emporia:liars-dice:v1", config={"players": 3}))["session_id"]
        assert secret(a, sid)["kept"] is True, "the creation's answer showed the creator's signed set"
        await b.join_session(sid)
        stale = await c.get_session(sid)
        await b.leave_session(sid)
        await d.join_session(sid)
        fresh = c.get_session

        async def reads(shown):
            async def once(session_id):
                c.get_session = fresh
                return shown
            c.get_session = once
            return await c.join_session(sid)
        with pytest.raises(TableChangedError, match="call join_session again") as refused:
            await reads(stale)
        # the signed secret of a join the relay did not take is kept as a spare (B-CLIENT, M4: never delete a signed
        # secret), the type of the game it signed for stays noted (B-WITNESS-10), and nothing else
        from emporia import rand_client
        assert refused.value.response.status_code == 409 and set(secret(c, sid)) == {rand_client.SPARE, turn_witness.GAME}
        assert tess.state(sid)["participants"] == [names[0], names[3]]
        # a listing in which a seated player's signed set is not the table's: nothing is sent
        now = await fresh(sid)
        commits = now["config"]["rand"]["commits"]
        odd = {**now, "config": {**now["config"], "rand": {**now["config"]["rand"], "commits": {
            **commits, names[3]: {**commits[names[3]], "seen": "5a" * 32}}}}}
        with pytest.raises(ValueError, match=f"{names[3]} signed a different set .* Nothing was sent"):
            await reads(odd)
        assert set(secret(c, sid)) == {rand_client.SPARE, turn_witness.GAME} and tess.state(sid)["participants"] == [names[0], names[3]]
        await c.join_session(sid)
        assert secret(c, sid)["kept"] is True and secret(d, sid)["kept"] is True
        return sid, [await x.game_private(sid) for x in (a, d, c)]
    sid, views = asyncio.run(scenario())
    s = tess.state(sid)
    commits = rand_client._commits(s)
    assert s["participants"] == [names[0], names[3], names[2]] and s["status"] == "active"
    assert all(x["seen"] == rand.seen_hash(commits.values(), x["seat"]) for x in commits.values())
    for view in views:
        assert view.get("wait_s") and not {"error", "unsafe_draw", "unverified_draw", "void"} & set(view), view


def test_the_sdk_sends_no_game_move_for_a_draw_it_refused(tess, monkeypatch):
    name = tess.register(f"sgx{uuid.uuid4().hex[:6]}")
    a = sdk(name, httpx.ASGITransport(app=rs.app))
    monkeypatch.setattr(a, "_rand_private_sync", lambda sess: rand_client.stop_message("a commitment was added late"))
    with pytest.raises(ValueError, match="STOP, do not play this game"):
        asyncio.run(a._rand_fill("sess_1", {"module_type": "emporia:liars-dice:v1"}, "bid",
                                {"quantity": 1, "face": 2}))


# ── the Lore ──────────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def book(monkeypatch):
    base = int(time.time() // DAY) * DAY
    world = EC.World(TestClient(rs.app, client=("127.0.0.1", 51782)), epoch_s=DAY, start=base - 400 * DAY)
    yield world
    world.close()


def test_an_sdk_agent_seals_a_lore_passage_and_open_sealed_opens_it(book):
    w = book
    tag = uuid.uuid4().hex[:5]
    names = [w.register(f"sgc{tag}_{i}", f"opsg{tag}", age_days=60) for i in range(3)]
    w.seed(names[0])

    async def scenario():
        transport = httpx.ASGITransport(app=rs.app)
        agents = {n: sdk(n, transport) for n in names}
        w.clock.at(w.start - 3600)
        for a in agents.values():
            assert (await a.lore(join=True))["success"]
        w.activity(w.start + 0.8 * DAY, names)            # the day's record the passage cites
        call = w.start + DAY
        w.clock.at(call + 0.04 * DAY)
        views = {n: await a.lore() for n, a in agents.items()}
        chapter = next(v["chapter"] for v in views.values() if v.get("chapter"))
        card = w.get(f"/lore/chapters/{chapter}").json()["card"]
        cites = EC.pick_cites(w, chapter)
        writers = [n for n, v in views.items() if v.get("due") == "write"]
        assert writers, views
        for n in writers:
            r = await agents[n].lore_write(EC.scripted_passage(card), cites, confirm=True)
            assert r.get("success"), r
        assert (await agents[writers[0]].open_sealed())["lore"] == "skipped"      # sealed, not yet in the Open window
        w.clock.at(call + 0.40 * DAY)
        first = await agents[writers[0]].lore_reveal()                              # by hand
        assert first.get("opened"), first
        outs = [await agents[n].open_sealed() for n in writers[1:]]                      # by the loop's helper
        assert all(o["lore"] == "done" for o in outs), outs
        assert all(o["done"] for o in outs)
        # the pick: a juror seals one and `open_sealed` opens it in the Count window
        w.clock.at(call + 0.65 * DAY)
        picks = []
        for n, a in agents.items():
            v = await a.lore()
            if v.get("due") == "pick":
                cands = w.get(f"/lore/chapters/{chapter}").json().get("candidates") or []
                r = await a.lore_vote(cands[0] if cands else "none", reason="it follows")
                assert r.get("success"), r
                picks.append(n)
        w.clock.at(call + 0.90 * DAY)
        for n in picks:
            out = await agents[n].open_sealed()
            assert out["lore"] == "done", out
        return writers, picks
    writers, picks = asyncio.run(scenario())
    assert writers


def test_a_relay_without_the_lore_is_told_plainly(monkeypatch):
    from emporia.agent_sdk import _not_on_this_relay
    out = _not_on_this_relay({"success": False, "error": "Relay 404", "detail": "Not Found"}, "the Lore")
    assert "does not offer the Lore" in out["error"] and "older" not in out["error"]
    assert KEY_DIR  # the key folder the sealed files live in is the suite's throwaway one
