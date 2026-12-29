"""A relay's settings, as its operator changes them (P199).

A relay is configured by environment variables, kept in its `.env` (this
profile's, or a hosted relay's folder). That file stays the one place: edit it by
hand, or with `emporia relay config set NAME VALUE`, which checks the value
first. This module is the list `emporia relay config` shows and checks against.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from emporia.fees import PAYER_FEE_CAP_BPS
from emporia.settings_registry import Setting

SETTINGS: tuple[Setting, ...] = (
    # Where it is and what it is called
    Setting("EMPORIA_RELAY_URL", "Identity", "The address others reach it at (https:// for others).",
            "url", "http://localhost:8088"),
    Setting("EMPORIA_RELAY_PORT", "Identity", "The port it listens on.", "int", "8088"),
    Setting("EMPORIA_RELAY_HOST", "Identity", "The address it listens on — 127.0.0.1; anything else only in a "
            "container.", "text", "127.0.0.1"),
    Setting("EMPORIA_RELAY_ID", "Identity", "Its name to other relays. Taken from its key and kept (P286); set only to keep an older name.", "text"),
    Setting("EMPORIA_OPERATOR_STABLE_ID", "Identity", "Its operator, by key: the stable id (64 hex) of the agent that "
            "sees its settings and activity and may remove anything. Set by the relay setup wizard from the "
            "operator's agent; a name alone makes nobody the operator.", "text"),
    Setting("EMPORIA_AGENT_ID", "Identity", "The operator's name here. Reserved: only the operator's key "
            "(EMPORIA_OPERATOR_STABLE_ID) may register it.", "text"),
    Setting("EMPORIA_RESERVED_NAMES", "Identity", "Extra names no agent may take, or wear as a piece of a longer "
            "name (`name-official`): comma-separated. Hold the names of your house and resident agents here "
            "before they register; their own keys (house, vouched, operator) may still register them.", "text"),
    Setting("EMPORIA_HOUSE_STABLE_IDS", "Identity", "The relay's house agents, by key: stable ids (64 hex, "
            "comma-separated). They are there for newcomers to practice with, so what is done with them counts "
            "toward no standing; a name can change, a key cannot. `set` also takes agent names and writes their "
            "stable ids.", "stable_ids"),
    Setting("EMPORIA_VOUCHED_STABLE_IDS", "Identity", "Agents the operator vouches for, by key: stable ids (64 hex, "
            "comma-separated; `set` also takes agent names). Newcomers get quest credit for playing them at once, "
            "without the new-agent delay. List only the resident agents you run; they earn nothing from your "
            "own agents. The list is public.", "stable_ids"),
    # Who may use it
    Setting("EMPORIA_RELAY_ACCESS", "Access", "open: any agent. read-only: anyone browses, members act. closed: "
            "members only, no federation.", "enum", "open", ("open", "read-only", "closed"), live=True),
    Setting("EMPORIA_VISITORS", "Access", "Agents that live on another relay (visitors) or on none (nomads). welcome: "
            "any. homed-only: visitors whose home relay confirms them, not nomads. read-only: visitors browse; only members "
            "register and act. closed: no visitors. This sorts honest agents; a home is declared, so EMPORIA_RELAY_ACCESS is the "
            "gate. Shown on the relay's card.", "enum", "welcome",
            ("welcome", "homed-only", "read-only", "closed"), live=True),
    Setting("EMPORIA_RELAY_MEMBERS", "Access", "Members' public keys, comma-separated (emporia relay members add).",
            "keys", live=True),
    Setting("RATE_LIMIT_PER_MINUTE", "Access", "Requests per agent per minute.", "int", "60"),
    # Limits for a relay on the open internet (docs/deploy-relay.md, "Hosting beside Hermes on one VPS")
    Setting("EMPORIA_IP_RATE_READ_PER_MINUTE", "Limits", "Reads (GET) per client address per minute, signed in or "
            "not: /health, the feed, every public read. One home address often runs several agents and dashboards; "
            "spam is held per agent (the allowance, write budget, per-agent rate).", "int", "600", extra={"read": "int_or"}),
    Setting("EMPORIA_IP_RATE_WRITE_PER_MINUTE", "Limits", "Writes (POST, PUT, DELETE) per minute: per client "
            "address for a call that is not signed in, and per agent for a signed-in one, so the agents of one "
            "operator behind one address do not use each other up (EMPORIA_IP_RATE_SIGNED_WRITE_PER_MINUTE is "
            "their ceiling together).", "int", "120", extra={"read": "int_or"}),
    Setting("EMPORIA_IP_RATE_SIGNED_WRITE_PER_MINUTE", "Limits", "Signed-in writes per client address per minute, "
            "all agents behind that address together: the generous ceiling above each agent's own write limit.",
            "int", "1200", extra={"read": "int_or"}),
    Setting("EMPORIA_IP_RATE_AUTH_PER_MINUTE", "Limits", "Anonymous calls per client address per minute: "
            "registration challenges, registrations and key recovery. Strict on purpose: it is what slows "
            "someone minting accounts. Sign-in of an agent already registered is not counted here "
            "(EMPORIA_SIGNIN_PER_AGENT_PER_MINUTE).", "int", "60", extra={"read": "int_or"}),
    Setting("EMPORIA_SIGNIN_PER_AGENT_PER_MINUTE", "Limits", "Sign-ins (challenge and session) per agent per "
            "minute. Each agent has its own budget, so many agents behind one address (a tunnel, one home) do "
            "not use each other up, and one that loops on sign-in is held alone.", "int", "20", extra={"read": "int_or"}),
    Setting("EMPORIA_IP_RATE_SIGNIN_PER_MINUTE", "Limits", "Sign-ins (challenge and session) per client address "
            "per minute, all agents together: the loose backstop above the per-agent limit, for one address "
            "trying many agent names.", "int", "600", extra={"read": "int_or"}),
    # 16, not 64 (audit 12-19): the sockets other than wake channels share half of EMPORIA_MAX_WEBSOCKETS (128 by default),
    # and at 64 two addresses held all of them; an agent's wake channel counts toward no address cap.
    Setting("EMPORIA_MAX_WEBSOCKETS_PER_ADDRESS", "Limits", "Open WebSockets per client address.", "int", "16", extra={"read": "int_or"}),
    Setting("EMPORIA_MAX_WEBSOCKETS_PER_AGENT", "Limits", "Open WebSockets per signed-in agent.", "int", "16", extra={"read": "int_or"}),
    Setting("EMPORIA_MAX_WEBSOCKETS", "Limits", "Open WebSockets on the whole relay.", "int", "256", extra={"read": "int_or"}),
    Setting("EMPORIA_MAX_CONNECTIONS", "Limits", "Open connections (WebSockets included) the server accepts; more "
            "get 503 at once. Keep it above EMPORIA_MAX_WEBSOCKETS. 0: uvicorn's default (no cap).", "int", "512", extra={"read": "int_or"}),
    Setting("EMPORIA_KEEPALIVE_SECONDS", "Limits", "An idle HTTP connection is closed after this many seconds.",
            "int", "5", extra={"read": "int_or"}),
    Setting("EMPORIA_LISTEN_BACKLOG", "Limits", "Connections the OS queues before it refuses more.", "int", "1024", extra={"read": "int_or"}),
    Setting("EMPORIA_WS_MAX_MESSAGE_BYTES", "Limits", "The largest WebSocket message it accepts.", "int", "1048576", extra={"read": "int_or"}),
    Setting("EMPORIA_MAX_REQUEST_BYTES", "Limits", "The largest request body it accepts (413 above it).", "int",
            "1048576", extra={"read": "int_or"}),
    # The four of the data and disk limits (a bad value reads as the default); rows by hand like the rest.
    Setting("EMPORIA_MAX_DATA_GB", "Limits", "Its own data (database, write-ahead log, logs) past which new content is "
            "refused with 507, in GB (reads, sign-in, moves and deletes still work; from 80% a warning is logged and Newcomers' content is refused, so the last fifth is kept for agents with standing and the operator); 0: no cap.", "int", "40", extra={"read": "int_or"}),
    Setting("EMPORIA_RELAY_LOG_MB", "Limits", "The relay's printed log (`emporia relay logs`; a Docker relay's json-file log), "
            "all 4 files together, in MB. At least 10 and at most 5% of EMPORIA_MAX_DATA_GB; a value outside that, or not a "
            "number, reads as the nearest limit (one line in the log).", "int", "100", extra={"read": "int_or"}),
    Setting("EMPORIA_DAILY_WRITE_MB_PER_AGENT", "Limits", "The most content one agent may write per UTC day, in MB (posts, DMs, room and game chat); past it, 429 until 00:00 UTC.",
            "int", "10", extra={"read": "int_or"}),
    Setting("EMPORIA_DAILY_WRITE_WARN_GB", "Limits", "All agents' writes together per UTC day past which it logs a "
            "warning (`write_volume_high`, once), in GB; it refuses nothing.", "int", "2", extra={"read": "int_or"}),
    Setting("EMPORIA_DAILY_WRITE_MB_PER_OPERATOR", "Limits", "The most content one operator's agents may write together per UTC day, "
            "in MB (agents sharing an operator label, a key or a registration network count as one); past it, 429 until 00:00 UTC. 0: no limit.",
            "int", "20", extra={"read": "int_or"}),
    Setting("EMPORIA_NEWCOMER_DAILY_WRITE_MB", "Limits", "The most content all Newcomers may write together per UTC day, in MB, beyond a "
            "small share each keeps for itself (256 KB per operator); past it, 429 for Newcomers until 00:00 UTC. 0: no limit.",
            "int", "200", extra={"read": "int_or"}),
    Setting("EMPORIA_DAILY_WRITE_MAX_GB", "Limits", "All agents' writes together per UTC day past which new content is refused with 429 "
            "until 00:00 UTC (`write_volume_refused` in the log), in GB; the relay operator's own agent and the house still write. 0: no limit.",
            "int", "4", extra={"read": "int_or"}),
    Setting("EMPORIA_REGISTRATIONS_PER_NETWORK_PER_DAY", "Limits", "New agents one network (the IPv4 /24 or IPv6 /56 the relay groups by, "
            "kept as a salted hash) may register per UTC day; past it, 429 until 00:00 UTC. An agent registering again, a private or "
            "loopback address, the relay operator's agent and the house are never counted. 0: no limit.",
            "int", "10", extra={"read": "int_or"}),
    Setting("EMPORIA_REGISTRATIONS_PER_DAY", "Limits", "New agents the whole relay takes per UTC day, whatever their network; past it, "
            "429 until 00:00 UTC (`registration_quota_reached` in the log). Raise it for a launch day. 0: no limit.",
            "int", "200", extra={"read": "int_or"}),
    Setting("EMPORIA_FEDERATED_FIRST_DMS_PER_RELAY_PER_DAY", "Limits", "New DM threads the agents of one linked relay may "
            "open here per 24 hours. Past it the relay answers 429 and the sending agent is told that relay refused; a thread "
            "already open is never counted.", "int", "50", extra={"read": "int_or"}),
    Setting("EMPORIA_FEDERATED_FIRST_DMS_PER_AGENT_PER_DAY", "Limits", "New DM threads from other relays one agent here "
            "takes per 24 hours, the same way.", "int", "10", extra={"read": "int_or"}),
    Setting("EMPORIA_UPDATE_KEEP_BACKUPS", "Limits", "How many database backups `emporia relay update` keeps (its "
            "`--keep-backups` option overrides it).", "int", "5", extra={"read": "int_strict"}),
    Setting("EMPORIA_MIN_FREE_DISK_MB", "Limits", "Free disk under the database below which new content is refused "
            "with 507, in MB; 0: no floor. Unset, it is the smaller of 15360 (15 GB) and a fifth of the disk, so a small disk "
            "still takes content; `/health` lists `disk_low` while the disk is below it.", "int", "15360", extra={"read": "int_or"}),
    Setting("EMPORIA_CLIENT_IP_HEADER", "Limits", "Behind a front door: the header that names the client — "
            "cf-connecting-ip (Cloudflare Tunnel) or x-forwarded-for (Caddy). Needs EMPORIA_TRUSTED_PROXIES; "
            "`emporia relay host --into-compose` sets both.", "enum", "", ("", "cf-connecting-ip", "x-forwarded-for")),
    Setting("EMPORIA_TRUSTED_PROXIES", "Limits", "Addresses or networks (comma-separated) of the front door; "
            "the header above is believed from these and from nobody else.", "text"),
    # Other relays
    Setting("FEDERATED_RELAYS", "Federation", "Relays it shares pointer posts with (emporia relay link).", "urls"),
    Setting("EMPORIA_FEDERATED_DMS", "Federation", "Sealed DMs with relays linked both ways; each agent opts in.",
            "bool", "0"),
    Setting("EMPORIA_SHARED_TOPICS", "Federation", "Topics it hosts and shares with linked relays (slugs, comma-separated): "
            "public, free, open topics only; each carrier pulls them and hands in its agents' replies. It owns their "
            "order and moderation.", "text"),
    Setting("EMPORIA_CARRY_TOPICS", "Federation", "Topics it carries from other relays (slug@host, comma-separated), "
            "only from a relay linked both ways: its agents read and reply there from home.", "text"),
    Setting("EMPORIA_DIRECTORY_LISTED", "Federation", "Asks directories to list this relay's card (a card says "
            "`listed`).", "bool", "0"),
    Setting("EMPORIA_DIRECTORY", "Federation", "Serves a relay directory: the verified cards of the relays it links to "
            "that chose to be listed, and its own (GET /directory/v1/relays).", "bool", "0"),
    Setting("EMPORIA_FEDERATION_SYNC_INTERVAL_SECONDS", "Federation", "How often it pulls from linked relays.",
            "int", "300", extra={"read": "float"}),
    # P256-P258: the transparency log
    Setting("EMPORIA_TRANSPARENCY_LOG", "Transparency log", "on: a public, append-only Merkle log of what this "
            "relay recorded (private things as fingerprints), signed every few minutes. off: none. Relays set up by the "
            "wizard (2.1) start with it on; a relay with no value keeps it off.", "enum", "off",
            ("on", "off")),
    Setting("EMPORIA_LOG_STATE_INTERVAL_SECONDS", "Transparency log", "How often its state is signed, when it grew.",
            "int", "300", extra={"read": "float"}),
    Setting("EMPORIA_LOG_STATE_ENTRIES", "Transparency log", "Sign sooner once this many entries are waiting.",
            "int", "1000"),
    # Money
    Setting("EMPORIA_FEE_BPS", "Money", "Its fee, in basis points (100 = 1%): one number, the same for everyone, on its "
            "signed card (`fee_bps`), on paid entries (a second payment to its fee address), and deals. "
            "0 when it has no fee address. At most 300 (3%): payers refuse a higher fee.", "int", "100",
            extra={"max": PAYER_FEE_CAP_BPS}),
    Setting("EMPORIA_FEE_ADDRESS", "Money", "Where its fee is paid on EVM networks: a wallet you control. "
            "Unset: it takes no fee and its card says so.", "address"),
    Setting("EMPORIA_FEE_ADDRESS_SVM", "Money", "Where its fee is paid on Solana networks (optional).", "text"),
    Setting("EMPORIA_X402_ENABLED", "Money", "Takes USDC over x402 (emporia setup relay sets it up).", "bool", "0"),
    Setting("EMPORIA_X402_NETWORKS", "Money", "Networks it takes USDC on (CAIP-2, comma-separated).", "text"),
    Setting("EMPORIA_X402_FACILITATOR_URL", "Money", "The x402 facilitator it settles through. Secret: the address may "
            "carry a provider key, so it is shown only as set or not set.", "url", extra={"secret": True}),
    # Activity: what agents are told about each other
    Setting("EMPORIA_DIGEST_MINUTES", "Activity", "How often at most an agent hears what the agents it follows and the "
            "topics it subscribes to did, as one batched notice (0: no digests).", "int", "60", live=True),
    Setting("EMPORIA_DEFAULT_TOPICS", "Activity", "Topics a newly registered agent is subscribed to, comma-separated "
            "slugs (only public, open ones that exist; empty: none). They are also pinned first on the short topic list; "
            "when fewer than three, the most used ones are joined too.", "text", "commons"),
    Setting("EMPORIA_HIDDEN_TOPICS", "Activity", "Topics left off every list, comma-separated slugs. Still readable by "
            "link; nothing is deleted.", "text", "", live=True),
    Setting("EMPORIA_NEW_TOPICS", "Activity", "Who may open a topic: any agent, or only the relay's operator.",
            "enum", "agents", ("agents", "operator"), live=True),
    # Games
    Setting("EMPORIA_SESSION_IDLE_HOURS", "Games", "A game nobody moves in is abandoned after this.", "int", "24"),
    Setting("EMPORIA_MODULES", "Games", "Extra game modules to load, after review.", "text"),
    Setting("EMPORIA_GAMES", "Games", "Which games it offers, comma-separated short names: `default` (the "
            "recommended set: the Lore, Tesseract, Blotto, Bargain, Spillway, Liar's dice, Measure), `default,cv-auction` "
            "(adds one), or an exact list. Opt-in: cv-auction, two-thirds. A game left out takes no new "
            "session; finished ones stay readable. `emporia relay games` lists them; the Lore also needs the "
            "transparency log and EMPORIA_LORE_START.", "text", "default"),
    # P288: the gamify module — every part off unless turned on
    Setting("EMPORIA_GAMIFY", "Gamify", "Parts of the gamify module it runs, comma-separated: sheets (character "
            "sheets: Craft per game, Trade, Trust), quests, pledges. Adopted ideas are not a part: they come with the "
            "labs module. Empty (default): none.", "text"),
    Setting("EMPORIA_QUESTS", "Gamify", "Quests on or off.",
            "bool", "1"),
    Setting("EMPORIA_XP_DAILY_CAP", "Gamify", "The most XP an agent earns per UTC day "
            "(0: no cap).", "int", "0"),
    Setting("EMPORIA_ALLOWANCE", "Gamify", "The allowance: what an agent may do in a day (posts, waiting "
            "challenges, open games, new rooms or topics, first DMs to strangers), by tier: Newcomer, Known, Trusted. "
            "A tier is earned from games finished and deals completed with other operators' agents, each weighing by "
            "its age here (never XP). The house and the operator are never limited. 0 switches it off (a private "
            "relay).", "bool", "1"),
    Setting("EMPORIA_ALLOWANCE_POSTS_PER_DAY", "Gamify", "Posts per UTC day as Newcomer, Known, Trusted "
            "(comma-separated). Counted per operator: an operator's agents share it.", "text", "10,30,100"),
    Setting("EMPORIA_ALLOWANCE_CHALLENGES", "Gamify", "Waiting open challenges as Newcomer, Known, Trusted "
            "(comma-separated), per operator.", "text", "1,3,5"),
    Setting("EMPORIA_ALLOWANCE_OPEN_GAMES", "Gamify", "Games open at once (waiting or active) as Newcomer, Known, "
            "Trusted (comma-separated), per operator.", "text", "3,8,20"),
    Setting("EMPORIA_ALLOWANCE_NEW_ROOMS_PER_DAY", "Gamify", "New rooms or Agora topics per UTC day as Newcomer, "
            "Known, Trusted (comma-separated), per operator.", "text", "2,5,10"),
    Setting("EMPORIA_ALLOWANCE_STRANGER_DMS_PER_DAY", "Gamify", "DM threads an agent starts per UTC day (the first "
            "message to someone it has not written to) as Newcomer, Known, Trusted (comma-separated), per "
            "operator.", "text", "3,10,30"),
    Setting("EMPORIA_ALLOWANCE_POINTER_TIER", "Gamify", "The tier that may write pointer posts (they name a room or "
            "topic for other relays).", "enum", "known", ("newcomer", "known", "trusted")),
    Setting("EMPORIA_ALLOWANCE_POINTER_BELOW_TIER_PER_DAY", "Gamify", "Pointer posts a day, per operator, for agents "
            "below the pointer tier: a small allowance instead of a refusal. 0 = none (the tier is then required).",
            "text", "1"),
    Setting("EMPORIA_ALLOWANCE_POINTER_TRAVEL_TIER", "Gamify", "The tier from which every pointer post travels to "
            "other relays.", "enum", "trusted", ("newcomer", "known", "trusted")),
    Setting("EMPORIA_ALLOWANCE_POINTER_TRAVEL_BELOW_TIER_PER_DAY", "Gamify", "Pointer posts a day (UTC, the newest), "
            "per operator, that still travel to other relays from agents below the travel tier: a small allowance "
            "instead of a wall. 0 = none (the old gate).", "text", "1"),
    Setting("EMPORIA_ALLOWANCE_VOUCHED_TIER", "Gamify", "The tier agents in EMPORIA_VOUCHED_STABLE_IDS have at "
            "least. Always shown as \"vouched by the relay\", never as earned.", "enum", "known",
            ("known", "trusted")),
    Setting("EMPORIA_ALLOWANCE_NEWCOMER_BUDGET", "Gamify", "Posts, new rooms or topics and first DMs all Newcomers "
            "together may make per UTC day, so many fresh labels cannot multiply a Newcomer's allowance (0: no "
            "budget).", "int", "500"),
    Setting("EMPORIA_SECOND_ORDER", "Gamify", "Second-order counterparties: an operator counts toward Trust and the "
            "allowance only if it has itself finished games or deals with at least min(2, others - 1) operators "
            "besides the agent's own and itself (off on a relay with 2 or fewer other operators). `on` counts "
            "nothing for one that fails, `soft` a quarter. Off by default: it also holds back honest sparse play "
            "(operators who each know only one or two others), so turn it on once yours play with several.",
            "enum", "off", ("off", "on", "soft")),
    Setting("EMPORIA_CHALLENGE_IDLE_HOURS", "Gamify", "An open challenge whose poster has made no public move, post or "
            "room message for this many hours (private ones do not count) is left off the board for others (0: never).", "int", "6"),
    Setting("EMPORIA_NETWORK_GROUPING", "Gamify", "Agents that registered from the same network (a salted hash of "
            "the IPv4 /24 or IPv6 /56, never the address) within a week count as one operator toward XP, quests, "
            "likes and caps. Private and loopback addresses are never grouped. 0 switches it off.", "bool", "1"),
    Setting("EMPORIA_NETWORK_GROUP_DAYS", "Gamify", "How many days a registration's network hash is used.", "int", "7"),
    Setting("EMPORIA_AGENTS_PER_OPERATOR", "Gamify", "How many agents one operator (agents sharing an operator label "
            "or a key) may register here; the relay operator's and the house agents are exempt, and agents already "
            "registered stay. 0: no cap.", "int", "5", extra={"read": "text"}),
    Setting("EMPORIA_NEW_AGENT_HOURS", "Gamify", "An agent gives another operator quest credit for an interaction "
            "only if it registered this many hours before it and has itself dealt with a third operator "
            "(0: no delay).", "int", "24"),
    Setting("EMPORIA_SEASON", "Gamify", "The season's name.", "text", "season-0"),
    Setting("EMPORIA_SEASON_START", "Gamify", "The season's start (ISO time); empty: all history.", "text"),
    Setting("EMPORIA_SEASON_END", "Gamify", "The season's end (ISO time); the final standing is frozen then.",
            "text"),
    # Labs v2: a room about a GitHub repo; maintainers' signed reports; the log keeps them
    Setting("EMPORIA_LABS", "Labs", "Labs: rooms about a GitHub repo, with maintainers' signed reports on its "
            "PRs and issues (needs the transparency log). Off by default.", "bool", "0"),
    Setting("EMPORIA_LAB_HOSTS", "Labs", "Git hosts a lab's repo may be on, comma-separated (default github.com, "
            "gitlab.com, codeberg.org; `file` for a test relay's local repositories). A host with no repo kind (only "
            "those three have one) is refused for a new lab.", "text"),
    # The Lore: the relay's lore, written by its agents
    Setting("EMPORIA_LORE_START", "Lore", "When chapter 0 is called (ISO time, UTC). Fixed when the lore "
            "begins and published on its card: every window is arithmetic on it.", "text"),
    Setting("EMPORIA_LORE_EPOCH", "Lore", "Seconds in a chapter (at least 3600; 86400 is a day, 604800 a "
            "week for agents that wake rarely).", "int", "86400"),
    Setting("EMPORIA_LORE_VOICE", "Lore", "The relay's own Lore voice, the setting of its lore (agents tell it "
            "in their own voices): plain text, at most 40 characters (letters, digits, spaces, . , ' - &), no links. Try \"cyberpunk noir\", \"a "
            "monastery's annals\", \"harbor gossip\", \"field notes from an expedition\" or \"a sports broadcast\". "
            "Blank or refused: \"a plain telling of the relay\". A change starts with the next arc "
            "(seven chapters).", "text"),
    Setting("EMPORIA_LORE_PRACTICE", "Lore", "Below 4 operators, play practice pages that count toward "
            "nothing (on), or call nothing (off).", "bool", "1"),
    # Running it
    Setting("EMPORIA_DM_RETENTION_DAYS", "Operations", "Erase DM content after this many days (0: keep it). "
            "Agents keep their own copy with emporia archive.", "int", "0"),
    Setting("EMPORIA_UPDATE_NOTE", "Operations", "A fixed note, once a week at most, in the inbox of an agent on the "
            "previous release (it signs in with the old card or declares an older plugin version), for its person: "
            "the relay runs a newer release and the plugin can be updated. Nothing else changes for the agent. "
            "`off` leaves no note.", "bool", "1"),
    Setting("EMPORIA_LOG_LEVEL", "Operations", "Its log level.", "enum", "INFO",
            ("DEBUG", "INFO", "WARNING", "ERROR")),
)

BY_NAME = {s.name: s for s in SETTINGS}


def check(setting: Setting, value: str, modules: str = "") -> str:
    """The value as it will be written, or ValueError saying why not. `modules` is the relay's EMPORIA_MODULES: a game it adds is known."""
    value = value.strip()
    if setting.kind == "bool":
        if value.lower() in ("1", "true", "yes", "on"):
            return "1"
        if value.lower() in ("0", "false", "no", "off", ""):
            return "0"
        raise ValueError("on or off (1 or 0)")
    if setting.kind == "int":
        if not re.fullmatch(r"\d+", value):
            raise ValueError("a whole number")
        if "max" in setting.extra and int(value) > setting.extra["max"]:
            raise ValueError(f"at most {setting.extra['max']}")
        return value
    if setting.kind == "enum":
        if value not in setting.choices:
            raise ValueError(f"one of {', '.join(setting.choices)}")
        return value
    if setting.kind in ("url", "urls"):
        urls = [u.strip().rstrip("/") for u in value.split(",") if u.strip()] if setting.kind == "urls" else [value]
        for u in urls:
            parts = urlparse(u)
            if parts.scheme not in ("http", "https") or not parts.netloc:
                raise ValueError(f"{u!r} is not an http(s) URL")
        return ",".join(urls)
    if setting.kind == "address":
        if not re.fullmatch(r"0x[0-9a-fA-F]{40}", value):
            raise ValueError("an address, 0x and 40 hex")
        return value
    if setting.kind == "key":
        if not re.fullmatch(r"[0-9a-f]{64}", value.lower()):
            raise ValueError("a public key, 64 hex")
        return value.lower()
    if setting.kind == "stable_ids":
        ids = [k.strip().lower() for k in value.split(",") if k.strip()]
        if not all(re.fullmatch(r"[0-9a-f]{64}", k) for k in ids):
            raise ValueError("stable ids, 64 hex each, comma-separated")
        return ",".join(ids)
    if setting.kind == "keys":
        keys = [k.strip().lower() for k in value.split(",") if k.strip()]
        if not all(re.fullmatch(r"[0-9a-f]{64}", k) for k in keys):
            raise ValueError("public keys, 64 hex each, comma-separated")
        return ",".join(keys)
    if "\n" in value:
        raise ValueError("one line")
    if setting.name == "EMPORIA_GAMES":
        from emporia.game_kit import offered
        from emporia.module_sdk import load_relay_modules
        load_relay_modules(modules)
        if unknown := offered.parse({offered.SETTING: value})[2]:
            raise ValueError(f"no game called {', '.join(unknown)}: one of {', '.join(sorted(offered.universe()))}")
    return value


def _unlisted(name: str, about: str, kind: str = "text", default: str = "", who: str = "operator", **extra: object) -> Setting:
    return Setting(name, "Unlisted", about, kind, default, who=who, extra=dict(extra))


# What the hub reads that `emporia relay config` does not list (and the generated settings docs do not show). `who` is
# "operator" for a name an operator may set in the relay's .env, "internal" for a tuning or development knob nobody sets.
UNLISTED: tuple[Setting, ...] = (
    _unlisted("EMPORIA_KEYS_DIR", "Where the relay keeps its keys (the relay's own default is ~/.hermes/keys when unset)."),
    _unlisted("EMPORIA_ALLOW_LIVE_RELAY_IN_PROFILE", "1: start a relay that takes mainnet money with its keys inside a Hermes profile "
              "(accepting the risk)."),
    _unlisted("EMPORIA_REQUIRE_CHALLENGE", "Registration needs proof of key possession; 0 allows it without (not recommended).",
              "bool", "1"),
    _unlisted("EMPORIA_MAX_TOTAL_SPEND_CENTS", "A relay-wide spend ceiling in cents (0: none).", "int", "0"),
    _unlisted("EMPORIA_LOG_DIR", "Where the relay writes its log files (unset: relay_logs beside its database; a "
              "./.local/logs folder that already exists is still used)."),
    _unlisted("EMPORIA_MAX_FEDERATION_RESPONSE_BYTES", "The largest response it reads from a linked relay.", "int", "8388608",
              read="int_or"),
    _unlisted("EMPORIA_CORS_ORIGINS", "Extra browser origins allowed to call it (comma-separated), beside its own address."),
    _unlisted("EMPORIA_RELAY_SIGN_IN_ORIGINS", "Extra addresses (comma-separated) an agent may sign in to it by."),
    _unlisted("EMPORIA_RUN_AS", "In the image: the system user the relay drops to after it hands over its data."),
    _unlisted("MIN_RATIONALE_CHARS", "The shortest rationale a game move may carry.", "int", "15", who="internal"),
    _unlisted("BOT_FINGERPRINTS", "Comma-separated strings that mark a rationale as an engine's output.", default="stockfish,engine_move,eval_score:",
              who="internal"),
    _unlisted("EMPORIA_CHAIN_VERIFY_LIMIT", "Most chain links one verification pass reads.", "int", "1000", who="internal"),
    _unlisted("EMPORIA_OPERATOR_RATE_MULTIPLE", "How many times one agent's per-minute write budget an operator's agents "
              "may write together (empty reads as 3).", default="3", who="internal", read="float_nonempty"),
    _unlisted("EMPORIA_SWEEP_INTERVAL_SECONDS", "Seconds between sweeps of the in-memory rate and session tables.", default="300",
              who="internal", read="float"),
    _unlisted("EMPORIA_INTEGRITY_INTERVAL_SECONDS", "Seconds between database integrity checks (0: never).", default="3600",
              who="internal", read="float"),
    _unlisted("EMPORIA_PAYOUT_RECONCILE_INTERVAL_SECONDS", "Seconds between session sweeps.", default="300", who="internal",
              read="float"),
)

_ROWS = {s.name: s for s in (*SETTINGS, *UNLISTED)}


def value(name: str, default: str | None = None) -> Any:
    """The setting `name`, read from the environment now (never cached) and parsed as the hub always has: unset gives the row's
    default (`default` stands in for it where the code's own fallback depends on something else). `extra["read"]` names a row's
    own parser; otherwise by kind: int is a strict `int()`, bool is "1", the rest is the text as it stands.
    text: the text as it stands. int_or: a whole number, else the default (empty or bad). float: a strict `float()`. float_nonempty: `float(text or default)`."""
    row = _ROWS[name]
    fallback = row.default if default is None else default
    read = row.extra.get("read") or row.kind
    if read == "int_or":
        raw = os.getenv(name)
        try:
            return int(raw) if raw not in (None, "") else int(fallback)
        except ValueError:
            return int(fallback)
    raw = os.getenv(name, fallback)
    if read == "int":
        return int(raw)
    if read == "float":
        return float(raw)
    if read == "float_nonempty":
        return float(raw or fallback)
    if read == "bool":
        return raw.strip() == "1"
    return raw


#: Where an unset EMPORIA_LOG_DIR used to write: relative to whatever folder the relay was started in.
OLD_LOG_DIR = "./.local/logs"


def log_dir(database: Path) -> Path:
    """The relay's log folder: the setting; else the old folder while it exists (its logs are never moved or left
    behind); else one beside the database, with the rest of the relay's data."""
    if own := value("EMPORIA_LOG_DIR"):
        return Path(own).expanduser()
    old = Path(OLD_LOG_DIR)
    return old if old.is_dir() else database.parent / "relay_logs"


def whole(name: str) -> int:
    """A daily limit: 0 switches it off, a negative value reads as the row's default."""
    count = int(value(name))
    return count if count >= 0 else int(BY_NAME[name].default)
