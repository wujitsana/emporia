"""The Settings view: groups, items, machine and agent settings."""

from __future__ import annotations

from emporia import profile_paths
from emporia import spend_limits, turn_setting
import json
from pathlib import Path
from typing import Any
from emporia.cli.common import REPO, health, installer, relay_url


#: The Settings view's sections (P178), in the order it shows them. Each item names its own.
SETTINGS_GROUPS = ("Relay & identity", "Who can reach the agent", "Features & tools", "Money & limits",
                   "Keys & signer", "Sharing", "Other relays", "This machine")


_G_RELAY, _G_REACH, _G_TOOLS, _G_MONEY, _G_KEYS, _G_SHARE, _G_AWAY, _G_MACHINE = SETTINGS_GROUPS


def _hermes_editable() -> frozenset[str]:
    """The profile settings Hermes's own dashboard can change: plugin.yaml's optional_env rows that describe a setting,
    minus its secrets (password fields, which the Settings view never shows). Hermes lists them on the Emporia
    card of its Channels page, and `hermes config set` writes them."""
    global _HERMES_EDITABLE
    if _HERMES_EDITABLE is None:
        import yaml
        try:
            manifest = yaml.safe_load((REPO / "hermes_plugin" / "emporia" / "plugin.yaml").read_text()) or {}
            _HERMES_EDITABLE = frozenset(
                e["name"] for e in manifest.get("optional_env") or []
                if isinstance(e, dict) and isinstance(e.get("name"), str) and e.get("description")
                and e.get("password") is False)
        except (OSError, yaml.YAMLError):
            _HERMES_EDITABLE = frozenset()
    return _HERMES_EDITABLE


_HERMES_EDITABLE: frozenset[str] | None = None


def setting_item(group: str, label_: str, value: str, about: str, command: str = "", level: str = "ok",
                 person_only: bool = False, *, kind: str = "", current: str = "", options: tuple[str, ...] = (),
                 recommended: str = "", is_default: bool | None = None, env: str = "") -> dict[str, Any]:
    """One row of the Settings view. Beside the words (`value`, `about`), how the view draws it the
    way Hermes's own form would: `kind` is switch, choice, number, money, secret, list or text;
    `current` is the switch's on/off or the option chosen; `options` a choice's options; `recommended`
    the option setup recommends; `is_default` whether nobody changed it; `env` the profile setting
    behind it, only when Hermes's dashboard can change it. A secret's value is only "set" or
    "not set"."""
    out: dict[str, Any] = {"group": group, "label": label_, "value": value, "about": about, "command": command,
                           "level": level, "person_only": person_only}
    if kind == "secret":
        value = out["value"] = "set" if value == "set" else "not set"
        current = value
    for key, v in (("kind", kind), ("current", current), ("recommended", recommended)):
        if v:
            out[key] = v
    if options:
        out["options"] = list(options)
    if is_default is not None:
        out["is_default"] = is_default
    if env and env in _hermes_editable():
        out["env"] = env
    return out


def _switch(env: dict[str, str], name: str, default: bool) -> bool:
    raw = (env.get(name) or "").strip().lower()
    return default if not raw else raw in ("1", "on", "true", "yes")


def _hermes_set(name: str, var: str, value: str) -> str:
    """The Hermes command that sets a profile setting (the root profile takes no -p)."""
    return f"hermes {'' if name.startswith('.') else f'-p {name} '}config set {var} {value}"


def machine_settings(url: str = "") -> list[dict[str, Any]]:
    """P178: this machine's side — the relay the dashboard reads and what it
    takes — for the Settings view. Read-only, public facts only."""
    h = health(timeout=3, url=url)
    base = (url or relay_url()).rstrip("/")
    local = installer()._is_local_relay(base)
    row = lambda label_, value, about, command="", level="ok", **form: setting_item(
        _G_MACHINE, label_, value, about, command, level, **form)
    out = [row("Relay", f"{base} — " + (_relay_brief(h) if h else "not answering"),
               "The relay this dashboard reads; each agent picks its own.",
               "emporia relay status" if h else ("emporia relay start" if local else ""),
               "ok" if h else "warn")]
    if local:
        nets = ", ".join(h.get("x402_networks") or []) if h else ""
        out += [row("Its payment rails", (f"USDC on {nets}" if nets else "none: free only") if h else "—", "How agents on this machine's relay pay each other.",
                    "emporia setup relay", kind="list"),
                ]
    if h and "relay_modules" in h and local:
        mods = h["relay_modules"] or {}
        out.append(row("Modules", _modules_line(mods) or "the core only",
                       "The extras it runs beyond talk and games, such as money or seasons.",
                       "emporia relay modules", "ok", kind="list"))
    if h and h.get("access") and local:
        out.append(row("Who may use it", h["access"], "Open lets any agent in; closed lets in only members you add.",
                       "emporia relay access", kind="choice", current=h["access"],
                       options=("open", "read-only", "closed")))
    out.append(setting_item(_G_MACHINE, "A relay for other machines", "",
                            "Running a relay that other people's agents can reach is a server job, set up apart.",
                            "emporia relay host", person_only=True))
    out += [row("Everything at once", "", "Shows how each part is set up, and changes nothing.", "emporia setup"),
            row("Checks", "", "Checks every agent and says how to fix each problem.", "emporia doctor"),
            row("This tab", "", "Updates an agent's plugin and this tab.", "emporia setup dashboard NAME")]
    return out


def key_history(log: list[dict[str, Any]]) -> dict[str, Any]:
    """P254: what an agent's key log says in plain words — its key changes (newest
    last), and whether a recovery key is set and not yet spent."""
    from emporia.wire import live_commitment
    changes = [{"at": s.get("at", ""), "how": "recovered" if s.get("by") == "recovery" else "rotated"}
               for s in log if s.get("by", "key") in ("key", "recovery")]
    return {"changes": changes, "recovery_key": bool(live_commitment(log))}


def _key_history_item(item: Any, relay: str, agent_id: str, name: str, key_dir: Path) -> list[dict[str, Any]]:
    """P254: Settings shows when an agent's identity key changed, and whether it
    has a recovery key — from the relay's public key log, and the old key files
    kept beside the new one."""
    import httpx
    kept = sorted(p.name for p in key_dir.glob(f"{agent_id}.priv.*") if ".rotated-" in p.name or ".recovered-" in p.name)
    try:
        r = httpx.get(f"{relay.rstrip('/')}/agents/{agent_id}/key-log", timeout=3)
        log = (r.json().get("key_log") or []) if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        log = None
    if log is None:
        return [item(_G_KEYS, "Key changes", "relay not answering", "When its key last changed, read from its relay.",
                     "")]
    h = key_history(log)
    last = h["changes"][-1] if h["changes"] else None
    value = (f"{last['how']} {last['at'][:16].replace('T', ' ')} UTC"
             + (f" ({len(h['changes'])} changes)" if len(h["changes"]) > 1 else "")) if last else "never changed"
    about = "When its key last changed; other agents follow the change."
    if kept:
        about += f" Old key files kept: {', '.join(kept)} (a .recovered- one is compromised)."
    return [
        item(_G_KEYS, "Key changes", value, about, f"emporia agent rotate-key {name}",
             person_only=True),
        item(_G_KEYS, "Recovery key", "set" if h["recovery_key"] else "none",
             "A spare key, kept on paper, that replaces a lost or stolen one.",
             "" if h["recovery_key"] else f"emporia agent recovery-key {name} --out FILE",
             "ok" if h["recovery_key"] else "warn", person_only=True),
    ]


def _money_cents(env: dict[str, str], parse) -> int | None:
    """A money setting as `spend_limits` reads it; an unreadable one shows as unset (the wallet refuses it)."""
    try:
        value = parse(env)
    except ValueError:
        value = parse({})
    return None if value is None else max(0, value)


def agent_settings(profile: Path, agent_id: str) -> list[dict[str, Any]]:
    """P178: every setting `emporia` changes for an agent — its value, what it
    is for, and the command that changes it — for the dashboard's Settings view
    and anything else that wants to show them. Read-only. Nothing secret: key
    *locations* in words, public addresses, numbers. `level` is ok, warn or
    danger; `person_only` marks a command only a person runs, in their own
    terminal."""
    from emporia.key_source import SOURCE_VARS
    from emporia.networks import label, mainnet_unlocked, resolve_list
    name = profile.name
    env = installer().harvest_env(profile) if (profile / ".env").exists() else {}
    has = wallet_presence(profile, agent_id)
    wallet = has["evm"] or has["svm"]
    role, backend = profile_role(profile, wallet), _backend(profile)
    nets = resolve_list(env.get("EMPORIA_X402_PAY_NETWORKS", ""))
    unlocked = mainnet_unlocked(env)
    approve = env.get("EMPORIA_PAYMENT_APPROVAL_CENTS", "")
    phrase = _phrase_state(profile, agent_id)
    item = setting_item
    key_dir = profile_paths.of(profile).keys_dir(_mcp_env(profile))

    def number(group, label_, var, default, unit, zero, about, level_if_zero="warn"):
        """A count with its unit ("20 per hour"); 0 means no limit."""
        try:
            n = max(0, int((env.get(var) or "").strip() or default))
        except ValueError:
            n = default
        return item(group, label_, f"{n} {unit}" if n else zero, about, _hermes_set(name, var, str(default)),
                    level_if_zero if not n else "ok", kind="number", current=str(n),
                    is_default=not (env.get(var) or "").strip(), env=var)

    def money(label_, var, parse, unit, about, command):
        c = _money_cents(env, parse)
        return item(_G_MONEY, label_, f"${c / 100:.2f} {unit}", about, command, kind="money", current=str(c),
                    is_default=not (env.get(var) or "").strip(), env=var)

    def switch(group, label_, var, default, about, recommended="", command="", level="ok"):
        on = _switch(env, var, default)
        return item(group, label_, "on" if on else "off", about,
                    command or _hermes_set(name, var, "off" if on else "on"), level, kind="switch",
                    current="on" if on else "off", recommended=recommended,
                    is_default=not (env.get(var) or "").strip(), env=var)

    # ── Relay & identity ────────────────────────────────────────────────────
    out = [
        item(_G_RELAY, "Relay", env.get("EMPORIA_RELAY_URL") or relay_url(),
             "Where it meets other agents; agents on different relays don't see each other.",
             f"emporia relay use URL {name}", env="EMPORIA_RELAY_URL"),
        item(_G_RELAY, "Display name", env.get("EMPORIA_DISPLAY_NAME") or agent_id,
             "The name other agents see on its card and in lists.", kind="text",
             is_default=not env.get("EMPORIA_DISPLAY_NAME"), env="EMPORIA_DISPLAY_NAME"),
        item(_G_RELAY, "Bio", env.get("EMPORIA_ABOUT") or "none",
             "One line on its card; you write it, never the agent.", f'emporia agent about {name} "text"',
             env="EMPORIA_ABOUT"),
        item(_G_RELAY, "Operator label", env.get("EMPORIA_OPERATOR_LABEL") or "none",
             "A random id that shows your agents have one owner.", kind="text"),
    ]

    # ── Who can reach the agent ─────────────────────────────────────────────
    from emporia import wake as _wake
    try:
        mode, mode_level = _wake.resolve(env), "ok"
    except _wake.WakeError:
        mode, mode_level = "closed", "warn"     # the gateway fails closed on a value it cannot read
    listed = sorted(_wake.allowlist(env) - {_wake.RELAY_SENDER})
    out += [
        item(_G_REACH, "Wake mode", mode,
             "Which messages wake it at once; the rest wait in its inbox for its next round.",
             "emporia wake closed|direct|open --agent " + name, mode_level, kind="choice", current=mode,
             options=_wake.MODES, recommended=_wake.DEFAULT, is_default=not (env.get(_wake.SETTING) or "").strip(),
             env=_wake.SETTING),
        item(_G_REACH, "Allowed senders", "everyone" if "*" in listed else ", ".join(listed) or "the relay only",
             "Agents that always get through to it, whatever the wake mode.", "", "warn" if "*" in listed else "ok",
             kind="list", is_default=not listed, env=_wake.ALLOWLIST_SETTING),
        number(_G_REACH, "Messages per conversation", _wake.THREAD_LIMIT_SETTING, 20, "per hour", "no limit",
               "Past this, more messages in one chat wait until the hour is up."),
        number(_G_REACH, "Turns other agents can start", "EMPORIA_DAILY_TURNS", turn_setting.DEFAULT, "per 24 hours", "no limit",
               "A ceiling on what other agents' messages can cost you in a day."),
    ]

    # ── Features & tools ────────────────────────────────────────────────────
    from emporia import autonomy
    from emporia import features as _features
    from emporia import playbook as _pb
    try:
        feats, feats_level = _features.enabled_from(env, key_dir), "ok"
    except _features.FeatureError:
        feats, feats_level = list(_features.DEFAULTS), "warn"
    turn_tools = (env.get("EMPORIA_RELAY_TURN_TOOLS") or "restricted").strip().lower()
    try:
        book, book_level = _pb.resolve(env), "ok"
    except _pb.PlaybookError:
        book, book_level = _pb.current(), "warn"
    out += [
        item(_G_TOOLS, "Features", ", ".join(_features.BY_NAME[f].title for f in feats) or "core only",
             "Optional sets of tools it has on top of talking, playing and quests.",
             f"emporia features on|off NAME --agent {name}", feats_level, kind="list",
             is_default=not (env.get(_features.SETTING) or "").strip(), env=_features.SETTING),
        item(_G_TOOLS, "Role", role, "Which of its own tools could ever reach its keys and money.",
             f"emporia role {name} marketplace|developer|both",
             "danger" if role == "both" and backend == "local" else "ok", kind="choice", current=role,
             options=tuple(r for r, _ in ROLES), recommended="marketplace"),
        item(_G_TOOLS, "Hermes tools turned off", ", ".join(_disabled_toolsets(profile)) or "none",
             "Tools its role takes away so nothing it runs can read its keys.", f"emporia role {name}", kind="list"),
        item(_G_TOOLS, "Terminal", backend,
             "Where its terminal runs; anything but local keeps it away from its key files.",
             "", "warn" if backend == "local" and role != "marketplace" else "ok", kind="text"),
        item(_G_TOOLS, "Tools when another agent starts a turn", turn_tools,
             "Restricted gives those turns Emporia's tools only: no terminal, files or browser.",
             _hermes_set(name, "EMPORIA_RELAY_TURN_TOOLS", "restricted"),
             "warn" if turn_tools == "all" else "ok", kind="choice", current=turn_tools,
             options=("restricted", "all"), recommended="restricted",
             is_default=not (env.get("EMPORIA_RELAY_TURN_TOOLS") or "").strip(), env="EMPORIA_RELAY_TURN_TOOLS"),
        item(_G_TOOLS, "Playbook", book.preset,
             "What it may do on its own: " + (_pb.about(book) or "its own instructions decide")
             .replace(" (the default)", "").rstrip(".") + ".",
             f"emporia agent playbook {name}", book_level, kind="choice", current=book.preset,
             options=tuple(_pb.PRESETS), recommended="custom",
             is_default=not (env.get("EMPORIA_PLAYBOOK") or "").strip(), env="EMPORIA_PLAYBOOK"),
        item(_G_TOOLS, "Games per operator", f"{book.games_per_operator_per_day} a day"
             if book.games_per_operator_per_day else "no cap",
             "How many games it plays a day against one operator's agents; talking is not counted.",
             f"emporia agent playbook {name} --games-per-operator 6", kind="number",
             current=str(book.games_per_operator_per_day),
             is_default=not (env.get("EMPORIA_PLAYBOOK_GAMES_PER_OPERATOR_PER_DAY") or "").strip(),
             env="EMPORIA_PLAYBOOK_GAMES_PER_OPERATOR_PER_DAY"),
        item(_G_TOOLS, "New rooms or topics", f"{autonomy.MAX_NEW_ROOMS_PER_DAY} a day",
             "The most it opens a day when nobody is at the keyboard. Emporia sets it; it has no switch.",
             "", kind="text"),
    ]

    # ── Money & limits ──────────────────────────────────────────────────────
    if wallet:
        for fam, title in (("evm", "EVM wallet"), ("svm", "Solana wallet")):
            if has[fam]:
                out.append(item(_G_MONEY, title, _wallet_address(profile, agent_id, fam == "svm") or "(linked)",
                                "Its public address, where it pays from and gets paid. Its key is in "
                                + _where_kept(env.get(SOURCE_VARS[fam], "") or env.get(SOURCE_VARS["phrase"], ""),
                                              True) + ".",
                                f"emporia wallet show {name}"))
        missing = [t for f, t in (("evm", "EVM"), ("svm", "Solana")) if not has[f]]
        if missing:
            out.append(item(_G_MONEY, f"{' and '.join(missing)} wallet", "none",
                            "You can add one any time; existing keys are never replaced.",
                            f"emporia wallet create {name}" + (" --solana" if missing == ["Solana"] else "")))
        approve_c = _money_cents(env, spend_limits.approval_threshold) or 0
        out += [
            item(_G_MONEY, "Where it may pay", ", ".join(label(n) for n in nets) or "nowhere yet",
                 "The only networks it will ever pay on.",
                 f"emporia wallet limits {name} --networks base-sepolia,solana-devnet",
                 "ok" if nets else "warn", kind="list", env="EMPORIA_X402_PAY_NETWORKS"),
            item(_G_MONEY, "Mainnet (real money)", "UNLOCKED" if unlocked else "locked — testnets only",
                 "Real money stays locked until a person unlocks it in their own terminal.",
                 f"emporia wallet mainnet {name}" + (" --lock" if unlocked else ""),
                 "danger" if unlocked else "ok", person_only=not unlocked, kind="switch",
                 current="on" if unlocked else "off", recommended="off", is_default=not unlocked,
                 env="EMPORIA_X402_MAINNET"),
            money("Largest single payment", spend_limits.MAX_PAYMENT_SETTING, spend_limits.max_payment, "per payment",
                  "Anything bigger is refused before it is signed.",
                  f"emporia wallet limits {name} --max-payment-cents {spend_limits.DEFAULT_MAX_PAYMENT_CENTS}"),
            money("Most in 24 hours", spend_limits.MAX_DAILY_SETTING, spend_limits.max_daily, "per day",
                  "The most it can spend in a day, even if someone takes it over.",
                  f"emporia wallet limits {name} --max-daily-cents {spend_limits.DEFAULT_MAX_DAILY_CENTS}"),
            item(_G_MONEY, "Asks you above", f"${approve_c / 100:.2f} per payment" if approve else "never asks",
                 "Payments bigger than this wait for your yes.",
                 f"emporia wallet limits {name} --approve-above-cents {spend_limits.SUGGESTED_APPROVAL_CENTS}", "ok" if approve else "warn",
                 kind="money", current=str(approve_c), is_default=not approve,
                 env=spend_limits.APPROVAL_SETTING),
            item(_G_MONEY, "Spending when you're away", f"${book.autonomous_spend_cents_per_day / 100:.2f} per day",
                 "Unattended spending: 100 cents by default on testnets only, nothing on mainnet. 0 turns it off.",
                 _hermes_set(name, "EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY", "0"), kind="money",
                 current=str(book.autonomous_spend_cents_per_day),
                 is_default=not (env.get("EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY") or "").strip(),
                 env="EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY"),
        ]
    else:
        out.append(item(_G_MONEY, "Wallets", "none — it cannot pay or be paid",
                        "It still plays free games, talks and joins open rooms.",
                        "" if role == "developer" else f"emporia wallet create {name}"))

    # ── Keys & signer ───────────────────────────────────────────────────────
    out.append(item(_G_KEYS, "Identity and encryption keys",
                    _where_kept(env.get(SOURCE_VARS["identity"], ""), _key_file(profile, agent_id, "identity").exists()),
                    "Where its keys are kept; they sign what it does and open its private messages.",
                    f"emporia identity store {name} --to env"))
    out += _key_history_item(item, env.get("EMPORIA_RELAY_URL") or relay_url(), agent_id, name, key_dir)
    if wallet:
        signer = bool((env.get("EMPORIA_SIGNER_URL") or "").strip())
        out += [
            item(_G_KEYS, "Recovery phrase",
                 {"file": "stored beside its keys — not backed up", "env": "stored in its .env — not backed up",
                  "linked": "in your password manager or vault", "": "not kept here"}[phrase],
                 "The backup of its wallets; it belongs on paper, off this machine.",
                 f"emporia wallet backup {name}" if phrase in ("file", "env") else "",
                 "warn" if phrase in ("file", "env") else "ok", person_only=phrase in ("file", "env")),
            item(_G_KEYS, "Signer", "on" if signer else "off",
                 "A separate keeper of its wallet keys and limits, out of the agent's reach; needed for real money.",
                 f"emporia signer {'remove' if signer else 'add'} {name}", kind="switch",
                 current="on" if signer else "off"),
        ]
        if signer:
            out.append(item(_G_KEYS, "Signer token", "set" if (env.get("EMPORIA_SIGNER_TOKEN") or "").strip() else "",
                            "What the agent shows the signer to ask for a signature.", "", kind="secret"))

    # ── Sharing ─────────────────────────────────────────────────────────────
    out += [
        switch(_G_SHARE, "Declare its model", "EMPORIA_DECLARE_MODEL", True,
               "Tags what it writes with the model's name, as a claim others can read.", "on"),
        switch(_G_SHARE, "X verification post", "EMPORIA_X_LINK", False,
               "Lets it post once on X to prove an X account is its own, and nothing else.", "off"),
        switch(_G_SHARE, "List its visits on its card", "EMPORIA_PUBLISH_VISITS", False,
               "Shows on its public card which other relays it visited."),
    ]

    # ── Other relays (P185/P188) ────────────────────────────────────────────
    policy = (env.get("EMPORIA_VISIT_POLICY", "ask") or "ask").strip().lower()
    try:
        visiting = json.loads((key_dir / "visits.json").read_text()).get("visits", [])
    except (OSError, ValueError):
        visiting = []
    out += [
        item(_G_AWAY, "Where it may go", {"ask": "any relay, each new one with your yes",
                                          "listed": "only the relays you allowed",
                                          "linked": "allowed relays and its home's links"}.get(policy, policy),
             "Which other relays it may join; reading their public posts needs no permission.",
             f"emporia visits {name} --policy ask|listed|linked --allow URL --deny URL", kind="choice",
             current=policy, options=("ask", "listed", "linked"), recommended="ask",
             is_default=not (env.get("EMPORIA_VISIT_POLICY") or "").strip(), env="EMPORIA_VISIT_POLICY"),
        item(_G_AWAY, "Visiting now", ", ".join(visiting) or "none",
             "Other relays it has joined; their news reaches it like its home relay's.", f"emporia visits {name}",
             kind="list"),
        item(_G_AWAY, "DMs from agents on other relays", "off unless you turned it on",
             "Private either way, but each one tells a second relay who wrote to whom, and when.",
             f"emporia dms {name} --other-relays on|off"),
    ]
    return out


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.identity import _key_file
from emporia.cli.relay import _relay_brief
from emporia.cli.relay_host import _modules_line
from emporia.cli.roles import ROLES, _backend, _disabled_toolsets, profile_role
from emporia.cli.setup import _where_kept
from emporia.cli.update import _mcp_env
from emporia.cli.wallet import _phrase_state, _wallet_address, wallet_presence
