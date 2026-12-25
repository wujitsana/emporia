"""`emporia card GAME_ID`: a result card (SVG) and one replay file (HTML) the browser re-checks, from public records.

The record is the suite's real export line (`tests/test_games_export.good_export`: a finished Liar's dice game on a
recorded drand round, signed with test keys). No relay runs and no network is used: the relay's two public reads are
a function here. The page's own checks run in `node` where it is installed (the same script the page carries).
"""
import argparse
import copy
import hashlib
import json
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from emporia import cli, game_export, replay_page, result_card
from emporia.cli import card as card_cli
from tests.test_games_export import good_export

HOST = "relay.example"
NODE = shutil.which("node")
TALK = "two threes, surely"                                  # the table talk the fixture's first move carries
WHY = "Reading the table and what the bids imply"            # its signed reason


def relay(lines, *, status="completed", session_status=200, page=50, touched="", health=None):
    """The two public reads of a relay that holds `lines`, as `result_card.read_record` asks them; `calls` records
    every read. `health`: what its `/health` says beyond `status` (a 2.1.2 relay: nothing about replay pages); a
    string is served as it is, an exception is raised."""
    calls = []

    def get(path, params):
        calls.append((path, dict(params)))
        if path == "/health":
            if isinstance(health, Exception):
                raise health
            if isinstance(health, str):
                return 200, health, {}
            return 200, json.dumps({"status": "ok", "version": "2.1.2", **(health or {})}), {}
        if path.startswith("/sessions/"):
            sid = path.split("/")[-1]
            line = next((x for x in lines if x["session_id"] == sid), None)
            if session_status != 200:
                return session_status, "{}", {}
            if line is None:
                return 404, json.dumps({"detail": "Session not found"}), {}
            return 200, json.dumps({"session_id": sid, "status": status, "module_type": line["module"],
                                    "created_at": line["created_at"], "updated_at": touched or line["ended_at"]}), {}
        assert path == "/games/export"
        from emporia import relay_server  # noqa: F401 - the routes import through it
        from emporia.routes import games_export
        if params["since"] and not games_export._is_time(params["since"]):     # the relay's own check, not a stand-in's
            return 400, "{}", {}
        after = sorted((x for x in lines if x["ended_at"] > params["since"] and x.get("exported", True)),
                       key=lambda x: x["ended_at"])[:min(page, params["limit"])]
        body = "".join(json.dumps({k: v for k, v in x.items() if k != "exported"}, sort_keys=True) + "\n" for x in after)
        return 200, body, {"x-next-since": after[-1]["ended_at"] if after else params["since"]}
    get.calls = calls
    return get


def embedded(page: str, name: str = "record") -> str:
    return re.search(rf'<script type="application/json" id="{name}">(.*?)</script>', page, re.S).group(1)


def page_scripts(page: str) -> list[str]:
    return re.findall(r"<script>\n(.*?)</script>", page, re.S)


def in_page_check(page: str) -> dict:
    """Run the page's own check script (its first inline script) on the record the page carries, in node."""
    js = ("const vm=require('vm');const fs=require('fs');const src=fs.readFileSync(process.argv[1],'utf8');"
          "const rec=fs.readFileSync(process.argv[2],'utf8');"
          "const box={crypto:globalThis.crypto,TextEncoder,atob};vm.createContext(box);"
          "vm.runInContext(src+'\\nglobalThis.emporiaCheck=emporiaCheck;',box);"
          "box.emporiaCheck(rec).then(r=>console.log(JSON.stringify({sha256:r.sha256,findings:r.findings,"
          "not_here:r.not_here,moves:r.moves})));")
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "check.js").write_text(page_scripts(page)[0], encoding="utf-8")
        (Path(d) / "record.json").write_text(embedded(page), encoding="utf-8")
        out = subprocess.run([NODE, "-e", js, str(Path(d) / "check.js"), str(Path(d) / "record.json")],
                             capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-800:]
    return json.loads(out.stdout)


def statuses(found: dict, check: str) -> set[str]:
    return {f["status"] for f in found["findings"] if f["check"] == check}


# ---- reading the public record --------------------------------------------------------------------------------------

def test_the_record_is_read_with_the_two_public_reads_a_2_1_2_relay_serves():
    line = good_export()
    get = relay([line])
    got = result_card.read_record(get, line["session_id"])
    assert got == {"line": line}
    paths = [p for p, _ in get.calls]
    assert paths == [f"/sessions/{line['session_id']}", "/games/export"]
    params = get.calls[1][1]
    assert set(params) == {"module", "since", "limit"}, "only the filters 2.1.2's export takes"
    assert params["module"] == line["module"] and params["since"] < line["ended_at"]


def test_a_game_further_down_the_export_is_found_page_by_page():
    """A row touched since the game ended has a later `updated_at` than the export's order: the second look starts at
    the time the game was made and walks the pages."""
    lines = [good_export() for _ in range(3)]
    for i, x in enumerate(lines):
        x["ended_at"] = f"2023-08-23T15:54:24.00000{i}+00:00"
    get = relay(lines, page=1, touched="2024-01-01T00:00:00+00:00")
    got = result_card.read_record(get, lines[2]["session_id"])
    assert got["line"]["session_id"] == lines[2]["session_id"]
    assert [p for p, _ in get.calls].count("/games/export") == 4, "one empty look, then three pages"


@pytest.mark.parametrize("kw, says", [
    ({"session_status": 404}, "holds no game"),
    ({"session_status": 403}, "not public"),
    ({"session_status": 401}, "not public"),
    ({"status": "active"}, "not finished"),
])
def test_a_game_that_is_not_a_finished_public_one_gives_no_record(kw, says):
    line = good_export()
    got = result_card.read_record(relay([line], **kw), line["session_id"])
    assert "line" not in got and says in got["error"]


def test_a_game_the_relay_does_not_export_gives_no_record():
    """A private or sealed game is never in `GET /games/export`: whatever `/sessions/{id}` says, there is no card."""
    line = {**good_export(), "exported": False}
    got = result_card.read_record(relay([line]), line["session_id"])
    assert "line" not in got and "finished public game" in got["error"]


@pytest.mark.parametrize("bad", ["", "../etc", "sess x", "sess_1?module=x", "a" * 90, "sess_1/../../keys"])
def test_a_game_id_that_is_no_id_is_refused_before_any_read(bad):
    get = relay([])
    assert "error" in result_card.read_record(get, bad) and get.calls == []


# ---- the card -------------------------------------------------------------------------------------------------------

def test_the_card_names_players_game_outcome_date_relay_and_what_to_check_it_by():
    line = good_export()
    sha = replay_page.record_sha256(replay_page.record_text(line))
    card = result_card.svg(line, HOST, sha)
    root = ET.fromstring(card)                                      # well-formed
    assert root.tag.endswith("svg")
    text = " ".join(t.text or "" for t in root.iter() if t.tag.endswith("text"))
    for seat in line["seats"]:
        assert seat["agent_id"] in text
    for must in ("LIAR'S DICE", f"{line['result']['winner'].upper()} WINS", line["ended_at"][:10], HOST, line["session_id"],
                 sha, "drand round 1000", line["referee"]["relay_public_key"][:16]):
        assert must in text, must
    assert "PRACTICE" not in text


def _only_inline_font(text: str) -> str:
    """The text with the wordmark's inlined font taken out: the one `url(` a card or a page may hold is that data: URL."""
    from emporia import brand
    assert text.count("url(") == text.count("url(data:font/woff2;base64,")
    return text.replace(brand.font_css(), "")


def test_the_card_is_text_and_generated_pictures_only():
    card = _only_inline_font(result_card.svg(good_export(), HOST, "0" * 64))
    for never in ("<image", "<script", "href", "<foreignObject", "@import", "url(", "<a "):
        assert never not in card, never
    assert card.count('xmlns="http://www.w3.org/2000/svg"') >= 1
    assert "http" not in card.replace("http://www.w3.org/2000/svg", "")


def test_nothing_a_player_wrote_beyond_its_name_is_on_the_card():
    line = good_export()
    card = result_card.svg(line, HOST, "0" * 64)
    assert TALK not in card and WHY not in card
    for row in line["moves"]:
        assert str(row.get("signature") or "~none~") not in card


def test_a_practice_game_says_so_on_the_card_and_the_page():
    line = good_export()
    line["config"] = {**line["config"], "practice": True}
    assert "PRACTICE" in result_card.svg(line, HOST, "") and "counts toward nothing" in result_card.svg(line, HOST, "")
    page = replay_page.render(line)
    assert '<span class="tag">practice</span>' in page and replay_page.PRACTICE_NOTE in page
    plain = replay_page.render(good_export())
    assert '<span class="tag">' not in plain


def test_a_name_with_markup_in_it_is_escaped_on_the_card_and_in_the_heading():
    line = good_export()
    line["seats"][0]["agent_id"] = '<script>x</script>&"'
    ET.fromstring(result_card.svg(line, HOST, ""))                  # still well-formed
    assert "<script>x" not in result_card.svg(line, HOST, "")
    page = replay_page.render(line)
    assert len(re.findall(r"<script\b", page)) == 4, "the two data blocks and the two scripts, and no other"


# ---- the replay page ------------------------------------------------------------------------------------------------

def test_the_renderer_takes_a_public_record_and_nothing_else():
    """One module, `render(line)`: no profile, no file of the caller's, no relay to ask."""
    page = replay_page.render(good_export())
    assert page.startswith("<!DOCTYPE html>")
    with pytest.raises(ValueError):
        replay_page.render({"format": "something else"})


def test_the_page_loads_nothing():
    line = good_export()
    page = replay_page.render(line, relay_host=HOST)
    assert f'content="{replay_page.POLICY}"' in page and "default-src 'none'" in replay_page.POLICY
    shell = _only_inline_font(page.replace(embedded(page), "").replace(embedded(page, "made"), ""))
    for never in (" src=", " href=", "<link", "<img", "<iframe", "<object", "<embed", "@import", "url(", "fetch(",
                  "XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon", "import(", "http://", "https://",
                  "innerHTML", "outerHTML", "document.write", "eval("):
        assert never not in shell, never


def test_the_page_carries_the_record_whole_and_the_card_shows_its_hash():
    line = good_export()
    page = replay_page.render(line)
    text = embedded(page)
    assert json.loads(text) == json.loads(json.dumps(line, default=str))
    assert text == replay_page.record_text(line)
    sha = hashlib.sha256(text.encode()).hexdigest()
    assert json.loads(embedded(page, "made"))["record_sha256"] == sha
    # the embedded line is a valid export line: the offline verifier reads it as it reads the relay's
    assert game_export.verify_line(json.loads(text))["verdict"] == game_export.verify_line(line)["verdict"]


def test_words_a_player_wrote_cannot_close_the_data_block_or_start_a_script():
    line = good_export()
    evil = '</script><script>alert(1)</script><img src=x onerror=alert(2)><!-- '
    line["table_talk"]["messages"] = [{"agent_id": line["seats"][0]["agent_id"], "content": evil, "untrusted": True}]
    line["moves"][1]["say"] = evil
    line["moves"][1]["rationale"] = evil
    page = replay_page.render(line)
    assert evil not in page and "<img" not in page and "<!--" not in page
    assert len(re.findall(r"<script\b", page)) == 4 and len(re.findall(r"</script>", page)) == 4
    assert json.loads(embedded(page))["moves"][1]["say"] == evil, "the words are kept, as data"


def test_the_full_checkers_findings_are_carried_as_their_makers_word():
    line = good_export()
    report = game_export.verify_line(line)
    made = json.loads(embedded(replay_page.render(line, report=report, made_by="the test", made_at="2026-12-15"), "made"))
    assert made["by"] == "the test" and made["report"]["verdict"] == report["verdict"]
    assert [f["check"] for f in made["report"]["findings"]] == [f["check"] for f in report["findings"]]
    assert json.loads(embedded(replay_page.render(line), "made"))["report"] is None


def test_the_page_says_not_checked_without_scripts_and_names_what_it_cannot_check():
    page = replay_page.render(good_export())
    assert "Not checked yet" in page and "Not checked offline" in page
    check = page_scripts(page)[0]
    for said in ("beacon_bls", "the game's rules are not in this file", "join_signature", "the relay's clock"):
        assert said in check, said


# ---- the page's own checks, run as the page runs them ---------------------------------------------------------------

needs_node = pytest.mark.skipif(not NODE, reason="node is not installed: the page's script is not run here")


@needs_node
def test_the_page_recomputes_the_hashes_and_signatures_of_a_good_record():
    line = good_export()
    page = replay_page.render(line)
    found = in_page_check(page)
    assert found["sha256"] == json.loads(embedded(page, "made"))["record_sha256"]
    for check in ("log_chain", "seat_key", "move_signature", "commit_signature", "reveal_hash", "referee"):
        assert statuses(found, check) == {"ok"}, (check, found["findings"])
    assert len([f for f in found["findings"] if f["check"] == "move_signature"]) == 5 == len(found["moves"])
    # the result holds decimal numbers (rating_scores 1.0, 0.5): the referee's hash is over their written form
    assert any(isinstance(v, float) for v in line["result"]["rating_scores"].values())
    # what it cannot check is said, never skipped
    assert {n["check"] for n in found["not_here"]} == {"beacon_bls", "rand", "result", "join_signature", "times"}
    assert all(n["why"] for n in found["not_here"])


def _tampered(change) -> dict:
    line = good_export()
    change(line)
    return in_page_check(replay_page.render(line))


@needs_node
@pytest.mark.parametrize("change, fails", [
    (lambda x: x["moves"][1]["payload"].update(quantity=5), {"log_chain", "move_signature"}),
    (lambda x: x["moves"][2].update(rationale="another reason"), {"move_signature"}),
    (lambda x: x["moves"][1].update(say="other words"), {"move_signature"}),
    (lambda x: x["moves"][2].update(step_number=7), {"move_signature"}),
    (lambda x: x["moves"].pop(2), {"log_chain"}),
    (lambda x: x["result"].update(winner=next(s["agent_id"] for s in x["seats"]        # the seat that did not win
                                              if s["agent_id"] != x["result"].get("winner"))), {"referee"}),
    (lambda x: x["referee"].update(signature="00" * 64), {"referee"}),
    (lambda x: x["seats"][0].update(public_key_hex=x["seats"][1]["public_key_hex"]), {"seat_key"}),
    (lambda x: x["rand"]["reveals"][x["seats"][0]["agent_id"]].update(s="00" * 32), {"reveal_hash"}),
    (lambda x: x["rand"]["commits"][x["seats"][0]["agent_id"]].update(beacon_round=1001), {"commit_signature"}),
], ids=["payload", "reason", "table-talk", "step", "move-removed", "result", "referee-signature", "seat-key",
        "revealed-secret", "commitment"])
def test_the_page_fails_a_record_that_was_changed(change, fails):
    found = _tampered(change)
    failed = {f["check"] for f in found["findings"] if f["status"] == "fail"}
    assert fails <= failed, found["findings"]


@needs_node
def test_a_seat_that_changed_keys_reads_not_checked_never_ok_or_fail():
    found = _tampered(lambda x: x["seats"][0].update(key_log=[{"any": "entry"}]))
    name_rows = [f for f in found["findings"] if f["check"] == "seat_key" and f["status"] == "unchecked"]
    assert len(name_rows) == 1 and "changed keys" in name_rows[0]["detail"]
    assert "unchecked" in statuses(found, "move_signature") and "fail" not in statuses(found, "move_signature")


@needs_node
def test_the_page_writes_json_as_python_signs_it():
    """The page re-serializes what was signed. Its writer gives Python's bytes for the values that differ between the
    two languages: decimals, large whole numbers, non-ASCII and control characters, key order beyond the BMP."""
    values = [{"b": 1, "a": [1.0, 0.5, 1e22, 1e-7, -0.0, 12345678901234567890, 2 ** 53 + 1, True, None]},
              {"é": "naïve   \U0001F600 \x7f \x00 \x1f \" \\ / \t\n", "\U0001F600": 1, "￿": 2, "z": {"y": [], "x": {}}},
              {"s": "<script>&amp;</script>", "n": -5, "big": 10 ** 30, "f": 3.14159, "e": 1.5e300}, "plain", 7, [], {}]
    check = Path(replay_page.__file__).parent / "replay_files" / "check.js"
    js = ("const c=require(process.argv[1]);const v=JSON.parse(require('fs').readFileSync(0,'utf8'));"
          "console.log(JSON.stringify(v.map(t=>[c.canonical(c.parseRecord(t),false),c.canonical(c.parseRecord(t),true)])))")
    texts = [replay_page._embedded(json.dumps(v, sort_keys=True)) for v in values]
    out = subprocess.run([NODE, "-e", js, str(check)], input=json.dumps(texts), capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr[-800:]
    for value, (tight, spaced) in zip(values, json.loads(out.stdout), strict=True):
        assert tight == json.dumps(value, sort_keys=True, separators=(",", ":")), value
        assert spaced == json.dumps(value, sort_keys=True), value


# ---- the command ----------------------------------------------------------------------------------------------------

def _run(monkeypatch, capsys, get, *argv) -> tuple[int, str]:
    monkeypatch.setattr(cli, "_anonymous_get", lambda base, **kw: get)
    code = cli.build_parser().parse_args(["card", *argv])
    rc = code.func(code)
    return rc, capsys.readouterr().out


def test_the_command_writes_the_two_files_and_says_what_was_checked(monkeypatch, capsys, tmp_path):
    line = good_export()
    out = tmp_path / "cards"
    rc, said = _run(monkeypatch, capsys, relay([line]), line["session_id"], "--relay", f"https://{HOST}", "--out", str(out))
    assert rc == 0, said
    assert sorted(p.name for p in out.iterdir()) == [f"{line['session_id']}.html", f"{line['session_id']}.svg"]
    page = (out / f"{line['session_id']}.html").read_text()
    sha = hashlib.sha256(embedded(page).encode()).hexdigest()
    assert sha in (out / f"{line['session_id']}.svg").read_text() and sha in said
    assert "liars-dice v1" in said and HOST in said and "none failed" in said and "not checked offline" in said
    assert json.loads(embedded(page, "made"))["report"]["verdict"] == game_export.verify_line(line)["verdict"]


def test_the_command_writes_nothing_for_a_record_that_fails_its_checks(monkeypatch, capsys, tmp_path):
    line = good_export()
    line["moves"][1]["payload"]["quantity"] = 5
    out = tmp_path / "cards"
    rc, said = _run(monkeypatch, capsys, relay([line]), line["session_id"], "--relay", f"https://{HOST}", "--out", str(out))
    assert rc == 1 and "FAILS" in said and not out.exists()


def test_the_command_writes_nothing_for_a_game_that_is_not_public(monkeypatch, capsys, tmp_path):
    line = good_export()
    out = tmp_path / "cards"
    rc, said = _run(monkeypatch, capsys, relay([line], session_status=403), line["session_id"], "--relay",
                    f"https://{HOST}", "--out", str(out))
    assert rc == 1 and "Nothing was written" in said and not out.exists()


def test_the_command_needs_a_relay_and_a_folder(monkeypatch, capsys, tmp_path):
    line = good_export()
    rc, said = _run(monkeypatch, capsys, relay([line]), line["session_id"], "--relay", f"https://{HOST}")
    assert rc == 1 and "--out DIR" in said
    monkeypatch.setattr(cli, "_own_profile", lambda args: None)
    rc, said = _run(monkeypatch, capsys, relay([line]), line["session_id"])
    assert rc == 1 and "no relay to read from" in said
    rc, said = _run(monkeypatch, capsys, relay([line]), line["session_id"], "--relay", "file:///etc", "--out", str(tmp_path))
    assert rc == 1 and "no relay to read from" in said


def test_for_an_agent_the_files_go_into_its_own_profile(monkeypatch, capsys, tmp_path):
    line = good_export()
    profile = tmp_path / "profiles" / "shop"
    profile.mkdir(parents=True)
    monkeypatch.setattr(cli, "_own_profile", lambda args: (profile, "shop"))
    monkeypatch.setattr(cli, "_mcp_env", lambda p: {"EMPORIA_RELAY_URL": f"https://{HOST}/"})
    rc, said = _run(monkeypatch, capsys, relay([line]), line["session_id"])
    assert rc == 0, said
    made = sorted(p.relative_to(profile).as_posix() for p in profile.rglob("*") if p.is_file())
    assert made == [f"emporia/cards/{line['session_id']}.html", f"emporia/cards/{line['session_id']}.svg"]


def test_the_command_prints_the_public_replay_address_on_a_relay_that_serves_the_page(monkeypatch, capsys, tmp_path):
    """A relay whose /health says `replay_pages` serves `GET /replay/GAME_ID`: the command prints that address beside the
    two files. Read with no sign-in, like the record."""
    line = good_export()
    get = relay([line], health={"replay_pages": True})
    rc, said = _run(monkeypatch, capsys, get, line["session_id"], "--relay", f"https://{HOST}/", "--out", str(tmp_path))
    assert rc == 0, said
    assert f"  public  https://{HOST}/replay/{line['session_id']}" in said.splitlines()
    assert "the relay serves the same replay" in said
    assert [c for c in get.calls if c[0] == "/health"] == [("/health", {})]


@pytest.mark.parametrize("health", [None, {"replay_pages": False}, {"replay_pages": "yes"}, "not json", "[1]",
                                    OSError("no answer")])
def test_a_relay_without_the_page_gets_the_local_files_only(monkeypatch, capsys, tmp_path, health):
    """N-1: a 2.1.2 relay's /health names no `replay_pages` and it has no such route, so no address is printed; a
    /health that cannot be read is the same. The two files are written either way."""
    line = good_export()
    out = tmp_path / "cards"
    rc, said = _run(monkeypatch, capsys, relay([line], health=health), line["session_id"], "--relay", f"https://{HOST}",
                    "--out", str(out))
    assert rc == 0, said
    assert "/replay/" not in said and "  public " not in said
    assert sorted(p.suffix for p in out.iterdir()) == [".html", ".svg"]


def test_no_address_is_printed_for_a_game_that_gave_no_card(monkeypatch, capsys, tmp_path):
    line = good_export()
    get = relay([line], session_status=403, health={"replay_pages": True})
    rc, said = _run(monkeypatch, capsys, get, line["session_id"], "--relay", f"https://{HOST}", "--out", str(tmp_path))
    assert rc == 1 and "/replay/" not in said
    assert not [c for c in get.calls if c[0] == "/health"], "the relay is not asked what it serves for a game it does not show"


def test_the_command_reads_with_no_sign_in():
    """`_anonymous_get` is `emporia.fetch.get` with no header of the agent's: what a stranger is shown."""
    import inspect
    src = inspect.getsource(card_cli._anonymous_get) + inspect.getsource(card_cli.cmd_card)
    for never in ("bearer", "Authorization", "identity", "sign(", "_as_agent", "keys"):
        assert never not in src, never


def test_card_is_a_command_of_both_forms():
    from emporia import cli_hints
    assert "card" in cli_hints.COMMANDS
    assert cli_hints.localize("emporia card sess_1", plugin=True) == "hermes emporia card sess_1"


def test_a_kept_quickstart_ends_with_the_card_command_for_its_practice_game():
    from emporia import quickstart
    run = argparse.Namespace(root=Path("/tmp/emporia-quickstart-x"), url="http://127.0.0.1:8123", relay=None,
                             game_id="sess_abc123")
    lines: list[str] = []
    quickstart._keep_lines(run, lines.append)
    assert any("card sess_abc123 --relay http://127.0.0.1:8123 --out emporia-cards" in x for x in lines), lines
    run.game_id = ""
    lines.clear()
    quickstart._keep_lines(run, lines.append)
    assert not any(" card " in x for x in lines)


def test_the_dashboard_only_shows_the_command():
    """Visibility only: the page builds a string for a person to copy. It calls nothing and writes nothing."""
    dash = Path(__file__).resolve().parents[1] / "dashboard" / "src"
    for name in ("cardCommand.ts", "ui/CardCommand.tsx"):
        src = (dash / name).read_text()
        for never in ("fetch(", "api.", "httpFetch", "post(", "method:", "onClick"):
            assert never not in src, (name, never)
    assert "<CardCommand session={session} />" in (dash / "ui" / "ArenaMatch.tsx").read_text()


def test_a_tampered_copy_keeps_its_own_hash_apart_from_the_card():
    """The card names the hash of the record its replay file carries: a record changed afterwards has another."""
    line = good_export()
    other = copy.deepcopy(line)
    seats = [s["agent_id"] for s in line["seats"]]
    other["result"]["winner"] = next(a for a in seats if a != line["result"].get("winner"))   # a different seat won
    assert replay_page.record_sha256(replay_page.record_text(line)) != replay_page.record_sha256(replay_page.record_text(other))


# ---- S13: a typed --relay goes through the checked public-address fetch ---------------------------------------------

def test_a_typed_relay_is_read_through_the_public_fetch_and_a_private_one_is_refused(monkeypatch, capsys, tmp_path):
    from emporia import fetch
    seen = []
    # a host the operator listed goes the direct way (that is the point of the list): none is listed here, whatever the
    # shell or a profile's .env of the machine running the tests says
    monkeypatch.delenv("EMPORIA_TRUSTED_LOCAL_HOSTS", raising=False)
    from tests.fetch_helpers import use_real_fetch
    use_real_fetch(monkeypatch)           # the suite's stand-in skips the check this test is about
    monkeypatch.setattr(fetch, "get", lambda *a, **k: seen.append(("direct", a[0])) or (_ for _ in ()).throw(AssertionError))
    real = fetch.get_public
    for host in ("http://127.0.0.1:9", "https://127.0.0.1", "https://10.0.0.5", "https://[::1]", "https://localhost"):
        monkeypatch.setattr(fetch, "_lookup", lambda h, p: [(0, 0, 0, "", ("127.0.0.1" if h == "localhost" else h.strip("[]"), 0))])
        code = cli.build_parser().parse_args(["card", "sess_x", "--relay", host, "--out", str(tmp_path)])
        assert code.func(code) == 1
        said = capsys.readouterr().out
        assert "could not read" in said and ("public address" in said or "https" in said), (host, said)
    assert not seen, "nothing reached a private address"
    assert fetch.get_public is real


def test_local_lets_a_relay_on_this_machine_be_read_the_old_way(monkeypatch, capsys, tmp_path):
    from emporia import fetch
    asked = []

    class R:
        status_code, text, headers = 404, "{}", {}
    monkeypatch.setattr(fetch, "get", lambda url, **k: asked.append(url) or R())
    monkeypatch.setattr(fetch, "get_public", lambda *a, **k: (_ for _ in ()).throw(AssertionError("checked fetch")))
    code = cli.build_parser().parse_args(["card", "sess_x", "--relay", "http://127.0.0.1:8089", "--local", "--out", str(tmp_path)])
    code.func(code)
    assert asked and asked[0].startswith("http://127.0.0.1:8089")


# ---- the owner's own line on the card (`--quote STEP`) ---------------------------------------------------------------

def _owner_run(monkeypatch, capsys, tmp_path, line, *argv, session_status=200):
    """The command run as the agent that played seat 0 (its profile holds EMPORIA_AGENT_ID); returns (rc, said, out)."""
    out = tmp_path / "cards"
    profile = tmp_path / "profiles" / "shop"
    profile.mkdir(parents=True)
    owner = line["seats"][0]["agent_id"]
    monkeypatch.setattr(cli, "_own_profile", lambda args: (profile, "shop"))
    monkeypatch.setattr(cli, "_mcp_env", lambda p: {"EMPORIA_RELAY_URL": f"https://{HOST}/", "EMPORIA_AGENT_ID": owner})
    rc, said = _run(monkeypatch, capsys, relay([line], session_status=session_status),
                    line["session_id"], "--out", str(out), *argv)
    return rc, said, out


def _own_step(line):
    owner = line["seats"][0]["agent_id"]
    return next(m for m in line["moves"] if m.get("sender") == owner and "step_number" in m)


def test_no_quote_by_default(monkeypatch, capsys, tmp_path):
    line = good_export()
    rc, said, out = _owner_run(monkeypatch, capsys, tmp_path, line)
    assert rc == 0, said
    assert WHY not in (out / f"{line['session_id']}.svg").read_text()


def test_the_owners_signed_line_is_on_the_card_with_its_note(monkeypatch, capsys, tmp_path):
    line = good_export()
    mv = _own_step(line)
    step, talk = mv["step_number"], " ".join(str(mv.get("say") or "").split())
    rc, said, out = _owner_run(monkeypatch, capsys, tmp_path, line, "--quote", str(step))
    assert rc == 0, said
    card = (out / f"{line['session_id']}.svg").read_text()
    assert (talk or WHY) in card and f"signed this at step {step}, before the result" in card   # table talk first
    ET.fromstring(card)


def test_a_reason_is_escaped_and_capped_at_a_word_and_a_long_word_is_cut():
    line = good_export()
    mv = _own_step(line)
    mv.pop("say", None)                                            # no table talk: the reason is the line
    mv["rationale"] = "<script>alert(1)</script> & " + "word " * 60 + "x" * 300
    said = result_card.signed_line(line, mv["step_number"], mv["sender"])
    assert len(said["text"]) <= result_card.QUOTE_LIMIT and said["text"].endswith("...")
    card = result_card.svg(line, HOST, "0" * 64, said)
    ET.fromstring(card)
    assert "<script" not in card and "&lt;script&gt;" in card and "&amp;" in card
    mv["rationale"] = "y" * 1000                                   # one very long word
    said = result_card.signed_line(line, mv["step_number"], mv["sender"])
    assert len(said["text"]) <= result_card.QUOTE_LIMIT
    card = result_card.svg(line, HOST, "0" * 64, said)
    assert max(len(t.text or "") for t in ET.fromstring(card).iter() if t.tag.endswith("text")) < 140


def test_an_opponents_step_is_refused_and_nothing_is_written(monkeypatch, capsys, tmp_path):
    line = good_export()
    owner = line["seats"][0]["agent_id"]
    theirs = next(m for m in line["moves"] if m.get("sender") not in (None, owner) and "step_number" in m)
    rc, said, out = _owner_run(monkeypatch, capsys, tmp_path, line, "--quote", str(theirs["step_number"]))
    assert rc == 1 and "is not a move by" in said and "Nothing was written" in said and not out.exists()
    assert WHY not in said


def test_a_step_that_is_no_move_or_carries_no_reason_is_refused():
    line = good_export()
    mv = _own_step(line)
    mv.pop("say", None)
    mv["rationale"] = "  "
    assert "no table talk and no reason" in result_card.signed_line(line, mv["step_number"], mv["sender"])["error"]
    assert "is not a move by" in result_card.signed_line(line, 999, mv["sender"])["error"]


def test_a_game_that_is_not_public_gives_no_quote(monkeypatch, capsys, tmp_path):
    line = good_export()
    rc, said, out = _owner_run(monkeypatch, capsys, tmp_path, line, "--quote", str(_own_step(line)["step_number"]),
                               session_status=403)
    assert rc == 1 and "not public" in said and not out.exists()


def test_the_replay_page_never_takes_a_quote():
    import inspect
    assert "said" not in inspect.signature(replay_page.render).parameters


def test_the_quote_is_the_moves_table_talk_when_it_has_some_else_its_reason():
    line = good_export()
    mv = _own_step(line)
    mv["say"], mv["rationale"] = "  Bold   bid, friends. ", "two threes is safe"
    assert result_card.signed_line(line, mv["step_number"], mv["sender"])["text"] == "Bold bid, friends."
    mv["say"] = ""
    assert result_card.signed_line(line, mv["step_number"], mv["sender"])["text"] == "two threes is safe"


def test_the_page_claims_no_check_before_its_script_has_made_one():
    """With scripts off, no hashing, or a check that throws, the fixed words must not say that the browser checked (Duet, 12-23)."""
    from emporia import replay_page
    source = Path(replay_page.__file__).read_text()
    fixed = source[source.index('<p class="sub">'):source.index("</p>", source.index('<p class="sub">'))]
    assert "re-checked" not in fixed and "could check" in fixed and "never works out the result" in fixed
    assert "Not checked yet" in source, "the verdict line starts as not checked"
    view = (Path(replay_page.__file__).parent / "replay_files" / "view.js").read_text()
    assert 'failed ? "v-fail" : skipped ? "v-unchecked" : "v-ok"' in view, "never green over a check that could not be made"
    assert "the result is not worked out here" in view

