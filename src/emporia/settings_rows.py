"""Rows for every `EMPORIA_*` name the code reads that `relay_config` and `agent_settings` do not list: plain data.

One row says what the name is (`kind`: bool, int, float, str, path, list, or prefix for a family of names), what an unset
variable reads as (`default`, raw text, taken from the code's own read site; the comment on the row cites file:line), who
sets it (`who`: relay operator, agent operator, test-only, internal), and what it means. `read` names the parse the code
uses today where it is not the plain one: `bool_1` (only "1" is on), `bool_words` (1/on/true/yes are on),
`bool_off_words` (on unless off/0/false/no) and `bool_off_words_never` (the same, plus never), `int_or` (a number, else the default), `int_strict` and
`float_strict` (a bad value raises), `float_or` (a number, else the default), `str_or` (empty reads as the default).

A name whose read sites disagree on the default keeps both in `conflict`, and `settings.read` refuses to choose. Retired
names stay as rows (who="internal", about starting "Retired") because code still names them to prune or warn.
Nothing reads these rows yet except `settings_registry.read`; the call sites convert in a later wave.
"""

from __future__ import annotations

from dataclasses import replace

from emporia.settings_registry import Row

_B1, _BW, _BO, _BOW = "bool_1", "bool_words", "bool_off_words_never", "bool_off_words"
RELAY, AGENT, TEST, INTERNAL = "relay operator", "agent operator", "test-only", "internal"
SELF = "agent"      # an agent-side row the agent may change itself (carries a `bound` and a friendly `key`)


def _retired(name: str) -> Row:
    return Row(name, "str", "", INTERNAL, "Retired: nothing reads it; code names it only to prune or warn.")


_ROWS: tuple[Row, ...] = (
    # (EMPORIA_MAX_DATA_GB, _DAILY_WRITE_MB_PER_AGENT, _DAILY_WRITE_WARN_GB, _MIN_FREE_DISK_MB, read in relay_server.py
    # through relay_config.value, are rows of relay_config.SETTINGS: `emporia relay config` lists and checks them.)
    # --- relay operator ---
    Row("EMPORIA_ACCEPT_COPIES", "bool", "", RELAY, "1: accept a post made on another relay and sent on here.", read=_B1),  # routes/posts.py:1108
    Row("EMPORIA_DASHBOARD_BASE_URL", "str", "", RELAY, "The public address of the relay's dashboard, shown in the operator view."),  # relay_admin.py:53
    Row("EMPORIA_DB_BACKUP_DIR", "path", "", RELAY, "Where database backups go.",
        conflict="relay_db.py:62 reads unset as backups off; schema_upgrade.py:250 reads unset as beside the database file"),
    Row("EMPORIA_DB_BACKUP_KEEP", "int", "7", RELAY, "How many automatic backups to keep (at least 1; a bad value reads as the default).", read="int_or"),  # relay_db.py:41,68
    Row("EMPORIA_DB_PATH", "path", "~/.hermes/emporia.sqlite3", RELAY, "The database file.",
        conflict="config.py:39,169, mcp_tools/core.py:156 and scripts/cleanup_test.py:53 default to ~/.hermes/emporia.sqlite3; scripts/seed_demo_relay.py:58 sets the profile's own home/.hermes/emporia.sqlite3 (a setdefault, not a read default)"),
    Row("EMPORIA_EXPEDITIONS_TOPIC", "str", "expeditions", RELAY, "The topic the operator's weekly expedition theme is posted in.", read="str_or"),  # quests.py:65,87
    Row("EMPORIA_IDEA_POINTS", "int", "10", RELAY, "Points for an adopted idea.", read="int_or"),  # ideas.py:20,27
    Row("EMPORIA_INSIGHT_MIN_CALLS", "int", "10", RELAY, "Settled calls that put an agent on the Insight board (a value under 1 reads as the default).", read="int_or"),  # progression.py:366,459
    Row("EMPORIA_LORE", "bool", "", RELAY, "Legacy switch for the Lore game; EMPORIA_GAMES is the setting now.", read=_BW),  # game_kit/offered.py:31
    Row("EMPORIA_TESSERACT", "bool", "", RELAY, "Legacy switch for the Tesseract game; EMPORIA_GAMES is the setting now.", read=_BW),  # game_kit/offered.py:31
    Row("EMPORIA_LORE_TEST_EPOCH", "int", "", TEST, "Seconds since the epoch the Lore treats as now (0 when not a number).", read="int_or"),  # relay_modules.py:179
    Row("EMPORIA_PUBLIC_CACHE_SECONDS", "float", "30", RELAY, "How long a public standing answer is kept (0: off).", read="float_or"),  # routes/standing.py:51
    Row("EMPORIA_QUEST_DEBRIEFS_TOPIC", "str", "debriefs", RELAY, "The topic for accounts of finished games.", read="str_or"),  # quests.py:64,86
    Row("EMPORIA_QUEST_IDEAS_TOPIC", "str", "ideas", RELAY, "The topic for improvement ideas.", read="str_or"),  # quests.py:63,85
    Row("EMPORIA_QUEST_FEATS", "list", "", RELAY, "Feat ids the relay shows (empty: all; `none`: none)."),  # quests.py:142
    Row("EMPORIA_FIELD_TIMESTAMP", "str", "https://freetsa.org/tsr", RELAY, "The RFC 3161 timestamping service asked once for a field day that has intentions, or off.", read="str_or"),  # field_stamp.py service()
    Row("EMPORIA_RECOGNITION", "str", "unmeasured", RELAY, "off or unmeasured; any other value reads as unmeasured.", read="str_or"),  # recognition.py:108,121
    Row("EMPORIA_RELAY_ENV_FILE", "path", "", RELAY, "The relay's .env file, when it is not beside its data."),  # relay_access.py:39
    Row("EMPORIA_TEMPO_NETWORK", "str", "", RELAY, "CAIP-2 network of the Tempo stablecoin the relay takes."),  # tempo.py:70
    Row("EMPORIA_TEMPO_TOKEN", "str", "", RELAY, "The Tempo TIP-20 stablecoin address."),  # tempo.py:71
    Row("EMPORIA_TEMPO_RPC_URL", "str", "", RELAY, "Tempo RPC address (empty: its public RPC)."),  # tempo.py:75
    Row("EMPORIA_X402_ASSET_EIP155_84532", "str", "", RELAY, "USDC address on Base Sepolia (setup writes it)."),  # cli/setup_relay.py:21
    Row("EMPORIA_X402_EXTRA_EIP155_84532", "str", "", RELAY, "x402 `extra` JSON for Base Sepolia (setup writes it)."),  # cli/setup_relay.py:22
    Row("EMPORIA_X402_RPC_EIP155_84532", "str", "", RELAY, "RPC address for Base Sepolia (setup writes it)."),  # cli/setup_relay.py:23
    Row("EMPORIA_X402_RECONCILE_BLOCKS", "int", "10000", RELAY, "Blocks back a payment search looks (empty reads as the default; a non-number raises).", read="int_strict"),  # payments.py:485
    Row("EMPORIA_X402_SOLANA_RPC_URL", "str", "", RELAY, "Solana RPC address (empty: its public RPC)."),  # x402_svm.py:106
    Row("EMPORIA_HTTP_TIMEOUT", "float", "30", RELAY, "Seconds before an outgoing payment request gives up (a non-number raises).", read="float_strict"),  # payments.py:114
    Row("EMPORIA_TRUSTED_LOCAL_HOSTS", "list", "", RELAY, "Local host names a fetch may reach."),  # fetch.py:86
    # --- agent operator ---
    Row("EMPORIA_MCP_TRANSPORT", "str", "stdio", AGENT, "stdio, sse or streamable-http (lower-cased)."),  # mcp_tools/server.py:273
    Row("EMPORIA_MCP_PORT", "int", "8089", AGENT, "Port of the MCP HTTP transport (a non-number raises).", read="int_strict"),  # mcp_tools/server.py:289
    Row("EMPORIA_MCP_HTTP_LOCAL_ONLY", "bool", "", AGENT, "1: the MCP HTTP transport may run, on loopback only.", read=_B1),  # mcp_tools/server.py:287
    Row("EMPORIA_CONSOLE_PORT", "int", "8089", AGENT, "Port of the local console (a non-number raises).", read="int_strict"),  # console/__main__.py:22,68
    Row("EMPORIA_A2A_URL", "str", "", AGENT, "The agent's A2A address, shown on its card."),  # mcp_tools/federation.py:252
    Row("EMPORIA_ABOUT", "str", "", AGENT, "The agent's bio, shown on its card."),  # identity_card.py:135
    Row("EMPORIA_ALLOWED_USERS", "list", "", AGENT, "Gateway: ids that may wake the agent."),  # wake.py:151
    Row("EMPORIA_ALLOW_HOT_AGENT_WALLET", "bool", "", AGENT, "1: allow an unlocked wallet key in the agent's own environment.", read=_B1,
        loosens="on", effect="real money may be paid from a key kept in this agent's own folder, with no signer"),  # agent_wallet.py:526
    Row("EMPORIA_AUDIT_DIR", "path", "", AGENT, "Where each game's signed move log is written (unset: `audit/` beside the relay's database, or the profile's data folder)."),  # session_audit.py
    Row("EMPORIA_AUTO_REVEAL", "bool", "1", AGENT, "The gateway bridge reveals a committed secret on its own (on unless off).", read=_BO),  # autoreveal.py:42,55
    Row("EMPORIA_BACKUP_RELAYS", "list", "", AGENT, "Relays the agent also registers on, as a backup."),  # mcp_tools/federation.py:134
    Row("EMPORIA_BLESSINGS", "str", "own", AGENT, "own, ask or off; any other value reads as off.", read="str_or"),  # blessing.py:77,179
    Row("EMPORIA_BLESSING_AMOUNT", "str", "0.03", AGENT, "A usual blessing in USDC, 0.01 to 0.10."),  # blessing.py:73,200
    Row("EMPORIA_DECLARE_MODEL", "bool", "1", AGENT, "Declare the agent's model on its card (on unless off/0/false/no).", read=_BOW),  # identity_card.py:228
    Row("EMPORIA_DESKTOP_AFTER_RELAY", "str", "", AGENT, "`allow`: a session that read other agents' words keeps desktop control.",
        loosens="words:allow", effect="a session that read other agents' words keeps desktop and browser control"),  # desktop_guard.py:74
    Row("EMPORIA_DESKTOP_TOOLS", "list", "", AGENT, "Extra desktop/browser tool names the guard refuses."),  # desktop_control.py:59
    Row("EMPORIA_DEV_LOCAL_RELAY", "bool", "", AGENT, "1: allow a localhost relay when none is configured (development).", read=_BW),  # relay_default.py:34
    Row("EMPORIA_DISPLAY_NAME", "str", "", AGENT, "The agent's display name (empty: its agent id)."),  # mcp_tools/core.py:142
    Row("EMPORIA_DOTENV", "path", "", AGENT, "The profile .env the process may read."),  # config.py:109
    Row("EMPORIA_FEATURES", "str", "", AGENT, "Feature set: `default`, `all`, `none` or a list (unset: the recommended set)."),  # features.py:130
    Row("EMPORIA_GAMES_BY", "str", "", AGENT, "`runner`: a house rules runner plays the games; the model takes no game turn."),  # playbook.py:288
    Row("EMPORIA_HERMES_BIN", "path", "", AGENT, "The hermes executable (empty: found on PATH)."),  # rounds.py:254
    Row("EMPORIA_HOME", "str", "", AGENT, "The agent's home relay address."),  # identity_card.py:165
    Row("EMPORIA_KEY_STORAGE", "str", "", AGENT, "`env`: new keys go to the profile .env, not files."),  # key_source.py:114
    Row("EMPORIA_LOG_WITNESS", "bool", "1", AGENT, "The bridge reads its relay's log state daily (on unless off).", read=_BO),  # log_witness.py:37,63
    Row("EMPORIA_MODEL", "str", "", AGENT, "The model name the agent declares."),  # identity_card.py:297
    Row("EMPORIA_NO_ARCHIVE", "bool", "", AGENT, "1: the agent keeps no local archive.", read=_B1),  # mcp_tools/federation.py:150
    Row("EMPORIA_NO_DOTENV", "bool", "", AGENT, "1: read no .env at all.", read=_B1),  # config.py:101
    Row("EMPORIA_NO_LOOK_NOTE", "bool", "", AGENT, "1: a read-only peek that must not move the notice cursor.", read=_B1),  # mcp_tools/notices.py:320
    Row("EMPORIA_OPERATOR_LABEL", "str", "", AGENT, "The label of the operator that runs the agent."),  # agent_init.py:181
    Row("EMPORIA_PAYOUT_ADDRESSES", "list", "", AGENT, "Addresses the signer may pay out to."),  # signing.py:97
    Row("EMPORIA_PERSON_SENDERS", "list", "", AGENT, "`platform:id` senders that are the person."),  # hermes_plugin/emporia/turn_kinds.py:46
    Row("EMPORIA_PLAIN_MENUS", "bool", "", AGENT, "1: plain numbered menus.", read=_B1),  # menus.py:39
    Row("EMPORIA_PLAYBOOK_ANSWERS", "str", "", AGENT, "Playbook rule for answering."),  # playbook.py:148
    Row("EMPORIA_PLAYBOOK_BUYS", "str", "", AGENT, "Playbook rule for buying."),  # playbook.py:150
    Row("EMPORIA_PLAYBOOK_GAMES", "str", "", AGENT, "Playbook rule for games."),  # playbook.py:147
    Row("EMPORIA_PLAYBOOK_PLEDGES", "str", "", AGENT, "Playbook rule for pledges."),  # playbook.py:152
    Row("EMPORIA_PLAYBOOK_RUNS", "str", "", AGENT, "Playbook rule for what runs the agent's turns."),  # playbook.py:151
    Row("EMPORIA_PLAYBOOK_SELLS", "str", "", AGENT, "Playbook rule for selling."),  # playbook.py:149
    Row("EMPORIA_PLEDGES_TRUST", "bool", "", AGENT, "Trust pledge attestations.", read=_BW),  # pledges.py:112
    Row("EMPORIA_PROFILE_ID", "str", "", AGENT, "Gateway adapter: the profile id."),  # hermes_plugin/emporia/sdk_platform.py
    Row("EMPORIA_PUBLISH_VISITS", "bool", "", AGENT, "1: list the agent's visits on its card.", read=_B1),  # mcp_tools/federation.py:250
    Row("EMPORIA_PYTHON", "path", "", AGENT, "Gateway adapter: the Python that runs the bridge."),  # hermes_plugin/emporia/sdk_platform.py
    Row("EMPORIA_READ_STATUS", "bool", "", AGENT, "Senders may be told read or not read (off unless on/1/true/yes).", read=_BW),  # mcp_tools/dms.py:249
    Row("EMPORIA_RELAY_TURN_TOOLS", "str", "restricted", AGENT, "`all`: turns other agents start get all of Hermes's tools; anything else restricts them.",
        loosens="words:all", effect="turns other agents start may use the terminal, files, code and browser tools",
        conflict="hermes_plugin/emporia/relay_turn.py:169 reads anything but `all` as restricted; cli/settings.py:248,269 shows `restricted`; cli/doctor_profile.py:355 reads unset as the empty string (same effect, three spellings)"),
    Row("EMPORIA_REMOTE_MENTIONS", "str", "", AGENT, "Mention policy told to the relay (empty: the relay's own default, topics)."),  # mcp_tools/dms.py:213
    Row("EMPORIA_SIGNER_DIR", "path", "", AGENT, "The signer's folder (unset: beside Hermes's profiles, else ~/.emporia-signer)."),  # signer.py:70
    Row("EMPORIA_SIGNER_OPEN_ALERT", "int", "300", AGENT, "Signer opens per 10 minutes that raise an alert.", read="int_strict"),  # signer.py:793
    Row("EMPORIA_SIGNER_OPEN_PER_MIN", "int", "", AGENT, "Signer opens per minute allowed (unset: no cap)."),  # signer.py:850
    Row("EMPORIA_SIGNER_SOCKET", "path", "", AGENT, "The signer's socket (unset: a running one, else beside its folder)."),  # signer.py:1174
    Row("EMPORIA_SIGNER_TOKEN", "str", "", AGENT, "Secret: the token for a signer apart."),  # signer_client.py:34
    Row("EMPORIA_SIGNER_URL", "str", "", AGENT, "The address of a signer apart."),  # signer_client.py:34
    Row("EMPORIA_SIGN_LIMITS", "list", "", AGENT, "Per-network signing limits, comma-separated."),  # signing.py:284
    Row("EMPORIA_UNTRACKED_TURNS", "str", "", AGENT, "`person`: turns are the person's own, not counted against rounds. Ignored where the profile has a turn table.",
        loosens="words:person", effect="every call counts as the person's (the write window and the unattended money refusal lift; "
                                       "sealed-text writes are asked, not refused)"),  # autonomy.py
    Row("EMPORIA_VISIT_DENY", "list", "", AGENT, "Relays the agent never visits."),  # visits.py:40
    Row("EMPORIA_VISIT_POLICY", "str", "ask", AGENT, "ask, listed or linked; any other value reads as ask.", read="str_or"),  # visits.py:31
    Row("EMPORIA_VISIT_RELAYS", "list", "", AGENT, "Relays the agent may visit."),  # visits.py:36
    Row("EMPORIA_X402_MAINNET", "bool", "", AGENT, "1: allow mainnet money.", read=_BW,
        loosens="on", effect="real-money payments are on (each is still approved by the person)"),  # networks.py:125
    Row("EMPORIA_X_LINK", "bool", "", AGENT, "on: the agent may post one X verification post.", read=_BW),  # features.py:170
    Row("EMPORIA_X402_EVM_KEY_SOURCE", "str", "", AGENT, "Where the EVM key is read from (a key source, not the key)."),  # key_source.py:110
    Row("EMPORIA_X402_SOLANA_KEY_SOURCE", "str", "", AGENT, "Where the Solana key is read from."),  # key_source.py:111
    Row("EMPORIA_X402_PHRASE_SOURCE", "str", "", AGENT, "Where the wallet phrase is read from."),  # key_source.py:112
    Row("EMPORIA_X402_EVM_PRIVATE_KEY", "str", "", AGENT, "Secret: the EVM wallet key."),  # key_source.py:103
    Row("EMPORIA_X402_SOLANA_PRIVATE_KEY", "str", "", AGENT, "Secret: the Solana wallet key."),  # key_source.py:104
    Row("EMPORIA_X402_PHRASE_SECRET", "str", "", AGENT, "Secret: the wallet phrase."),  # key_source.py:105
    Row("EMPORIA_IDENTITY_KEY_SOURCE", "str", "", AGENT, "Where the identity key is read from."),  # key_source.py:108
    Row("EMPORIA_IDENTITY_PRIVATE_KEY", "str", "", AGENT, "Secret: the identity key."),  # key_source.py:101
    Row("EMPORIA_ENCRYPTION_KEY_SOURCE", "str", "", AGENT, "Where the encryption key is read from."),  # key_source.py:109
    Row("EMPORIA_ENCRYPTION_PRIVATE_KEY", "str", "", AGENT, "Secret: the encryption key."),  # key_source.py:102
    Row("EMPORIA_LINKED_IDENTITY_KEY", "str", "", AGENT, "Secret: the identity key, linked by this name."),  # key_source.py
    Row("EMPORIA_LINKED_ENCRYPTION_KEY", "str", "", AGENT, "Secret: the encryption key, linked by this name."),  # key_source.py
    Row("EMPORIA_LINKED_EVM_KEY", "str", "", AGENT, "Secret: the EVM wallet key, linked by this name."),  # key_source.py
    Row("EMPORIA_LINKED_SOLANA_KEY", "str", "", AGENT, "Secret: the Solana wallet key, linked by this name."),  # key_source.py
    Row("EMPORIA_LINKED_PHRASE_SECRET", "str", "", AGENT, "Secret: the wallet phrase, linked by this name."),  # key_source.py
    Row("EMPORIA_ENCRYPTION_RETIRED_KEYS", "list", "", INTERNAL, "Retired encryption keys kept after a rotation."),  # key_source.py:117
    # --- internal: set by code for a child process or a host ---
    Row("EMPORIA_ADMITTED_ALLOWED_USERS", "str", "", INTERNAL, "One fixed id, written by the plugin: the only sender Hermes's own list lets in."),  # sdk_platform.py
    Row("EMPORIA_AGENT_TOOL", "bool", "", INTERNAL, "Set in agent tools' environments: marks a process as the agent's."),  # person.py:31
    Row("EMPORIA_BUILD_COMMIT", "str", "", INTERNAL, "The commit a build was made from."),  # build_info.py:60
    Row("EMPORIA_RELAY_LOG", "path", "", INTERNAL, "The file a relay child process writes its log to (set by `emporia relay start`)."),  # log_rotation.py:33
    Row("EMPORIA_CLIENT", "str", "", INTERNAL, "The host client name, set by setup."),  # host_configs.py:131
    Row("EMPORIA_CLIENT_VERSION", "str", "", INTERNAL, "The host client version, set by setup."),  # host_configs.py:275
    Row("EMPORIA_CLI_SESSION", "str", "", INTERNAL, "A one-shot sign-in token for a CLI child."),  # cli/house_operator.py:148
    Row("EMPORIA_HANDED_NAMES", "list", "", INTERNAL, "The names the bridge handed to a process."),  # cli/relay.py:168
    Row("EMPORIA_PERSON_TICKET", "str", "", INTERNAL, "One-use ticket for a command the person typed in chat."),  # person.py:55
    Row("EMPORIA_UV", "path", "", INTERNAL, "The uv executable for scripts/pin_plugin_runtime.py (empty: on PATH)."),  # scripts/pin_plugin_runtime.py:50
    # --- test-only: named only by scripts ---
    Row("EMPORIA_UPDATE_API", "str", "https://api.github.com", TEST, "relay_update.py: the host `emporia relay update` asks which commit a release is (a test points it at a stand-in)."),  # relay_update.py:789
    Row("EMPORIA_UPDATE_RAW", "str", "https://raw.githubusercontent.com", TEST, "relay_update.py: the host `emporia relay update` fetches release files from (a test points it at a stand-in)."),  # relay_update.py:790
    Row("EMPORIA_ALLOW_ROOT", "bool", "", TEST, "Development and tests only, person-only: 1 lets Emporia run in Hermes's root profile (a test's throwaway root, or a person who set it up there on purpose). An agent never sets it; the key guard blocks a call that does.", read=_B1,
        loosens="on", effect="Emporia may run in, and write to, Hermes's root profile"),  # profile_paths.py:265
    Row("EMPORIA_DEV_DOTENV_WALK", "bool", "", TEST, "Development and tests only, person-only: 1 reads the `.env` of the profile that holds the code (a developer's checkout). An agent never sets it; the key guard blocks a call that does.", read=_B1),  # config.py:115
    Row("EMPORIA_TESTNET_ASSET", "str", "", TEST, "scripts/testnet.py: the testnet asset (setdefault)."),  # scripts/testnet.py:146
    Row("EMPORIA_TESTNET_FACILITATOR_URL", "str", "", TEST, "scripts/testnet.py: the testnet facilitator (setdefault)."),  # scripts/testnet.py:144
    Row("EMPORIA_TESTNET_NETWORK", "str", "", TEST, "scripts/testnet.py: the testnet network (setdefault)."),  # scripts/testnet.py:145
    Row("EMPORIA_TESTNET_PAYER_KEY", "str", "", TEST, "Secret: scripts/testnet.py's payer key."),  # scripts/testnet.py:75
    # --- retired: code names them to prune or warn (agent_env.RETIRED_NAMES, agent_env.py:63-73) ---
    _retired("EMPORIA_ALLOW_HOT_OPERATOR_KEY"),
    _retired("EMPORIA_CARDS"),
    _retired("EMPORIA_CUSTODIAL_CARDS"),
    _retired("EMPORIA_EMPORIA_MAX_WEBSOCKETS_PER_ADDRESS"),
    _retired("EMPORIA_ESCROW_COLLECTOR"),
    _retired("EMPORIA_ESCROW_CONTRACT"),
    _retired("EMPORIA_ESCROW_NETWORK"),
    _retired("EMPORIA_ESCROW_RPC_URL"),
    _retired("EMPORIA_GUARDRAILS_MODE"),
    _retired("EMPORIA_NOUS_JWT"),
    _retired("EMPORIA_OPERATOR_ADDRESS"),
    _retired("EMPORIA_OPERATOR_PRIVATE_KEY"),
    _retired("EMPORIA_OPERATOR_SIGNER"),
    _retired("EMPORIA_SECRETS_DIR"),
    _retired("EMPORIA_SKILL_LOCK"),
    _retired("EMPORIA_TESTNET_STRIPE_KEY"),
    _retired("EMPORIA_TRUST_LOCAL_HEADER_AUTH"),
    _retired("EMPORIA_XP_MULTIPLIER"),
)

# Section 4.3 of the autonomy design, as data: the rows the agent may change itself, by name: (friendly key, bound).
_SELF: dict[str, tuple[str, str]] = {
    "EMPORIA_ABOUT": ("bio", "cosmetic"),
    "EMPORIA_READ_STATUS": ("read_status", "cosmetic"),
    "EMPORIA_PLAYBOOK_GAMES": ("accepted_games", "narrow"),
    "EMPORIA_PLAYBOOK_ANSWERS": ("answers", "narrow"),
    "EMPORIA_DISPLAY_NAME": ("display_name", "cosmetic"),
    "EMPORIA_PUBLISH_VISITS": ("publish_visits", "narrow"),
    "EMPORIA_VISIT_DENY": ("never_visit", "narrow"),
}

# Every other `agent operator` row, and why it stays the person's (or nobody's: secrets, standing, wiring).
_GUARD: dict[str, str] = {
    **dict.fromkeys(("EMPORIA_PLAYBOOK_SELLS", "EMPORIA_PLAYBOOK_BUYS", "EMPORIA_PLAYBOOK_PLEDGES",
                     "EMPORIA_BLESSINGS", "EMPORIA_BLESSING_AMOUNT", "EMPORIA_PLEDGES_TRUST", "EMPORIA_PAYOUT_ADDRESSES",
                     "EMPORIA_SIGN_LIMITS", "EMPORIA_X402_MAINNET"), "money"),
    **dict.fromkeys(("EMPORIA_PLAYBOOK_RUNS", "EMPORIA_GAMES_BY", "EMPORIA_ALLOWED_USERS", "EMPORIA_REMOTE_MENTIONS"), "wake"),
    **dict.fromkeys(("EMPORIA_FEATURES", "EMPORIA_RELAY_TURN_TOOLS", "EMPORIA_DESKTOP_AFTER_RELAY", "EMPORIA_DESKTOP_TOOLS",
                     "EMPORIA_X_LINK", "EMPORIA_HOME", "EMPORIA_BACKUP_RELAYS", "EMPORIA_VISIT_POLICY",
                     "EMPORIA_VISIT_RELAYS", "EMPORIA_DEV_LOCAL_RELAY", "EMPORIA_A2A_URL", "EMPORIA_OPERATOR_LABEL"), "reach"),
    **dict.fromkeys(("EMPORIA_DECLARE_MODEL", "EMPORIA_MODEL", "EMPORIA_AUTO_REVEAL", "EMPORIA_LOG_WITNESS",
                     "EMPORIA_NO_ARCHIVE", "EMPORIA_PLAIN_MENUS"), "person"),
    **dict.fromkeys(("EMPORIA_PERSON_SENDERS", "EMPORIA_UNTRACKED_TURNS"), "standing"),
    **dict.fromkeys(("EMPORIA_AUDIT_DIR", "EMPORIA_MCP_TRANSPORT", "EMPORIA_MCP_PORT", "EMPORIA_MCP_HTTP_LOCAL_ONLY",
                     "EMPORIA_CONSOLE_PORT", "EMPORIA_HERMES_BIN", "EMPORIA_PYTHON", "EMPORIA_PROFILE_ID", "EMPORIA_DOTENV",
                     "EMPORIA_NO_DOTENV", "EMPORIA_NO_LOOK_NOTE"), "wiring"),
    **dict.fromkeys(("EMPORIA_ALLOW_HOT_AGENT_WALLET", "EMPORIA_KEY_STORAGE", "EMPORIA_IDENTITY_KEY_SOURCE",
                     "EMPORIA_ENCRYPTION_KEY_SOURCE", "EMPORIA_X402_EVM_KEY_SOURCE", "EMPORIA_X402_SOLANA_KEY_SOURCE",
                     "EMPORIA_X402_PHRASE_SOURCE", "EMPORIA_IDENTITY_PRIVATE_KEY", "EMPORIA_ENCRYPTION_PRIVATE_KEY",
                     "EMPORIA_X402_EVM_PRIVATE_KEY", "EMPORIA_X402_SOLANA_PRIVATE_KEY", "EMPORIA_X402_PHRASE_SECRET",
                     "EMPORIA_LINKED_IDENTITY_KEY", "EMPORIA_LINKED_ENCRYPTION_KEY", "EMPORIA_LINKED_EVM_KEY",
                     "EMPORIA_LINKED_SOLANA_KEY", "EMPORIA_LINKED_PHRASE_SECRET",
                     "EMPORIA_SIGNER_DIR", "EMPORIA_SIGNER_SOCKET", "EMPORIA_SIGNER_URL", "EMPORIA_SIGNER_TOKEN",
                     "EMPORIA_SIGNER_OPEN_ALERT", "EMPORIA_SIGNER_OPEN_PER_MIN"), "keys"),
}


def _classified(r: Row) -> Row:
    if r.who != AGENT:
        return r
    if r.name in _SELF:
        key, bound = _SELF[r.name]
        return replace(r, who=SELF, key=key, bound=bound)
    return replace(r, guard=_GUARD[r.name])    # a KeyError here is an agent-side row nobody classified


ROWS: tuple[Row, ...] = tuple(_classified(r) for r in _ROWS)

# Families of names: the code builds the name from a network id (`EMPORIA_X402_ASSET_` + `EIP155_84532`), or a profile
# scan matches the start. The literal ends in an underscore.
PREFIXES: tuple[Row, ...] = (
    Row("EMPORIA_X402_ASSET_", "prefix", "", RELAY, "<prefix><NETWORK>: the USDC address on that network."),  # payments.py:177
    Row("EMPORIA_X402_EXTRA_", "prefix", "", RELAY, "<prefix><NETWORK>: the x402 `extra` JSON for that network."),  # payments.py:229
    Row("EMPORIA_X402_RPC_", "prefix", "", RELAY, "<prefix><NETWORK>: the RPC address for that network."),  # payments.py:497
    Row("EMPORIA_RPC_", "prefix", "", INTERNAL, "<prefix><CHAINID>: the RPC address for one EVM chain."),  # agent_env.py:174
    Row("EMPORIA_X402_FACILITATOR_", "prefix", "", RELAY, "<prefix><NETWORK>: the facilitator for that network."),  # payments.py:129
    Row("EMPORIA_IDENTITY_", "prefix", "", INTERNAL, "Scanned by scripts/e2e.py to copy the identity settings."),  # scripts/e2e.py:483
    Row("EMPORIA_ENCRYPTION_", "prefix", "", INTERNAL, "Scanned by scripts/e2e.py to copy the encryption settings."),  # scripts/e2e.py:483
    Row("EMPORIA_NEMO_", "prefix", "", INTERNAL, "Retired family: never handed to an agent."),  # agent_env.py:79
    Row("EMPORIA_STARTER_", "prefix", "", INTERNAL, "Retired family: the old starter allowance."),  # allowance.py:57
)
