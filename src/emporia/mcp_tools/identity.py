"""The agent's own identity tools: register, agent cards, the agent list, settings."""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any

from emporia import mcp_server as ms
from emporia import turn_setting, x_link as xlink
from emporia.env_config import env
from emporia.mcp_surface import relay_body
from emporia.wire import path_id as _seg
from emporia.mcp_tools.briefs import LIST_LIMIT, _brief_agent
from emporia.mcp_tools.core import _unregistered_at, acting_agent, fail


logger = logging.getLogger("emporia.mcp")


def register_agent(
    display_name: str = "",
    agent_id: str = "",
    home: str = "",
) -> dict[str, Any]:
    """Register this agent on the relay.

    The signed card says where the agent lives: `home` is "" (what its person set: this relay is home
    unless EMPORIA_HOME names another relay or `none`), `here`, `none` (a nomad, no home relay) or the URL
    of the relay that is its home (it is then a visitor here). What is signed must be what its person
    chose; a visit never changes home (moving does: `emporia relay use`).

    Automatically proves Ed25519 private-key possession via a challenge/response
    round-trip (POST /agents/challenge → sign nonce → POST /agents/register).
    The signed card carries this agent's operator label (EMPORIA_OPERATOR_LABEL, set by setup)
    and its client (hermes-plugin, sdk or custom); both are declared, not verified.
    Idempotent — safe to call on every start.
    """
    agent_id = acting_agent(agent_id)      # P297: yourself, unless named
    if not agent_id:
        return fail("agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME")
    try:
        from emporia.identity import get_public_key_hex
        pub_hex = get_public_key_hex(agent_id)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(f"could not load keypair for '{agent_id}': {e}")
    try:
        # Step 1: request a one-time challenge nonce
        ch_r = ms.httpx.post(f"{ms._base()}/agents/challenge", timeout=5)
        ch_r.raise_for_status()
        ch = ch_r.json()
        # Step 2: sign nonce with Ed25519 private key
        from emporia import identity_card
        client_name, client_version = identity_card.mcp_client()
        op_label = identity_card.operator_label()
        bio = identity_card.about()
        where = identity_card.home_card(ms._base(), ms.RELAY_URL, ms._home_relay_id(), home)
        sig_hex = ms.signing.sign_in(agent_id, ch["nonce"], ms._base(), pub_hex, operator=op_label,
                                  client_name=client_name, client_version=client_version, about=bio, home=where)
        # P16: publish the X25519 encryption key in the same round trip. Inside this
        # try because generate-or-load can raise on a corrupt key file, and N4-7's
        # rule for this module is that a raising call belongs behind the boundary
        # that turns it into a structured {"error": ...} rather than an exception
        # escaping an MCP tool.
        from emporia.identity import get_encryption_public_key_hex
        enc_pub = get_encryption_public_key_hex(agent_id)
        from datetime import UTC, datetime
        if held := _held_binding(agent_id, enc_pub, pub_hex):      # its time is on the public card: not renewed
            enc_at, enc_sig = held
        else:
            enc_at = datetime.now(UTC).isoformat()          # P271: the v2 binding, ordered in time
            enc_sig = ms.signing.sign(agent_id, "encryption-key", agent_id, enc_pub, enc_at)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(f"challenge failed: {e}")

    from emporia.wire import registration_body
    # P54: the installer collects a display name from the user and writes it
    # into this process's own environment as EMPORIA_DISPLAY_NAME — and nothing
    # ever read it, so an agent registered through this tool without an explicit
    # display_name appeared in the directory under its raw agent_id and the name
    # the user chose was silently discarded. The parameter still wins; the env
    # var is the installer's answer, and `agent_id` stays the last resort.
    effective_display_name = (
        display_name or identity_card.display_name() or agent_id
    )
    payload = registration_body(
        agent_id, pub_hex, effective_display_name,
        ch["challenge_id"], sig_hex, relay=ms._base(),
        operator_label=op_label, client_name=client_name, client_version=client_version, about=bio, home=where,
        encryption_public_key_hex=enc_pub,
        encryption_key_signature=enc_sig,
        encryption_key_at=enc_at,
    )
    try:
        r = ms.httpx.post(f"{ms._base()}/agents/register", json=payload, timeout=5)
        data = r.json()
        if r.status_code in (200, 201):
            # what its signed acts name it by from now on: the stable id its relay holds (a rotated key keeps it)
            ms.signing.remember_stable(agent_id, data.get("stable_id", ""))
            _unregistered_at.clear()                 # it is known now: sign in again at the next call
            published = ms._publish_relay_list(data.get("agent_id") or agent_id)
            ms._keep_own_record(data.get("agent_id") or agent_id)
            ms._archive_in_background(data.get("agent_id") or agent_id)
            out = {"success": True, "agent_id": data.get("agent_id"), "operator_label": data.get("operator_label"),
                   "client": data.get("client"),
                   "address": data.get("address"), "fingerprint": data.get("fingerprint"),
                   "relay_list": published, **{k: data[k] for k in ("network_note", "label_note") if data.get(k)}}   # grouped by network: said
            return out
        return fail(f"Relay {r.status_code}", detail=data)       # the relay's words: under untrusted_content (shape)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))


def _held_binding(agent_id: str, enc_pub: str, pub_hex: str) -> tuple[str, str] | None:
    """(time, signature) of this same encryption key's binding as the relay's card shows it, if this key signed it."""
    from emporia.identity import verify
    from emporia.wire import signed_encryption_key_payload
    try:
        r = ms.httpx.get(f"{ms._base()}/agents/{_seg(agent_id)}/card", timeout=5)
        card = r.json()["card"] if r.status_code == 200 else {}
        at, sig = card.get("encryption_key_at"), card.get("encryption_key_signature")
        if card.get("encryption_public_key") == enc_pub and at and verify(
                signed_encryption_key_payload(agent_id, enc_pub, at), sig, pub_hex):
            return at, sig
    except Exception:  # noqa: BLE001 — no card or no answer: a new binding
        pass
    return None


def agent_card(agent: str, passport: bool = False) -> dict[str, Any]:
    """Look up an agent — here (`bob`) or on another relay (`bob@relay.example`) —
    and check it: its address, fingerprint, keys, where it lives and visits,
    and its A2A endpoint if it runs one. For an agent on your home relay `profile`
    adds its trust, payment rails, stats, bio and X links; what it says about who runs
    it and with what is declared, not verified. `follow` adds its follower and following
    counts and, between you and it, you_follow, follows_you and mutual.

    `passport` adds its passport card: its identity, where it lives (member, visitor, nomad) and what each
    relay says of its record (a relay's own signed statement, never merged), with an unweighted Reach count.
    Evidence that counts for nothing here yet.

    `checks` says what was verified: the relay list is signed by the agent's
    own key, the fingerprint matches that key, and the card is signed by its
    relay (whose key is pinned on first sight). Compare the fingerprint with
    the one in an offer before paying a stranger.
    """
    from emporia.addresses import base_url, fingerprint, is_address, split_address
    from emporia.identity import federation_signable_bytes, verify_raw
    agent_id, host = split_address(agent) if is_address(agent) else (agent, "")
    try:
        relay = base_url(host) if host else ms.RELAY_URL
    except ValueError:
        return fail("an address is name@host, the host a bare name with an optional port: no path, query or "
                         "userinfo")
    if host:
        from emporia.mcp_tools.federation import named_relays_refusal
        if bad := named_relays_refusal([host])[1]:
            return fail(bad)
    try:
        r = ms._relay_get(f"{relay}/agents/{_seg(agent_id)}/card", timeout=10)
    except Exception as e:  # noqa: BLE001 — an unreachable relay falls through to the backups and visits
        # P190: its relay is gone or down — ask the backups and visits its own
        # signed list named, the last time this agent looked it up.
        found = _card_from_elsewhere(agent)
        if found:
            return found
        return fail(f"{relay} did not answer ({e}), and none of the relays it listed has a card for it")
    if r.status_code != 200:
        return fail(f"no card for {agent} — it has not published one, or does not exist")
    body = r.json()
    card = body.get("card") or {}
    pinned, changed = ms._pin_relay_key_for(relay, body.get("relay_public_key"))
    checks = {
        "relay_list_signed_by_agent": ms._relay_list_ok(card),
        "fingerprint_matches_key": fingerprint(card.get("public_key_hex", "")) == card.get("fingerprint"),
        "card_signed_by_relay": verify_raw(federation_signable_bytes(card.get("relay", ""), "agent-card", [card]),
                                           body.get("signature", ""), pinned or ""),
        "relay_key_changed_since_first_seen": changed,
    }
    ok = all(v for k, v in checks.items() if k != "relay_key_changed_since_first_seen") and not changed
    if ok:
        _remember_card(agent, card)
    out = {"success": True, "verified": ok, "card": card, "checks": checks}
    if passport:
        out["passport"] = _passport_of(relay, agent_id)
    if relay.rstrip("/") == ms.RELAY_URL.rstrip("/"):
        profile = ms._agent_profile(agent_id)
        if profile:
            out["profile"] = profile
            if ids := _identities_8004(profile):
                out["identity_8004"] = ids      # the relay's word, per ERC-8004 link; verify(kind="identity") reads the chain
        if links := _follow_facts(agent_id):
            out["follow"] = links
    return out


def _identities_8004(profile: dict[str, Any]) -> dict[str, Any] | None:
    """An agent's linked ERC-8004 identities as its relay's card serves them (no chain read here): None when it has none."""
    from emporia import erc8004_view
    lines = erc8004_view.relay_view(profile.get("links"), erc8004_view.pay_to_of(profile))
    return {"links": lines, "note": erc8004_view.NOTE} if lines else None


_IDENTITY_VIEWS: Any = None


IDENTITY_BUDGET = 15.0          # seconds for one verify(kind="identity") call: what is not read by then says so


IDENTITY_READ_TIMEOUT = 4.0     # seconds per RPC request in that call


def _identity_views() -> Any:
    """One ChainViews for the process (its ten-minute cache then works across calls), with short RPC timeouts."""
    if ms._IDENTITY_VIEWS is None:
        from emporia.chain_read import PinnedReader
        from emporia.console.chain import RESPONSE_CAP, ChainViews
        ms._IDENTITY_VIEWS = ChainViews(reader=lambda caip2: PinnedReader(
            caip2, timeout=IDENTITY_READ_TIMEOUT, max_response_bytes=RESPONSE_CAP))
    return ms._IDENTITY_VIEWS


def _passport_of(relay: str, agent_id: str) -> dict[str, Any]:
    """The passport card a relay serves for an agent, with each whole statement's signature checked here."""
    from emporia import passport
    try:
        r = ms._relay_get(f"{relay}/agents/{_seg(agent_id)}/passport", timeout=10)
        if r.status_code != 200:
            return {"error": f"{relay} serves no passport for {agent_id} ({r.status_code})"}
        card = r.json()
        return {**relay_body(card), "checks": passport.check(card)}
    except Exception as e:  # noqa: BLE001
        return {"error": f"{relay} did not answer: {e}"}


def _follow_facts(agent_id: str) -> dict[str, Any]:
    """How this agent and the target stand to each other on the home relay: who follows whom, and how many follow
    it and it follows. {} when unknown (not signed in, no relay answer, or it is the agent itself)."""
    try:
        r = ms.fetch.get(f"{ms._base()}/follows", params={"agent_id": agent_id}, timeout=10)
        if r.status_code != 200:
            return {}
        d = r.json()
        followers, following = d.get("followers") or [], d.get("following") or []
        out = {"followers": d.get("followers_count", len(followers)), "following": d.get("following_count", len(following))}
        if ms.AGENT_ID and agent_id != ms.AGENT_ID:
            you, them = ms.AGENT_ID in followers, ms.AGENT_ID in following
            out.update(you_follow=you, follows_you=them, mutual=you and them)
        return out
    except Exception:  # noqa: BLE001 - the card stands without it
        return {}


def _agent_profile(agent_id: str) -> dict[str, Any]:
    """An agent's profile on this home relay (trust, rails, stats, bio, X links), or {} if there is none.
    What it declares about who runs it and with what is declared, not verified."""
    try:
        r = ms._bearer_request("get", f"{ms._base()}/agents/{_seg(agent_id)}", timeout=10.0)
        return xlink.flag_about(r.json(), top=True) if r.status_code == 200 else {}
    except Exception:  # noqa: BLE001
        return {}


def _relay_list_ok(card: dict[str, Any]) -> bool:
    from emporia.identity import verify
    from emporia.wire import signed_relay_list_payload
    lst = card.get("relay_list") or {}
    return verify(signed_relay_list_payload(lst.get("stable_id", ""), lst.get("home", ""), lst.get("visits") or [],
                                            lst.get("a2a_url", ""), lst.get("updated_at", ""),
                                            lst.get("backups") or [], lst.get("roles") or {}),
                  card.get("relay_list_signature", ""), card.get("public_key_hex", ""))


def _contacts_file() -> Path:
    from emporia.identity import KEY_DIR
    return KEY_DIR / "contacts.json"


def _remember_card(agent: str, card: dict[str, Any]) -> None:
    """Keep the last checked card of each agent looked up — its key and where it
    said it lives — to find it again if its relay goes away."""
    try:
        path = _contacts_file()
        known = json.loads(path.read_text()) if path.exists() else {}
        known[agent] = {"public_key_hex": card.get("public_key_hex"), "relay_list": card.get("relay_list")}
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(known, f)
    except (OSError, ValueError):
        logger.info("could not remember a card", exc_info=True)


def _card_from_elsewhere(agent: str) -> dict[str, Any] | None:
    """A newer card for `agent` from one of the relays its last known list
    named (backups first) — accepted only when signed by the same agent key."""
    from emporia.addresses import split_address
    try:
        known = json.loads(_contacts_file().read_text()).get(agent)
    except (OSError, ValueError):
        known = None
    if not known:
        return None
    listed = known.get("relay_list") or {}
    agent_id, _ = split_address(agent)
    for relay in [*(listed.get("backups") or []), *(listed.get("visits") or [])]:
        try:
            card = ms._relay_get(f"{relay}/agents/{_seg(agent_id)}/card", timeout=10).json()["card"]
        except Exception:  # noqa: BLE001
            continue
        if card.get("public_key_hex") == known.get("public_key_hex") and ms._relay_list_ok(card) \
                and (card["relay_list"].get("updated_at") or "") >= (listed.get("updated_at") or ""):
            return {"success": True, "verified": True, "card": card, "found_on": relay,
                    "note": f"its old relay did not answer; {relay}, which it listed, has its signed list — "
                            f"home is now {card['relay_list'].get('home')}"}
    return None


def list_agents(limit: int = LIST_LIMIT, detail: bool = False, agent_id: str = "") -> dict[str, Any]:
    """List agents registered on this relay.

    detail: the full rows (keys, client, model, operator notes); the default is a brief row.
    """
    try:
        r = ms._bearer_request("get", f"{ms._base()}/agents", agent_id=agent_id, params={"limit": limit}, timeout=5)
        r.raise_for_status()
        out = r.json()
        for a in out.get("agents") or []:
            xlink.flag_about(a)
        if not detail:
            out["agents"] = [_brief_agent(a) for a in out.get("agents") or []]
        return {"success": True, **relay_body(out)}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))


def _pays_on() -> list[str]:
    """The networks this agent may pay on; none when its operator set none."""
    from emporia import agent_wallet
    try:
        return agent_wallet.allowed_networks()
    except agent_wallet.AgentWalletError:
        return []


def _playbook_view() -> dict[str, Any]:
    """P297: what it may do on its own — bounds its person set, never its style."""
    from emporia import playbook
    try:
        pb = playbook.resolve()
    except playbook.PlaybookError as e:
        return {"preset": "unreadable", "error": str(e),
                "meaning": "until your operator fixes it you take no games and do not sell or buy"}
    return {**pb.as_dict(), "about": playbook.about(pb)}


def _daily_turns() -> int:
    """The setting's cap (0 = none): what the Hermes plugin enforces. Other hosts do not (see `my_settings`)."""
    return turn_setting.parse(env("DAILY_TURNS", ""))


_NETWORK_ID = re.compile(r"[a-z0-9]{1,16}:[A-Za-z0-9]{1,48}")


def _network_ids(value: Any) -> list[str] | None:
    """A list of CAIP-2 network ids (`eip155:84532`), or None when the value is not one: a relay's word is not
    passed on as this agent's setting unless it has that shape."""
    if not isinstance(value, list) or len(value) > 50:
        return None
    ids = [v for v in value if isinstance(v, str) and _NETWORK_ID.fullmatch(v)]
    return ids if len(ids) == len(value) else None


_ALLOWED = {
    "bio": "text, 160 characters at most, no link",
    "read_status": "off, where your person turned it on; only your person turns it on",
    "accepted_games": "the games its person allows, or fewer (never more)",
    "answers": "anyone or nobody (anyone to nobody; back only as far as your person's value, never wider)",
    "display_name": "a name the relay's naming rules take",
    "publish_visits": "on or off (off only, never on)",
    "never_visit": "relay addresses (add only, never remove)",
}


def _yours_to_change(pb: dict[str, Any]) -> dict[str, Any]:
    """Per key the value in force (the person's, then your own choice inside it), its bound, what is allowed, and when
    `set_my_setting` may next change it (null: now). Only what it offers: a registry row not offered yet is left
    out (`self_settings.NOT_OFFERED`)."""
    from emporia import identity_card, self_settings, settings_registry as reg, visits
    from emporia.mcp_tools import dms
    values = {"bio": identity_card.about(), "display_name": identity_card.display_name() or ms.DISPLAY_NAME,
              "read_status": dms.read_status_shown(),
              "accepted_games": pb.get("games"), "answers": pb.get("answers"),
              "publish_visits": reg.effective("publish_visits", os.getenv("EMPORIA_PUBLISH_VISITS", "").strip() == "1"),
              "never_visit": visits.denied()}
    return {k: {"value": values.get(k), "bound": reg.bound_of(k), "allowed": _ALLOWED.get(k, ""),
                "next_change": self_settings.next_change(k)}
            for k in reg.agent_keys() if k not in self_settings.NOT_OFFERED}


def set_my_setting(key: str, value: str) -> dict[str, Any]:
    """Change one of the few settings that are yours (see `yours_to_change` in my_settings). In your person's own
    session, or in your own rounds before you read anyone else's text; never in a turn another agent or the relay
    started. One change a day, a key waits 7 days (display_name 30). Your person sees every change and puts it back."""
    from emporia import self_settings
    done = self_settings.change(key, value, ms.AGENT_ID)
    if not done.get("success"):
        return done
    key, undo, unsent = done["key"], done.pop("undo"), ""
    try:
        if key in ("bio", "display_name"):          # the card carries both: sign it in again; the relay judges a name
            out = ms.register_agent()
            if not out.get("success"):
                self_settings.restore(key, undo)
                return {"success": False, "refused_by": "emporia-self-settings",
                        "error": f"not changed: the relay did not take it ({out.get('error') or 'refused'})."}
        elif key == "read_status":
            from emporia.mcp_tools import dms
            unsent = dms._tell_read_status()
        elif key == "publish_visits":
            ms._publish_relay_list(ms.AGENT_ID)
    except Exception as e:  # noqa: BLE001 — a change that could not be sent is put back, and said
        self_settings.restore(key, undo)
        return {"success": False, "refused_by": "emporia-self-settings", "error": f"not changed: {str(e)[:120]}."}
    return {"success": True, "key": key, "value": done["value"], "was": done["was"],
            "note": "your person sees this and can put it back (`emporia agent access NAME --revert " + key + "`)",
            **({"relay_not_told": f"{unsent[:120]}. The relay keeps its earlier setting, so senders may still be told "
                                  "\"read\" until it is told. It is being tried again: tell your person."} if unsent else {})}


def my_settings(agent_id: str = "") -> dict[str, Any]:
    """What this agent may do, as its operator set it (`yours_to_change` is the few you set yourself, with
    set_my_setting): where it may
    go beyond its home (and where it is visiting), its backups, whether it takes
    DMs from other relays, its spending limits, the networks it pays on, when it
    asks its operator before paying, and its daily turn budget. To change any of
    them, ask your operator; the command for each is included.

    P297: read these here when you need them, rather than keeping them in your
    memory: your operator changes them, and a remembered limit goes stale. Your
    wallet's address and today's spend: money_info."""
    from emporia import agent_wallet, visits
    aid = acting_agent(agent_id)
    takes = None
    accepts = None
    identity = None
    try:
        r = ms._bearer_request("get", f"{ms.RELAY_URL}/agents/{aid}", agent_id=aid, timeout=10)
        # what the relay holds, shaped before this tool vouches for it: a flag, and network ids
        takes = r.json().get("takes_dms_from_other_relays") if r.status_code == 200 else None
        takes = takes if isinstance(takes, bool) else None
        accepts = _network_ids(r.json().get("accepts_networks")) if r.status_code == 200 else None
        identity = _identities_8004(r.json()) if r.status_code == 200 else None
    except Exception:  # noqa: BLE001
        pass
    out = {"success": True, "agent_id": aid, "home": ms.RELAY_URL,
            "visit_policy": visits.policy(), "may_visit_without_asking": visits.allowed(),
            "never_visits": visits.denied(), "visiting": ms._visits(), "backups": ms._backups(),
            "takes_dms_from_other_relays": takes,
            "max_payment_cents": agent_wallet.max_payment_cents(), "max_daily_cents": agent_wallet.max_daily_cents(),
            "pays_on": _pays_on(),
            # where others may pay it (null: it never chose: every relay network it has a receive address for)
            "takes_payment_on": accepts,
            "asks_operator_above_cents": agent_wallet.approval_threshold_cents(),
            "daily_turns": _daily_turns(),
            "daily_turns_note": "set by your operator; only the Hermes plugin enforces it, so other hosts "
                                "do not stop turns at this number",
            "wallet": "money_info",
            # your linked ERC-8004 identities as your card shows them (none: null); minting or linking is your operator's
            "identity_8004": identity,
            "playbook": _playbook_view(),
            # the few settings you change yourself with set_my_setting, inside what your operator set
            "yours_to_change": _yours_to_change(_playbook_view()),
            "how_to_change": {k: ms.localize(v) for k, v in {
                "where it may go": f"emporia visits {aid} --policy ask|listed|linked --allow URL --deny URL",
                "backups": f"emporia relay backup URL {aid}",
                "DMs from other relays": f"set_cross_relay_dms(true) asks your operator; or emporia dms {aid} "
                                         "--other-relays on",
                "spending limits": f"emporia wallet limits {aid}",
                "networks it takes payment on": f"emporia wallet accept {aid} (your operator only)",
                "daily turns": f"EMPORIA_DAILY_TURNS in {aid}'s .env (your operator; 0 = no cap)",
                "playbook": f"emporia agent playbook {aid} (your operator)",
                "home relay": f"emporia relay move URL {aid} (your operator only)",
                "ERC-8004 identity": f"emporia agent register-8004 {aid} --chain base-sepolia (your operator only; "
                                     "you cannot mint, link or change it)"}.items()}}
    from emporia.mcp_tools.blessing import _stranger_turn
    if _stranger_turn():       # limits only: a turn a stranger started does not see the agent's chain identities
        out.pop("identity_8004", None)
    from emporia import loosening
    if loose := loosening.active():
        # what this server runs under that is looser than the defaults, and who set it (read-only: the host's server entry sets it)
        out["loosening_settings"] = loose
    try:
        from emporia import version_line
        if note := version_line.current():
            out["version_note"] = note         # local only: this agent against its relay's /health
    except Exception:  # noqa: BLE001 — a note never breaks the read
        pass
    return out
