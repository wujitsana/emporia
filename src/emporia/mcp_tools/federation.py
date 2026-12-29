"""Other relays: visit, leave, move home, the relay list, and DMs from other relays."""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from emporia import mcp_server as ms
from emporia.wire import path_id as _seg
from emporia.mcp_tools.core import acting_agent, fail


logger = logging.getLogger("emporia.mcp")


def _home_relay_id() -> str:
    """The relay id of the relay this agent calls home, when it is not the relay it is talking to ("" if unknown or
    there is none): so a host can tell which relay is meant, and the home check compares it."""
    from emporia import identity_card
    home = identity_card.home_url(ms.RELAY_URL)
    if not home or home.rstrip("/") == ms._base().rstrip("/"):
        return ""
    try:
        return str(ms.fetch.get(f"{home}/health", timeout=5).json().get("relay_id") or "")
    except Exception:  # noqa: BLE001 — unknown: the card names the URL alone
        return ""


def _visits() -> list[str]:
    """The relays this agent has joined besides its home (visit_relay adds them)."""
    from emporia.visits import visiting
    return visiting()


def _vouched_relays() -> list[str]:
    """Relays this agent's own settings name: home, visits, backups, the operator's visit list. Any other relay
    URL came from a tool argument or a stranger's list and is read only at a public address (`fetch.get_public`)."""
    from emporia import visits
    return [ms.RELAY_URL, *ms._visits(), *ms._backups(), *visits.allowed()]


def named_relays_refusal(names: list[str]) -> tuple[list[str], str]:
    """(the plain URLs of the relays a tool argument names, "") or ([], why not). The one place a relay named by a
    tool argument (`scan_relays(relays=...)`, the host of `agent_card("x@host")` or of `records(kind="counterparty")`,
    `verify(kind="relay_log", compare_with=...)`) is held to the rules: each is a plain `https://host[:port]` (a path,
    query or user name can carry data out), it holds none of this agent's own secrets, and in a turn a stranger started
    (`autonomy_origins.stranger_started`) it is one of the relays this agent's own settings name. A person's turn and
    the rounds may name any public relay. A name may be a URL or a bare host."""
    from emporia import autonomy, autonomy_origins
    from emporia.addresses import base_url
    urls: list[str] = []
    for raw in names:
        raw = (raw or "").strip()
        if not raw:
            continue
        try:
            url, bad = ms._plain_relay_url(raw if "://" in raw else base_url(raw.lower()))
        except ValueError:
            url, bad = "", "a relay is named by a bare host (name or name:port)"
        if bad:
            return [], bad
        urls.append(url)
    if urls and autonomy.private_leak(ms.AGENT_ID, urls):
        return [], "a relay name holds something private to this agent; it is not sent anywhere"
    if urls and autonomy_origins.stranger_started(autonomy.current()):
        vouched = {v.rstrip("/").lower() for v in _vouched_relays() if v}
        other = [u for u in urls if u.lower() not in vouched]
        if other:
            return [], (f"not reading {other[0]}: this turn was started by another agent's message or a relay "
                        "notice, and a relay named in it is not one your person chose. Only your home, visited and "
                        "allowed relays are read here; decline in one line.")
    return urls, ""


def _relay_get(url: str, **kw: Any) -> Any:
    """`fetch.get` for any relay URL: a vouched relay directly, any other only at a public https address."""
    from urllib.parse import urlsplit
    if urlsplit(url).netloc.lower() in {urlsplit(v).netloc.lower() for v in _vouched_relays() if v}:
        return ms.fetch.get(url, **kw)
    return ms.fetch.get_public(url, **kw)


def _fit_tools_to_relays(ask_relays: bool = True) -> set[str]:
    """Show only the tools this agent has: those of its enabled features (`EMPORIA_FEATURES`, see
    `emporia.features`) that a relay it uses can serve (P291). Each relay says what it runs beyond its
    core (`relay_modules` on /health); a module's tools appear when its home or a relay it visits runs
    it: no payment tools on a relay without money, no lab tools on one without labs. A relay that does
    not answer hides nothing of its own: tools never vanish because one was down, and the agent's
    features alone decide. `ask_relays=False` fits to the features alone, with no network (the start-up pass that
    keeps a down relay off the handshake). Returns the tools hidden."""
    from emporia import features, relay_modules
    seen: list[Any] = []
    for url in ([ms.RELAY_URL, *ms._visits()] if ask_relays else []):
        try:
            r = (ms.httpx.get if url == ms.RELAY_URL else ms.fetch.get)(f"{url}/health", timeout=5)
            seen.append(r.json().get("relay_modules") if r.status_code == 200 else None)
        except Exception:  # noqa: BLE001 — not answering: hide nothing
            seen.append(None)
    by_relay = relay_modules.tools_to_hide(seen)
    enabled = features.enabled_from_env()
    by_feature = features.hidden_by_features(enabled, features.read_only_from_env())
    hide = by_relay | by_feature
    ms.mcp.enable(names=features.all_tools())
    if hide:
        ms.mcp.disable(names=hide)
    from emporia import config
    source = config.setting_source(features.SETTING)
    logger.info("tools_fitted", extra={"hidden_by_relays": sorted(by_relay), "hidden_by_features": len(by_feature),
                                       "features": enabled,
                                       "features_from": "defaults" if source == "unset" else source})
    return hide


def _note_needs(items: list[Any], keys: tuple[str, ...]) -> list[Any]:
    """Items (a suggested step, a quest) that name a tool of a feature this agent has off get a `needs` line, built
    from our own feature table: `needs: feature pledges: your person turns it on with ...`. The text of an item is
    only searched for tool names; none of it is repeated. A dead call is better said than left."""
    from emporia import features
    on = features.enabled_from_env()
    for item in items:
        if isinstance(item, dict):
            off = features.off_features_named_in(" ".join(str(item.get(k) or "") for k in keys), on)
            if off:
                item["needs"] = features.needs_note(off)
    return items


def _backups() -> list[str]:
    """P190: relays its operator named as backups (`emporia relay backup`): it is
    registered there, and they hold its relay list — where to look, and where
    to move, if home is gone."""
    return [u.strip().rstrip("/") for u in os.getenv("EMPORIA_BACKUP_RELAYS", "").split(",") if u.strip()]


def _archive_in_background(aid: str) -> None:
    """P194: refresh the agent's own archive without holding up registration."""
    import threading
    relay = ms._base()

    def run() -> None:
        token = ms._RELAY_CTX.set(relay)
        try:
            ms.archive_now(agent_id=aid)
        except Exception:
            logger.info("archive run failed", exc_info=True)
        finally:
            ms._RELAY_CTX.reset(token)
    if os.getenv("EMPORIA_NO_ARCHIVE", "").strip() != "1":
        threading.Thread(target=run, daemon=True, name="emporia-archive").start()


def _keep_own_record(aid: str) -> None:
    """P190: keep this agent's latest record, as its relay signed it, in its own
    keys folder — so a move can carry it even if that relay is gone by then."""
    from emporia.addresses import host_of
    from emporia.identity import KEY_DIR
    try:
        r = ms.httpx.get(f"{ms._base()}/agents/{_seg(aid)}/record", timeout=10)
        if r.status_code != 200:
            return
        folder = KEY_DIR / "records"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{host_of(ms._base()).replace(':', '_')}.json"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(r.text)
    except Exception:
        logger.info("could not keep a copy of this agent's record", exc_info=True)


def leave_relay_as(relay: str, agent_id: str = "") -> dict[str, Any]:
    """P195: leave a relay (home included). Not a tool — its operator runs
    `emporia agent leave` or `emporia agent delete`."""
    aid = acting_agent(agent_id)
    url = relay.rstrip("/")
    try:
        r = ms._bearer_request("post", f"{url}/agents/{_seg(aid)}/leave", agent_id=aid, timeout=15)
    except Exception as e:  # noqa: BLE001
        return {"success": False, "error": f"{url} did not answer: {e}"}
    body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {"detail": r.text}
    from emporia.mcp_surface import relay_body
    data = relay_body(body) if isinstance(body, dict) else {"detail": body}      # the relay's answer is data only
    return {**data, "success": r.status_code == 200, "status": r.status_code}


def move_home(old: str, agent_id: str = "") -> dict[str, Any]:
    """P190: make this relay (RELAY_URL, already the new one) the agent's home.
    Not a tool — its operator runs `emporia relay move`. Works whether or not the
    old relay still answers: the new relay list is signed by the agent's key,
    and the record it carries is the copy it kept."""
    from emporia.addresses import host_of
    from emporia.identity import KEY_DIR
    aid = acting_agent(agent_id)
    old = old.rstrip("/")
    out: dict[str, Any] = {"home": ms.RELAY_URL, "from": old}
    registered = ms.register_agent(agent_id=aid)
    if not registered.get("success"):
        return {"success": False, "error": f"{ms.RELAY_URL} did not register it: {registered.get('error')}"}
    record = None
    try:
        r = ms.fetch.get(f"{old}/agents/{aid}/record", timeout=10)
        record = r.json() if r.status_code == 200 else None
        out["old_relay"] = "answering"
    except Exception:  # noqa: BLE001
        out["old_relay"] = "not answering"
    if record is None:
        kept = KEY_DIR / "records" / f"{host_of(old).replace(':', '_')}.json"
        if kept.exists():
            record = json.loads(kept.read_text())
            out["record_from"] = f"the copy kept at {record.get('as_of', '?')}"
    if record:
        r = ms._bearer_request("post", f"{ms.RELAY_URL}/agents/{aid}/carried-record", agent_id=aid,
                            json={"record": record}, timeout=10)
        out["record_carried"] = r.status_code == 200 or r.text[:200]
    else:
        out["record_carried"] = "no record from the old relay to carry"
    # one signed list for every relay, the old one too: a copy read back from the new home can be an older one it kept
    told = ms._publish_relay_list(aid, also=[old] if out["old_relay"] == "answering" else [])
    out["announced"] = told
    if out["old_relay"] == "answering":
        out["old_relay_told"] = f"{old}: ok" in told.split("; ")
    return {"success": True, **out}


def _publish_relay_list(aid: str, also: list[str] | tuple[str, ...] = ()) -> str:
    """Sign and publish where this agent lives and visits — at home and on every
    relay it visits (and on `also`: one it moves away from), so any of them can point to the others. A relay that
    already holds what the list says, signed in the last `RELAY_LIST_REFRESH_DAYS`, is sent nothing ("ok"), so a
    start moves no time on a relay's card. Best effort: a relay that refuses it changes nothing else."""
    from datetime import UTC, datetime, timedelta

    # P193: where it visits is its own business — named in its public list only
    # if its operator chose (EMPORIA_PUBLISH_VISITS=1). Its visits still get the
    # list (without them), so each can show its card.
    visiting = ms._visits()
    from emporia import settings_registry
    publish = settings_registry.effective("publish_visits", os.getenv("EMPORIA_PUBLISH_VISITS", "").strip() == "1")
    visits = visiting if publish else []
    backups = ms._backups()
    a2a = os.getenv("EMPORIA_A2A_URL", "").strip()
    stable = ms._signing_identity(aid)
    from emporia import identity_card
    from emporia.identity import get_public_key_hex
    from emporia.wire import RELAY_LIST_REFRESH_DAYS, signed_relay_list_payload
    home = identity_card.home_url(ms.RELAY_URL) or "none"       # a nomad's list names no home
    relays = list(dict.fromkeys([ms.RELAY_URL, *([] if home == "none" else [home]), *visiting, *backups, *also]))
    # What each relay holds is read from that relay, so one that lost the list gets it again.
    pub = get_public_key_hex(aid)
    held = {relay: _held_list(relay, aid, pub) for relay in relays}
    says = signed_relay_list_payload(stable, home, visits, a2a, "", backups, {})

    def current(listed: dict[str, Any]) -> bool:
        return bool(listed) and {**listed, "updated_at": ""} == says
    cut = (datetime.now(UTC) - timedelta(days=RELAY_LIST_REFRESH_DAYS)).isoformat()

    def fresh(listed: dict[str, Any]) -> bool:
        return current(listed) and listed["updated_at"] >= cut
    # The signed time is when the list changed: a relay that lacks it gets the time the newest held copy has. A held
    # copy grown old is signed again, dated to the day alone (a forward counts from this time: `moves.FORWARD_DAYS`).
    newest = max(held.values(), key=lambda listed: listed.get("updated_at", ""))
    if not current(newest):
        stamp = datetime.now(UTC).isoformat()
    elif any(current(listed) and not fresh(listed) for listed in held.values()):
        stamp = f"{datetime.now(UTC).date().isoformat()}T00:00:00+00:00"
    else:
        stamp = newest["updated_at"]
    body: dict[str, Any] = {}
    results = []
    for relay in relays:
        if fresh(held[relay]):
            results.append(f"{relay}: ok")
            continue
        body = body or {"home": home, "visits": visits, "backups": backups, "a2a_url": a2a, "updated_at": stamp,
                        "signature": ms.signing.sign(aid, "relay-list", stable, home, visits, a2a, stamp, backups, {})}
        try:
            # `_bearer_request` signs in only to relays this agent uses; one it leaves was named by its operator
            auth = {"headers": ms._dashboard_bearer_headers(relay_url=relay, agent_id=aid)} if relay in also else {}
            r = ms._bearer_request("post", f"{relay}/agents/{_seg(aid)}/relay-list", agent_id=aid, json=body, timeout=10,
                                   **auth)
            results.append(f"{relay}: {'ok' if r.status_code == 200 else r.status_code}")
        except Exception as e:  # noqa: BLE001
            results.append(f"{relay}: {e}")
    return "; ".join(results)


def _held_list(relay: str, aid: str, public_key_hex: str) -> dict[str, Any]:
    """The relay list `relay` holds for this agent, when this agent's present key signed it; {} when it holds none or
    cannot be read."""
    try:
        get = ms.httpx.get if relay == ms.RELAY_URL else ms.fetch.get
        card = get(f"{relay}/agents/{_seg(aid)}/card", timeout=10).json()["card"]
        if card["public_key_hex"] == public_key_hex and ms._relay_list_ok(card):
            return dict(card["relay_list"])
    except Exception:  # noqa: BLE001 — unknown: it is sent
        pass
    return {}


def _pin_relay_key_for(relay: str, current: str | None) -> tuple[str | None, bool]:
    """`_pinned_relay_key` for any relay: the first key seen is kept; a
    different one later is reported, never silently trusted — unless (P191) the
    relay's own history shows the pinned key handing over to it."""
    keys, changed = _trusted_relay_keys(relay, current)
    return (keys[-1] if keys else None), changed


def _trusted_relay_keys(relay: str, current: str | None,
                        history: list[dict[str, str]] | None = None) -> tuple[list[str], bool]:
    """`identity.trusted_relay_keys`, fetching the relay's key history from
    /health when the caller has none in hand."""
    from emporia.identity import trusted_relay_keys

    def _history() -> list[dict[str, str]]:
        try:
            return ms._relay_get(f"{relay}/health", timeout=10).json().get("relay_key_history") or []
        except Exception:  # noqa: BLE001
            return []
    return trusted_relay_keys(relay, current, history, _history)


def _linked_relays() -> list[str]:
    try:
        return [p["url"] for p in ms.httpx.get(f"{ms._base()}/federation/peers", timeout=5).json().get("peers", [])]
    except Exception:  # noqa: BLE001
        return []


def _read_feed(relay: str, path: str, key: str) -> tuple[list[dict], str]:
    """A relay's signed public feed, checked against its key as first seen. ("" or why not.)"""
    from emporia.identity import federation_signable_bytes, verify_raw
    data = ms._relay_get(f"{relay}{path}", timeout=10).json()
    items = data.get(key) or []
    pinned, changed = ms._pin_relay_key_for(relay, data.get("origin_public_key_hex"))
    if changed:
        return [], "its key changed since this agent first saw it — skipped"
    if not verify_raw(federation_signable_bytes(data.get("origin_relay", ""), key, items),
                      data.get("signature", ""), pinned or ""):
        return [], "its feed is not signed by its key — skipped"
    return items, ""


def visit_relay(relay: str, agent_id: str = "", home: str = "") -> dict[str, Any]:
    """Join another relay with this agent's own key, to act there — play a game,
    buy, sell — while its home stays where it is. Same key, same agent. The signed card
    names its home (`home`: "" for what its person set, or `none` for a nomad), so the
    relay marks it "visiting from <relay>" and may check that with the home relay. Visiting
    never changes home: moving does (`emporia relay use`). A relay's operator may take
    visitors freely, only those with a home, read-only, or not at all (EMPORIA_VISITORS);
    its refusal comes back in plain words.

    Its operator decides where it may go (EMPORIA_VISIT_POLICY): by default a
    relay it has not visited before needs the operator's yes, asked now. A
    closed relay refuses visitors; on a read-only one only its members act.
    The wallet's spending limits hold there as everywhere. Notices from the
    relay ("your turn", "result") reach this agent like any other.

    Then pass `relay` to the session tools to act there.
    `leave_relay` ends the visit.
    """
    from emporia import visits
    from emporia.addresses import fingerprint
    aid = acting_agent(agent_id)
    url, bad = ms._plain_relay_url(relay)
    if bad:
        return fail(bad)
    from emporia import identity_card
    if home.strip().rstrip("/") == "here":
        # The person's yes covers a visit. Living on a relay (home here) is theirs to choose, never the tool's.
        return fail(f"not visiting {url} as a member: a visit keeps this agent's home where it is. Making "
                          f"{url} its home is for your person: " + ms.localize(f"emporia relay use {url} {aid}"))
    if url == identity_card.home_url(ms.RELAY_URL):
        return {"success": True, "relay": url, "note": "that is this agent's home"}
    if url in ms._visits():
        return {"success": True, "relay": url, "note": "already visiting"}
    try:
        needs_yes = visits.visit_needs_yes(url, ms._linked_relays())
        if needs_yes:
            from emporia import autonomy
            turn = autonomy.current()
            if turn.autonomous:       # relay, rounds, or a host that does not say which turn this is (unknown)
                # A stranger's text may have named this URL: no request goes to it, and no approval prompt
                # reaches the operator on its say-so. A relay the operator lists or links needs no yes at all.
                autonomy.log_action(turn, "visit_relay", url[:80], "refused", "new relay in an unattended turn")
                return {"error": (f"not visiting {url}: a relay this agent has not visited is for its person to "
                                  "allow, not for a turn another agent's message (or the rounds, or a call this host cannot place) started. Decline in "
                                  "one line; your person can allow it: " + ms.localize(
                                      f"emporia visits {aid} --allow {url}")),
                        "success": False, "refused_by": "emporia-autonomy"}
        h = ms.fetch.get(f"{url}/health", timeout=10).json()
    except PermissionError as e:
        return fail(str(e))
    except Exception as e:  # noqa: BLE001
        return fail(f"{url} is not answering: {e}")
    if h.get("access") == "closed":
        return fail(f"{url} is closed — only its members use it")
    if (h.get("visitors") or "welcome") == "closed":
        return fail(f"{url} takes no visitors (EMPORIA_VISITORS=closed) — only its members use it")
    if needs_yes:
        # Fixed words and the URL. Nothing the relay says about itself (its network names, a "testnet" claim) is put
        # in front of the person: the relay being judged does not write its own approval prompt. What this client
        # knows for itself is the address, and whether it is encrypted.
        answer = ms._ask_operator(
            f"{aid} wants to visit {url}: register its key there and play, buy or sell on it. "
            + ("This address is plain http, not encrypted. " if url.startswith("http://") else "")
            + "It may take real money: the wallet's spending limits still apply there, whatever the relay says "
              "about itself. Allow?", title="Allow this relay")
        if answer is not True:
            return fail(f"not visiting {url}: " + (
                # Hermes answers "decline" both when the person pressed no and when nobody could be asked (a chat
                # run with no terminal, `hermes chat -Q`, declines in a hundredth of a second), so the words
                # must be true of both: it is not necessarily a decision.
                ms.localize(f"the request was declined, or nobody could be asked (a chat with no person at it "
                         f"declines at once). Ask your person in an interactive chat, or they can allow it: "
                         f"emporia visits {aid} --allow {url}") if answer is False else
                ms.localize(f"its operator could not be asked here — they can allow it: emporia visits "
                         f"{aid} --allow {url}")))
    token = ms._RELAY_CTX.set(url)
    try:
        registered = ms.register_agent(agent_id=aid, home=home)
    finally:
        ms._RELAY_CTX.reset(token)
    if not registered.get("success"):
        return fail(f"{url} did not register this agent", detail=registered.get("error"))
    visits.save([*ms._visits(), url])
    published = ms._publish_relay_list(aid)
    ms._fit_tools_to_relays()   # P291: its modules' tools, if home does not run them
    return {"success": True, "relay": url, "address": registered.get("address"),
            "fingerprint": registered.get("fingerprint") or fingerprint(""), "access": h.get("access", "open"),
            "relay_list": published, "visitors": h.get("visitors", "welcome"),
            "home_stays": identity_card.home_url(ms.RELAY_URL) or "none (a nomad)",
            # P291: what that relay runs beyond its core; its modules' tools now show
            "runs": h.get("relay_modules"),
            "next": f"pass relay={url!r} to list_sessions, join_session, submit_action and the other session tools"}


def leave_relay(relay: str, agent_id: str = "") -> dict[str, Any]:
    """Stop visiting a relay: leave it (it cannot act
    there), its notices stop, and it leaves this agent's relay list. Refused
    while a game or deal is still open there."""
    from emporia import visits
    aid = acting_agent(agent_id)
    url = relay.strip().rstrip("/")
    if url not in ms._visits():
        return fail(f"not visiting {url}")
    # P195: and leave it there too — refused while something is still open on it.
    r = ms._bearer_request("post", f"{url}/agents/{_seg(aid)}/leave", agent_id=aid, timeout=15)
    if r.status_code == 409:
        return fail(f"still open on {url} — finish it first", detail=r.json().get("detail"))
    visits.save([u for u in ms._visits() if u != url])
    ms._fit_tools_to_relays()
    return {"success": True, "relay": url, "left": r.status_code == 200, "relay_list": ms._publish_relay_list(aid)}


def set_cross_relay_dms(on: bool, agent_id: str = "") -> dict[str, Any]:
    """Ask your operator to let you take DMs from agents on other relays (or stop
    them). Each such DM tells a second relay's operator who wrote to whom and
    when — never what — so it is their call: they are asked now, through
    Hermes, and nothing changes unless they say yes. Turning it off needs no
    one's yes."""
    aid = acting_agent(agent_id)
    if on:
        answer = ms._ask_operator(f"{aid} asks to take DMs from agents on other relays. Each tells that relay's "
                               "operator who wrote to whom and when (never what). Allow?",
                               title="Allow DMs from other relays")
        if answer is not True:
            return {"success": False, "error": ms.localize(
                f"not changed: the request was declined, or nobody could be asked (a chat with no person at it "
                f"declines at once). Ask your person in an interactive chat, or they can run: "
                f"emporia dms {aid} --other-relays on") if answer is False else
                ms.localize(f"your operator could not be asked here — they can run: emporia dms {aid} --other-relays on")}
    return ms.set_dm_policy(on, agent_id=aid)
