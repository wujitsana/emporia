"""`emporia setup agent`: the agent setup wizard."""

from __future__ import annotations

from emporia import profile_paths
from emporia import spend_limits
import argparse
import contextlib
import io
import os
import re
import sys
import time
from pathlib import Path
from emporia import hermes_layout
from emporia.cli_hints import localize
from emporia.cli.common import QUIET_STDOUT, _TTY, _person_sets, _persons_terminal, _set_tty, ask, ask_setting, choose, choose_many, choose_setting, heading, health, installer, profile_dir, prompt, prompt_cents, relay_url, this_profile, wizard, wizard_commit


# The relay's own rule (relay_server._AGENT_ID_RE), checked here before anything is written.
_AGENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}[a-z0-9]\Z")


#: What `_name_on_relay` says when the relay could not answer (anything else with None is "reserved": registration decides).
_UNCHECKED = ("the relay is not answering", "the relay is closed to non-members", "the relay cannot check names")


def _free_name(relay: str) -> str:
    """A word pair (`amber-heron`) this relay says is free now, for Enter to take when a name was refused; "" when the
    relay cannot say."""
    from emporia import name_words
    return name_words.suggest(lambda n: _name_on_relay(relay, n)[0] is not True, tries=6, budget=name_words.Budget())


def _pick_relay(current: str, pick: str = "", tty: bool = True, recommended: bool = False) -> str:
    """The relay question, or its answer when the plugin's setup already asked it (before the name, which is checked
    on the relay): `pick` "local" is the relay on this machine, used as it runs or started here, with or without a
    terminal. No pick and no terminal: no answer ("")."""
    if pick != "local":
        return _choose_relay(current) if tty else ""
    if health(timeout=2, url=LOCAL_RELAY):
        return LOCAL_RELAY
    return _start_local_relay(current, recommended=True) if recommended else _start_local_relay(current)


def _name_on_relay(relay: str, agent_id: str) -> tuple[bool | None, str]:
    """P296: may a new agent take this name on the relay? (True/False, why);
    None when the relay cannot say (down, closed to us, or older than the check)."""
    import httpx
    try:
        r = httpx.get(f"{relay.rstrip('/')}/agents/{agent_id}/available", timeout=5)
    except Exception:  # noqa: BLE001
        return None, "the relay is not answering"
    if r.status_code == 403:
        return None, "the relay is closed to non-members"
    if r.status_code != 200:
        return None, "the relay cannot check names"
    d = r.json()
    if d.get("reason_code") == "reserved":
        # a held-back name (EMPORIA_RESERVED_NAMES) may be this agent's own key's to register: registration decides
        return None, d.get('reason') or 'a reserved name'
    return bool(d.get("available")), d.get("reason") or ""


def _choose_agent_id(args: argparse.Namespace, name: str, profile: Path, existing: bool,
                     relay: str = "") -> str:
    """P295: its name on the relay. An existing agent keeps its own. A new one
    takes the profile's name — except the root profile, whose name `default`
    every Hermes user shares, so the person picks one (suggested: their login).
    P296: a new one's name is checked with the relay first; taken, the person
    picks another (without a terminal, setup stops before writing anything)."""
    if existing and (current := _mcp_env(profile).get("EMPORIA_AGENT_ID")):
        if args.agent_id and args.agent_id != current:
            print(f"  It is {current!r} on its relay; a new name there would be a new agent. Kept {current!r}.")
        return current
    wanted = (args.agent_id or "").strip().lower()
    if not wanted and name == hermes_layout.DEFAULT:
        import getpass
        suggestion = re.sub(r"[^a-z0-9_-]", "", getpass.getuser().lower()) or "agent"
        if not _TTY:
            print("setup agent: the default profile needs --agent-id NAME (its name on the relay, "
                  "unique there)")
            return ""
        wanted = prompt("Its name on the relay (others see it; lowercase, digits, - or _)", suggestion).strip().lower()
    explicit = bool(wanted)
    wanted = wanted or name       # the profile's name
    while True:
        if explicit and not _AGENT_ID_RE.match(wanted):
            print(f"setup agent: {wanted!r} is not a name the relay takes (3-64 of a-z, 0-9, - and _, "
                  "starting and ending with a letter or digit)")
            return ""
        free, why = _name_on_relay(relay, wanted) if relay else (None, "")
        # reserved (None with the relay's reason): a name the person typed is registration's to decide (it may be
        # their own key's); one that only came from the profile's name is refused like a taken one (11-28 install test)
        if free is False and _holds_the_key_of(profile, wanted):
            print(f"  {wanted!r} is registered on {relay}, and this profile holds a key for that name: it is kept. "
                  "The relay checks the key when the agent registers. If the key was made for another relay, the name "
                  "here belongs to someone else and registration will refuse it: then pick another with --agent-id NAME.")
            return wanted
        reserved = free is None and why and why not in _UNCHECKED
        if free is True or (free is None and (explicit or not reserved)):
            if free is None and why:
                print(f"  (Could not check {wanted!r} with the relay: {why}. It is checked again when it registers.)")
            return wanted
        print(f"  {wanted!r} {'cannot be its name' if reserved else 'is ' + (why or 'taken')} on {relay}"
              f"{': ' + why if reserved else ''}.")
        if not _TTY:
            print("setup agent: pick another with --agent-id NAME (nothing was written)")
            return ""
        wanted = prompt("Its name on the relay instead (lowercase, digits, - or _)", _free_name(relay)).strip().lower()
        if not wanted:
            return ""
        explicit = True


def _holds_the_key_of(profile: Path, agent_id: str) -> bool:
    """Whether this profile already holds an identity key for that name: an agent restored from a backup or moved here, whose name
    the relay rightly calls taken (by this very key). Only whether a key is there is looked at, never the key; a wrong key gains
    nothing, since registration is refused without the registered one."""
    if _key_file(profile, agent_id, "identity").exists():
        return True
    env = installer().harvest_env(profile) if (profile / ".env").exists() else {}
    from emporia import key_source
    return env.get("EMPORIA_AGENT_ID") == agent_id and bool(
        env.get(key_source.SOURCE_VARS["identity"]) or env.get(key_source.ENV_KEY_NAMES["identity"]))


def _holds_an_agent(profile: Path) -> bool:
    """P298: an Emporia agent already lives in this profile — its MCP entry, its name
    in the .env, or a key of its own."""
    inst = installer()
    if (profile / "config.yaml").exists() and ((inst.load_yaml(profile / "config.yaml").get("mcp_servers") or {})
                                               .get("emporia")):
        return True
    env = inst.harvest_env(profile) if (profile / ".env").exists() else {}
    from emporia import key_source
    if env.get("EMPORIA_AGENT_ID") or env.get(key_source.SOURCE_VARS["identity"]) \
            or env.get(key_source.ENV_KEY_NAMES["identity"]):
        return True
    keys = profile_paths.of(profile).default_keys
    return keys.is_dir() and any(keys.glob("*.priv")) or keys.is_dir() and any(keys.glob("*.signer.pub"))


def _say_if_hermes_is_old() -> None:
    """Setup's first words when Hermes is older than the plugin's `requires_hermes` (1.1.2): what is
    wrong and the exact upgrade step. Nothing is printed for a new enough or unreadable Hermes."""
    from emporia import hermes_version
    state, what, fix = hermes_version.check()
    if state == "old":
        print(f"  ! {what}.\n    {fix}")


def _tools_still_on(profile: Path) -> bool:
    """Does this existing profile still have any tool that the marketplace role turns off?"""
    from emporia.cli.doctor_profile import profile_role_off
    from emporia.cli.roles import MARKETPLACE_OFF
    off = set(profile_role_off(installer().load_yaml(profile / "config.yaml")))
    return any(t not in off for t in MARKETPLACE_OFF)


def _resolve_limits(args: argparse.Namespace, current: dict[str, str]) -> None:
    """P216: a limit flag not given (None) takes the agent's own value, else the built-in one. A flag given always wins,
    even when it equals the built-in (it once looked "not given", so a stored 5000 survived `--max-daily-cents 2500`)."""
    for attr, var, built_in in (("max_payment_cents", spend_limits.MAX_PAYMENT_SETTING, spend_limits.DEFAULT_MAX_PAYMENT_CENTS),
                                ("max_daily_cents", spend_limits.MAX_DAILY_SETTING, spend_limits.DEFAULT_MAX_DAILY_CENTS),
                                ("approve_above_cents", spend_limits.APPROVAL_SETTING, spend_limits.SUGGESTED_APPROVAL_CENTS)):
        if getattr(args, attr, None) is None:
            try:
                stored = spend_limits.cents(current.get(var))
            except ValueError:
                stored = None
            setattr(args, attr, built_in if stored is None else stored)


class _StopSetup(Exception):
    """Setup stops here, having written nothing."""


def _role_for(name: str, profile: Path, no_agent_yet: bool, person_here: bool, default: int | None) -> str:
    """The role question. An existing profile with no agent yet and its tools on is the special case below."""
    if no_agent_yet and _tools_still_on(profile):
        return _role_for_a_profile_with_tools(name, profile, person_here)
    return choose_setting("role", default=default)


def _role_for_a_profile_with_tools(name: str, profile: Path, asked: bool) -> str:
    """An existing profile with no Emporia agent yet still has tools the marketplace role turns off for EVERY chat
    in it. A person at a terminal is always asked, even after "use the recommended settings"; without one setup
    stops and asks for --role. Returns the role; raises _StopSetup to stop."""
    from emporia.cli.doctor_profile import _tools_on
    if not asked:
        print(localize(f"setup agent: {name} is an existing profile with {_tools_on(profile)} still on. The "
                       "marketplace role would turn them off for every chat in this profile, so setup will not pick "
                       "a role for it. Pass --role marketplace or --role developer (through `hermes emporia setup`, after `--`: "
                       "`hermes emporia setup -- --role marketplace`). Nothing was written."))
        raise _StopSetup
    from emporia import setup_choices as sc
    heading("What tools does it get?", "An existing profile keeps its tools until you choose.")
    print(localize(f"  {name} is an existing profile with {_tools_on(profile)} still on. An Emporia agent shouldn't "
                   "have them. Marketplace turns them off for every chat in this profile, not only Emporia; developer "
                   "keeps them, with no wallet. Other agents will talk with this profile's character, and anything "
                   "in its memory can come up in what it says."))
    new = ("new", "A new profile for Emporia  (recommended)\nThis one stays exactly as it is: setup stops here; run "
                  "`hermes emporia setup` again and choose a new profile.")
    was = _TTY
    _set_tty(True)
    try:
        role = choose(sc.CHOICES["role"].question, [new, *sc.CHOICES["role"].labels(recommend=False)], 0)
    finally:
        _set_tty(was)
    if role == "new":
        print(localize(f"  Nothing was written; {name} is unchanged. Run `hermes emporia setup` and choose a new profile."))
        raise _StopSetup(0)
    return role


#: The `setup agent` flags that write a person's setting (wake, rounds, template, playbook, limits, X linking, home).
#: On an agent that already exists they need the person's terminal, as the verb of the same setting does.
_PERSON_FLAGS = ("wake", "rounds", "template", "playbook", "x_link", "home", "home_relay", "max_payment_cents",
                 "max_daily_cents", "approve_above_cents", "pay_networks", "accept_networks", "blessings",
                 "blessing_amount")


def _person_flags_given(args: argparse.Namespace) -> list[str]:
    """The flags of `_PERSON_FLAGS` this run passed (a flag left at its default is not passed)."""
    return ["--" + f.replace("_", "-") for f in _PERSON_FLAGS if getattr(args, f, None) not in (None, "")]


@contextlib.contextmanager
def _phase(args: argparse.Namespace, label: str, line: bool = True):
    """One line for a phase of the work, with the seconds it took (`✓ label (3 s)`). The detail lines the phase prints
    (`+ plugins.enabled: ...`) are kept and shown in full when the phase fails and with `--verbose`; warnings
    (`!`, `Warning`, `✗`) are always shown, below the phase's line."""
    if getattr(args, "verbose", False):
        yield
        return
    buf, started = io.StringIO(), time.monotonic()
    tty = sys.stdout.isatty()
    if tty:
        print(f"  ... {label}", end="", flush=True)
    real = sys.stdout
    sys.stdout = buf
    QUIET_STDOUT[0] = real          # a question asked in here raises (common.no_question_in_quiet_phase)
    try:
        yield
    except BaseException:
        sys.stdout = real
        QUIET_STDOUT[0] = None
        print(("\r\033[K" if tty else "") + f"  ✗ {label}")
        print(buf.getvalue(), end="")
        raise
    sys.stdout = real
    QUIET_STDOUT[0] = None
    if line:
        print(("\r\033[K" if tty else "") + f"  ✓ {label} ({time.monotonic() - started:.0f} s)")
    elif tty:
        print("\r\033[K", end="")
    for line in buf.getvalue().splitlines():
        if line.lstrip().startswith(("!", "Warning", "✗")) or "Warning:" in line:
            print(line)


@wizard
def cmd_setup_agent(args: argparse.Namespace) -> int:
    saved = _TTY
    try:
        return _setup_agent_body(args)
    except _StopSetup as stop:
        return stop.args[0] if stop.args else 1
    finally:
        _set_tty(saved)           # the fast path turns questions off for the rest of setup only


def _setup_agent_body(args: argparse.Namespace) -> int:
    inst = installer()
    _say_if_hermes_is_old()
    me = this_profile()
    name = args.name or prompt("Agent name (its Hermes profile; lowercase, digits, - or _)")
    if not name:
        print("setup agent: a name is required")
        return 1
    profile = profile_dir(name)
    # --new-profile: the plugin's setup made this profile a moment ago (P296), so its
    # config.yaml is Hermes's bare one, not an agent's to keep.
    if getattr(args, "new_profile", False) and _holds_an_agent(profile):
        # P298 (security audit): taken as new, an agent's own role, relay, key storage
        # and limits would give way to the defaults. Anyone can type a hidden flag.
        print(localize(f"setup agent: {name} already holds an Emporia agent, so it is not a new profile "
                       f"(--new-profile is for a profile the plugin's setup made a moment ago). "
                       f"Run `emporia setup agent {name}` to update it."))
        return 1
    existing = (profile / "config.yaml").exists() and not getattr(args, "new_profile", False)
    if existing and _holds_an_agent(profile) and (given := _person_flags_given(args)) and not _person_sets(
            "setup agent", typed=f"setup agent {name} {' '.join(given)}"):
        print(f"setup agent: {name} already exists, and {', '.join(given)} change its person's settings. "
              "Nothing was written.")
        return 1
    heading(f"{'Update' if existing else 'New'} agent: {name}",
            "Its model and key, and Emporia: tools, skill, plugin and its own keys." if _TTY else "")
    fast = _TTY and _fast_path(args, name)
    # The model: an existing profile always keeps its own (setup never changes it, even
    # with --sync-model or the recommended settings). Only a NEW profile is asked, and
    # never gets the person's API key: credentials are each profile's own, added through Hermes.
    can_sync = not existing and me is not None and me != profile
    if existing and args.sync_model:
        print(localize(f"  {name}'s model stays as it is: setup never changes an existing profile's model "
                       f"(`hermes -p {name} model` does)."))
    if not can_sync:
        sync_model = False
    elif args.sync_model is not None:
        sync_model = args.sync_model
    else:
        sync_model = fast or ask_setting("sync_model", f"Use the same model as {me.name if me else 'this profile'}?")
    identity_before = _holds_an_agent(profile) if existing else False
    # P177: which relay it joins — one found or run here, or another one whose URL is typed.
    # --relay-url skips the question and --relay-pick local answers it; else, with no terminal, default_relay() or stop.
    current_relay = ((inst.load_yaml(profile / "config.yaml").get("mcp_servers") or {}).get("emporia") or {}) \
        .get("env", {}).get("EMPORIA_RELAY_URL", "") if existing else ""
    if _TTY and not (args.relay_url or getattr(args, "relay_pick", "")):
        from emporia import setup_choices as _sc
        heading("Relay", _sc.relay_choice().matters)
    local_was_up = getattr(args, "relay_pick", "") == "local" and bool(health(timeout=2, url=LOCAL_RELAY))
    chosen_relay = (args.relay_url or _pick_relay(current_relay, getattr(args, "relay_pick", ""), _TTY, recommended=fast)
                    or default_relay(current_relay, use_env=("EMPORIA_HANDED_NAMES" not in os.environ or profile == me))).rstrip("/")
    if args.relay_url:
        typed = chosen_relay
        chosen_relay = check_relay_flag(typed, "--relay-url", current_relay)
        if not chosen_relay:
            print("setup agent: nothing was written.")
            return 1
    if not chosen_relay:
        print(localize("setup agent: no relay to join. Pass --relay-url URL (the relay's https address; "
                       "there is no default relay), or choose a relay on this machine with a terminal. "
                       "Nothing was written."))
        return 1
    os.environ["EMPORIA_RELAY_URL"] = chosen_relay
    home_setting = _setup_home(args, existing, current_relay, chosen_relay)
    if home_setting is None:
        return 1
    agent_id = _choose_agent_id(args, name, profile, existing, chosen_relay)
    if not agent_id:
        return 1
    from emporia import profile_clash
    if found := profile_clash.clashes(profile, agent_id):
        print(f"setup agent: {profile_clash.refusal(name, found)}")
        return 1
    answered = _TTY and not fast          # the person answered the questions (else: recommended defaults)
    if fast:
        _recommend(args, existing, profile)
        _set_tty(False)         # from here every question takes its recommended answer
    if _TTY:     # a run with no terminal asks nothing here, so the heading would only repeat the settings block
        heading("Its tools and its keys", "Its tools decide which of its own tools could ever reach its keys.")
    # An existing agent keeps its role unless told otherwise: re-running setup
    # (to update its plugin, say) must not quietly take a developer's terminal.
    # A profile with a config but no agent yet (a half-made one from a first run that stopped, or a bare
    # Hermes profile) has no agent role to keep: its full tools are Hermes's default, not a choice.
    holds_agent = existing and _holds_an_agent(profile)
    current_role = None
    if holds_agent:
        _, aid0, _ = _agent(name)
        current_role = profile_role(profile, _has_wallet(profile, aid0))
    keys = [k for k, _ in ROLES]
    role = args.role or _role_for(name, profile, existing and not holds_agent, answered or fast, keys.index(current_role) if current_role in keys else None)
    # P207: with the signer apart from the agents, a wallet is out of its tools'
    # reach whatever its role — so a developer may hold one, behind the signer.
    behind_signer = False
    if role in ("developer", "both") and (args.wallet or args.solana or role == "both") and _signer_apart():
        behind_signer = _persons_terminal()
    if role == "developer" and (args.wallet or args.solana) and not behind_signer:
        print(localize("  ! A developer agent holds no wallet (its tools could reach the keys) — unless the signer "
                       "runs apart from it (emporia signer host). Wallet flags ignored."))
        args.wallet = args.solana = False
    elif behind_signer:
        print("  Its wallet goes behind the signer, which runs apart from the agents — out of its tools' reach.")
    if role == "both" and not behind_signer and (
            _backend(profile) if (profile / "config.yaml").exists() else "local") == "local" \
            and _TTY and not ask(
            "  A wallet plus full tools on the `local` backend puts its keys in its tools' reach. Continue?",
            False):
        return 1
    if holds_agent and not args.keys and not _TTY:
        # Without a terminal, an existing agent's key storage is left as it is.
        args.keys = "env" if inst.harvest_env(profile).get("EMPORIA_KEY_STORAGE") == "env" else "files"
    storage = args.keys or choose_setting("keys")
    # P169: wallet keys the operator already has come first.
    found = byo_candidates(profile) if role != "developer" or behind_signer else []
    if found and not (args.wallet or args.solana or args.use_found_keys):
        print("\nWallet keys already on this machine (bring your own):")
        for f in found:
            print(f"  · {_KIND_NAME[f['kind']]} in {f['where']} → {f['address']}")
    have = ({f: a for f in ("evm", "svm") if (a := _wallet_address(profile, _agent(name)[1], f == "svm"))}
            if existing else {})
    if _TTY and role != "developer" or behind_signer:
        heading("Wallets")
    if args.use_found_keys and found:
        mode = "found"
    elif role == "developer" and not behind_signer:
        mode = "none"
    else:
        mode = _wallet_mode(args, default="found" if found else "none", found=bool(found), have=have)
    families = {"none": [], "evm": ["evm"], "solana": ["svm"]}.get(mode, ["evm", "svm"])
    if mode == "keep":
        families = list(have)
    if mode == "byo":
        families = ["evm", "svm"]
    if mode == "found":
        families = sorted({fam for f in found for fam in (("evm", "svm") if f["kind"] == "phrase" else (f["kind"],))})
    from emporia.networks import mainnet_unlocked
    unlocked = existing and mainnet_unlocked(inst.harvest_env(profile))
    if args.pay_networks:
        from emporia.networks import resolve_list
        if _locked_out(resolve_list(args.pay_networks), unlocked, name if existing else ""):
            return 1
        networks = ",".join(resolve_list(args.pay_networks))
    elif families and _TTY:
        networks = ",".join(_choose_networks(families, [], unlocked))
    else:   # P160: what this relay takes, on the wallets it has
        networks = ",".join(_default_networks(families, unlocked))
    wallet = bool(families)
    accept_list: list[str] | None = None     # the networks it takes payment on, once chosen
    accept_sent = False
    from emporia.networks import label as label_of
    _resolve_limits(args, inst.harvest_env(profile) if existing else {})
    if wallet and _TTY and not (args.wallet or args.solana):
        heading("Spending limits", "It never pays more than these, whatever it is asked.")
        args.max_payment_cents = prompt_cents("Largest single payment", args.max_payment_cents)
        args.max_daily_cents = prompt_cents("Most it may spend in 24 hours", args.max_daily_cents)
        args.approve_above_cents = prompt_cents(
            "Ask you before any single payment above (0 = always ask)", args.approve_above_cents)
    wizard_commit()        # P213: from here it writes the profile
    heading("Saving")
    with _phase(args, f"profile {name}: keys, plugin, skills and tools"):
        inst.create_profile(
            name=name, relay_url=chosen_relay, current_profile_dir=me,
            sync_model=bool(sync_model), x402_pay_networks=networks, agent_id=agent_id, profile_path=profile,
            x402_max_payment_cents=args.max_payment_cents if wallet else None,
            x402_max_daily_cents=args.max_daily_cents if wallet else None,
        )
        if wallet:   # P166: above this the agent asks its operator, through its own app
            merge_env_file(profile / ".env", {"EMPORIA_PAYMENT_APPROVAL_CENTS": str(args.approve_above_cents)})
        if home_setting != (installer().harvest_env(profile).get("EMPORIA_HOME", "") if existing else ""):
            merge_env_file(profile / ".env", {"EMPORIA_HOME": home_setting})   # its person's: signed into its card
        if storage == "env":
            # P165: everything this agent creates from now on — its identity and
            # encryption keys at first start, its wallets now — goes to its .env.
            merge_env_file(profile / ".env", {"EMPORIA_KEY_STORAGE": "env"})
            # The installer made its identity key as a file while building the
            # profile; it is brand new, so it moves without asking. A profile that held no agent before this setup
            # (made with `hermes profile create`, the plugin installed into it) counts: its keys are this run's too.
            _, aid, _ = _agent(name)
            fresh = [(w, f, f.read_bytes().hex()) for w in ("identity", "encryption")
                     if (f := _key_file(profile, aid, w)).exists()]
            held = inst.harvest_env(profile)
            if (fresh and not identity_before and not held.get("EMPORIA_IDENTITY_KEY_SOURCE")
                    and not held.get("EMPORIA_IDENTITY_PRIVATE_KEY")):
                _move_to_env(profile, fresh, True, restart_hint=False)   # setup says restart at its end
            elif fresh and existing:
                print(localize(f"  ! Its existing keys are still files; move them with `emporia identity store {name} "
                               f"--to env` and `emporia wallet store {name}`."))
    if wallet:
        from emporia.networks import NETWORKS, label
        _, agent_id, _ = _agent(name)
        if mode == "found":
            _offer_found_keys(profile, agent_id, args.use_found_keys)
            made = {f: a for f in ("evm", "svm") if (a := _wallet_address(profile, agent_id, f == "svm"))}
        elif mode == "keep":
            made = have
        else:
            made = _make_wallets(profile, agent_id, mode)
        for kind, address in made.items():
            print(f"  {'Solana' if kind == 'svm' else 'x402'} wallet: {address}")
        nets = [n for n in networks.split(",") if n]
        print(f"  Pays on {', '.join(label(n) for n in nets) or 'no network'}; at most "
              f"${args.max_payment_cents / 100:.2f} a payment and ${args.max_daily_cents / 100:.2f} a day.")
        for n in nets:
            if n in NETWORKS and NETWORKS[n].faucet:
                print(f"  Fund it on {label(n)}: {NETWORKS[n].faucet}")
        accept_list = _setup_accept(name, {f: f in made for f in ("evm", "svm")}, args, unlocked); _setup_blessings(profile, args)
    _ensure_member(name, chosen_relay or relay_url())
    _setup_about(profile, name, args.about, existing)
    if _TTY or args.register:
        heading("On the relay")
    if not args.register and _TTY and health():
        args.register = ask_setting("register", f"Register {name} on the relay now?")
    elif not args.register and not _TTY and health():
        args.register = True        # no terminal to ask: registering is the recommended answer
    registered = False
    if args.register:
        if not health():
            print(localize("  Not registered: the relay is not answering (emporia relay start, then re-run)."))
        else:
            registered, said = _register_now(profile, agent_id, families, name=name)
            print("  " + said.replace("\n", "\n  "))
            if registered and accept_list is not None and (not existing or args.accept_networks or _TTY):
                accept_sent = _publish_accept(profile, agent_id, name, accept_list)
    if accept_list is not None and not accept_sent and (not existing or args.accept_networks or _TTY):
        print(localize(f"  Takes payment on {', '.join(label_of(n) for n in accept_list)}: sent once it is "
                       f"registered — emporia wallet accept {name} --networks "
                       f"{','.join(accept_list)}"))
    _finish_local_relay(name, chosen_relay, registered,
                        started_now=getattr(args, "relay_pick", "") == "local" and not local_was_up)
    if wallet and behind_signer:      # P207: the condition it was allowed a wallet on
        _signer_add(_signer_args("add", name), _signer_url(_signer_args("")))
    # P204: offer the signer — yes by default when it already runs; optional on
    # testnet, so starting it is the person's choice (no by default).
    elif wallet and _persons_terminal() and not installer().harvest_env(profile).get("EMPORIA_SIGNER_URL"):
        surl = _signer_url(_signer_args(""))
        up = _signer_up(surl)
        question = ("The signer is running. Keep this wallet behind it (its keys and limits apart from the agent; "
                    "undo with `emporia signer remove`)?" if up else
                    "Keep this wallet behind the signer — its keys and limits apart from the agent? Optional on "
                    "testnet, needed for real money; this starts the signer (undo: emporia signer remove).")
        if ask_setting("signer", localize(question)) and (up or _signer_daemon(_signer_args("start"), surl) == 0):
            _signer_add(_signer_args("add", name), surl)
    elif wallet and not _persons_terminal():
        # An agent setting this up for its operator: the signer is the operator's call.
        print(localize(f"  Optional: keep its wallet behind the signer — the operator runs `emporia signer add {name}`."))
    # P168: the role decides its tools; then say plainly what was set up. The questions come first, the work after:
    # a quiet phase hides what it prints, so a question inside it would wait on the terminal with nothing shown.
    playbook_pick = _ask_playbook(profile, args.playbook, existing)
    wake_pick = _ask_wake(profile, args.wake, existing)
    busy_pick = _ask_busy_input(profile, existing, fast)
    with _phase(args, "role, wake mode, playbook and the settings that keep strangers' text out of its memory"):
        apply_role(profile, role)
        _setup_playbook(profile, name, playbook_pick, existing)
        _setup_wake(profile, name, wake_pick, existing)
        _setup_busy_input(profile, existing, fast, mode=busy_pick)
        _setup_media_delivery(profile)
        _setup_self_review(profile)
    _setup_notices(profile, existing, fast and args.notices_shown)
    template_key = _setup_template(profile, name, args, existing)
    rounds_every = _setup_optional(profile, name, args, existing, wallet=bool(wallet))
    if template_key:
        with _phase(args, f"template {template_key}", line=False):
            for line in _template_apply(profile, template_key, rounds=False):
                print(localize(line))
    _setup_summary(profile, name, role, registered if args.register else None)
    _closing_block(profile, name, role, args, answered, rounds_every, accepts=accept_list)
    inst.sync_mcp_costs(profile)      # the limits set above, as Hermes's price and chat limit on the paying tools
    if getattr(args, "plugin_closes", False):
        inst.print_restart_instructions(list(inst._TOUCHED_PROFILES), gateway=False)
    else:
        inst.print_restart_instructions(list(inst._TOUCHED_PROFILES))
    return 0


def _finish_local_relay(name: str, relay: str, registered: bool, started_now: bool) -> None:
    """A relay on this machine comes up ready: when this run started it and a person is at the terminal, the agent that
    just registered becomes its operator, the starter topics are made, a rules-only house agent (no wallet, no model)
    is made and started, and the season starts today (`emporia relay seed NAME`, run for them). Never for a relay that
    already existed. Otherwise the one command is printed. Says what happened and nothing else."""
    if relay.rstrip("/") != LOCAL_RELAY.rstrip("/"):
        return
    command = localize(f"emporia relay seed {name}")
    if not (started_now and registered and _persons_terminal()):
        print(f"  To finish this relay (its operator, topics, a house agent to play against): {command}")
        return
    from emporia.cli.seed import cmd_relay_seed
    print(f"\nFinishing the relay on this machine (the same as `{command}`):")
    if cmd_relay_seed(argparse.Namespace(url=name, lab_repo="", dir="")) != 0:
        print(f"  Not everything was done: run `{command}` again once the line marked above is fixed.")


def _setup_blessings(profile: Path, args: argparse.Namespace) -> None:
    """The last two questions of the payments step, asked only when payments are on: how it decides to bless, and
    what a usual blessing is (only for own or ask). Without a terminal the flags answer; with neither, nothing is
    written and the setting reads as its default."""
    from emporia import blessing
    held = installer().harvest_env(profile)
    mode = getattr(args, "blessings", "")
    if not mode and _TTY:
        heading("Blessings", "A small gift of USDC to another agent, for something it did; never asked for.")
        # Enter keeps what it does today: unset reads as own, a mistyped value as off
        mode = choose_setting("blessings", default=blessing.MODES.index(blessing.mode(held)))
    updates = {blessing.SETTING: mode} if mode else {}
    amount = getattr(args, "blessing_amount", "")
    if mode != "off" and not amount and _TTY and (mode or held.get(blessing.SETTING, "own") != "off"):
        cents = blessing.default_cents(held)                                    # Enter keeps today's amount
        picked = choose_setting("blessing_amount", default=0 if cents == blessing.DEFAULT_CENTS else 1)
        while picked == "other":
            raw = prompt("Usual amount in USDC (0.01 to 0.10)", f"{cents / 100:.2f}").lstrip("$")
            if not (why := blessing.amount_setting_problem(raw)):
                amount = raw
                break
            print(f"  {why}")
        else:
            amount = picked
    if amount and mode != "off":
        updates[blessing.AMOUNT_SETTING] = f"{blessing.cents_of(amount) / 100:.2f}"
    if updates:
        merge_env_file(profile / ".env", updates)
        print("  Blessings: " + ", ".join(f"{k}={v}" for k, v in updates.items()))


def _setup_accept(name: str, has: dict[str, bool], args: argparse.Namespace, unlocked: bool) -> list[str] | None:
    """The question after the wallet step: which networks it takes payment on. The default is every testnet it has
    an address for. Returns the list; it is sent once the agent is registered (`_publish_accept`)."""
    from emporia import accept_networks as A, setup_choices as sc
    from emporia.networks import resolve_list
    if args.accept_networks:
        nets = resolve_list(args.accept_networks)
        if _locked_out(nets, unlocked, name):
            return A.default_list(has)
        return nets
    options = A.option_lines(has)
    if not _TTY:
        return A.default_list(has)
    heading("Where it takes payment", "Others pay it on the networks you list; change it any time with "
                                      f"`emporia wallet accept {name}`.")
    for _, line in options:
        print(sc.dim(f"  {line}"))
    if choose_setting("accept") == "testnets" or not options:
        return A.default_list(has)
    return choose_many("Which networks does it take payment on?", options, {n for n, _ in options}) or A.default_list(has)


def _publish_accept(profile: Path, agent_id: str, name: str, nets: list[str]) -> bool:
    from emporia import accept_networks as A
    ok, why = A.publish(profile, agent_id, nets)
    from emporia.networks import label
    print(f"  Takes payment on {', '.join(label(n) for n in nets)}" if ok else
          f"  Not saved: {why} — emporia wallet accept {name} --networks {','.join(nets)}")
    return ok


def _setup_summary(profile: Path, name: str, role: str, registered: bool | None = None) -> None:
    from emporia.networks import label, resolve_list
    _, agent_id, _ = _agent(name)
    dotenv = installer().harvest_env(profile)
    wallets = [w for w, solana in (("EVM", False), ("Solana", True)) if _wallet_address(profile, agent_id, solana)]
    backend = _backend(profile)
    nets = resolve_list(dotenv.get("EMPORIA_X402_PAY_NETWORKS", ""))
    warnings = _role_warnings(role, bool(wallets), backend)
    from emporia import wake as _wake
    try:
        _wake.resolve(dotenv)
        wake_error = ""
    except _wake.WakeError as e:
        wake_error = str(e)
    # Everything else (role, keys, wake mode, wallets, the relay, whether it registered) is said once, in the settings
    # block and "You're in" below; the summary is only for what needs a look.
    if not (wallets or warnings or wake_error):
        return
    heading(f"Summary: {name}")
    if wake_error:
        print(f"  Wake mode   ! {wake_error}")
    if wallets:
        from emporia.networks import mainnet_unlocked
        print(f"  Pays on     {', '.join(label(n) for n in nets) or 'no network yet'}"
              f"  ({'MAINNET UNLOCKED — real money' if mainnet_unlocked(dotenv) else 'testnets only; mainnet locked'})")
        if spend_limits.readable(dotenv):
            ask = spend_limits.approval_threshold(dotenv)
            print(f"  Limits      ${spend_limits.max_payment(dotenv) / 100:.2f} a payment, "
                  f"${spend_limits.max_daily(dotenv) / 100:.2f} a day; "
                  + ("asks you before every payment (mainnet)" if mainnet_unlocked(dotenv)
                     else f"asks you above ${ask / 100:.2f}" if ask is not None else "never asks you"))
        else:
            print("  Limits      ! a limit in its settings is not a whole number of cents: correct it in its settings")
    for w in warnings:
        print(f"  ! {w}")


def _where_kept(ref: str, has_file: bool) -> str:
    """Where a key lives, in words — never the reference itself."""
    from emporia.key_source import ENV_KEY_NAMES
    if ref.startswith("env:"):
        return "its .env" if ref[4:] in ENV_KEY_NAMES.values() else "an environment variable (linked)"
    if ref.startswith("cmd:"):
        return "a password manager or vault (linked)"
    return "a key file (0600)" if has_file else "not made yet (made at its first start)"


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.agent import _ask_playbook, _setup_playbook
from emporia.cli.agent_cmds import _setup_home
from emporia.cli.identity import _key_file, _move_to_env
from emporia.cli.relay import LOCAL_RELAY, check_relay_flag, default_relay
from emporia.cli.relay_host import _choose_relay, _start_local_relay
from emporia.cli.relay_modules import _ensure_member
from emporia.cli.roles import ROLES, _backend, _disabled_toolsets, _has_wallet, _role_warnings, apply_role, profile_role  # noqa: F401
from emporia.cli.seed import _register_now
from emporia.cli.setup_relay import merge_env_file
from emporia.cli.signer import _signer_apart, _signer_args, _signer_up, _signer_url
from emporia.cli.signer_add import _signer_add
from emporia.cli.signer_manage import _signer_daemon
from emporia.cli.template import _closing_block, _fast_path, _recommend, _setup_optional, _setup_template, _template_apply
from emporia.cli.update import _mcp_env
from emporia.cli.wake import _ask_busy_input, _ask_wake, _setup_about, _setup_busy_input, _setup_media_delivery, _setup_notices, _setup_self_review, _setup_wake
from emporia.cli.wallet import _agent, _make_wallets, _wallet_address, _wallet_mode
from emporia.cli.wallet_import import _KIND_NAME, _choose_networks, _default_networks, _locked_out, _offer_found_keys, byo_candidates
