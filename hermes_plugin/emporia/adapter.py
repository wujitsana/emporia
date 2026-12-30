"""Emporia platform adapter for the Hermes gateway.

Inbound only: relay events (challenges, invites, DMs, room messages, your turn,
results) become messages in the agent's Emporia session. The agent acts through
the Emporia MCP server's signed tools, so `send()` posts nothing to the relay.

This file runs inside Hermes and imports nothing from Emporia. It starts
Emporia's bridge with Emporia's own interpreter (`EMPORIA_PYTHON`) and reads
one JSON line per event:

    {"v": 1, "text": "...", "sender": "...", "frame_type": "...", "id": "..."}

The bridge owns the relay connection (authentication, reconnect with backoff).
This adapter owns the process: it restarts the bridge with backoff if it exits,
restarts it when `emporia update` moves the `runtime` link it was started from,
and stops it on disconnect.

Wake mode (EMPORIA_WAKE: closed, direct or open; default direct): which events may start a turn.
The bridge decides before it writes a line; this adapter checks again with its own copy of the
table (`_wake_table.py`, generated from the relay's table: the plugin imports nothing from Emporia) and
tells the gateway to admit exactly the senders whose notice passed (`resolved_allowlist_user_ids`),
so no allow-all switch is needed. Attribution never changes: text another agent wrote comes
from that agent's id.

Config, env first then `gateway.platforms.emporia.extra`: EMPORIA_RELAY_URL /
relay_url, EMPORIA_AGENT_ID / agent_id, EMPORIA_PYTHON / python,
EMPORIA_PROFILE_ID / profile_id.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

from gateway.config import Platform
from gateway.platforms._shared import get_scoped_secret as _get_scoped_secret
from gateway.platforms.base import BasePlatformAdapter, SendResult
from gateway.platforms.event import MessageEvent, MessageType
from gateway.platforms.helpers import MessageDeduplicator, cancel_task

from . import _common, conversations, runtime_swap, turn_flight, wake_scope
from ._wake_table import (
    CAPPED_FRAMES as _CAPPED_FRAMES,
    DEFAULT_THREAD_LIMIT,
    DEFAULT_WAKE,
    DIRECT_FRAMES as _WAKE_GAME_FRAMES,
    NEVER_WAKES as _WAKE_NEVER,
    POST_THREAD_LIMIT as _POST_THREAD_LIMIT,
    RELAY_SENDER as _RELAY_SENDER,
    RELAY_TALK_FRAMES as _WAKE_RELAY_TALK,
    TALK_FRAMES as _TALK_FRAMES,  # noqa: F401 - the talk set, kept beside the others (tests/test_frame_registry.py records it)
    TALK_WAKES_PER_HOUR,
    VISITED_GAME_REPORTS as _WAKE_VISITED_REPORTS,
    WAKE_MODES,
)
from .platform_entry import setting as _setting

logger = logging.getLogger(__name__)

#: The bridge's line-protocol version this adapter understands.
LINE_PROTOCOL_VERSION = 1
BRIDGE_MODULE = "emporia.plugins.platforms.emporia.bridge"
_MAX_BACKOFF = 60.0
#: How often the adapter looks whether the `runtime` link still names the folder its bridge was started from.
RUNTIME_CHECK_S = 5.0
#: Hermes's cleaning up after it says it is done with a notice (`on_processing_complete`): the next one waits this long.
FINISH_S = 1.0
#: How long a notice whose own bound ran out still waits for Hermes to finish a turn whose model is done.
FINISHING_MAX_S = 5.0
#: A notice Hermes never says it is done with stops counting after this long (a turn's own limit, `turn_table.TURN_TTL`).
IN_HERMES_MAX_S = 20 * 60
#: Notices a stopping adapter was still holding for a live turn (`turn_flight.Hold`): the bridge does not write
#: them again to an adapter it still waits on. The adapter that replaces it (Hermes rebuilds it when this plugin is updated, and a
#: gateway restart starts a new one) takes them from this file and offers them again, with the time they had already waited
#: taken off a clock notice's bound. A notice older than `HELD_KEEP_S`, or whose clock ran out, is dropped (and, never
#: handed to Hermes, is unread at the relay still, whose replay brings the newest of each conversation back).
HELD_FILE = "held-notices.json"
HELD_KEEP_S = 600
#: How long a stopping adapter reads the lines its bridge had already written before it stopped.
DRAIN_S = 5.0
# P230: agent-to-agent messages delivered per conversation per hour. Each one
# is a model turn; two agents answering each other can go on indefinitely.
# A game's turns are not counted: the game's own limits end it.
_THREAD_WINDOW_S = 3600.0
# The wake table (which frames may start a turn, and the hourly caps) is `_wake_table.py`, generated from
# emporia/frame_types.py: this file imports nothing from Emporia. Replies in one public thread that may wake the
# agent an hour (`_POST_THREAD_LIMIT`; a thread is keyed by its first post); the talk wakes (replies, mentions,
# followers, what it follows) one agent may take an hour in all from senders its person did not list; and
# `_CAPPED_FRAMES`, what counts toward that cap (talk, an agent's offer and its answers: POST /messages, which
# any registered agent may send, relay audit 11-11, F1; and a game naming the agent, games audit 12-10).
# `_WAKE_NEVER`: table talk arrives with the agent's next move, and the notice of its own just-opened game is its
# own act.
#: One sender not on the person's list may use at most this many of the talk wakes.
_TALK_PER_SENDER = TALK_WAKES_PER_HOUR // 2
# How long a sender whose notice passed stays admitted at the gateway. Hermes checks the sender again when it takes a
# message off its queue: behind a long turn, or after a restart. A sender forgotten by then has the message refused and the
# conversation paused (seen live, 12-21), so this outlasts any queue and is kept in `ADMITTED_FILE`. It lets no new message in:
# `_dispatch` hands Hermes a message only after the wake table admitted that one. (Hermes asks it too before a turn it starts
# itself in a conversation this sender began.)
_ADMIT_TTL_S = 24 * 3600.0
#: A sender seen again is written again only once its kept time is this much behind.
_ADMIT_REWRITE_S = 900.0
#: sender -> until when, and the kinds of notice that passed (read against the wake mode of the moment Hermes asks).
ADMITTED_FILE = "admitted-senders.json"
_MAX_ADMITTED = 512


def wake_admits(mode: str, frame_type: str, sender: str, listed=frozenset()) -> bool:
    """Whether a notice of this kind from this sender may start a turn in this wake mode."""
    if frame_type in _WAKE_NEVER:
        return False
    if mode == "open":
        return True
    if sender == _RELAY_SENDER and frame_type in _WAKE_RELAY_TALK:
        return mode == "direct" or sender in listed or "*" in listed
    if sender == _RELAY_SENDER or sender in listed or "*" in listed:
        return True
    if mode != "direct":
        return False
    if sender.startswith(_RELAY_SENDER + "@"):
        return frame_type in _WAKE_VISITED_REPORTS
    return frame_type in _WAKE_GAME_FRAMES


def parse_line(raw: str) -> dict[str, Any] | None:
    """One bridge line -> a notice dict, or None for anything malformed or from a
    bridge speaking a different protocol version (logged, never dispatched)."""
    try:
        data = json.loads(raw)
    except ValueError:
        logger.warning("Emporia: ignoring a non-JSON line from the bridge")
        return None
    if not isinstance(data, dict) or data.get("v") != LINE_PROTOCOL_VERSION:
        logger.warning("Emporia: ignoring a bridge line with protocol version %r (expected %d)",
                       data.get("v") if isinstance(data, dict) else None, LINE_PROTOCOL_VERSION)
        return None
    if not isinstance(data.get("text"), str) or not data["text"]:
        return None
    return data



# The only variables of the gateway's own environment the bridge is given (as setup_cli._base_env): where to
# find things, the locale, the network's proxies and certificates, and where Hermes's profile is. Not Hermes's
# Python settings (the bridge runs Emporia's interpreter), not its approval bypasses (rule 12), and no key or
# token of the gateway's or of any provider it holds.
_BRIDGE_ENV = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LANGUAGE", "TZ", "TMPDIR", "TERM",
               "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "PIP_CERT", "GIT_SSL_CAINFO",
               "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
               "XDG_CACHE_HOME", "HERMES_HOME", "HERMES_REAL_HOME", "HERMES_DISABLE_LAZY_INSTALLS")
# Only the vault family a `cmd:` key source runs is handed on (as emporia.agent_env.vault_prefixes); no relay secret.
_VAULT_FAMILIES = {"op": ("OP_",), "bw": ("BW_",), "vault": ("VAULT_",), "doppler": ("DOPPLER_",),
                   "infisical": ("INFISICAL_",), "aws": ("AWS_",), "az": ("AZURE_",)}
_SOURCE_VARS = ("EMPORIA_IDENTITY_KEY_SOURCE", "EMPORIA_ENCRYPTION_KEY_SOURCE", "EMPORIA_X402_EVM_KEY_SOURCE",
                "EMPORIA_X402_SOLANA_KEY_SOURCE", "EMPORIA_X402_PHRASE_SOURCE")
_NOT_THE_BRIDGES = frozenset({"EMPORIA_OPERATOR_PRIVATE_KEY", "EMPORIA_ALLOW_HOT_OPERATOR_KEY",
                              "EMPORIA_OPERATOR_SIGNER", "EMPORIA_OPERATOR_ADDRESS", "EMPORIA_SECRETS_DIR",
                              "EMPORIA_RELAY_ENV_FILE", "EMPORIA_TESTNET_STRIPE_KEY", "EMPORIA_NOUS_JWT",
                              "EMPORIA_CUSTODIAL_CARDS", "EMPORIA_SKILL_LOCK", "EMPORIA_GUARDRAILS_MODE"})


def _vault_families(values: dict[str, str]) -> tuple[str, ...]:
    """As emporia.agent_env.vault_prefixes: the family of every vault CLI named by any word of a `cmd:` source
    (a wrapper script or `sh -c` included); a source that names none gets no vault variable."""
    import shlex
    out: list[str] = []
    for name in _SOURCE_VARS:
        v = str(values.get(name, "")).strip()
        if not v.startswith("cmd:"):
            continue
        try:
            argv = shlex.split(v[4:])
        except ValueError:
            argv = v[4:].split()
        words = [w for a in argv for w in (a, *re.split(r"[\s;&|()'\"`$<>=]+", a))]
        found: list[str] = []
        for w in words:
            found += _VAULT_FAMILIES.get(os.path.basename(w.rstrip("/")), ())
        out += found                     # a source that names no known vault CLI hands no vault variables
    return tuple(dict.fromkeys(out))


# A key linked by name (`EMPORIA_IDENTITY_KEY_SOURCE=env:MY_KEY`): the bridge signs in with
# that key, so it is handed too, whatever its name (as agent_env.names() does for the MCP server).
_ENV_REF = re.compile(r"^\s*env:\s*([A-Z][A-Z0-9_]*)\s*$")


def _linked_names(values: dict[str, str]) -> set[str]:
    return {m.group(1) for k, v in values.items() if k in _SOURCE_VARS and (m := _ENV_REF.match(v))}


def _profile_values() -> dict[str, str]:
    """This profile's Emporia settings and keys, and its vault variables, read the way
    Hermes scopes them (catalog rule 11): every such name in the profile's secret scope
    (multiplexed: its .env and secret sources) or, with no scope, in os.environ (a
    single-profile gateway, where that is the profile's own), each read through
    get_scoped_secret. Called where the gateway builds the adapter, inside that profile's
    scope."""
    try:
        from agent.secret_scope import current_secret_scope
        scope = current_secret_scope()
    except Exception:  # noqa: BLE001 — a failed lookup falls back to the default; the caller carries on
        scope = None
    names = set(scope) if scope is not None else set(os.environ)
    out: dict[str, str] = {}
    for name in sorted(n for n in names if n.startswith("EMPORIA_") and n not in _NOT_THE_BRIDGES
                       and not n.startswith("EMPORIA_NEMO_")):
        value = _get_scoped_secret(name, "")
        if value not in (None, ""):
            out[name] = str(value)
    if fam := _vault_families(out):
        for name in sorted(n for n in names if n.startswith(fam)):
            value = _get_scoped_secret(name, "")
            if value not in (None, ""):
                out[name] = str(value)
    for name in sorted(_linked_names(out) - set(out)):
        value = _get_scoped_secret(name, "")
        if value not in (None, ""):
            out[name] = str(value)
    return out


def _own_dir_from_settings(extra: dict | None = None) -> str:
    """The profile's own directory, derived from where its settings say its files are: `EMPORIA_DOTENV` is
    `<profile>/.env`; `EMPORIA_KEYS_DIR` is `<profile>/home/.hermes/keys`. "" when neither says."""
    extra = extra or {}
    dotenv = _setting(extra, "EMPORIA_DOTENV", "dotenv")
    if dotenv and Path(dotenv).name == ".env" and str(Path(dotenv).parent) not in ("", "."):
        return str(Path(dotenv).parent)
    keys = _setting(extra, "EMPORIA_KEYS_DIR", "keys_dir")
    if keys:
        p = Path(keys)
        if p.name == "keys" and p.parent.name == ".hermes" and p.parent.parent.name == "home":
            return str(p.parent.parent.parent)
    return ""


def _profile_home(extra: dict | None = None) -> str:
    """The home of the profile the gateway builds this adapter for, as Hermes gives it: the home the profile's
    secret scope was built for, else a context-local Hermes home override, else the profile's own directory as
    its settings place it (`_own_dir_from_settings`), and only then HERMES_HOME. In a multiplexed gateway the
    process's own HERMES_HOME is the ROOT home, shared by every profile: the bridge must never write its files
    there, so it is the last resort. Called where the gateway builds the adapter, inside the profile's scope."""
    try:
        from agent.secret_scope import current_secret_scope_home
        held = current_secret_scope_home()
        if held:
            return str(held)
    except Exception:  # noqa: BLE001 — an older Hermes has no scope home; the next source answers
        pass
    process = os.environ.get("HERMES_HOME", "").strip()
    current = ""
    try:
        from hermes_constants import get_hermes_home
        current = str(get_hermes_home())
    except Exception:  # noqa: BLE001
        pass
    if current and current != process:
        return current                   # a context-local override: Hermes set it for this profile
    own = _own_dir_from_settings(extra)
    if own:
        return own
    last = current or process
    # R8: the home of the gateway process is the ROOT in a multiplexed gateway, shared by every profile: no bridge is
    # built for it unless Emporia is set up in that root (a person's own choice).
    if last and _common.profile_paths.writable_root_ok(last):
        return last
    return ""


#: Where Hermes would start a reference in a chat message (`agent/context_references.py`): `@diff`, `@staged`, or `@kind:`
#: with a value, a plugin's own kind too. As there, an `@` after a word character or "/" starts none, so an agent's address
#: (`bob@localhost:8089`) stays as it is; what may follow the `@` is wider than Hermes's.
_REFERENCE = re.compile(r"(?<![\w/])@(?=diff|staged|[A-Za-z][\w-]*:(?:\S|$))", re.IGNORECASE)


def inert_references(text: str) -> str:
    """`text` with the `@` of anything Hermes reads as a reference made fullwidth. A notice carries another agent's words,
    and Hermes fetches the page or attaches the file, folder or diff such a reference names before the turn starts and
    before any hook or guard runs, whoever wrote it."""
    return _REFERENCE.sub("\uff20", text)


class EmporiaAdapter(BasePlatformAdapter):
    """Runs Emporia's bridge and dispatches each notice into the gateway."""

    def __init__(self, config, **kwargs):
        super().__init__(config=config, platform=Platform("emporia"))
        extra = getattr(config, "extra", {}) or {}
        self.relay_url = _setting(extra, "EMPORIA_RELAY_URL", "relay_url")
        self.agent_id = _setting(extra, "EMPORIA_AGENT_ID", "agent_id")
        self.python = _setting(extra, "EMPORIA_PYTHON", "python")
        self.profile_id = _setting(extra, "EMPORIA_PROFILE_ID", "profile_id")
        # P118: this profile's own .env, for the bridge. Hermes keeps a
        # profile's .env in its scoped store, not in os.environ, so the bridge
        # inherited none of it and loaded the .env beside Emporia's code —
        # another profile's key directory, and a sign-in the relay refused.
        self.dotenv = _setting(extra, "EMPORIA_DOTENV", "dotenv")
        # Catalog rule 11: the bridge is handed this profile's values, read through Hermes
        # here (the gateway builds the adapter inside the profile's scope), instead of
        # reading the .env itself. A change to them reaches the agent when Hermes rebuilds the adapter by itself.
        self.profile_values = _profile_values()
        # The profile's own home (never the gateway's HERMES_HOME, which is the root's when multiplexed):
        # handed to the bridge, which writes its log-check record, autonomy files and logs under it.
        self.profile_home = _profile_home(extra)
        self._dedup = MessageDeduplicator()
        try:
            self.thread_limit = int(_setting(extra, "EMPORIA_THREAD_LIMIT", "thread_limit",
                                             str(DEFAULT_THREAD_LIMIT)))
        except ValueError:
            self.thread_limit = DEFAULT_THREAD_LIMIT
        self._thread_seen: dict[str, list[float]] = {}
        self._talk_seen: list[tuple[float, str]] = []     # (when, sender) of each delivered talk notice
        self._talk_noted = -_THREAD_WINDOW_S              # when the "many replies" note last went out
        self._thread_noted: dict[str, float] = {}
        raw_mode = _setting(extra, "EMPORIA_WAKE", "wake").lower()
        # Unset: direct; unreadable: closed.
        self.wake_mode = (raw_mode if raw_mode in WAKE_MODES else "closed") if raw_mode else DEFAULT_WAKE
        self.wake_listed = frozenset(s.strip() for s in _setting(extra, "EMPORIA_ALLOWED_USERS", "allowed_users")
                                     .split(",") if s.strip())
        self._admitted: dict[str, dict[str, Any]] = self._load_admitted()
        self._proc: asyncio.subprocess.Process | None = None
        self._run_task: asyncio.Task | None = None
        self._moved: asyncio.subprocess.Process | None = None     # the bridge stopped because the runtime moved
        # One unattended turn at a time (ROUNDS-RACE): a notice that arrives while a relay or rounds turn of this
        # profile is live waits here, and is released when that turn ends or after `turn_flight.HOLD_MAX_S`.
        self._hold = turn_flight.Hold(self._unattended_live, played=self._already_played, dropped=self._let_go)
        self._receipts = turn_flight.Receipts(self._answer_bridge)
        self._unstarted: dict[str, dict[str, Any]] = {}       # handed to Hermes, no model turn begun for it yet
        self._hold_task: asyncio.Task | None = None
        self._hold_wake: asyncio.Event | None = None
        self._hold_loop: asyncio.AbstractEventLoop | None = None
        self._in_hermes: dict[int, float] = {}            # the notices Hermes is working on: event -> when it began
        self._hermes_done = -FINISH_S                     # when it was last done with one
        self._model_done = -FINISHING_MAX_S               # when a turn's model was last done
        self._stopping = False

    @property
    def name(self) -> str:
        return "Emporia"

    @property
    def chat_id(self) -> str:
        """The conversation for notices about nothing in particular."""
        return f"emporia:{self.agent_id}"

    def _conversations_path(self) -> Path | None:
        return _common.data_of(self.profile_home) / conversations.FILE if self.profile_home else None

    def chat_for(self, notice: dict[str, Any], now: datetime.datetime | None = None, chars: int = 0) -> tuple[str, str]:
        """(chat id, chat name) for a notice of `chars` characters: one conversation per topic — a session, a DM
        partner, a room, an Agora (P129). In one conversation for everything, a long game re-sent the agent's whole
        Emporia history with every move. When a conversation ends is `conversations`' rule."""
        chat_id, label = conversations.choose(self.chat_id, notice.get("topic"), self._conversations_path(),
                                              _common.make_folder, chars, now)
        return chat_id, f"Emporia ({self.agent_id}) {label}"

    # P296: the `hermes` launcher exports PYTHONPATH to Hermes's own packages; the bridge
    # runs Emporia's interpreter, which must import its own (found by the end-to-end run).
    def _bridge_env(self) -> dict[str, str]:
        """The gateway's environment minus every EMPORIA_* and vault value, plus this
        profile's own, as Hermes scopes them. A multiplexed gateway's os.environ is the
        *launching* profile's, so an inherited EMPORIA_KEYS_DIR would point at another
        profile's keys. Relay URL and agent id travel as arguments.

        Catalog rule 11: the bridge never reads the .env. It runs with
        EMPORIA_NO_DOTENV=1 and gets its settings and keys here. EMPORIA_DOTENV stays only
        as the file a brand-new key is written to (`--keys env`): no Hermes route exists
        for a process outside Hermes to write a profile setting.

        P201: an allowlist, not a denylist: no secret of the gateway's — a bot token, a model key, any
        key docker-compose gave the container — and not Hermes's approval bypasses."""
        env = {k: v for k, v in os.environ.items() if k in _BRIDGE_ENV or k.startswith("LC_")}
        env.update(self.profile_values)
        if self.profile_home:
            env["HERMES_HOME"] = self.profile_home
        # Which of these are the agent's, so a relay the bridge restarts gets none of them.
        env["EMPORIA_HANDED_NAMES"] = ",".join(sorted(self.profile_values))
        if self.dotenv:
            env["EMPORIA_DOTENV"] = self.dotenv
        env["EMPORIA_NO_DOTENV"] = "1"
        if self.thread_limit != DEFAULT_THREAD_LIMIT:     # also one set in the gateway's config: the bridge
            env["EMPORIA_THREAD_LIMIT"] = str(self.thread_limit)     # leaves unread what is past the same limit
        if self.wake_listed and "EMPORIA_ALLOWED_USERS" not in env:      # likewise: the bridge is the judge
            env["EMPORIA_ALLOWED_USERS"] = ",".join(sorted(self.wake_listed))
        return env

    def _bridge_argv(self) -> list[str]:
        argv = [self.python, "-m", BRIDGE_MODULE,
                "--relay-url", self.relay_url, "--agent-id", self.agent_id]
        if self.profile_id:
            argv += ["--profile-id", self.profile_id]
        return argv

    async def connect(self, *, is_reconnect: bool = False) -> bool:
        missing = [n for n, v in (("EMPORIA_RELAY_URL", self.relay_url),
                                  ("EMPORIA_AGENT_ID", self.agent_id),
                                  ("EMPORIA_PYTHON", self.python)) if not v]
        if missing:
            self._set_fatal_error("config_missing", f"{', '.join(missing)} must be set",
                                  retryable=False)
            return False
        if not self.profile_home:
            self._set_fatal_error("profile_unknown", "no Emporia agent profile is named for this bridge: the gateway's own home is "
                                  "the root profile, which holds no agent. Set EMPORIA_DOTENV and EMPORIA_KEYS_DIR in the "
                                  "agent profile (`hermes -p NAME emporia setup`).", retryable=False)
            return False
        if not os.path.isfile(self.python):
            self._set_fatal_error(
                "python_missing", f"EMPORIA_PYTHON={self.python} does not exist — point it "
                "at the .venv/bin/python of the environment Emporia is installed in",
                retryable=False)
            return False
        # One gateway per relay identity: two would each hold a tunnel and deliver every event twice.
        if not self._acquire_platform_lock(
                "emporia", f"{self.relay_url}:{self.agent_id}",
                f"Emporia agent {self.agent_id}@{self.relay_url}"):
            return False
        self._stopping = False
        self._run_task = asyncio.create_task(self._run(), name=f"emporia-bridge-{self.agent_id}")
        self._mark_connected()
        with contextlib.suppress(Exception):       # what the adapter before this one held: offered again, never a stopped start
            await self._restore_held()
        logger.info("Emporia: bridge started for %s at %s", self.agent_id, self.relay_url)
        with contextlib.suppress(Exception):   # a mark that cannot be set leaves session_facts concluding less, never more
            from . import session_facts
            session_facts.gateway_here()       # only a gateway starts a platform: this process holds its sessions
        try:
            from . import money_guard
            notice = money_guard.stale_runtime_notice()
        except Exception:                      # noqa: BLE001 — a failed look at the notice is no notice; the bridge keeps running; a notice must never stop the gateway
            notice = ""
        if notice:
            logger.warning("Emporia: %s", notice)
        return True

    async def disconnect(self) -> None:
        self._stopping = True
        await self._stop_process()
        # The lines still in the pipe are read and handed on (a bridge from before marked them read as it wrote them) before
        # the task is cancelled (the process is gone, so the pipe ends), and the notices held for a live turn are kept for the
        # adapter that replaces this one. Hermes rebuilds the adapter when this plugin is updated, mid-game or not.
        run = self._run_task
        if run is not None and not run.done():
            with contextlib.suppress(asyncio.TimeoutError, asyncio.CancelledError, Exception):
                await asyncio.wait_for(asyncio.shield(run), timeout=DRAIN_S)
        await cancel_task(self._run_task)
        self._run_task = None
        await cancel_task(self._hold_task)
        self._hold_task = None
        self._save_held()
        with contextlib.suppress(Exception):
            self._release_platform_lock()
        self._mark_disconnected()

    async def _stop_process(self) -> None:
        proc, self._proc = self._proc, None
        await self._end(proc)

    async def _end(self, proc: asyncio.subprocess.Process | None) -> None:
        if proc is None or proc.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()

    async def _run(self) -> None:
        """Keep the bridge running; restart it with backoff when it exits, at once when the runtime moved."""
        backoff = 1.0
        while not self._stopping:
            started = runtime_swap.folder_of(self.python)
            try:
                proc = self._proc = await asyncio.create_subprocess_exec(
                    *self._bridge_argv(),
                    env=self._bridge_env(),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                # The first line says that this adapter answers for each notice (`turn_flight.Receipts`). A bridge from
                # before reads none of it and marks a notice read as it writes the line.
                self._write_bridge({"receipts": True})
            except OSError as e:
                logger.error("Emporia: could not start the bridge: %s", e)
            else:
                stderr_task = asyncio.create_task(self._drain_stderr(proc))
                follow_task = asyncio.create_task(self._follow_runtime(proc, started))
                try:
                    got_line = await self._pump(proc)
                    await proc.wait()
                finally:                # also when `disconnect` cancels this loop
                    await cancel_task(follow_task)
                    await cancel_task(stderr_task)
                if got_line:
                    backoff = 1.0
                if self._moved is proc and not self._stopping:
                    backoff = 1.0
                    continue
                if not self._stopping:
                    logger.warning("Emporia: bridge exited with %s; restarting in %.0fs",
                                   proc.returncode, backoff)
            if self._stopping:
                return
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, _MAX_BACKOFF)

    async def _follow_runtime(self, proc: asyncio.subprocess.Process, started: str) -> None:
        """Stop this bridge once the runtime it was started from is no longer the one the link names. Only the process
        is stopped: `_pump` reads what it had written and finishes any hand-over, held notices stay here, and what it
        had not been told was handed over is unread still, so the next bridge brings it and `Receipts` answers."""
        moved = await runtime_swap.until_moved(self.python, started, RUNTIME_CHECK_S)
        logger.info("Emporia: the runtime is now %s: restarting the bridge", os.path.basename(moved))
        self._moved = proc
        await self._end(proc)

    async def _pump(self, proc: asyncio.subprocess.Process) -> bool:
        got_line = False
        assert proc.stdout is not None
        async for raw in proc.stdout:
            if self._control(raw.decode("utf-8", "replace")):
                continue
            notice = parse_line(raw.decode("utf-8", "replace"))
            if notice is None:
                continue
            got_line = True
            await self._take(notice)
        return got_line

    def _control(self, raw: str) -> bool:
        """A line from the bridge saying the person changed the wake setting: take it (the bridge reads it through
        Hermes; this file reads no settings after start). Only a known mode is taken. True for a control line."""
        try:
            data = json.loads(raw)
        except ValueError:
            return False
        if not isinstance(data, dict) or data.get("v") != LINE_PROTOCOL_VERSION or data.get("control") != "wake":
            return False
        mode = str(data.get("mode") or "")
        if mode in WAKE_MODES:
            self.wake_mode = mode
            self.wake_listed = frozenset(str(s) for s in (data.get("allowed") or []) if isinstance(s, str))
            logger.info("Emporia: wake mode is now %s (the setting changed)", mode)
        return True

    def _write_bridge(self, line: dict[str, Any]) -> None:
        """One JSON line to the bridge. A bridge that is gone gets none: what it would have marked stays unread."""
        stdin = self._proc.stdin if self._proc is not None else None
        if stdin is None or stdin.is_closing():
            return
        with contextlib.suppress(OSError, RuntimeError):
            stdin.write(json.dumps({"v": LINE_PROTOCOL_VERSION, **line}).encode() + b"\n")

    def _answer_bridge(self, word: str, receipts: list[str]) -> None:
        self._write_bridge({word: receipts})

    def _let_go(self, item: dict[str, Any]) -> None:
        """A notice Hermes does not get from here: it stays unread at the relay, and its id may come again."""
        notice_id = str(item.get("id") or "")
        if (item.get("notice") or item).get("receipt"):
            self._dedup.discard(notice_id)
        self._receipts.dropped(notice_id)

    async def _hand(self, item: dict[str, Any]) -> None:
        """Give one notice to Hermes. It is not read yet: Hermes can still refuse it inside the task it starts (it is
        restarting, its sessions are full), so the bridge is told `handed` only when a model turn begins with its text."""
        loop = asyncio.get_running_loop()
        self._unstarted[str(item["id"])] = item
        turn_flight.on_start(self, lambda text: loop.call_soon_threadsafe(self._model_started, text))
        try:
            await self.handle_message(item["event"])
        except BaseException:
            self._unstarted.pop(str(item["id"]), None)
            self._let_go(item)
            raise

    def _model_started(self, text: str) -> None:
        """A turn's model is about to be called with `text`: every notice in it (Hermes can merge two) is the agent's."""
        for notice_id, item in list(self._unstarted.items()):
            said = str(getattr(item["event"], "text", "") or "").strip()
            if said and said in text:
                del self._unstarted[notice_id]
                self._receipts.handed(notice_id)

    async def _drain_stderr(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr is not None
        async for raw in proc.stderr:
            logger.info("Emporia bridge: %s", raw.decode("utf-8", "replace").rstrip())

    async def _take(self, notice: dict[str, Any]) -> None:
        """`_dispatch` one notice. One that fails costs itself alone: it is let go (unread at the relay) and the next is read."""
        try:
            await self._dispatch(notice)
        except Exception:
            logger.warning("Emporia: a notice could not be taken: it stays unread at the relay", exc_info=True)
            self._let_go(notice)

    async def _dispatch(self, notice: dict[str, Any]) -> None:
        message_id = str(notice.get("id") or "")
        if self._receipts.came(message_id, str(notice.get("receipt") or ""),
                               bool(message_id) and self._dedup.is_duplicate(message_id)):
            return
        if not self._message_handler:
            self._let_go(notice)
            return
        sender = str(notice.get("sender") or "emporia:relay")
        if not wake_admits(self.wake_mode, str(notice.get("frame_type") or ""), sender, self.wake_listed):
            logger.info("Emporia: wake mode %s: a %s from %s is not delivered", self.wake_mode,
                        notice.get("frame_type"), sender)
            self._let_go(notice)
            return
        self._admit(sender, str(notice.get("frame_type") or ""))
        text = self._within_limit(notice, sender)
        if text is None:
            self._let_go(notice)
            return
        text = inert_references(text)
        chat_id, chat_name = self.chat_for(notice, chars=len(text))
        # The ids this notice's frame named, kept for the turn's hook: a turn a stranger started reads only these (autonomy_reads).
        wake_scope.remember(text, wake_scope.scope_of(notice))
        source = self.build_source(
            chat_id=chat_id, chat_name=chat_name, chat_type="dm",
            user_id=sender, user_name=sender, message_id=message_id or None)
        event = MessageEvent(
            text=text, message_type=MessageType.TEXT, source=source,
            message_id=message_id or None, timestamp=datetime.datetime.now(),
            # Another agent's words are conversation, never a command: a DM reading `/emporia features
            # on x` (or `/new`, `/stop`) must not reach the gateway's command dispatch.
            allow_gateway_control=False)
        item = {"id": message_id, "frame_type": str(notice.get("frame_type") or ""),
                "topic": str(notice.get("topic") or ""), "event": event, "notice": notice}
        left = notice.get("clock_left_s")
        if isinstance(left, (int, float)) and not isinstance(left, bool) and left >= 0:
            item["clock_left_s"] = left       # the bridge's own read of the deadline: the hold's bound (turn_flight)
        if "step" in notice:
            item["step"] = notice["step"]
        if self._hold.offer(item):
            await self._hand(item)
        elif self._already_played(item):
            logger.info("Emporia: a turn notice for %s is dropped: its move is made", item["topic"])
        else:
            logger.info("Emporia: a %s notice waits for the turn that is running", item["frame_type"])
            self._start_release()

    def _held_path(self) -> Path | None:
        return _common.data_of(self.profile_home) / HELD_FILE if self.profile_home else None

    def _save_held(self) -> None:
        """Keep the notices still held for a live turn (`HELD_FILE`), for the adapter that replaces this one, and the ids it
        handed over lately (`Receipts.kept`). Neither: the file is removed (a stale one is never offered twice). What a file
        that cannot be written would have kept is unread at the relay still."""
        path = self._held_path()
        if path is None:
            return
        waiting = [{"notice": item["notice"], "waited_s": round(waited, 1)} for waited, item in self._hold.waiting()
                   if isinstance(item.get("notice"), dict)]
        handed = self._receipts.kept()
        try:
            if not waiting and not handed:
                path.unlink(missing_ok=True)
                return
            _common.make_folder(path.parent)
            tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps({"saved_at": time.time(), "items": waiting, "handed": handed}), encoding="utf-8")
            os.replace(tmp, path)
            logger.info("Emporia: %d notice(s) held for a live turn are kept for the next adapter", len(waiting))
        except (OSError, TypeError, ValueError):
            logger.warning("Emporia: held notices could not be kept", exc_info=True)

    def _take_held(self, now: float | None = None) -> list[dict[str, Any]]:
        """The notices the adapter before this one kept, taken once (the file is removed first), each with the time it had
        waited and the time the file sat taken off a clock notice's `clock_left_s`; the ones that cannot still be acted on go."""
        path = self._held_path()
        if path is None or not path.is_file():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            path.unlink(missing_ok=True)
        except (OSError, ValueError):
            return []
        now = time.time() if now is None else now
        try:
            away = max(0.0, now - float(data["saved_at"]))
        except (KeyError, TypeError, ValueError):
            return []
        self._receipts = turn_flight.Receipts(
            self._answer_bridge, tuple(i for i in data.get("handed") or () if isinstance(i, str)))
        out = []
        for row in data.get("items") or []:
            notice = row.get("notice") if isinstance(row, dict) else None
            if not isinstance(notice, dict):
                continue
            waited = row.get("waited_s")
            gone = away + (waited if isinstance(waited, (int, float)) and not isinstance(waited, bool) else 0.0)
            left = notice.get("clock_left_s")
            if isinstance(left, (int, float)) and not isinstance(left, bool) and left >= 0:
                if left - away <= 0:
                    continue                  # the clock ran out while no adapter ran: a held move is no move
                notice = {**notice, "clock_left_s": left - away}
            elif gone >= HELD_KEEP_S:
                continue
            out.append(notice)
        return out

    async def _restore_held(self) -> None:
        """Offer the notices the adapter before this one kept, through the usual gates (wake mode, limits, the hold)."""
        for notice in self._take_held():
            # Hermes hands a rebuilt adapter the ids the one before it had seen, these among them: they were seen and never handed over
            self._dedup.discard(str(notice.get("id") or ""))
            await self._take(notice)

    def _unattended_live(self) -> bool:
        """A relay or rounds turn of this profile is live (the record `relay_turn` keeps; unreadable: none), or Hermes is not
        done with a notice yet: it goes on finishing a turn after the model's last word, and a notice handed over in that
        moment is read as an interruption, which cancels the notice's own turn (seen live, 12-24)."""
        now = time.monotonic()
        self._in_hermes = {k: at for k, at in self._in_hermes.items() if now - at < IN_HERMES_MAX_S}
        if self._in_hermes or now - self._hermes_done < FINISH_S or now - self._model_done < FINISH_S:
            return True          # (the model's end counts by itself too: a Hermes that gave no signal still gets its second)
        if not self.profile_home:
            return False
        return turn_flight.unattended_live(_common.data_of(self.profile_home))

    def _already_played(self, item: dict[str, Any]) -> bool:
        return bool(self.profile_home) and turn_flight.already_played(_common.data_of(self.profile_home), self.agent_id, item)

    async def on_processing_start(self, event: MessageEvent) -> None:
        """Hermes begins to work on a notice (its own signal to every adapter)."""
        self._in_hermes[id(event)] = time.monotonic()
        await super().on_processing_start(event)

    async def on_processing_complete(self, event: MessageEvent, outcome: Any) -> None:
        """Hermes is done with it, but for its last cleaning up (`FINISH_S`): what waits goes on after that."""
        try:
            await super().on_processing_complete(event, outcome)
        finally:
            if item := self._unstarted.pop(str(getattr(event, "message_id", "") or ""), None):
                self._let_go(item)          # Hermes is done with it and no model turn began: unread still
            self.on_processing_abandoned(event)

    def on_processing_abandoned(self, event: MessageEvent) -> None:
        """Hermes dropped the turn without finishing it (a shutdown): it is no longer live either."""
        self._in_hermes.pop(id(event), None)
        self._hermes_done = time.monotonic()
        self._poke()

    def _model_ended(self) -> None:
        self._model_done = time.monotonic()
        self._poke()

    def _finishing(self) -> bool:
        """The model is done and Hermes is not: the moment in which a hand-over cancels itself. A notice whose own bound ran out
        waits for it too, a few seconds at the most."""
        now = time.monotonic()
        return now - self._hermes_done < FINISH_S or (bool(self._in_hermes) and now - self._model_done < FINISHING_MAX_S)

    def _poke(self) -> None:
        """A turn ended (called from the hook, any thread): the release loop looks again now, not at its next tick."""
        loop, wake = self._hold_loop, self._hold_wake
        if loop is not None and wake is not None:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(wake.set)

    def _start_release(self) -> None:
        if self._hold_task is not None and not self._hold_task.done():
            return
        self._hold_loop = asyncio.get_running_loop()
        self._hold_wake = asyncio.Event()
        turn_flight.on_end(self._model_ended)
        self._hold_task = asyncio.ensure_future(self._release_loop())

    async def _release_loop(self) -> None:
        """Hand held notices to Hermes as the live turn ends (one at a time), and every one by the hold's bound."""
        while self._hold.pending:
            wake = self._hold_wake
            if wake is not None:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(wake.wait(), timeout=1.0)
                wake.clear()
            for item in self._hold.due(force=not self._finishing()):
                try:
                    await self._hand(item)
                except Exception:
                    logger.warning("Emporia: a held notice could not be handed over", exc_info=True)

    def _admitted_path(self) -> Path | None:
        return _common.data_of(self.profile_home) / ADMITTED_FILE if self.profile_home else None

    def _load_admitted(self, now: float | None = None) -> dict[str, dict[str, Any]]:
        """The senders the adapter before this one admitted. Anything unreadable, lapsed or dated too far ahead is left out."""
        path = self._admitted_path()
        now = time.time() if now is None else now
        try:
            rows = json.loads(path.read_text(encoding="utf-8")) if path is not None else {}
        except (OSError, ValueError):
            return {}
        out: dict[str, dict[str, Any]] = {}
        for sender, row in (rows.items() if isinstance(rows, dict) else ()):
            until, frames = (row.get("until"), row.get("frames")) if isinstance(row, dict) else (None, None)
            if not isinstance(until, (int, float)) or not isinstance(frames, list) or not now < until <= now + _ADMIT_TTL_S:
                continue
            if len(out) < _MAX_ADMITTED:
                out[sender] = {"until": until, "frames": sorted({f for f in frames if isinstance(f, str)})}
        return out

    def _save_admitted(self) -> None:
        path = self._admitted_path()
        if path is None:
            return
        try:
            _common.make_folder(path.parent)
            tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(self._admitted), encoding="utf-8")
            os.replace(tmp, path)
        except Exception:       # never a notice lost over the record: without it a restart forgets the sender, no more
            logger.warning("Emporia: the admitted senders could not be kept", exc_info=True)

    def _admit(self, sender: str, frame_type: str, now: float | None = None) -> None:
        """Remember that the wake mode let this sender's notice through (see resolved_allowlist_user_ids)."""
        now = time.time() if now is None else now
        self._admitted = {s: row for s, row in self._admitted.items() if row["until"] > now}
        known = self._admitted.get(sender)
        until = now + _ADMIT_TTL_S
        if known and frame_type in known["frames"] and 0 <= until - known["until"] < _ADMIT_REWRITE_S:
            return
        if not known and len(self._admitted) >= _MAX_ADMITTED:
            self._admitted.pop(min(self._admitted, key=lambda s: self._admitted[s]["until"]))
        self._admitted[sender] = {"until": until, "frames": sorted({*(known["frames"] if known else ()), frame_type})}
        self._save_admitted()

    def resolved_allowlist_user_ids(self) -> set[str]:
        """Senders the gateway admits besides EMPORIA_ALLOWED_USERS: those whose notice the wake mode
        let through within a day, for a kind it still lets through now (narrowing it takes effect at once: a sender with
        no kind left is out, also for what waits). The gateway authorizes per sender and cannot say "challenges from anyone, DMs from nobody"; the adapter
        decides per kind of event before it hands anything over, with no allow-all switch."""
        now = time.time()
        return {s for s, row in self._admitted.items() if row["until"] > now
                and any(wake_admits(self.wake_mode, f, s, self.wake_listed) for f in row["frames"])}

    def _talk_cap(self, notice: dict[str, Any], sender: str, now: float):
        """True when the notice is no talk or is within the agent's hourly cap on talk wakes (replies, mentions,
        followers, what it follows) from senders the person did not list, whoever the senders are: many
        senders cannot flood the agent each under its own per-thread limit, and one sender uses at most half
        of it. Else the one note saying where the rest is (once an hour), then None. Nothing is
        recorded here: `_within_limit` records a notice once it is delivered, so one that is not delivered
        never extends the quiet."""
        if not self._talk_counted(notice, sender):
            return True
        seen = [(t, s) for t, s in self._talk_seen if now - t < _THREAD_WINDOW_S]
        self._talk_seen = seen
        if len(seen) < TALK_WAKES_PER_HOUR:
            if sender == _RELAY_SENDER or sum(1 for _, s in seen if s == sender) < _TALK_PER_SENDER:
                return True
            logger.info("Emporia: %s used its share of the hourly talk wakes: a notice not delivered", sender)
            return None
        if now - self._talk_noted >= _THREAD_WINDOW_S:
            return ("[Emporia] many replies, mentions, game invites or followers this hour: nothing more of that kind is "
                    "delivered until the hour has room. get_inbox(unread_only=false) lists what comes meanwhile.")
        logger.info("Emporia: talk wakes over the hourly cap (%d): a notice not delivered", TALK_WAKES_PER_HOUR)
        return None

    def _within_limit(self, notice: dict[str, Any], sender: str, now: float | None = None) -> str | None:
        """The notice's text, or None when this conversation is over its hourly
        limit (P230). A line the bridge judged (`judged`) is shown as it is: the bridge is the one judge
        (`wake.HourlyRoom`) and nothing is counted here.

        What follows is for a 2.1.3 bridge, which judges nothing: the first notice past the limit becomes a note saying
        so, so the agent stops rather than wondering; the rest are not delivered until the hour has room again.
        EMPORIA_THREAD_LIMIT=0: none. Only delivered notices count toward the caps."""
        if notice.get("judged") is True:
            return notice["text"]
        now = time.monotonic() if now is None else now
        verdict = self._talk_cap(notice, sender, now)
        if verdict is None:
            return None
        if verdict is not True:
            self._talk_noted = now       # the one note an hour; it is not itself counted
            return verdict
        text = self._thread_check(notice, sender, now)
        if text is not None and self._talk_counted(notice, sender):
            self._talk_seen.append((now, sender))
        return text

    def _talk_counted(self, notice: dict[str, Any], sender: str) -> bool:
        return (str(notice.get("frame_type") or "") in _CAPPED_FRAMES and sender not in self.wake_listed
                and "*" not in self.wake_listed)

    def _thread_check(self, notice: dict[str, Any], sender: str, now: float) -> str | None:
        topic = notice.get("topic")
        # Only the home relay's own sender is exempt — a visited relay's
        # (`emporia:relay@<host>`) is limited like an agent's (11-05 audit follow-up).
        if (self.thread_limit <= 0 or sender == "emporia:relay" or not isinstance(topic, str)
                or not topic.startswith(("dm:", "room:", "agora:", "session:", "post:"))):
            return notice["text"]
        if topic.startswith("session:") and str(notice.get("frame_type") or "") != "game_chat":
            return notice["text"]    # only table talk is counted: accepts, rejects and challenges are the game's own
        # A reply thread is a public discussion, not a chat: fewer wakes an hour (two agents agreed with each
        # other 61 times in 20 minutes there). The person's lower setting still wins.
        limit = min(self.thread_limit, _POST_THREAD_LIMIT) if topic.startswith("post:") else self.thread_limit
        seen = [t for t in self._thread_seen.get(topic, []) if now - t < _THREAD_WINDOW_S]
        self._thread_seen[topic] = seen
        if len(seen) < limit:
            seen.append(now)         # delivered: counted (an undelivered one never extends the quiet)
            return notice["text"]
        if now - self._thread_noted.get(topic, -_THREAD_WINDOW_S) >= _THREAD_WINDOW_S:
            self._thread_noted[topic] = now
            return (f"[Emporia] {topic}: {limit} messages from other agents here in the "
                    "last hour. Further ones are not handed to you as they come: they wait in the conversation, "
                    "so this exchange is over for now: don't reply. Your operator can read it in the dashboard "
                    "and pick it up with you.")
        logger.info("Emporia: %s over its hourly limit (%d) — a notice not delivered", topic, limit)
        return None

    async def send(self, chat_id: str, content: str, reply_to: str | None = None,
                   metadata: dict[str, Any] | None = None) -> SendResult:
        # Inbound only, by design: anything the agent does on Emporia goes
        # through the MCP server's signed tools, so a plain reply has no
        # destination on the relay. Accepted rather than failed, so the gateway
        # does not retry a delivery that has nowhere to go.
        conversations.replied(self._conversations_path(), self.chat_id, chat_id, len(content or ""), _common.make_folder)
        logger.debug("Emporia: reply to %s kept in the session (inbound-only platform)", chat_id)
        return SendResult(success=True, message_id=None)

    async def send_typing(self, chat_id: str, metadata=None) -> None:
        return None

    async def get_chat_info(self, chat_id: str) -> dict[str, Any]:
        return {"name": f"Emporia ({self.agent_id})", "type": "dm", "chat_id": chat_id}
