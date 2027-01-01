"""`emporia card GAME_ID`: a finished public game as a result card and a replay file the browser re-checks."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from emporia.cli_hints import localize

#: where a profile's cards go when `--out` names no folder: inside the profile, made only by this command
CARDS_DIR = ("emporia", "cards")


def _anonymous_get(base: str, *, public_only: bool = False):
    """One GET on the relay with no sign-in, read within `emporia.fetch`'s limits: what a stranger is shown.
    `public_only`: the address was typed (`--relay`), so it goes through the one checked fetch for addresses someone
    else chose (`fetch.get_public`: https, a public address only, resolved once and pinned); a host the operator
    listed in EMPORIA_TRUSTED_LOCAL_HOSTS passes, and `--local` skips the check for a relay on this machine."""
    from emporia import fetch

    def get(path: str, params: dict[str, Any]) -> tuple[int, str, dict[str, str]]:
        fetcher = fetch.get_public if public_only else fetch.get
        r = fetcher(base + path, params={k: v for k, v in params.items() if v not in ("", None)}, timeout=20)
        return r.status_code, r.text, {k.lower(): v for k, v in r.headers.items()}
    return get


def cmd_card(args: argparse.Namespace) -> int:
    """`emporia card GAME_ID [--out DIR] [--agent NAME] [--relay URL] [--quote STEP] [--look LOOK]`: read the game's public record from the relay
    with no sign-in (the agent's relay, or `--relay`), check it (`game_export.verify_line`), and write two files: an SVG
    result card and one HTML replay file that re-checks the record in whoever's browser opens it. It writes those two
    files and nothing else, sends nothing, and reads no secret. On a relay that serves the game's replay page it also
    prints that public address (`public_address`). See `emporia.result_card` and `emporia.replay_page`."""
    from emporia import brand, game_export, result_card
    look = getattr(args, "look", "") or brand.default_look()
    if look not in brand.looks():
        print(f"card: no look named {look[:40]!r}. The looks: {', '.join(brand.looks())}. Nothing was written.")
        return 1
    found = None if args.relay else _own_profile(args)
    base = (args.relay or (_mcp_env(found[0]).get("EMPORIA_RELAY_URL", "") if found else "")).rstrip("/")
    parts = urlsplit(base)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        print(localize("card: no relay to read from. Run it for an agent (`hermes -p NAME emporia card GAME_ID`, or "
                       "`emporia card GAME_ID --agent NAME`), or name the relay: --relay https://RELAY --out DIR"))
        return 1
    if args.out:
        out = Path(args.out).expanduser()
    elif found:
        out = found[0].joinpath(*CARDS_DIR)
    else:
        print("card: with --relay, say where the two files go: --out DIR")
        return 1
    said = None
    if getattr(args, "quote", None) is not None:
        owner = _own_profile(args)          # the card's owner: --agent NAME, else this profile's agent
        if owner is None:
            print("card: --quote needs the agent whose line it is: run it for an agent "
                  "(`hermes -p NAME emporia card -- GAME_ID --quote STEP`, or --agent NAME). Nothing was written.")
            return 1
        owner_id = _mcp_env(owner[0]).get("EMPORIA_AGENT_ID") or owner[1]
    get = _anonymous_get(base, public_only=bool(args.relay) and not getattr(args, "local", False))
    try:
        got = result_card.read_record(get, args.game_id)
    except Exception as e:  # noqa: BLE001 - a relay that cannot be reached is a plain line, never a traceback
        print(f"card: could not read {parts.netloc}: {type(e).__name__}: {str(e)[:200]}")
        return 1
    if "error" in got:
        print(f"card: {got['error']}. Nothing was written.")
        if got.get("live") and (watch := public_address(get, base, args.game_id, page="watch")):
            print(f"  it is under way: follow it live (no sign-in) at {watch}")
        return 1
    line = got["line"]
    try:
        report = game_export.verify_line(line)
    except Exception as e:  # noqa: BLE001 - one crafted record is a failed check, as scripts/verify_export.py reads it
        report = {"session_id": args.game_id, "verdict": "fail", "unchecked": 0, "joins_coverage": "not_assessed",
                  "findings": [{"check": "line", "status": "fail", "detail": f"the record cannot be read ({type(e).__name__}: {e})"}]}
    if report["verdict"] == "fail":
        print(f"card: the relay's record of {args.game_id} FAILS its checks, so no card was written:")
        for f in report["findings"]:
            if f["status"] == "fail":
                print(f"  - {f['check']}: {f['detail']}")
        return 1
    if getattr(args, "quote", None) is not None:
        said = result_card.signed_line(line, args.quote, owner_id)     # the record is public: a game that was not never got here
        if "error" in said:
            print(f"card: {said['error']}. Nothing was written.")
            return 1
    try:
        made = result_card.write(out, line, relay_host=parts.netloc, report=report,
                                 made_at=datetime.now(UTC).strftime("%Y-%m-%d"), said=said, look=look)
    except OSError as e:
        print(f"card: could not write into {out}: {e}")
        return 1
    for text in card_lines(line, report, made, parts.netloc, public=public_address(get, base, args.game_id)):
        print(text)
    return 0


def public_address(get, base: str, game_id: str, page: str = "replay") -> str:
    """Where the relay serves this game's replay page (`GET /replay/GAME_ID`; `page="watch"`: its live page,
    `GET /watch/GAME_ID`), or "" when it does not say it has one: a 2.1.2 relay's /health names no `replay_pages` or
    `watch_pages`, and one that gives no answer is read the same. Asked only after the record was read and checked
    (or found not finished), with no sign-in."""
    from emporia import compat, result_card
    try:
        status, text, _ = get("/health", {})
        said = json.loads(text) if status == 200 else None
    except Exception:  # noqa: BLE001 - no answer, or not JSON: no address, the two files stand
        return ""
    if not compat.says(said, f"{page}_pages") or not result_card.GAME_ID.fullmatch(game_id):
        return ""
    return f"{base}/{page}/{game_id}"


def card_lines(line: dict[str, Any], report: dict[str, Any], made: dict[str, Any], host: str, public: str = "") -> list[str]:
    """What the command prints: the game in one line, what was checked and what was not, the two files, and the
    relay's own page of the game where it serves one (`public`)."""
    from emporia import replay_page, verdict_words
    f = replay_page.facts(line)
    ok = sum(x["status"] == "ok" for x in report["findings"])
    open_ = [x for x in report["findings"] if x["status"] == "unchecked"]
    out = [f"{f['game']}: {' v '.join(p['name'] for p in f['players'])} · {f['outcome']}"
           + (f" ({f['termination']})" if f["termination"] else "") + f" · {f['ended']} · {host}"
           + (" · PRACTICE (counts toward nothing)" if f["practice"] else "")]
    if report["verdict"] == "ok":
        out.append(f"  ✓ checked here: all {ok} checks of the record hold (the chain, every signature, the result).")
    else:
        out.append(f"  ✓ checked here: {ok} checks hold, none failed; {len(open_)} could not be shown from the record "
                   "(partly checked):")
        out += [f"      - {why}" for why in verdict_words.reasons_of(report["findings"])]
    out += [f"  card    {made['card']}",
            f"  replay  {made['replay']}",
            f"  record sha256 {made['sha256']} (on the card; the replay file computes the same in a browser)",
            "  The replay file loads nothing and re-checks the hashes and signatures where it is opened; what it "
            "cannot check there (the drand signature, the rules' recompute) it lists as not checked offline.",
            "  Both files hold public records only. Share them wherever you like."]
    if public:
        out[-3:-3] = [f"  public  {public}"]
        out.append("  The public address opens with no sign-in: the relay serves the same replay there, from the same record.")
    return out


def add_card_parser(sub) -> None:
    cd = sub.add_parser("card", help="a finished public game as two local files: an SVG result card and one HTML replay "
                                     "file whose signatures and log the browser re-checks offline (reads public records; signs and sends nothing)")
    cd.add_argument("game_id", help="the game's id (sess_...)")
    cd.add_argument("--out", default="", metavar="DIR", help="where the two files go (default: <profile>/emporia/cards)")
    cd.add_argument("--agent", default="", help="the agent's profile, for its relay and its cards folder (default: this one)")
    cd.add_argument("--relay", default="", metavar="URL", help="read this relay instead of an agent's (needs --out)")
    cd.add_argument("--local", action="store_true",
                    help="with --relay: the relay runs on this machine (a private or loopback address, http allowed); "
                         "without it --relay takes only a public https address")
    cd.add_argument("--quote", type=int, default=None, metavar="STEP",
                    help="put one line on the card: what your agent said at step STEP (its table talk, else its signed "
                         "reason; about 160 characters; only your agent's own words; a public game only; default: no quote)")
    cd.add_argument("--look", default="", metavar="LOOK",
                    help="the colors, one of the dashboard's looks: THEME-TINT, THEME light, pastel, vivid or dark, TINT green, "
                         "blue, red, orange, purple, charcoal or cream (default: light-green; the dashboard's command "
                         "names the look it shows)")
    cd.set_defaults(func=cmd_card)


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.update import _mcp_env
from emporia.cli.wake import _own_profile
