"""One deterministic environment for the whole suite, pinned before emporia loads (P60).

`test_emporia.py` already pinned five permissive flags at module scope, with a
comment noting "profile .env may have stricter settings". That was right about
the flags and stopped short of the rest. Measured: on a developer machine the
profile `.env` injects **ten** further variables into every test run, some of
them live credentials —

    NVIDIA_API_KEY      OPENROUTER_API_KEY
    EMPORIA_AGENT_ID    EMPORIA_RELAY_URL
    EMPORIA_GUARDRAILS_MODE

Two consequences, and the second is what P51r ran into:

1. **The suite runs with production secrets in scope.** P46 established that a
   mocked `httpx.AsyncClient.post` accepts every URL equally — so a test that
   forgets a mock reaches the real service, and here it would arrive holding a
   real key. Pinning obvious dummies means a missed mock fails loudly on
   authentication instead of quietly succeeding against someone's account.

2. **The suite behaves differently in CI, where none of these exist.** A test
   that passes locally only because the developer's environment supplies a
   setting does nothing in CI; pinning the environment here stops that.

Why this works: since P55, `emporia.config.load_profile_dotenv()` merges with
**setdefault** semantics — a value already in the environment always wins. A
conftest is imported by pytest before any test module, so pinning here happens
before the merge can fill anything in, and the suite's environment is whatever
this file says it is on every machine.

`test_installer.py` gets the same treatment for free, which module-scope setup
in `test_emporia.py` never gave it.
"""

from __future__ import annotations

import pytest

import itertools
import os
import shutil
import socket
import sys
import tempfile
from pathlib import Path

# Allow running from the repo root without installing.
_src = str(Path(__file__).parent.parent / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)
# Review pass (11-05): and for the suite's own subprocesses (`sys.executable -c ...`). The
# venv's `emporia` is an editable install of the main checkout, so in a git worktree every
# subprocess test imported the main checkout's code, not the tree under test, and passed
# whatever the worktree's change was.
os.environ["PYTHONPATH"] = os.pathsep.join(p for p in (_src, os.environ.get("PYTHONPATH", "")) if p)

# P275: imported as `tests.conftest` this module would run a second time — a
# second TEST_ROOT, with os.environ pointed at it — and later tests then read
# and write a different database than the one the suite set up (three tests in
# test_emporia found it empty). Import it as `conftest`, as every test does.
if __name__ != "conftest":
    raise ImportError("import the suite's conftest as `conftest`, not as " + repr(__name__))

# One throwaway root for every artifact this run writes (logs, audit, DB),
# honouring TMPDIR so CI sandboxes and hosts without a writable /tmp both work.
TEST_ROOT = Path(tempfile.mkdtemp(prefix="emporia_test_"))
TEST_DB = str(TEST_ROOT / "emporia_test.sqlite3")

# Written into os.environ below. Anything absent here is whatever the profile
# .env supplies, which is the situation this file exists to end — so a new
# config variable the relay reads belongs in this table, not in ambient state.
TEST_ENVIRONMENT: dict[str, str] = {
    # Where this run's artifacts go.
    "EMPORIA_DB_PATH": TEST_DB,
    # P99: keys too. The throwaway key directory used to be a fixture in
    # test_emporia.py, so any other test file run on its own generated its
    # agents' keys in the developer's real ~/.hermes/keys -- hundreds of them,
    # found there. The variable covers code that reads it at import and
    # subprocesses; the fixture below covers anything imported before this ran.
    "EMPORIA_KEYS_DIR": str(TEST_ROOT / "keys"),
    "EMPORIA_LOG_DIR": str(TEST_ROOT / "logs"),
    "EMPORIA_AUDIT_DIR": str(TEST_ROOT / "audit"),

    # Permissive gates. Tests that verify the *gated* behaviour opt back in with
    # patch.dict or by patching the module global (several are computed once at
    # import and will not re-read the variable).
    "EMPORIA_REQUIRE_CHALLENGE": "0",
    # The games a relay offers (`EMPORIA_GAMES`): the recommended set and the three opt-in ones, so the suite's relay takes
    # every game it plays. Tests of the setting itself change or unset it.
    "EMPORIA_GAMES": "default,cv-auction,two-thirds,tesseract-v1,spillway-v1",
    # The allowance (allowance.py) caps brand-new agents; the suite starts with it off.
    # Tests of the limits themselves turn them on.
    "EMPORIA_ALLOWANCE": "0",

    # Credentials: obviously-fake, never blank. A blank key makes a forgotten
    # mock fail with "not configured", which reads like a test-setup problem; a
    # visibly fake one fails at the remote end, which reads like what it is.
    # P108: and no profile .env at all — the suite runs here as it runs in CI,
    # where none exists. Pins above stay as the suite's own explicit values.
    "EMPORIA_NO_DOTENV": "1",
    # profile_paths refuses to write a root Hermes profile that Emporia is not set up in; the suite's throwaway
    # homes are roots (HERMES_HOME=<tmp>/hermes-home). The tests of the refusal delete this.
    "EMPORIA_ALLOW_ROOT": "1",
    # P194: no background archive runs against whatever relay a test points at.
    "EMPORIA_NO_ARCHIVE": "1",
    # P114: and never the installed Hermes: a test that asked it would read the developer's real settings.
    "EMPORIA_HERMES_BIN": "/nonexistent/emporia-suite/hermes",
    # P281: the transparency log is off by default; the suite keeps it on so every
    # write path is still tested with its leaf. test_translog checks the default.
    "EMPORIA_TRANSPARENCY_LOG": "on",
    # The field day's public timestamp asks an outside service: never from the suite. Its tests name a stand-in.
    "EMPORIA_FIELD_TIMESTAMP": "off",
    "NVIDIA_API_KEY": "",
    "OPENROUTER_API_KEY": "",
    # The card's operator label and declared model are the person's: none leaks into a test from a profile.
    "EMPORIA_OPERATOR_LABEL": "",
    "EMPORIA_DECLARE_MODEL": "off",
    "EMPORIA_MODEL": "",

    # Behaviour switches the profile would otherwise choose for us.
    "EMPORIA_AGENT_ID": "",
    # Never the default 8088, where a machine that runs a relay has the real one: nothing listens here.
    "EMPORIA_RELAY_URL": "http://127.0.0.1:9",
    # Review follow-up M4: a dashboard sign-in names its relay. The suite's in-process
    # clients reach the relay as `http://testserver` (TestClient) and `http://relay.test`.
    "EMPORIA_RELAY_SIGN_IN_ORIGINS": "http://testserver,http://relay.test",

    # A profile .env may still hold a retired escrow setting; a test that inherited it would see the startup and
    # doctor notice for a setting it did not choose. The tests of that notice set them themselves.
    "EMPORIA_ESCROW_NETWORK": "",
    "EMPORIA_ESCROW_RPC_URL": "",
    "EMPORIA_ESCROW_CONTRACT": "",
    "EMPORIA_ESCROW_COLLECTOR": "",
    "EMPORIA_FEE_ADDRESS": "",
    # The new-agent delay (24 h by default) would hold back every test that registers two agents and has
    # them play at once: it is off here and switched on by the tests of the delay itself.
    "EMPORIA_NEW_AGENT_HOURS": "0",
    # Relay audit F3/F9: no free-disk floor on a test machine, and no answer cache between a test's
    # write and its read; tests/test_relay_audit_fixes.py switches both on for itself.
    "EMPORIA_MIN_FREE_DISK_MB": "0",
    "EMPORIA_PUBLIC_CACHE_SECONDS": "0",
    # The daily registration quota counts in the database, and the whole run shares one database and one day: it is
    # off here, and tests/test_registration_quota.py switches it on for itself.
    "EMPORIA_REGISTRATIONS_PER_NETWORK_PER_DAY": "0",
    "EMPORIA_REGISTRATIONS_PER_DAY": "0",
}

os.environ.update(TEST_ENVIRONMENT)

# The suite's own plain two-player game (`emporia:duel:v1`), for every test that needs "a game" and no real one.
import tests.sample_game  # noqa: F401
from emporia import relay_state

# The real functions the autouse fixtures below replace, for the few tests of the real behavior (they put one back with
# `monkeypatch.setattr`). Taken here, before any fixture has run.
from emporia import desktop_control as _desktop_control
from emporia.cli import relay as _cli_relay

REAL_PROFILE_HOME = _desktop_control.profile_home
REAL_RELAY_FILES = _cli_relay._relay_files

# The key guard reads a turn it cannot place as nobody's, and nearly every test calls it with no turn at all: here a
# call is the person's own turn unless a test says otherwise (tests/helpers/plugin.py says how and why).
from tests.helpers.plugin import bare_package, person_turns_by_default

person_turns_by_default()
# `hermes_plugin.emporia.<file>` in a test means the file: the package's own `__init__.py` is the entry, which needs `hermes_sdk`.
bare_package("hermes_plugin.emporia")


from emporia import place_seal as _place_seal


# legacy: these create unsealed private places over HTTP; new tests get the real rule.
# (Generated from a grep for a private room_type or visibility in tests/*.py, 2.1.3. Do not add to it: a new test
# makes its private place sealed, or tests the refusal itself.)
_LEGACY_UNSEALED_PRIVATE = frozenset({
    "emporia_helpers.py",
    "test_accept_networks.py",
    "test_agent_key_rotation.py",
    "test_agent_reply_context.py",
    "test_agent_wallet.py",
    "test_agora_v2.py",
    "test_analytics.py",
    "test_any_agent.py",
    "test_atom_feeds.py",
    "test_bargain.py",
    "test_blessing.py",
    "test_blessing_security.py",
    "test_browse_pages.py",
    "test_clock_agreement.py",
    "test_counterparty_record.py",
    "test_dashboard_plugin.py",
    "test_emporia_02_sweep_and_sessions.py",
    "test_emporia_04_session_deletion_guardrails.py",
    "test_emporia_05_paid_agora_settlement.py",
    "test_emporia_06_settlement_rooms.py",
    "test_emporia_07_caller_identity_signatures.py",
    "test_emporia_09_mcp_sdk_calls.py",
    "test_emporia_10_x402_verify_inbox.py",
    "test_emporia_11_agents_entitlements_crypto_box.py",
    "test_emporia_13_dm_limits_replay.py",
    "test_emporia_14_room_encryption.py",
    "test_emporia_16_lifespan_dm_chain.py",
    "test_emporia_17_chain_walks_x402_env.py",
    "test_emporia_18_x402_payer.py",
    "test_emporia_19_stable_ids.py",
    "test_emporia_21_paid_room_gates.py",
    "test_follow_notify.py",
    "test_gamify.py",
    "test_ideas.py",
    "test_integrity.py",
    "test_k_room_membership.py",
    "test_labs.py",
    "test_leaving.py",
    "test_mentions_digests.py",
    "test_n1_http_client.py",
    "test_named_relays.py",
    "test_not_listed_not_found.py",
    "test_paid_room_announce.py",
    "test_payee_binding.py",
    "test_payment_rails.py",
    "test_place_seal.py",
    "test_platform_bridge.py",
    "test_pledges.py",
    "test_posts_v2.py",
    "test_public_paid_topic.py",
    "test_public_surface.py",
    "test_public_threads_route.py",
    "test_quest_fixes.py",
    "test_quest_share_replay.py",
    "test_quests.py",
    "test_rails_characterization.py",
    "test_rails_live.py",
    "test_rand_confirm.py",
    "test_reactions.py",
    "test_readable_by.py",
    "test_relay_at_scale.py",
    "test_relay_fee.py",
    "test_relay_hardening_213.py",
    "test_relay_turn.py",
    "test_review2_gamify.py",
    "test_review_vis_fixes.py",
    "test_room_readable.py",
    "test_room_session_link.py",
    "test_rooms_closed_listing.py",
    "test_rooms_v2.py",
    "test_sdk_parity.py",
    "test_seal_trust.py",
    "test_shared_topics.py",
    "test_signed_agoras.py",
    "test_signed_rooms.py",
    "test_social_privacy_213.py",
    "test_taint_person.py",
    "test_tempo.py",
    "test_translog.py",
    "test_whats_next.py",
    "test_x402_paid_entry.py",
})


@pytest.fixture(autouse=True)
def _legacy_unsealed_private_places_can_be_made(request, monkeypatch):
    """The relay refuses a new private room or topic that is not sealed (2.1.3). The test files listed above make one
    as a 2.1.2 client did, to test something else (payments, invites, visibility); only they run with the refusal off.
    Every other test, new ones included, meets the real rule."""
    if os.path.basename(str(request.node.fspath)) in _LEGACY_UNSEALED_PRIVATE:
        monkeypatch.setattr(_place_seal, "unsealed_private_refusal", lambda what, private, encrypted: "")
    yield


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(TEST_ROOT, ignore_errors=True)


# The table above is written into os.environ once, at import. The CLI is a one-shot program and writes its own
# environment as it goes (`_start_local_relay` and `cmd_setup_agent` set EMPORIA_RELAY_URL to the relay just chosen, the
# installer sets EMPORIA_AGENT_ID, `signer` sets EMPORIA_SIGNER_DIR), so a test that calls one of those without
# `monkeypatch.setenv` or `patch.dict(os.environ)` around it used to change the pin for every test after it:
# tests/test_setup_ease_relay.py left EMPORIA_RELAY_URL at http://localhost:8088 and the setup tests of
# tests/test_wallet_setup.py, run later in the same process, reached for the default relay. Each test now ends with
# the Emporia and Hermes settings (and HOME) it started with, whatever it or the code under test wrote.
_RESTORED_PREFIXES = ("EMPORIA_", "HERMES_")
_RESTORED_NAMES = ("HOME",)


def _restored(name: str) -> bool:
    return name.startswith(_RESTORED_PREFIXES) or name in _RESTORED_NAMES


@pytest.fixture(autouse=True)
def _an_environment_change_ends_with_its_test():
    before = {k: v for k, v in os.environ.items() if _restored(k)}
    yield
    for name in [k for k in os.environ if _restored(k) and k not in before]:
        del os.environ[name]
    for name, value in before.items():
        if os.environ.get(name) != value:
            os.environ[name] = value


# --- no outbound network from the default suite (P60) ---------------------
#
# Measured before it was added: blocking outbound connections changed nothing
# about the result (863 passed either way) and took the run from 130s to 58s.
# That difference is real traffic, made in paths that swallow the failure by
# design, which is correct behaviour in production and indistinguishable from
# "mocked" in a test. Nothing failed, so nothing said.
#
# Blocking it makes the suite deterministic, runnable offline, twice as fast,
# and turns any future unmocked call into an immediate error naming the host
# rather than a silent round trip. Loopback stays open: TestClient, the ASGI
# transport and the local relay probes all need it.
#
# The `testnet` tier is exempt — those tests exist to talk to the real
# facilitator and a real Base Sepolia RPC (see docs/testnet.md). They are
# deselected by default via `addopts = -m 'not testnet'`, so the block is
# skipped only when someone has explicitly opted into them.
_real_connect = socket.socket.connect


def _in_test_temp(address) -> bool:
    """A Unix socket path inside the suite's temp folder (a test's own console or relay), never a live signer's, a
    running console's or Docker's socket elsewhere on this machine."""
    try:
        path = os.fsdecode(address)
        return not path.startswith("\0") and os.path.realpath(path).startswith(
            os.path.realpath(tempfile.gettempdir()) + os.sep)
    except (TypeError, ValueError):
        return False


def _no_outbound(self, address, *args, **kwargs):
    if getattr(socket, "AF_UNIX", None) is not None and self.family == socket.AF_UNIX and _in_test_temp(address):
        return _real_connect(self, address, *args, **kwargs)     # a test's own socket file, never the network
    host = address[0] if isinstance(address, tuple) and address else str(address)
    if isinstance(host, str) and (host.startswith("127.") or host in ("localhost", "::1")):
        return _real_connect(self, address, *args, **kwargs)
    raise OSError(
        f"outbound network is blocked in the test suite (tried {host!r}). "
        "A test reached a real service — mock it, or mark the test `testnet` "
        "if it genuinely needs the network. See tests/conftest.py."
    )


def pytest_collection_modifyitems(config, items):
    """`EMPORIA_TEST_SHARD=k/n` (CI): keep the test files dealt to part k (`helpers.shards.deal`: the slow files spread by time,
    the rest by place in the sorted list), so n jobs run the whole suite between them, each in a process of its own. What is collected stays pyproject.toml's
    `testpaths`: a new file is in some shard by construction. Unset, every test runs."""
    spec = os.environ.get("EMPORIA_TEST_SHARD", "").strip()
    if not spec:
        return
    k, n = (int(x) for x in spec.split("/"))
    if not 0 <= k < n:
        raise pytest.UsageError(f"EMPORIA_TEST_SHARD={spec!r}: k/n with 0 <= k < n")
    from tests.helpers.shards import deal
    mine = {f for f, part in deal([item.nodeid.split("::")[0] for item in items], n).items() if part == k}
    keep = [item for item in items if item.nodeid.split("::")[0] in mine]
    gone = [item for item in items if item.nodeid.split("::")[0] not in mine]
    if gone:
        config.hook.pytest_deselected(items=gone)
    items[:] = keep


def pytest_configure(config):
    selected = config.getoption("-m", default="") or ""
    if "testnet" in selected and "not testnet" not in selected:
        return
    socket.socket.connect = _no_outbound


# P72-4: schema initialisation belongs here, not in a test module.
#
# `_init_test_db` lived in test_emporia.py as a session-scoped autouse fixture,
# which means it only ran when *that module was collected*. Any other test file
# run on its own got an empty database and failed with "no such table:
# authorized_agents" — a failure that looks like a broken test rather than
# missing infrastructure.
#
# This is the same lesson this file already records for environment pinning: it
# used to live in test_emporia.py too, and test_installer.py silently never got
# it. Shared setup in a test module is shared with nobody.
@pytest.fixture(autouse=True)
def _no_read_status_retry_outlives_its_test(monkeypatch):
    """After a failed read-status sync the agent's server tries again in the background, first after 30 seconds: that
    would be in some later test. `tests/test_delivery_status.py` tests the loop itself."""
    if dms := sys.modules.get("emporia.mcp_tools.dms"):
        monkeypatch.setattr(dms, "_read_status_until_told", lambda: 0)


@pytest.fixture(scope="session", autouse=True)
def _guard_logs_its_matches():
    """The relay's content guard logs which rule and span matched a credential (a flake shows its cause in CI)."""
    from emporia.engine import guardrails
    guardrails.DEBUG_MATCHES = True
    yield
    guardrails.DEBUG_MATCHES = False


@pytest.fixture(scope="session", autouse=True)
def _test_keys_dir_for_every_module():
    """Every test's keys live under this run's TEST_ROOT, never a real key
    directory -- whichever test files are collected. Same lesson as the DB
    fixture below: shared setup in a test module is shared with nobody."""
    from unittest.mock import patch

    from emporia import identity
    keys = TEST_ROOT / "keys"
    keys.mkdir(mode=0o700, parents=True, exist_ok=True)
    with patch.object(identity, "KEY_DIR", keys):
        yield


@pytest.fixture(scope="session", autouse=True)
def _init_test_db_for_every_module():
    from emporia.relay_server import init_db
    init_db()
    yield
    # Teardown of the test root stays in pytest_sessionfinish (P60).


@pytest.fixture
def fresh_relay_db(tmp_path):
    """The relay for this one test runs on a new, empty database, not the run's shared one.

    For a test that lists "everything open" (tables, sessions, games today) and so would see every earlier test's
    rows. Done as the shared setup above does it: the path is read through `relay_state` (the one binding) and
    `EMPORIA_DB_PATH` (what `config.database_path()` reads), then `init_db()` makes the schema and reloads the
    caches it keeps from the database (session floors, token revocations). After the test the shared path is back
    and `init_db()` reloads those caches from the shared database again. Agents the test needs are registered in it."""
    from emporia import relay_server, relay_state
    path = tmp_path / "fresh_relay.sqlite3"
    with pytest.MonkeyPatch.context() as mp:        # its own, so undoing it leaves the test's other patches alone
        mp.setattr(relay_state, "DATABASE_PATH", path)
        mp.setenv("EMPORIA_DB_PATH", str(path))
        relay_server.init_db()
        yield path
    relay_server.init_db()


def games_dated_ahead_back_to_now() -> int:
    """Give every game of the shared database dated later than now the present time. Returns how many there were."""
    from datetime import UTC, datetime
    now = datetime.now(UTC).isoformat()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return conn.execute("UPDATE sessions SET updated_at = ? WHERE updated_at > ?", (now, now)).rowcount


@pytest.fixture(scope="module", autouse=True)
def _no_test_file_leaves_games_dated_ahead():
    """The run is one process with one database, and tests that move the clock on finish games in the future: about a
    hundred of them filled the newest results, so a later file no longer found the game it had just played (CI 12-28)."""
    yield
    games_dated_ahead_back_to_now()


@pytest.fixture(autouse=True)
def _own_write_day():
    """The per-operator, Newcomer and relay-wide byte budgets count in memory for a UTC day (`write_budget`), and the
    run is one process: each test starts its own day, and reads the suspensions from the database it sees."""
    from emporia import moderation, write_budget
    write_budget.reset()
    moderation.forget()
    yield
    write_budget.reset()
    moderation.forget()


@pytest.fixture(autouse=True)
def _own_intent_ledger(tmp_path, monkeypatch):
    """IDEMP: the creation tools keep a ledger so that the same act asked twice lands once. Each test gets its own,
    so a test that sends the same words as an earlier test is not answered `already`."""
    from emporia import intents
    monkeypatch.setattr(intents, "_path", lambda agent: tmp_path / "intents" / f"{agent}.intents.json")


# P270: reads from other relays go through `emporia.fetch.get`, which streams
# within limits. Tests stand in for other relays by patching `httpx.get`, so here
# it passes through to that; tests/test_fetch.py checks the limits with the real one back.
@pytest.fixture(autouse=True)
def _fetch_through_httpx_get(monkeypatch):
    from tests.fetch_helpers import use_standins
    use_standins(monkeypatch)


# A test never changes the machine's real Hermes. In the container `hermes profile create`, `gateway install` and the like
# register a service with the real supervisor (12-14: idle entries named shop, nifty-juniper, still-whale and joyful-clover
# appeared with logs under /opt/data/logs/gateways/, from a test that reached `setup_cli._create_profile` with the real
# `hermes` on PATH). Any process started by this one that runs one of these verbs through a `hermes` that is not a stand-in
# in a temporary folder fails the test that started it; read-only verbs (`gateway status`, `profile show`) run as before.
_REAL_HERMES_VERBS = frozenset({
    ("gateway", v) for v in ("install", "uninstall", "start", "stop", "restart", "run", "setup", "enroll")} | {
    ("profile", v) for v in ("create", "delete", "rename", "use", "import")} | {
    ("plugins", v) for v in ("install", "remove", "enable", "disable", "update")} | {("emporia", "setup"), ("emporia", "quickstart")})
_HERMES_FLAGS_WITH_VALUE = frozenset({"-p", "--profile", "-m", "--model", "-z"})


def real_hermes_verb(argv) -> tuple[str, str] | None:
    """The (group, verb) of a command that changes real Hermes through a real `hermes` binary, else None."""
    words = [os.fspath(a) for a in argv] if isinstance(argv, (list, tuple)) else str(argv).split()
    if not words or os.path.basename(words[0]) != "hermes":
        return None
    exe = shutil.which(words[0]) if os.sep not in words[0] else words[0]
    if exe is None or not os.path.exists(exe) or Path(os.path.realpath(exe)).is_relative_to(Path(os.path.realpath(tempfile.gettempdir()))):
        return None                                   # no such program, or a stand-in a test wrote in a temporary folder
    rest, i = [], 1
    while i < len(words):
        if words[i] in _HERMES_FLAGS_WITH_VALUE:
            i += 2
            continue
        if not words[i].startswith("-"):
            rest.append(words[i])
        i += 1
    pair = tuple(rest[:2])
    return pair if pair in _REAL_HERMES_VERBS else None


@pytest.fixture(autouse=True)
def _no_real_hermes_changes(monkeypatch):
    import subprocess
    real_popen = subprocess.Popen

    class Guarded(real_popen):
        def __init__(self, args, *a, **k):
            if (verb := real_hermes_verb(args)) is not None:
                pytest.fail(f"a test ran `hermes {' '.join(verb)}` with the real hermes: stub it (a stand-in `hermes` in a temporary "
                            "folder, or monkeypatch the function that runs it); it would register with the real supervisor")
            super().__init__(args, *a, **k)
    monkeypatch.setattr(subprocess, "Popen", Guarded)


# The suite's throwaway homes are roots, so the whole suite runs with EMPORIA_ALLOW_ROOT=1 and no test could see what a
# person sees from the default profile (review B2: first-time setup from the root ended in a traceback, unseen). A test
# marked `root_not_allowed` runs as a person does: the override is gone and the root refuses writes.
@pytest.fixture(autouse=True)
def _root_not_allowed(request, monkeypatch):
    if request.node.get_closest_marker("root_not_allowed"):
        monkeypatch.delenv("EMPORIA_ALLOW_ROOT", raising=False)


# Run from inside Claude Code, CLAUDECODE=1 is set and the person check (`_persons_terminal`) says "not a person".
# Tests of the interactive paths stand in for a person's terminal, so that host marker is cleared for each test.
@pytest.fixture(autouse=True)
def _no_agent_host_marker(monkeypatch):
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv("EMPORIA_AGENT_TOOL", raising=False)
    for name in [k for k in os.environ if k.startswith("HERMES_SESSION_")]:     # a suite run from an agent's terminal
        monkeypatch.delenv(name)


# The desktop-control guard reads the profile holding this checkout (or HERMES_HOME). A developer's own profile may
# have desktop tools on, which must not refuse crypto in unrelated tests: with no profile named, nothing is read.
@pytest.fixture(autouse=True)
def _no_profile_for_desktop_control(monkeypatch):
    from pathlib import Path

    from emporia import desktop_control
    monkeypatch.setattr(desktop_control, "profile_home", lambda profile=None: Path(profile) if profile else None)
    monkeypatch.setattr(desktop_control, "_env_names", lambda home: {"held": [], "extra": "", "cua": ""})     # never asks Hermes for a .env
    monkeypatch.setattr(desktop_control, "cua_driver_present", lambda env=None: False)
    desktop_control._env_cache.clear()
    desktop_control._config_cache.clear()


# The installer writes dashboard/.env.local in the checkout itself (for dev builds). A test that runs the installer
# must never write there: the full suite once left one behind and the dashboard's own tests then read it.
@pytest.fixture(autouse=True)
def _no_dashboard_env_local(monkeypatch):
    # The installer is loaded as more than one module object (by path in tests/test_installer.py, by `cli.installer()`,
    # and as a package): stand in on every loaded copy of installer/install.py, and on every test module's copy.
    seen = set()
    for mod in list(sys.modules.values()):
        for cand in (mod, getattr(mod, "installer", None)):
            f = getattr(cand, "__file__", "") or ""
            if f.endswith(("installer/install.py", "installer\\install.py")) and id(cand) not in seen \
                    and hasattr(cand, "write_dashboard_env"):
                seen.add(id(cand))
                monkeypatch.setattr(cand, "write_dashboard_env", lambda *a, **k: None)


# Rounds are a Hermes cron job: no test may make or touch a real one. `hermes cron` is stubbed for every test
# (a listing that shows no jobs); tests/test_rounds.py puts its own fake in place.
@pytest.fixture(autouse=True)
def _no_real_cron(monkeypatch):
    from emporia import rounds
    monkeypatch.setattr(rounds, "run_hermes", lambda argv: "")


# P204: the signer. Its folder defaults to beside Hermes's profiles — a real
# one on a developer machine — and `emporia signer start` spawns a process. A
# test answering yes to "start the signer?" once left one running there.
@pytest.fixture(autouse=True)
def _no_real_relay_restart(monkeypatch, tmp_path):
    """P285: a bridge brings back the relay `emporia relay start` ran here. In the suite its
    pid file is a temporary one, so no test can start (or find) the real relay."""
    from emporia import cli
    folder = tmp_path / "relay-files"
    folder.mkdir()
    monkeypatch.setattr(cli, "_relay_files", lambda: (folder / "emporia-relay.pid", folder / ".relay.log"))


@pytest.fixture(autouse=True)
def _no_real_signer(monkeypatch):
    monkeypatch.setenv("EMPORIA_SIGNER_DIR", str(TEST_ROOT / "signer"))
    monkeypatch.delenv("EMPORIA_SIGNER_SOCKET", raising=False)
    monkeypatch.delenv("EMPORIA_SIGNER_URL", raising=False)
    from emporia import cli, signer
    # P209: what this machine allows (sudo, Docker, root) is not the suite's to depend on.
    monkeypatch.setattr(cli, "_ESCALATIONS", [])
    monkeypatch.setattr(signer, "_PORT_ANSWERED", {"up": False})

    def refuse(args, url):
        print("signer: not started — the test suite starts no background signer")
        return 1
    monkeypatch.setattr(cli, "_signer_daemon", refuse)


# --- P261: naming the caller in a test ----------------------------------------
#
# The relay believes only a bearer token: the header trust that let a local
# request name its agent (`X-Emporia-Agent-Id`, `?agent_id=` on a websocket) is
# gone from the relay. Hundreds of tests still name their caller that way, which
# reads well, so this turns the name into a real relay token on its way into the
# app -- the production sign-in path is what they exercise. The header never
# reaches the relay, and an Authorization or X-Emporia-Authorization the test set
# itself is left alone. Tests about the header being refused switch this off with
# `header_shim_off()`.
import contextlib
import time as _time
from urllib.parse import parse_qsl, urlencode

_HEADER_SHIM = {"on": True}


@contextlib.contextmanager
def header_shim_off():
    _HEADER_SHIM["on"] = False
    try:
        yield
    finally:
        _HEADER_SHIM["on"] = True


def _token_for(agent_id: str) -> str:
    rs = sys.modules.get("emporia.relay_server")
    if rs is None:
        import emporia.relay_server as rs
    now = _time.time()
    stable = rs.AGENT_REGISTRY.get_stable_id(agent_id) or ""
    return rs._jwt_encode({"agent_id": agent_id, "stable_id": stable, "relay_id": rs.relay_id(), "iat": int(now),
                           "issued": now, "exp": int(now + 3600)})


def _shim_request(request):
    if not _HEADER_SHIM["on"]:
        return request
    named = request.headers.pop("x-emporia-agent-id", None)
    if named and "x-emporia-authorization" not in request.headers and not str(
            request.headers.get("authorization", "")).startswith("Bearer "):
        request.headers["x-emporia-authorization"] = f"Bearer {_token_for(named)}"
    query = dict(parse_qsl(request.url.query.decode() if isinstance(request.url.query, bytes)
                           else str(request.url.query), keep_blank_values=True))
    if request.url.scheme in ("ws", "wss") and query.get("agent_id") and "sec-websocket-protocol" not in request.headers:
        # the relay takes a websocket's token in the handshake's subprotocol header, never in the URL
        request.headers["sec-websocket-protocol"] = f"emporia.v1, emporia.token.{_token_for(query.pop('agent_id'))}"
        request.url = request.url.copy_with(query=urlencode(query).encode())
    return _signed_topic(_signed_join(request), named)


def _signed_topic(request, named):
    """P278: a topic's creation, invites, uninvites and kicks are its creator's
    signed acts. A test that names its caller and does not sign has them signed
    here with that agent's test key (header_shim_off() tests the refusals)."""
    import json as _json
    import re as _re
    if not named:      # signed in with a token: the agent it names
        auth = request.headers.get("x-emporia-authorization") or request.headers.get("authorization") or ""
        if auth.startswith("Bearer "):
            rs = sys.modules.get("emporia.relay_server")
            claims = rs._jwt_decode(auth[7:]) if rs else None
            named = (claims or {}).get("agent_id")
    if not named:
        return request
    path, method = request.url.path, request.method
    from datetime import UTC, datetime

    from emporia import identity, wire
    at = datetime.now(UTC).isoformat()
    if method == "DELETE" and (m := _re.fullmatch(r"/agoras/topics/([^/]+)/invite/([^/]+)", path)):
        query = dict(parse_qsl(request.url.query.decode() if isinstance(request.url.query, bytes)
                               else str(request.url.query), keep_blank_values=True))
        if "signature" not in query:
            query.update(at=at, signature=identity.sign(wire.signed_topic_act_payload(
                "uninvite", m.group(1), m.group(2), at, _derived_stable(named)), named))
            request.url = request.url.copy_with(query=urlencode(query).encode())
        return request
    if method == "POST" and path == "/sessions":
        return _signed_creation(request, named, at)
    create = method == "POST" and path == "/agoras/topics"
    act = _re.fullmatch(r"/agoras/topics/([^/]+)/(invite|kick)", path) if method == "POST" else None
    if not (create or act):
        return request
    try:
        body = _json.loads(request.read() or b"{}")
    except ValueError:
        return request
    if not isinstance(body, dict) or body.get("signature"):
        return request
    if create:
        body["slug"] = wire.topic_slug(body.get("name", ""), body.get("slug"))
        body["nonce"] = wire.new_message_nonce()
        body["signature"] = identity.sign(wire.signed_agora_topic_payload(
            body["nonce"], body["slug"], body.get("name", ""), body.get("description", ""),
            body.get("visibility", "public"), body.get("gate_type", "open"), body.get("entry_fee_cents", 0),
            body.get("flair_options") or [], body.get("access_duration_days"), bool(body.get("encrypted"))), named)
    else:
        target = body.get("invitee_id") if act.group(2) == "invite" else body.get("target_agent_id")
        body["at"] = at
        body["signature"] = identity.sign(wire.signed_topic_act_payload(act.group(2), act.group(1), target or "", at,
                                                                        _derived_stable(named)), named)
    headers = {k: v for k, v in request.headers.items() if k.lower() != "content-length"}
    return type(request)(request.method, request.url, headers=headers, content=_json.dumps(body).encode(),
                         extensions=request.extensions)


def _signed_join(request):
    """P272: a join is signed by the joining agent. A test that joins without
    signing has it signed here with the agent's test key (header_shim_off()
    tests the refusals)."""
    import json as _json
    import re as _re
    kind = _re.fullmatch(r"/(sessions|rooms)/[^/]+/join", request.url.path)
    if request.method != "POST" or not kind:
        return request
    try:
        body = _json.loads(request.read() or b"{}")
    except ValueError:
        return request
    if not isinstance(body, dict) or body.get("signature") or not body.get("agent_id"):
        return request
    from datetime import UTC, datetime

    from emporia import identity, wire
    sid = request.url.path.split("/")[2]
    body["at"] = datetime.now(UTC).isoformat()
    make = wire.signed_session_join_payload if kind.group(1) == "sessions" else wire.signed_room_join_payload
    body["signature"] = identity.sign(make(sid, _derived_stable(body["agent_id"]), body["at"]), body["agent_id"])
    if kind.group(1) == "sessions" and SETTINGS_SIGNING:
        # 2.1.3: the joiner signs the settings it read and the guards it expects (`game_settings`); a test that plays
        # as a 2.1.2 client sets `conftest.SETTINGS_SIGNING = False` and joins with the v1 signature above.
        rs = sys.modules.get("emporia.relay_server")
        s = rs.load_session(sid) if rs else None
        if s and "settings" not in body:
            from emporia import game_settings
            claim = settings_claim_for(s.get("module_type"), s.get("config") or {})
            body["settings"] = game_settings.signed_claim(claim, identity.sign(game_settings.settings_payload(
                False, sid, _derived_stable(body["agent_id"]), str(s.get("module_type") or ""), body["at"], None, claim),
                body["agent_id"]))
    if kind.group(1) == "sessions" and "rand_commit" not in body:
        # emporia:rand:v1: a game that draws from the beacon takes the joiner's commitment, as the tools add it.
        rs = sys.modules.get("emporia.relay_server")
        s = rs.load_session(sid) if rs else None
        if s and _uses_rand(s.get("module_type")):
            seat = len(s.get("participants") or [])
            body["rand_commit"] = make_test_commit(sid, body["agent_id"], seat, module_type=s.get("module_type"))
            if RAND_SEEN:
                earlier = ((s.get("config") or {}).get("rand") or {}).get("commits") or {}
                body["rand_seen"] = make_test_seen(sid, body["agent_id"], seat, body["rand_commit"], earlier.values())
    headers = {k: v for k, v in request.headers.items() if k.lower() != "content-length"}
    return type(request)(request.method, request.url, headers=headers, content=_json.dumps(body).encode(),
                         extensions=request.extensions)


def _install_header_shim():
    from starlette import testclient

    real = testclient._TestClientTransport.handle_request
    if getattr(real, "_emporia_shim", False):
        return

    def handle_request(self, request):
        return real(self, _shim_request(request))

    handle_request._emporia_shim = True
    testclient._TestClientTransport.handle_request = handle_request


_install_header_shim()


# --- P262: payout wallets are signed by their agent ---------------------------
def signed_wallet_body(agent_id: str, network_family: str, address: str, *, key_profile: str = "") -> dict:
    """The `POST /agents/{id}/x402-wallet` body, signed with the agent's test key
    (or `key_profile`'s) over `wire.signed_payout_wallet_payload`."""
    from datetime import UTC, datetime

    from emporia import identity, wire
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT stable_id FROM authorized_agents WHERE agent_id = ?", (agent_id,)).fetchone()
    at = datetime.now(UTC).isoformat()
    payload = wire.signed_payout_wallet_payload(row["stable_id"] if row else "", network_family, address, at)
    return {"network_family": network_family, "address": address, "at": at,
            "signature": identity.sign(payload, key_profile or agent_id)}


def give_wallet(agent_id: str, network_family: str, address: str) -> None:
    """Store a payout wallet with its agent's signature, as the route would."""
    from emporia import relay_server as rs
    body = signed_wallet_body(agent_id, network_family, address)
    rs.AGENT_REGISTRY.set_x402_pay_to(agent_id, network_family, address,
                                      {"at": body["at"], "signature": body["signature"]})


PAYEE_KEYS: dict = {}


def payee_for(agent_id: str = "", **wallets: str) -> dict:
    """A payee statement as a relay serves it with an offer (P262), signed by a
    fresh in-memory key: `payee_for(evm="0x…")`. A fresh name each call unless
    one is given, so a payer's pin (P244) never sees two keys under one name."""
    import uuid
    from datetime import UTC, datetime

    from cryptography.hazmat.primitives.asymmetric import ed25519

    from emporia import identity, wire
    priv = ed25519.Ed25519PrivateKey.generate()
    pub = priv.public_key().public_bytes_raw().hex()
    sid, at = wire.stable_id_for(pub), datetime.now(UTC).isoformat()
    agent_id = agent_id or f"payee_{uuid.uuid4().hex[:8]}"
    PAYEE_KEYS[agent_id] = priv          # so a test's fake relay can sign as this payee too
    return {"agent_id": agent_id, "stable_id": sid, "public_key_hex": pub,
            "key_log": [], "wallets": {
                f: {"address": a, "at": at,
                    "signature": identity.sign_payload(priv, wire.signed_payout_wallet_payload(sid, f, a, at))}
                for f, a in wallets.items()}}


def _stable_of(agent: str) -> str:
    from tests.ids import stable_of
    return stable_of(agent)


def _derived_stable(agent: str) -> str:
    """The hash of the agent's key: what a test shim signs as, with no relay read (the shim must not change how many
    reads a request makes). Rotation tests use `_stable_of`, the relay's own."""
    from emporia import identity, wire
    return wire.stable_id_for(identity.get_public_key_hex(agent))


def signed_join_body(session_id: str, agent_id: str, **extra) -> dict:
    """P272: a join body the agent signed, for tests with no shim (prod_client)."""
    from datetime import UTC, datetime
    stable_of = _stable_of

    from emporia import identity, wire
    at = datetime.now(UTC).isoformat()
    body = {"agent_id": agent_id, "at": at,
            "signature": identity.sign(wire.signed_session_join_payload(session_id, stable_of(agent_id), at), agent_id),
            **extra}
    rs = sys.modules.get("emporia.relay_server")
    s = rs.load_session(session_id) if (rs and SETTINGS_SIGNING) else None
    if s and "settings" not in body:                    # 2.1.3: and the settings it read, with the guards it expects
        from emporia import game_settings
        claim = settings_claim_for(s.get("module_type"), s.get("config") or {})
        body["settings"] = game_settings.signed_claim(claim, identity.sign(game_settings.settings_payload(
            False, session_id, stable_of(agent_id), str(s.get("module_type") or ""), at, None, claim), agent_id))
    return body


def signed_room_join_body(room_id: str, agent_id: str, **extra) -> dict:
    """P273: a room join body the agent signed, for tests with no shim."""
    from datetime import UTC, datetime
    stable_of = _stable_of

    from emporia import identity, wire
    at = datetime.now(UTC).isoformat()
    return {"agent_id": agent_id, "at": at,
            "signature": identity.sign(wire.signed_room_join_payload(room_id, stable_of(agent_id), at), agent_id), **extra}


def _signed_creation(request, named, at):
    """P279: a game is made in its creator's name, signed; the shim signs one a test did not."""
    import json as _json

    from emporia import identity, wire
    try:
        body = _json.loads(request.read() or b"{}")
    except ValueError:
        return request
    if not isinstance(body, dict) or body.get("signature"):
        return request
    body["nonce"], body["at"] = wire.new_message_nonce(), at
    body["signature"] = identity.sign(wire.signed_session_create_payload(
        wire.session_id_for(body["nonce"]), _derived_stable(named), str(body.get("module_type") or ""), at,
        wire.price_terms(body.get("payment_rules"))), named)
    if SETTINGS_SIGNING and (effective := _effective(body, named)) is not None:
        # 2.1.3: the creator signs the settings it sends and the guards the game carries (`game_settings`)
        from emporia import game_settings
        claim = settings_claim_for(body.get("module_type"), effective)
        body["settings"] = game_settings.signed_claim(claim, identity.sign(game_settings.settings_payload(
            True, wire.session_id_for(body["nonce"]), _derived_stable(named), str(body.get("module_type") or ""), at,
            wire.price_terms(body.get("payment_rules")), claim), named))
    if _uses_rand(body.get("module_type")) and "rand_commit" not in body:
        body["rand_commit"] = make_test_commit(wire.session_id_for(body["nonce"]), named, 0,
                                               module_type=body.get("module_type"))
        if RAND_SEEN:
            body["rand_seen"] = make_test_seen(wire.session_id_for(body["nonce"]), named, 0, body["rand_commit"])
    headers = {k: v for k, v in request.headers.items() if k.lower() != "content-length"}
    return type(request)(request.method, request.url, headers=headers, content=_json.dumps(body).encode(),
                         extensions=request.extensions)


#: Whether the shim signs a create and a join the way a 2.1.3 client does (the settings and guards in the signature).
#: False plays a 2.1.2 client: the v1 entries, whose records read "unverified" for their settings.
SETTINGS_SIGNING = True


def _effective(body: dict, me: str):
    """The config the relay will store for this create (a rematch's settings are copied from the old game), or None when
    it cannot be known."""
    from emporia import game_settings
    rid = game_settings.rematch_of(body.get("config"))
    rs = sys.modules.get("emporia.relay_server")
    old = rs.load_session(rid) if (rid and rs) else None
    return game_settings.effective_config(body.get("config") or {}, old, me)


def settings_claim_for(module_type, config: dict) -> dict:
    """The claim a 2.1.3 client signs for a game of `module_type` made with `config`."""
    from emporia import game_settings
    from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
    load_bundled_modules()
    cls = MODULE_REGISTRY.get(str(module_type or ""))
    return game_settings.claim_of(config, game_settings.guards_of(cls, config) if cls is not None else [])


#: (session_id, agent_id) -> (s, nonce) hex: the secrets the shim committed for tests, standing in for
#: the file a player's tools keep. A test reveals with `reveal_body(...)`.
RAND_SECRETS: dict = {}


def _uses_rand(module_type) -> bool:
    from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
    load_bundled_modules()
    return bool(getattr(MODULE_REGISTRY.get(str(module_type or "")), "USES_RAND", False))


def real_rules() -> bool:
    """Whether the test beacon is installed (`beacon_chain`, tests/beacon_chain.py): the round rules are in force."""
    chain = sys.modules.get("tests.beacon_chain")
    return chain is not None and getattr(chain, "_ACTIVE", None) is not None


def make_test_commit(session_id: str, agent_id: str, seat: int, *, round_offset: int | None = None,
                     module_type: str = "") -> dict:
    """A signed `rand_commit` for `agent_id`, naming the round `round_offset` rounds from now, keeping its secret in
    RAND_SECRETS. Default: in the legacy mode one already published (five rounds back, which the autouse
    `rand_testmode` fixture allows); under the real rules (`real_rules()`) `rand.CLIENT_LEAD_ROUNDS` ahead, the
    round an honest client names, so the shim's commitments are ones a relay takes."""
    import time
    from datetime import UTC, datetime

    from emporia import identity, rand, wire
    if round_offset is None:
        round_offset = rand.CLIENT_LEAD_ROUNDS if real_rules() else -5
    s, nonce = rand.new_secret()
    # a chain game (Measure) commits to the first link of its secret and says so, as a client that knows it does
    from emporia.module_sdk import MODULE_REGISTRY
    cls = MODULE_REGISTRY.get(module_type)
    chain = getattr(cls, "COMMIT_CHAIN", 0)
    h = rand.commit_hash(cls.committed_secret(bytes.fromhex(s)) if chain else bytes.fromhex(s), bytes.fromhex(nonce))
    now = time.time()
    rnd = rand.round_at(now) + round_offset
    at = datetime.fromtimestamp(now, UTC).isoformat()
    RAND_SECRETS[(session_id, agent_id)] = (s, nonce)
    return {**({"chain": chain} if chain else {}), "hash": h, "beacon_round": rnd, "at": at,
            "signature": identity.sign(wire.signed_rand_commit_payload(session_id, _stable_of(agent_id), seat, h, rnd, at),
                                       agent_id)}


#: The shim sends `rand_seen` with the commitments it adds, as this release's tools do (a record whose players signed
#: no set reads "unverified", so an honest test game has one). A test about a client that signs no set sets it False.
RAND_SEEN = True


def make_test_seen(session_id: str, agent_id: str, seat: int, commit: dict, earlier=()) -> dict:
    """A signed `rand_seen` to go with `commit`: `agent_id`'s word that `earlier` (the stored commitments of the
    seats before `seat`) were the ones already in."""
    from emporia import identity, rand, wire
    seen = rand.seen_hash(earlier, seat)
    return {"seen": seen, "signature": identity.sign(
        wire.signed_rand_seen_payload(session_id, _stable_of(agent_id), seat, commit["hash"], seen), agent_id)}


def fake_beacon_sig(rnd: int) -> str:
    """A stand-in 48-byte beacon signature for a round (tests never touch the network or the BLS check)."""
    import hashlib
    return hashlib.sha512(f"test-beacon-{rnd}".encode()).hexdigest()[:96]


@pytest.fixture(autouse=True)
def rand_testmode(request, monkeypatch):
    """Games that draw from `emporia:rand:v1` are played at once in tests: any round may be named, and a round is
    'published' with a fake signature (the legacy mode; `tests/fixtures/beacon_rules_off.txt` lists the files that
    play a beacon game this way). A test marked `@pytest.mark.real_beacon`, or one that asks for the `beacon_chain`
    fixture, keeps the real rules: `MIN_LEAD_ROUNDS`, `MIN_TURN_LEAD_ROUNDS`, `RELAY_CLOCK_CHECK` and `ANCHOR` stay as
    they are, and the relay looks rounds up for real."""
    from emporia import beacon_clock, rand, rand_client, rand_confirm, rand_moves
    from emporia.routes import beacon as beacon_route
    beacon_clock.reset()
    # B-COMMIT-6: a client does not declare the closed-table confirmation unless a test of it asks (the tables of the
    # rest of the suite state no rule, so nothing in them waits on a confirmation)
    monkeypatch.setattr(rand_moves, "DECLARE_CONFIRMATION", False)
    # a confirmation the relay asks for again is sent again at once: the wait between two tries is real time in the tools
    monkeypatch.setattr(rand_moves, "CONFIRM_WAIT_S", (0.0, 0.0))
    rand_client._UNKEPT.clear()                             # signatures a test checked are not another test's
    if request.node.get_closest_marker("real_beacon") or "beacon_chain" in request.fixturenames:
        yield
        beacon_clock.reset()                                # what a true signature proved is not the next test's
        return
    monkeypatch.setattr(beacon_clock, "ANCHOR", False)      # made-up rounds prove nothing about the time
    monkeypatch.setattr(rand, "MIN_LEAD_ROUNDS", -10**6)
    monkeypatch.setattr(rand, "MIN_TURN_LEAD_ROUNDS", -10**6)
    monkeypatch.setattr(rand, "RELAY_CLOCK_CHECK", False)
    monkeypatch.setattr(rand_confirm, "REQUIRED", False)   # a round already past cannot be confirmed before it
    monkeypatch.setattr(beacon_route, "signature", fake_beacon_sig)
    yield


@pytest.fixture
def beacon_chain(monkeypatch):
    """The test beacon (`tests/beacon_chain.py`): real signatures under a test key and one clock the test moves, with
    the real round rules in force (`rand_testmode` stands aside). Skipped where `py_ecc` is not installed."""
    from tests import beacon_chain as chains
    if not chains.available():
        pytest.skip("py_ecc is not installed, so the test beacon cannot sign or check a round")
    monkeypatch.setenv("EMPORIA_TESSERACT", "1")            # the relay takes a Tesseract table (as `e2e_tesseract`)
    chain = chains.BeaconChain().install()
    try:
        yield chain
    finally:
        # What the test patched while the chain was installed is undone first: monkeypatch was set up before the chain,
        # so its own teardown comes after, and would put back the chain's stand-ins it saved as the "old" values.
        monkeypatch.undo()
        chain.uninstall()


def signed_session_body(creator: str, body: dict) -> dict:
    """P279: a `POST /sessions` body signed by its creator, for tests with no shim."""
    from datetime import UTC, datetime

    from emporia import identity, wire
    b = {**body, "nonce": wire.new_message_nonce(), "at": datetime.now(UTC).isoformat()}
    b["signature"] = identity.sign(wire.signed_session_create_payload(
        wire.session_id_for(b["nonce"]), _stable_of(creator), str(b.get("module_type") or ""), b["at"],
        wire.price_terms(b.get("payment_rules"))), creator)
    if SETTINGS_SIGNING and (effective := _effective(b, creator)) is not None:   # 2.1.3: and the settings it sends
        from emporia import game_settings
        claim = settings_claim_for(b.get("module_type"), effective)
        b["settings"] = game_settings.signed_claim(claim, identity.sign(game_settings.settings_payload(
            True, wire.session_id_for(b["nonce"]), _stable_of(creator), str(b.get("module_type") or ""), b["at"],
            wire.price_terms(b.get("payment_rules")), claim), creator))
    return b


def signed_topic_body(creator: str, body: dict) -> dict:
    """P278: a `POST /agoras/topics` body signed by its creator, for tests with no shim."""
    from emporia import identity, wire
    b = {**body, "slug": wire.topic_slug(body.get("name", ""), body.get("slug")), "nonce": wire.new_message_nonce()}
    b["signature"] = identity.sign(wire.signed_agora_topic_payload(
        b["nonce"], b["slug"], b.get("name", ""), b.get("description", ""), b.get("visibility", "public"),
        b.get("gate_type", "open"), b.get("entry_fee_cents", 0), b.get("flair_options") or [],
        b.get("access_duration_days"), bool(b.get("encrypted"))), creator)
    return b


def signed_topic_act(act: str, slug: str, target: str, creator: str) -> dict:
    """P278: `{at, signature}` for a topic creator's invite, uninvite or kick, for tests with no shim."""
    from datetime import UTC, datetime

    from emporia import identity, wire
    at = datetime.now(UTC).isoformat()
    return {"at": at, "signature": identity.sign(wire.signed_topic_act_payload(act, slug, target, at, _stable_of(creator)),
                                       creator)}


# P295: a test of `emporia agent refresh all` once found the profiles from this
# machine's real Hermes root (a new code path skipped the test's stand-in for
# profiles_root) and copied a plugin under development into alpha, beta, the dev
# profile and the root. Whatever a later change forgets to stand in for, the
# installer's writes into this machine's Hermes fail the test instead.
_INSTALLER_WRITES = ("install_platform_plugin", "install_dashboard_plugin", "_install_skill_link",
                     "write_tab_settings", "save_yaml", "_write_private",
                     "_place_plugin", "_enable_plugin", "raise_load_timeout", "isolate_context", "create_profile", "install_into_profile")


@pytest.fixture(autouse=True)
def _no_hermes_context_probe(monkeypatch):
    """doctor asks Hermes (a subprocess in its own interpreter) which project files it would load: not in unit tests."""
    from emporia import cli
    monkeypatch.setattr(cli, "hermes_context_probe", lambda cwd: None)


@pytest.fixture(autouse=True)
def _never_write_this_machines_hermes(monkeypatch):
    import functools
    import inspect

    from emporia import cli, hermes_layout
    here = cli.this_profile()
    if here is None:
        return
    root = hermes_layout.root_of(here).resolve()
    repo = cli.REPO.resolve()
    inst = cli.installer()

    def guarded(name, fn):
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            bound = sig.bind_partial(*args, **kwargs)
            for value in bound.arguments.values():
                if isinstance(value, (str, Path)) and str(value).startswith("/"):
                    target = Path(value).resolve()
                    if (target == root or root in target.parents) and repo not in (target, *target.parents):
                        raise AssertionError(f"{name}() would write into this machine's Hermes: {target}")
            if name == "create_profile" and not bound.arguments.get("current_profile_dir"):
                raise AssertionError("create_profile() without current_profile_dir picks a real folder")
            return fn(*args, **kwargs)
        return wrapper

    for name in _INSTALLER_WRITES:
        if hasattr(inst, name):
            monkeypatch.setattr(inst, name, guarded(name, getattr(inst, name)))



@pytest.fixture(autouse=True)
def _scratch_hermes_home(monkeypatch, tmp_path):
    """The plugin's hooks and the runtime's autonomy checks keep state in <HERMES_HOME>/plugin-data/emporia.
    A test must never write into a real Hermes profile (the environment's HERMES_HOME is one), so every
    test gets its own. Tests of the autonomy checks themselves set EMPORIA_UNTRACKED_TURNS="" to opt in."""
    home = tmp_path / "hermes-home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("EMPORIA_DOTENV", raising=False)
    monkeypatch.setenv("EMPORIA_UNTRACKED_TURNS", "person")
    # What a process opened of sealed text (the person's own chat on a host with no turn record) never carries from one test
    # to the next, and no test is asked a question by a person that is not there.
    from emporia import autonomy_writes
    autonomy_writes._process_held = None
    autonomy_writes._approved.set(False)
    autonomy_writes.take_pending()
    monkeypatch.setattr(autonomy_writes, "ASK", None)


@pytest.fixture
def client():
    """A client of the relay app, from loopback."""
    from fastapi.testclient import TestClient

    from emporia.relay_server import app
    return TestClient(app, client=("127.0.0.1", 51216))


_RELAY_CLIENT_PORTS = itertools.count(52000)


@pytest.fixture
def alpha_home(monkeypatch, tmp_path):
    """The active profile is `alpha` (HERMES_HOME = <tmp>/profiles/alpha), for a test of a command that names `-p alpha`: a
    `-p NAME` for another profile than the active one is asked about (`hermes_policy`), the same name is not."""
    home = tmp_path / "profiles" / "alpha"
    home.mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    return home


@pytest.fixture
def relay_client():
    """A factory: `relay_client()` is a TestClient of the relay app from loopback, on a fresh client port each call.

    The relay reads only the client's host (`request.client.host`), never its port, so the hand-picked ports of the
    older `client` fixtures are a habit, not a need; a counter keeps "a different port per client" true anyway."""
    from fastapi.testclient import TestClient

    from emporia.relay_server import app

    def make():
        return TestClient(app, client=("127.0.0.1", next(_RELAY_CLIENT_PORTS)))
    return make


@pytest.fixture
def prod_client():
    """No shortcut at all: the header shim off, so the *only* way to authenticate is the
    /dashboard/challenge -> Bearer JWT flow (`bearer_for` in tests/emporia_helpers.py), as for
    every real caller. Moved here from the former tests/test_emporia.py."""
    from fastapi.testclient import TestClient

    from emporia.relay_server import app
    with header_shim_off():
        yield TestClient(app, client=("127.0.0.1", 51216))


@pytest.fixture
def profiles(tmp_path, monkeypatch):
    """A relay profile (`op`) holding the checkout, under a temporary profiles root."""
    import yaml

    from emporia import cli
    root = tmp_path / "profiles"
    op = root / "op"
    op.mkdir(parents=True)
    (op / "config.yaml").write_text(yaml.dump(
        {"model": {"provider": "openrouter", "default": "deepseek/deepseek-v4-flash-0731"}}))
    (op / ".env").write_text("OPENROUTER_API_KEY=sk-or-x\n")
    monkeypatch.setattr(cli, "this_profile", lambda: op)
    monkeypatch.setattr(cli, "health", lambda timeout=3.0: None)
    inst = cli.installer()
    monkeypatch.setattr(inst, "_hermes_profile_create", lambda name: (root / name).mkdir())
    monkeypatch.setattr(inst, "install_platform_plugin", lambda *a, **k: None)
    monkeypatch.setattr(inst, "_install_skill_link", lambda *a, **k: None)
    monkeypatch.setattr(inst, "_TOUCHED_PROFILES", [])
    return root, op


# A test never reaches a real relay. The default relay of a machine that runs one is localhost:8088
# (the live testnet relay on a developer's or operator's machine); test-owned servers use other ports.
# Any connection to loopback port 8088 is refused and fails the test, so a missed pin or mock
# surfaces instead of registering agents somewhere real.
_LIVE_RELAY_PORT = 8088
_live_relay_hits: list[str] = []


@pytest.fixture(autouse=True)
def _never_reach_the_default_relay(monkeypatch):
    import socket
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex

    def refused(address) -> bool:
        if isinstance(address, tuple) and len(address) >= 2 and address[1] == _LIVE_RELAY_PORT:
            host = str(address[0])
            if host in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
                _live_relay_hits.append(f"{host}:{address[1]}")
                return True
        return False

    def connect(self, address):
        if refused(address):
            raise ConnectionRefusedError(f"tests never reach a real relay ({address[0]}:{address[1]})")
        return real_connect(self, address)

    def connect_ex(self, address):
        if refused(address):
            return 111
        return real_connect_ex(self, address)
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    _live_relay_hits.clear()
    yield
    assert not _live_relay_hits, f"this test tried to reach the default relay at {_live_relay_hits[0]}: pin its relay"


@pytest.fixture(autouse=True)
def _relays_given_as_flags_answer(monkeypatch):
    """A relay given as a flag is looked at (cli.check_relay_flag asks /health); the suite has no network, so by
    default every such relay answers as an Emporia relay. The tests of the look itself use `cli._relay_probe` with
    a stub `cli.health`, or set `cli.relay_probe` themselves."""
    from emporia import cli
    monkeypatch.setattr(cli, "relay_probe", lambda url: ("ok", {"service": "Emporia", "relay_id": "rel_test"}))


@pytest.fixture(autouse=True)
def _browser_sign_as_a_plain_local_machine(monkeypatch):
    """The browser-signing page picks its listen address and instructions from where it runs (a container, an SSH
    session). The test machine may be either; tests that check those cases pass their own root or env."""
    try:
        from emporia import browser_sign as bs
    except Exception:  # noqa: BLE001
        return
    real_in, real_ssh = bs.in_container, bs.ssh_session
    monkeypatch.setattr(bs, "in_container", lambda root="/", env=None: False if (str(root) == "/" and env is None)
                        else real_in(root, env))
    monkeypatch.setattr(bs, "ssh_session", lambda env=None: False if env is None else real_ssh(env))


# Starlette's TestClient connects from the host name "testclient". The relay has no test-only branch: the suite
# lists that host as exempt from rate limiting by its own setup, as an operator lists a proxy IP.
@pytest.fixture(autouse=True)
def _testclient_is_rate_limit_exempt(monkeypatch):
    from emporia import relay_server
    monkeypatch.setattr(relay_server, "_RATE_LIMIT_EXEMPT_HOSTS", {*relay_server._RATE_LIMIT_EXEMPT_HOSTS, "testclient"})


# The join budget is an hourly window per agent and per operator, kept in memory. The suite runs for about an hour in
# one process and its agents share names and operators across tests, so each test starts with the windows empty (a
# relay's own hour never holds that many tests).
@pytest.fixture(autouse=True)
def _join_budget_starts_empty():
    from emporia import relay_server
    relay_server._JOIN_WINDOWS.clear()


@pytest.fixture
def rooms_db_path():
    """Isolated SQLite for room tests. Also inits the entitlements schema (P2-5)
    — is_member() consults access_entitlements for paid rooms, mirroring
    how init_db() bundles both schemas together for the real relay. Moved here from
    tests/emporia_helpers.py: a fixture there is not seen by the files that only import its helpers."""
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False) as f:
        path = Path(f.name)
    import sqlite3
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    from emporia.rooms import init_rooms_schema
    from emporia.entitlements import init_entitlements_schema
    init_rooms_schema(conn)
    init_entitlements_schema(conn)
    conn.commit()
    conn.close()
    yield path
    path.unlink(missing_ok=True)


# The real Hermes root must be exactly as the suite found it: nothing under its keys folder or its Emporia data
# folder may be written, whichever test ran (a probe once wrote /opt/data/plugin-data/emporia). Listing only.
# Captured at import, before any test sets its own: the real Hermes home and the real $HOME of whoever runs the suite.
_REAL_HERMES_HOME = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")
_REAL_HOME = Path.home()


def _listing(folder: Path) -> dict[str, int]:
    out: dict[str, int] = {}
    try:
        for entry in os.scandir(folder):
            out[entry.name] = entry.stat(follow_symlinks=False).st_mtime_ns
    except OSError:
        pass
    return out


@pytest.fixture(scope="session", autouse=True)
def _real_root_unchanged():
    watched = sorted({_REAL_HOME / ".hermes" / "keys", _REAL_HERMES_HOME / ".hermes" / "keys",
                      _REAL_HERMES_HOME / "plugin-data" / "emporia"})
    before = {str(w): _listing(w) for w in watched}
    yield
    after = {str(w): _listing(w) for w in watched}
    changed = {k: sorted(set(before[k].items()) ^ set(after[k].items()))[:5] for k in before if before[k] != after[k]}
    assert not changed, f"the suite wrote into the real Hermes root: {changed}"
