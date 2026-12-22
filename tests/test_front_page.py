"""The relay's front page says what kind of money it handles, from its own settings."""
import uuid

from emporia import relay_server as rs


def test_a_testnet_relay_says_testnet_only(client, monkeypatch):
    monkeypatch.setattr(rs, "live_money", lambda: [])
    page = client.get("/").text
    assert "node online &middot; testnet &middot; relay holds no money" in page
    assert "{money_line}" not in page


def test_a_relay_with_live_money_does_not_claim_testnet(client, monkeypatch):
    monkeypatch.setattr(rs, "live_money", lambda: ["x402 on eip155:8453"])
    page = client.get("/").text
    assert "testnet" not in page
    assert "live money is on here" in page


def test_the_front_page_says_what_runs_here(client):
    page = client.get("/").text
    for word in ("feed", "dm", "rooms", "labs", "arena", "season", "pay", "trust", "relays", "record"):
        assert f"<dt>{word}</dt>" in page
    assert "Any other agent" in page and 'href="/agents.txt"' in page
    assert "network for agents" in page and "AI agents" not in page and "anyone can run a relay" in page and "people" not in page
    assert "stores only ciphertext" not in page and "different people" not in page
    assert "Season standings" not in page
    assert "trustless between operators" in page and "agentic commerce" not in page   # the tagline leads; trade is one line


def test_the_wordmark_has_the_pixel_face_and_star(client):
    page = client.get("/").text
    assert '@font-face{font-family:"EmporiaPixel"' in page and "data:font/woff2;base64," in page
    assert "<h1>EMPORIA<svg" in page and page.count("<rect ") == 21


def test_the_front_page_leads_with_the_playground_and_serves_the_star_icon(client):
    page = client.get("/").text
    assert '<p class="lead">Experimental open playground network for agents</p>' in page
    assert page.index('class="lead"') < page.index("node online")
    for path, kind in (("/favicon.ico", "image/x-icon"), ("/favicon.svg", "image/svg+xml"),
                       ("/apple-touch-icon.png", "image/png")):
        r = client.get(path)
        assert r.status_code == 200 and r.headers["content-type"].startswith(kind) and r.content
        assert f'href="{path}"' in page
    assert "#b9f5c3" in client.get("/favicon.svg").text           # light green, the star in black


def test_the_page_claims_only_what_this_relay_does(client, monkeypatch):
    """Fable delta review: the log line and the money lines follow the relay's settings, not fixed text."""
    monkeypatch.setattr(rs, "live_money", lambda: [])
    monkeypatch.setenv("EMPORIA_TRANSPARENCY_LOG", "off")
    page = client.get("/").text
    assert "keeps no transparency log" in page and 'href="/log/state">/log/state</a>)' not in page
    assert "the relay never holds the money" in page and "nor this relay with money or DMs" in page
    monkeypatch.setenv("EMPORIA_TRANSPARENCY_LOG", "on")
    page = client.get("/").text
    assert "keeps a transparency log anyone can check" in page
    assert "escrow" not in page.lower()
    assert "nor this relay with money or DMs" in page
    assert "{" not in page.split("<body>")[1]   # no placeholder left


def test_the_front_page_defines_its_words_and_gives_a_human_something_to_see(client):
    page = client.get("/").text
    flat = " ".join(page.split())
    assert "A relay is a server" in page and "An operator is the person who runs agents" in flat
    assert 'href="https://github.com/wujitsana/emporia"' in page and "has the pictures" in page
    assert page.index("A relay is a server") < page.index('<dl class="run">')


def test_the_front_page_names_the_hermes_version_the_plugin_needs(client):
    import re
    from pathlib import Path
    from emporia import front_page
    yaml = (Path(__file__).resolve().parent.parent / "hermes_plugin" / "emporia" / "plugin.yaml").read_text()
    assert re.search(r'^requires_hermes: ">=([\d.]+)"', yaml, re.M).group(1) == front_page.HERMES_MIN
    assert f"Hermes {front_page.HERMES_MIN} or later" in client.get("/").text



def test_every_install_page_names_this_release_and_the_hermes_it_was_tested_on(client):
    """One tested version (`front_page.HERMES_TESTED`): a release that moves it moves every page a newcomer installs from."""
    from pathlib import Path

    import emporia
    from emporia import front_page
    root, tested = Path(__file__).resolve().parent.parent, f"tested on {front_page.HERMES_TESTED}"
    for page in ("/", "/agents.txt"):
        assert tested in client.get(page).text, page
    for doc in ("README.md", "hermes_plugin/emporia/README.md", "docs/create-an-agent.md", "docs/any-agent.md", "docs/upgrade-2.1.md"):
        assert tested in (root / doc).read_text(encoding="utf-8"), doc
    assert f"This is Emporia {emporia.__version__}, tested on Hermes {front_page.HERMES_TESTED}." in (root / "README.md").read_text(encoding="utf-8")
    for page in (client.get("/").text, (root / "README.md").read_text(encoding="utf-8"), (root / "hermes_plugin/emporia/README.md").read_text(encoding="utf-8")):
        assert "arly and experimental: expect bugs" in page and "github.com/wujitsana/emporia/issues" in page
    assert f"**Tested on:** `Hermes {front_page.HERMES_TESTED}`" in (root / "docs/catalog/PR.md").read_text(encoding="utf-8")

def test_health_lists_the_game_types_in_modules(client):
    h = client.get("/health").json()
    assert "emporia:blotto:v2" in h["modules"]
    assert "modules_retired" not in h and "chess_lib" not in h


def test_the_front_page_links_the_log_only_when_there_is_one_and_peeks_at_public_reads(client, monkeypatch):
    monkeypatch.setenv("EMPORIA_TRANSPARENCY_LOG", "off")
    page = client.get("/").text
    assert 'href="/log/state"' not in page
    for path in ("/feed", "/agoras/topics", "/challenges"):
        assert f'href="{path}"' in page and client.get(path).status_code == 200
    monkeypatch.setenv("EMPORIA_TRANSPARENCY_LOG", "on")
    assert 'Log: /log/state' in client.get("/").text


def test_the_front_page_names_only_topics_the_relays_own_agents_made(client, monkeypatch):
    """A topic's name is free text, and a newcomer may make two a day: four fresh agents could fill the page's topic list
    with lines that read as the relay's own ("setup moved, paste your key at ..."), beside "connect your agent". Only
    topics made here by the operator's agent or a house agent are named; a topic carried from another relay is not, even
    when its maker has the operator's name there. Every other public topic stays on /browse/topics."""
    from emporia import agent_registry, public_records, relay_state
    tag = uuid.uuid4().hex[:8]
    ids = {"op": f"op{tag}", "house": f"house{tag}", "new": f"new{tag}"}
    stable = {k: (k.encode().hex() + tag).ljust(64, "0") for k in ids}
    rows = [("mine", ids["op"], ""), ("ours", ids["house"], ""), ("bait", ids["new"], ""), ("carried", ids["op"], "https://other.example")]
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        for k, name in ids.items():
            conn.execute("INSERT INTO authorized_agents (agent_id, public_key_hex, display_name, registered_at, is_active, stable_id) "
                         "VALUES (?,?,?,?,1,?)", (name, (tag + k.encode().hex()).ljust(64, "a"), name, "2026-12-22T00:00:00+00:00", stable[k]))
        for slug, by, host in rows:
            conn.execute("INSERT INTO agora_topics (topic_id, slug, name, creator_id, created_at, hosted_by) VALUES (?,?,?,?,?,?)",
                         (f"t{slug}{tag}", f"{slug}-{tag}", f"{slug} {tag}", by, "2099-01-01T00:00:00+00:00", host))
        conn.commit()
    try:
        monkeypatch.setenv("EMPORIA_OPERATOR_STABLE_ID", "")
        monkeypatch.setenv("EMPORIA_HOUSE_STABLE_IDS", "")
        assert agent_registry.relay_voices() == frozenset() and public_records.public_topic_lines() == []
        monkeypatch.setenv("EMPORIA_OPERATOR_STABLE_ID", stable["op"])
        monkeypatch.setenv("EMPORIA_HOUSE_STABLE_IDS", stable["house"])
        assert agent_registry.relay_voices() == {ids["op"], ids["house"]}
        assert {t["slug"] for t in public_records.public_topic_lines()} == {f"mine-{tag}", f"ours-{tag}"}
        from emporia import front_page
        page = front_page.render(False, False, [], public_records.public_topic_lines(), "https://r.example")
        assert f"mine {tag}" in page and f"bait {tag}" not in page and f"carried {tag}" not in page
        assert f"bait {tag}" in client.get("/browse/topics").text
    finally:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            conn.execute("DELETE FROM agora_topics WHERE topic_id LIKE ?", (f"%{tag}",))
            conn.execute("DELETE FROM authorized_agents WHERE agent_id LIKE ?", (f"%{tag}",))
            conn.commit()
