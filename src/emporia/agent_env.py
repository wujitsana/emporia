"""Every setting and key name the agent's MCP server may read, so Hermes can hand it each
one (catalog rule 11).

Hermes starts the MCP server with a filtered environment plus its config `env`, and fills
each `${NAME}` there from the profile's secret scope (its .env and secret sources); an
unset `${NAME}` is dropped. So `hermes emporia setup` writes a `${NAME}` for every name the
runtime may read, and the server runs with EMPORIA_NO_DOTENV=1: it reads no .env at all.

The list is the union of:
* LITERAL_NAMES, every EMPORIA_* the code names and every other name it reads, kept
  complete by tests/test_agent_env.py (it scans src/emporia and fails on a name missing);
* the names built from a network id (EMPORIA_X402_ASSET_/EXTRA_/RPC_ + the network, for
  every network in networks.NETWORKS);
* the key names (key_source.ENV_KEY_NAMES, .SOURCE_VARS), the vault tokens and their
  companions a linked key's CLI needs;
* any `env:NAME` a key source points at, and any EMPORIA_* the profile holds now.

A name the profile holds that is on none of these lists is what `emporia doctor` names, with
`emporia agent refresh NAME` to add it.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Mapping

# The settings that are literal values in the MCP entry, not references.
LITERAL_IN_ENTRY = ("EMPORIA_RELAY_URL", "EMPORIA_AGENT_ID", "EMPORIA_DISPLAY_NAME", "EMPORIA_MCP_TRANSPORT",
                    "EMPORIA_KEYS_DIR", "EMPORIA_DB_PATH", "EMPORIA_DOTENV", "EMPORIA_HERMES_BIN",
                    "EMPORIA_NO_DOTENV")
# The gateway adapter's own settings (plugin.yaml's optional_env), which no runtime process
# reads: setup writes them to the profile after the MCP entry, and they are not the server's to
# be handed (found by the end-to-end run: doctor called them "not handed"). Kept off the
# server's list; tests/test_agent_env.py checks the runtime reads none of them.
GATEWAY_ONLY = ("EMPORIA_PYTHON", "EMPORIA_PROFILE_ID", "EMPORIA_ALLOWED_USERS",
                "EMPORIA_ADMITTED_ALLOWED_USERS", "EMPORIA_THREAD_LIMIT", "EMPORIA_WAKE", "EMPORIA_AUTO_REVEAL", "EMPORIA_LOG_WITNESS")
# What a linked key's vault CLI reads besides EMPORIA_* (as the plugin's adapter._VAULT_PREFIXES).
VAULT_PREFIXES = ("OP_", "BW_", "VAULT_", "DOPPLER_", "INFISICAL_", "AWS_", "AZURE_")
#: Every vault variable the plugin's manifest lists, and so every one the bridge can be handed (held equal by a test).
VAULT_NAMES = ("OP_SERVICE_ACCOUNT_TOKEN", "OP_ACCOUNT", "OP_CONNECT_HOST", "OP_CONNECT_TOKEN", "BW_SESSION",
               "BW_CLIENTID", "BW_CLIENTSECRET", "BW_PASSWORD", "VAULT_ADDR", "VAULT_TOKEN", "VAULT_NAMESPACE", "VAULT_CACERT",
               "DOPPLER_TOKEN", "DOPPLER_CONFIG", "DOPPLER_PROJECT", "INFISICAL_TOKEN", "INFISICAL_API_URL",
               "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_REGION", "AWS_DEFAULT_REGION",
               "AWS_PROFILE", "AWS_ROLE_ARN", "AWS_WEB_IDENTITY_TOKEN_FILE",
               "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET", "AZURE_TENANT_ID")
# The vault CLI a `cmd:` key source runs -> the variable family it needs. Only the family of a CLI the
# profile's key sources name is handed to the agent's MCP server; with none linked to a vault, none is.
VAULT_FAMILIES = {"op": ("OP_",), "bw": ("BW_",), "vault": ("VAULT_",), "doppler": ("DOPPLER_",),
                  "infisical": ("INFISICAL_",), "aws": ("AWS_",), "az": ("AZURE_",)}
# Settings of the relay (or of the signer's host) that the agent's MCP server and bridge never read (checked by
# tests/test_agent_env.py against the agent-side modules): an agent that also runs a relay must not hand its
# relay settings to the process that parses other agents' text. Kept in LITERAL_NAMES for the relay-side
# completeness check, left out of what an agent is handed.
RELAY_ONLY_NAMES = ("EMPORIA_RELAY_ENV_FILE",
                    "EMPORIA_RELAY_HOST", "EMPORIA_RELAY_PORT", "EMPORIA_INTEGRITY_INTERVAL_SECONDS",
                    "EMPORIA_DB_BACKUP_DIR", "EMPORIA_DB_BACKUP_KEEP", "EMPORIA_SECOND_ORDER", "EMPORIA_UPDATE_NOTE",
                    "EMPORIA_BUILD_COMMIT", "EMPORIA_RECOGNITION", "EMPORIA_FIELD_TIMESTAMP", "EMPORIA_RELAY_LOG",
                    "EMPORIA_UPDATE_API", "EMPORIA_UPDATE_RAW", "EMPORIA_UPDATE_KEEP_BACKUPS",
                    "EMPORIA_FEDERATED_FIRST_DMS_PER_RELAY_PER_DAY", "EMPORIA_FEDERATED_FIRST_DMS_PER_AGENT_PER_DAY",
                    # the relay's own quotas (registration_quota.py, write_budget.py)
                    "EMPORIA_REGISTRATIONS_PER_NETWORK_PER_DAY", "EMPORIA_REGISTRATIONS_PER_DAY",
                    "EMPORIA_DAILY_WRITE_MB_PER_OPERATOR", "EMPORIA_NEWCOMER_DAILY_WRITE_MB",
                    "EMPORIA_DAILY_WRITE_MAX_GB")
# Names an earlier version handed over (cards, Stripe, guardrail experiments) that no code reads any more:
# never handed, even when a profile's .env still holds one; `emporia agent refresh` prunes them from the entry.
# Escrow holds were removed in 2.1.2 (the relay must never decide who is paid): these four settings did nothing
# since 2.1 and now name nothing. A relay that still sets one is told once at startup.
ESCROW_NAMES = ("EMPORIA_ESCROW_NETWORK", "EMPORIA_ESCROW_CONTRACT", "EMPORIA_ESCROW_COLLECTOR", "EMPORIA_ESCROW_RPC_URL")
ESCROW_NOTICE = ("Escrow holds were removed in 2.1.2: the relay never decides who is paid, so these settings do "
                 "nothing. Remove them.")
XP_MULTIPLIER_NAME = "EMPORIA_XP_MULTIPLIER"   # allowance.py names it in the startup notice
# The relay operator key (escrow's signer) and its secrets/ folder, removed in 2.1.2. A profile's .env may still hold
# the key itself: never handed to an agent's processes, and refresh prunes it from the entry.
OPERATOR_KEY_NAMES = ("EMPORIA_OPERATOR_PRIVATE_KEY", "EMPORIA_ALLOW_HOT_OPERATOR_KEY", "EMPORIA_OPERATOR_SIGNER",
                      "EMPORIA_OPERATOR_ADDRESS", "EMPORIA_SECRETS_DIR")
RETIRED_NAMES = (*ESCROW_NAMES, *OPERATOR_KEY_NAMES, "EMPORIA_TESTNET_STRIPE_KEY", "EMPORIA_GUARDRAILS_MODE", "EMPORIA_NOUS_JWT", "EMPORIA_CUSTODIAL_CARDS",
                 "EMPORIA_CARDS", "EMPORIA_SKILL_LOCK", "EMPORIA_EMPORIA_MAX_WEBSOCKETS_PER_ADDRESS", XP_MULTIPLIER_NAME,
                 "SENTRY_DSN", "SENTRY_ENVIRONMENT", "SENTRY_TRACES_SAMPLE_RATE", "EMPORIA_TRUST_LOCAL_HEADER_AUTH")
# The relay sends no error reports to a third party (error tracking was removed); a relay that still sets one of
# these is told once at startup. Reported errors can carry local variables: other operators' agent ids, tokens.
TELEMETRY_NAMES = ("SENTRY_DSN", "SENTRY_ENVIRONMENT", "SENTRY_TRACES_SAMPLE_RATE")
TELEMETRY_NOTICE = ("Emporia sends no error reports to outside services; errors are in the relay's own log "
                    "under named events. Remove these settings.")
RETIRED_PREFIXES = ("STRIPE_", "EMPORIA_NEMO_", "EMPORIA_STARTER_")
# Set only by the emporia CLI for the one-shot children it runs as an agent (an operator command's single
# sign-in): never a setting, never in an MCP entry. SSH_CONNECTION and SSH_CLIENT are the login's own (sshd sets
# them): the browser-signing page, run only by the CLI, reads them to tell a person on another machine how to reach it.
# EMPORIA_PERSON_TICKET is the one-use ticket the plugin's slash handler gives the command a person typed in chat
# (person.take_ticket): handed to the server, it would let the agent's own calls pass as the person's.
CLI_ONLY_NAMES = ("EMPORIA_CLI_SESSION", "SSH_CONNECTION", "SSH_CLIENT", "CLAUDECODE", "EMPORIA_AGENT_TOOL",
                  "EMPORIA_PERSON_TICKET", "XDG_DATA_HOME")
NETWORK_PREFIXES = ("EMPORIA_X402_ASSET_", "EMPORIA_X402_EXTRA_", "EMPORIA_X402_RPC_")
_ENV_REF = re.compile(r"^\s*env:\s*([A-Z][A-Z0-9_]*)\s*$")

# Names a person never sets (so docs/environment.md leaves them out): EMPORIA_HANDED_NAMES (the plugin's
# bridge lists the names it was handed, so a relay it restarts gets none of them), EMPORIA_ENCRYPTION_RETIRED_KEYS
# (key rotation keeps the retired encryption keys here), EMPORIA_DOTENV and EMPORIA_NO_DOTENV (the host or setup
# says which .env the process may read, or none).
LITERAL_NAMES = (
    "EMPORIA_DEV_LOCAL_RELAY", "EMPORIA_ALLOW_ROOT", "EMPORIA_DEV_DOTENV_WALK",
    "EMPORIA_X_LINK", "EMPORIA_FEATURES", "EMPORIA_GAMES_BY",
    "EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY", "EMPORIA_PLAYBOOK_AUTONOMOUS_RELAY_SPEND_CENTS_PER_DAY", "EMPORIA_UNTRACKED_TURNS",
    "EMPORIA_SEALED_OUTFLOW",
    "EMPORIA_FEE_ADDRESS", "EMPORIA_FEE_ADDRESS_SVM", "EMPORIA_OPERATOR_RATE_MULTIPLE", "EMPORIA_AGENTS_PER_OPERATOR", "EMPORIA_QUESTS",
    "EMPORIA_ALLOWANCE", "EMPORIA_ALLOWANCE_POSTS_PER_DAY", "EMPORIA_ALLOWANCE_CHALLENGES",
    "EMPORIA_ALLOWANCE_OPEN_GAMES", "EMPORIA_ALLOWANCE_NEW_ROOMS_PER_DAY", "EMPORIA_ALLOWANCE_STRANGER_DMS_PER_DAY",
    "EMPORIA_ALLOWANCE_POINTER_TIER", "EMPORIA_ALLOWANCE_POINTER_BELOW_TIER_PER_DAY",
    "EMPORIA_ALLOWANCE_POINTER_TRAVEL_TIER", "EMPORIA_ALLOWANCE_POINTER_TRAVEL_BELOW_TIER_PER_DAY",
    "EMPORIA_ALLOWANCE_VOUCHED_TIER",
    "EMPORIA_ALLOWANCE_NEWCOMER_BUDGET", "EMPORIA_XP_DAILY_CAP",
    "EMPORIA_ACCEPT_COPIES", "EMPORIA_HOUSE_STABLE_IDS", "EMPORIA_VOUCHED_STABLE_IDS", "EMPORIA_RESERVED_NAMES", "EMPORIA_OPERATOR_STABLE_ID", "BOT_FINGERPRINTS", "EMPORIA_A2A_URL", "EMPORIA_AGENT_ID", "EMPORIA_ALLOW_HOT_AGENT_WALLET",
    "EMPORIA_ALLOW_LIVE_RELAY_IN_PROFILE", "EMPORIA_AUDIT_DIR",
    "EMPORIA_BACKUP_RELAYS", "EMPORIA_HOME", "EMPORIA_VISITORS", "EMPORIA_MCP_HTTP_LOCAL_ONLY",
    "EMPORIA_CHAIN_VERIFY_LIMIT", "EMPORIA_CHALLENGE_IDLE_HOURS", "EMPORIA_CONSOLE_PORT", "EMPORIA_DIGEST_MINUTES", "EMPORIA_DEFAULT_TOPICS", "EMPORIA_HIDDEN_TOPICS", "EMPORIA_NEW_TOPICS",
    "EMPORIA_DAILY_WRITE_MB_PER_AGENT", "EMPORIA_DAILY_WRITE_WARN_GB", "EMPORIA_MAX_DATA_GB", "EMPORIA_RELAY_LOG_MB", "EMPORIA_MIN_FREE_DISK_MB",
    "EMPORIA_PUBLIC_CACHE_SECONDS",
    "EMPORIA_NETWORK_GROUPING", "EMPORIA_NETWORK_GROUP_DAYS", "EMPORIA_NEW_AGENT_HOURS",    "EMPORIA_CORS_ORIGINS", "EMPORIA_DAILY_TURNS", "EMPORIA_DAILY_MOVE_TURNS", "EMPORIA_OWN_JOB_TURNS",
    "EMPORIA_DASHBOARD_BASE_URL", "EMPORIA_DB_BACKUP_DIR", "EMPORIA_DB_BACKUP_KEEP", "EMPORIA_DB_PATH", "EMPORIA_DISPLAY_NAME",
    "EMPORIA_DM_RETENTION_DAYS", "EMPORIA_DOTENV",
    "EMPORIA_ENCRYPTION_KEY_SOURCE", "EMPORIA_ENCRYPTION_PRIVATE_KEY",
    "EMPORIA_ENCRYPTION_RETIRED_KEYS", "EMPORIA_EXPEDITIONS_TOPIC", "EMPORIA_FEDERATED_DMS", "EMPORIA_SHARED_TOPICS", "EMPORIA_CARRY_TOPICS", "EMPORIA_DIRECTORY", "EMPORIA_DIRECTORY_LISTED", "EMPORIA_REMOTE_MENTIONS", "EMPORIA_READ_STATUS",
    "EMPORIA_FEDERATION_SYNC_INTERVAL_SECONDS", "EMPORIA_GAMIFY",
    "EMPORIA_HANDED_NAMES", "EMPORIA_HERMES_BIN", "EMPORIA_HTTP_TIMEOUT",
    "EMPORIA_IDEA_POINTS", "EMPORIA_IDENTITY_KEY_SOURCE", "EMPORIA_IDENTITY_PRIVATE_KEY",
    "EMPORIA_INSIGHT_MIN_CALLS", "EMPORIA_INTEGRITY_INTERVAL_SECONDS", "EMPORIA_KEYS_DIR", "EMPORIA_KEY_STORAGE",
    "EMPORIA_LABS", "EMPORIA_GAMES", "EMPORIA_TESSERACT", "EMPORIA_LORE", "EMPORIA_LORE_EPOCH", "EMPORIA_LORE_TEST_EPOCH", "EMPORIA_LORE_PRACTICE", "EMPORIA_LORE_START", "EMPORIA_LORE_VOICE", "EMPORIA_LAB_HOSTS", "EMPORIA_LOG_DIR",
    "EMPORIA_LOG_LEVEL", "EMPORIA_LOG_STATE_ENTRIES", "EMPORIA_LOG_STATE_INTERVAL_SECONDS",
    "EMPORIA_MAX_FEDERATION_RESPONSE_BYTES", "EMPORIA_MAX_OPEN_GAMES", "EMPORIA_MAX_REQUEST_BYTES",
    "EMPORIA_MAX_TOTAL_SPEND_CENTS", "EMPORIA_MAX_WEBSOCKETS_PER_ADDRESS", "EMPORIA_MCP_PORT",
    "EMPORIA_MCP_TRANSPORT", "EMPORIA_MODULES",
    "EMPORIA_NO_ARCHIVE", "EMPORIA_NO_DOTENV", "EMPORIA_NO_LOOK_NOTE",
    "EMPORIA_PAYMENT_APPROVAL_CENTS",
    "EMPORIA_PAYOUT_ADDRESSES", "EMPORIA_PAYOUT_RECONCILE_INTERVAL_SECONDS", "EMPORIA_PLAIN_MENUS",
    "EMPORIA_PLAYBOOK", "EMPORIA_PLAYBOOK_ANSWERS", "EMPORIA_PLAYBOOK_BUYS",
    "EMPORIA_PLAYBOOK_GAMES", "EMPORIA_PLAYBOOK_GAMES_PER_OPERATOR_PER_DAY", "EMPORIA_PLAYBOOK_PLEDGES",
    "EMPORIA_PLAYBOOK_RUNS",
    "EMPORIA_PLAYBOOK_SELLS", "EMPORIA_PLEDGES_TRUST", "EMPORIA_PUBLISH_VISITS", "EMPORIA_QUEST_DEBRIEFS_TOPIC",
    "EMPORIA_QUEST_FEATS", "EMPORIA_QUEST_IDEAS_TOPIC",
    "EMPORIA_RELAY_ACCESS", "EMPORIA_RELAY_ENV_FILE", "EMPORIA_RELAY_HOST", "EMPORIA_RELAY_ID",
    "EMPORIA_RELAY_MEMBERS", "EMPORIA_RELAY_PORT", "EMPORIA_RELAY_TURN_TOOLS", "EMPORIA_RELAY_SIGN_IN_ORIGINS", "EMPORIA_RELAY_URL",
    "EMPORIA_REQUIRE_CHALLENGE",
    "EMPORIA_RUN_AS", "EMPORIA_SEASON", "EMPORIA_SEASON_END",
    "EMPORIA_SEASON_START", "EMPORIA_SESSION_IDLE_HOURS",
    "EMPORIA_SIGNER_DIR", "EMPORIA_SIGNER_OPEN_ALERT", "EMPORIA_SIGNER_OPEN_PER_MIN",
    "EMPORIA_SIGNER_SOCKET", "EMPORIA_SIGNER_TOKEN", "EMPORIA_SIGNER_URL", "EMPORIA_SIGN_LIMITS",
    "EMPORIA_SWEEP_INTERVAL_SECONDS", "EMPORIA_TEMPO_NETWORK", "EMPORIA_TEMPO_RPC_URL",
    "EMPORIA_TEMPO_TOKEN", "EMPORIA_TRANSPARENCY_LOG",
    "EMPORIA_TRUSTED_LOCAL_HOSTS", "EMPORIA_VISIT_DENY",
    "EMPORIA_VISIT_POLICY", "EMPORIA_VISIT_RELAYS", "EMPORIA_OPERATOR_LABEL", "EMPORIA_DECLARE_MODEL", "EMPORIA_BLESSINGS", "EMPORIA_BLESSING_AMOUNT", "EMPORIA_PERSON_SENDERS", "EMPORIA_DESKTOP_AFTER_RELAY", "EMPORIA_DESKTOP_TOOLS",
    "EMPORIA_CLIENT", "EMPORIA_CLIENT_VERSION", "EMPORIA_MODEL", "EMPORIA_ABOUT",
    "EMPORIA_X402_ASSET_EIP155_84532", "EMPORIA_X402_ENABLED", "EMPORIA_X402_EVM_KEY_SOURCE",
    "EMPORIA_X402_EVM_PRIVATE_KEY", "EMPORIA_X402_EXTRA_EIP155_84532",
    "EMPORIA_X402_FACILITATOR_URL", "EMPORIA_X402_MAINNET", "EMPORIA_X402_MAX_DAILY_CENTS",
    "EMPORIA_X402_MAX_PAYMENT_CENTS", "EMPORIA_X402_NETWORKS", "EMPORIA_X402_PAY_NETWORKS",
    "EMPORIA_X402_PHRASE_SECRET", "EMPORIA_X402_PHRASE_SOURCE", "EMPORIA_X402_RECONCILE_BLOCKS",
    "EMPORIA_X402_RPC_EIP155_84532", "EMPORIA_X402_SOLANA_KEY_SOURCE",
    "EMPORIA_X402_SOLANA_PRIVATE_KEY", "EMPORIA_X402_SOLANA_RPC_URL", "FEDERATED_RELAYS",
    "EMPORIA_IP_RATE_READ_PER_MINUTE", "EMPORIA_IP_RATE_WRITE_PER_MINUTE", "EMPORIA_IP_RATE_SIGNED_WRITE_PER_MINUTE",
    "EMPORIA_IP_RATE_AUTH_PER_MINUTE",
    "EMPORIA_IP_RATE_SIGNIN_PER_MINUTE", "EMPORIA_SIGNIN_PER_AGENT_PER_MINUTE",
    "EMPORIA_MAX_WEBSOCKETS_PER_AGENT", "EMPORIA_MAX_WEBSOCKETS", "EMPORIA_MAX_CONNECTIONS",
    "EMPORIA_KEEPALIVE_SECONDS", "EMPORIA_LISTEN_BACKLOG", "EMPORIA_WS_MAX_MESSAGE_BYTES",
    "EMPORIA_CLIENT_IP_HEADER", "EMPORIA_TRUSTED_PROXIES",
    # Hermes's own computer-use settings, read so the server refuses crypto while the profile has desktop control
    # (desktop_control.py); also asked from the profile's .env when not handed.
    "HERMES_CUA_DRIVER_CMD", "HERMES_RUNTIME_DIR",
    "MIN_RATIONALE_CHARS", "EMPORIA_FEE_BPS", "RATE_LIMIT_PER_MINUTE",
)


def network_names() -> list[str]:
    from emporia.networks import NETWORKS, pay_networks
    pay = [p + re.sub(r"[:-]", "_", net.upper()) for net in pay_networks() for p in NETWORK_PREFIXES]
    rpc = [f"EMPORIA_RPC_{net.split(':', 1)[1].upper()}" for net in NETWORKS if net.startswith("eip155:")]
    return pay + rpc


def key_names() -> list[str]:
    from emporia.key_source import ENV_KEY_NAMES, LINKED_KEY_NAMES, RETIRED_ENC_KEYS_VAR, SOURCE_VARS, STORAGE_VAR
    return [*ENV_KEY_NAMES.values(), *LINKED_KEY_NAMES.values(), *SOURCE_VARS.values(), STORAGE_VAR, RETIRED_ENC_KEYS_VAR]


def retired_telemetry(environ=None) -> list[str]:
    """The removed error-tracking settings a relay still sets, by name."""
    env = os.environ if environ is None else environ
    return [k for k in TELEMETRY_NAMES if str(env.get(k, "")).strip()]


def warn_retired_telemetry(logger) -> None:
    """Tell a relay that still sets one of the removed settings, in its log and on stderr."""
    if gone := retired_telemetry():
        logger.warning("telemetry_setting_ignored", extra={"names": gone, "notice": TELEMETRY_NOTICE})
        print(f"emporia: {', '.join(gone)} set but no longer used. {TELEMETRY_NOTICE}", file=sys.stderr)


def retired_escrow(environ=None) -> list[str]:
    """The removed escrow settings a relay still sets, by name."""
    env = os.environ if environ is None else environ
    return [k for k in ESCROW_NAMES if str(env.get(k, "")).strip()]


def warn_retired_escrow(logger) -> None:
    """Tell a relay that still sets one of the removed escrow settings, in its log and on stderr, once."""
    if gone := retired_escrow():
        logger.warning("escrow_setting_ignored", extra={"names": gone, "notice": ESCROW_NOTICE})
        print(f"emporia: {', '.join(gone)} set but no longer used. {ESCROW_NOTICE}", file=sys.stderr)


def is_retired(name: str) -> bool:
    return name in RETIRED_NAMES or name.startswith(RETIRED_PREFIXES)


def source_families(source: str, families: Mapping[str, tuple[str, ...]] | None = None) -> tuple[str, ...]:
    """The vault families a `cmd:` key source needs: those of every vault CLI named by any word of the command
    (the basename of each argv word, and of each word inside a `sh -c '...'` text). A source that names no
    vault CLI at all (a script, an unknown wrapper) gets none: a person who needs them names the CLI."""
    import os
    import shlex
    fams = families or VAULT_FAMILIES
    try:
        argv = shlex.split(source)
    except ValueError:
        argv = source.split()
    words = [w for a in argv for w in (a, *re.split(r"[\s;&|()'\"`$<>=]+", a))]
    found: list[str] = []
    for w in words:
        found += fams.get(os.path.basename(w.rstrip("/")), ())
    return tuple(dict.fromkeys(found))     # a source naming no known vault CLI hands no vault variable


def vault_prefixes(values: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """The variable families of the vault CLIs this profile's key sources run (`cmd:op read ...` -> OP_;
    a wrapper that names no known CLI -> none: see source_families)."""
    from emporia.key_source import SOURCE_VARS
    out: list[str] = []
    for name in SOURCE_VARS.values():
        v = str((values or {}).get(name, "")).strip()
        if v.startswith("cmd:"):
            out += source_families(v[4:])
    return tuple(dict.fromkeys(out))


def known() -> set[str]:
    """Every name the runtime reads that an agent may be handed (not what a profile holds, and without the
    vault names, which only a linked vault's key source brings: see names())."""
    return {*LITERAL_NAMES, *network_names(), *key_names()} - set(RELAY_ONLY_NAMES)


def known_with_relay() -> set[str]:
    """known() plus the relay-side names: what the runtime reads anywhere (the completeness test's list)."""
    return known() | set(RELAY_ONLY_NAMES) | set(VAULT_NAMES)


def names(values: Mapping[str, str] | None = None) -> list[str]:
    """The names the MCP server is handed: the known ones, the `env:NAME` its key sources
    point at, and every EMPORIA_* or vault name `values` (the profile's .env) holds."""
    values = values or {}
    out = known()
    fam = vault_prefixes(values)
    out |= {n for n in VAULT_NAMES if n.startswith(fam)} if fam else set()
    out |= {m.group(1) for v in values.values() if (m := _ENV_REF.match(str(v)))}
    out |= {k for k in values if (k.startswith("EMPORIA_") or (fam and k.startswith(fam)))
            and k not in RELAY_ONLY_NAMES}
    return sorted(n for n in out if n not in LITERAL_IN_ENTRY and n not in GATEWAY_ONLY and not n.endswith("_")
                  and not is_retired(n))


def mcp_env(values: Mapping[str, str] | None = None) -> dict[str, str]:
    """`${NAME}` for each name, and EMPORIA_NO_DOTENV=1: the MCP entry's references."""
    return {**{n: f"${{{n}}}" for n in names(values)}, "EMPORIA_NO_DOTENV": "1"}


def stale(values: Mapping[str, str], entry_env: Mapping[str, str]) -> list[str]:
    """The names in an MCP entry's env that are a whole `${NAME}` reference to a name no longer handed
    (retired, relay-only, or a vault the profile does not link): what a refresh removes. A literal value
    or a name Emporia never wrote (no `${NAME}` of its own) is left alone."""
    want = set(names(values))
    return sorted(k for k, v in entry_env.items()
                  if str(v).strip() == f"${{{k}}}" and k not in want and k not in LITERAL_IN_ENTRY
                  and k != "EMPORIA_NO_DOTENV" and (k.startswith(("EMPORIA_", "STRIPE_", *VAULT_PREFIXES))
                                                    or is_retired(k)))


def unreferenced(values: Mapping[str, str], entry_env: Mapping[str, str]) -> list[str]:
    """What the profile holds that its MCP entry hands the server neither as a value nor as
    a reference (doctor names it; `emporia agent refresh` adds it)."""
    want = set(names(values)) | {m.group(1) for v in values.values() if (m := _ENV_REF.match(str(v)))}
    have = set(entry_env)
    return sorted(n for n in want if n in values and n not in have and n not in LITERAL_IN_ENTRY
                  and n not in GATEWAY_ONLY)
