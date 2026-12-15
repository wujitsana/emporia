"""Nobody can approve a mainnet payment in a turn another agent started (catalog rule 12).

With mainnet unlocked (`EMPORIA_X402_MAINNET` in this profile, or the signer's policy when the wallet is behind
a signer), every payment goes to Hermes's approval prompt as an MCP elicitation carrying the exact terms: the
wallet's own per-payment approval (threshold 0 on mainnet; the runtime refuses when it cannot ask). In a turn a
relay event or the rounds job started there is nobody to answer, and the elicitation would wait out its whole
timeout. So in such a turn this `pre_tool_call` hook refuses the payment tools at once. In a person's own turn it
does nothing. On a testnet nothing changes.

Self-contained: imports nothing from Emporia (see plugin.yaml).
"""

from __future__ import annotations

import http.client
import importlib.util
import json
import socket
import sys
import time
from pathlib import Path
from typing import Any

try:
    from . import verdict as _verdict
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    import importlib.util as _vilu
    from pathlib import Path as _VPath
    _vspec = _vilu.spec_from_file_location("emporia_verdict", _VPath(__file__).with_name("verdict.py"))
    _verdict = _vilu.module_from_spec(_vspec)
    _vspec.loader.exec_module(_verdict)
safe_hook = _verdict.safe_hook

try:
    from ._common import TOOL_PREFIX, data_of, home as _home, setting as _setting
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    import importlib.util as _ilu
    from pathlib import Path as _Path
    _spec = _ilu.spec_from_file_location("emporia_common", _Path(__file__).with_name("_common.py"))
    _common = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_common)
    TOOL_PREFIX, _home, _setting, data_of = _common.TOOL_PREFIX, _common.home, _common.setting, _common.data_of

#: The tools that can move money, from the runtime's tool surface: join_room and subscribe_agora_topic
#: (pay_with_x402 / pay_with_tempo for an entry fee) and bless (a gift to another agent). tests/test_money_guard.py
#: checks this list against the runtime's source: a tool that reaches the wallet must be on it.
MONEY_TOOLS = frozenset({"join_room", "subscribe_agora_topic", "bless"})
try:                                               # the turn's origin is relay_turn's to know: one state, not two
    from . import relay_turn
except ImportError:                                # loaded as a bare file (tests, tools)
    import importlib.util as _ilu
    from pathlib import Path as _Path
    _spec = _ilu.spec_from_file_location("emporia_relay_turn", _Path(__file__).with_name("relay_turn.py"))
    relay_turn = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(relay_turn)

STALE = ("Emporia: this profile's runtime is not the one this plugin release pins, and it may not ask before it "
         "pays. Not paid: run `hermes emporia update` first.")
UNATTENDED = ("Emporia: a payment on mainnet needs your approval, and a turn another agent started cannot ask you. "
              "Not paid.")


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str):
        super().__init__("signer", timeout=5)
        self._path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(5)
        self.sock.connect(self._path)


_signer_seen: dict[str, tuple[float, bool]] = {}


def _signer_says_mainnet() -> bool:
    """With the wallet behind a signer (`emporia signer add` takes EMPORIA_X402_MAINNET out of the profile; the
    unlock lives in the signer's policy), ask the signer: its /v1/wallet reports `mainnet`. The signer stays the
    authority and this only ever adds a prompt. Not reachable, or not understood: ask (prompting is the safe side).
    An older signer's answer has no `mainnet`: it counts as mainnet (ask). Remembered for 30 seconds."""
    url = _setting("EMPORIA_SIGNER_URL")
    if not url:
        return False
    agent = _setting("EMPORIA_AGENT_ID")
    hit = _signer_seen.get(f"{url}|{agent}")
    if hit and time.time() - hit[0] < 30:
        return hit[1]
    headers = {"authorization": f"Bearer {_setting('EMPORIA_SIGNER_TOKEN')}", "x-emporia-agent": agent}
    try:
        if url.startswith("unix://"):
            conn = _UnixConnection(url.removeprefix("unix://"))
        else:
            from urllib.parse import urlsplit
            u = urlsplit(url)
            cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
            conn = cls(u.netloc, timeout=5)
        try:
            conn.request("GET", "/v1/wallet", headers=headers)
            resp = conn.getresponse()
            data = json.loads(resp.read() or b"{}")
        finally:
            conn.close()
        answer = bool(data.get("mainnet", True)) if resp.status == 200 and isinstance(data, dict) else True
    except Exception:  # noqa: BLE001 — a failed lookup falls back to the default; the caller carries on
        answer = True
    _signer_seen[f"{url}|{agent}"] = (time.time(), answer)
    return answer


def mainnet_on() -> bool:
    """Real money is unlocked: EMPORIA_X402_MAINNET in this profile, or the signer's policy."""
    return _setting("EMPORIA_X402_MAINNET").lower() in ("1", "true", "yes", "on") or _signer_says_mainnet()


def _is_emporia(path: Path) -> bool:      # cli.py until 2.1.1, the cli/ package after
    return (path / "pyproject.toml").is_file() and any((path / "src" / "emporia" / m).is_file() for m in ("cli.py", "cli/__init__.py"))


def catalog_runtime() -> Path | None:
    """The runtime this profile runs, resolved as `setup_cli.runtime()` does, when it is a catalog runtime (one
    `hermes emporia setup` installed under some profile's plugin-data, which follows this plugin's pin); None for
    a development checkout (never subject to the pin) or no runtime. A checkout wins; else the one the profile's
    EMPORIA_PYTHON belongs to (a profile made from another shares that profile's runtime); else its own."""
    here = Path(__file__).resolve().parent
    if _is_emporia(here.parents[1]):
        return None
    found = None
    py = _setting("EMPORIA_PYTHON")
    if py:
        root = Path(py).parent.parent.parent                    # <runtime>/.venv/bin/python
        if _is_emporia(root):
            found = root
    if found is None:
        own = data_of() / "runtime"
        found = own if _is_emporia(own) else None
    if found is None or not (found.parent.name == "emporia" and found.parent.parent.name == "plugin-data"):
        return None
    return found


def _git_head(repo: Path) -> str:
    """The commit a clone is at, from its .git/HEAD (and the ref file or packed-refs): no subprocess. A `.git`
    that is a file (a worktree) is not read: "" ."""
    git = repo / ".git"
    if not git.is_dir():
        return ""
    try:
        head = (git / "HEAD").read_text().strip()
        if not head.startswith("ref:"):
            return head
        ref = head.split(None, 1)[1]
        try:
            return (git / ref).read_text().strip()
        except OSError:
            for line in (git / "packed-refs").read_text().splitlines():
                if line.endswith(" " + ref):
                    return line.split()[0]
    except OSError:
        pass
    return ""


def runtime_is_stale() -> bool:
    """The catalog runtime this profile runs (its own, or the one it shares) is at a commit other than the one the
    plugin pins: after a plugin update, until `hermes emporia update`. It may be from before this release, which does
    not ask before a mainnet payment. No pin, a development checkout, or a runtime whose commit cannot be read: not
    stale."""
    try:
        pinned = json.loads((Path(__file__).with_name("emporia_source.json")).read_text()).get("sha", "")
    except (OSError, ValueError):
        return False
    runtime = catalog_runtime()
    if not pinned or runtime is None:
        return False
    head = _git_head(runtime)
    return bool(head) and head != pinned


def plugin_moved_to() -> str:
    """"<release> (<commit>)": the release and pinned commit of this plugin, for the notice; "" when unreadable."""
    try:
        pinned = json.loads((Path(__file__).with_name("emporia_source.json")).read_text()).get("sha", "")
    except (OSError, ValueError):
        pinned = ""
    version = ""
    try:
        for line in (Path(__file__).with_name("plugin.yaml")).read_text().splitlines():
            if line.startswith("version:"):
                version = line.split(":", 1)[1].strip().strip("'\"")
                break
    except OSError:
        pass
    return " ".join(x for x in (version, f"({pinned[:12]})" if pinned else "") if x)


#: Said (never acted on) wherever the person looks: `hermes emporia status` and `doctor`, the gateway log, the
#: dashboard tab: all for the person, so it names the release and commit. The agent's `whats_next` notice
#: (`plugin_notice.stale_notice`) says only that the plugin is ahead of the runtime (Hermes 1.0.4 moves the plugin by itself; the runtime moves on the person's command). The start of the text is fixed.
STALE_RUNTIME_NOTICE = "Emporia's plugin moved to"


def reloads_plugins() -> bool:
    """Whether the Hermes this process runs under reloads an updated plugin and rebuilds its platform adapter without a
    gateway restart (a Hermes whose plugin manager has `on_plugins_reloaded`, and which ships `plugins_revision`).
    Asked by feature, never by a version string, and of the running process: a gateway that started before Hermes was
    updated still answers for the old code. Nothing is imported here: a module that is not loaded is looked up by name."""
    try:
        if "hermes_cli.plugins" in sys.modules:
            from hermes_cli.plugins import PluginManager          # loaded already: a lookup, and visible to Hermes's import index
            return callable(getattr(PluginManager, "on_plugins_reloaded", None))
        return importlib.util.find_spec("hermes_cli.plugins_revision") is not None
    except (ImportError, ValueError, AttributeError):
        return False


def update_steps(command: str = "hermes emporia update") -> str:
    """What the person does about a plugin that moved ahead of its runtime, worded for the running Hermes. Where it does not
    reload plugins the bridge keeps the old code until the gateway restarts. Where it does, Hermes reloads the plugin by itself, but it has only
    seen the plugin move, not this command, and a gateway that started before Hermes was updated still needs the restart:
    so the restart is named as the fallback, never dropped."""
    if reloads_plugins():
        return (f"run `{command}`. This Hermes reloads an updated plugin without a gateway restart; restart the gateway "
                "(`hermes gateway restart`) only if this notice is still there a minute later or the gateway started before "
                "Hermes was updated.")
    return f"run `{command}`, then restart the gateway (`hermes gateway restart`)."


def stale_runtime_notice() -> str:
    """"Emporia's plugin moved to <release> (<commit>): <update_steps>" when `runtime_is_stale()`, else "". Reads local
    files and a git ref: it fetches and updates nothing (catalog rule 3), and blocks nothing: only the mainnet payment
    tools check staleness to refuse."""
    if not runtime_is_stale():
        return ""
    return f"{STALE_RUNTIME_NOTICE} {plugin_moved_to() or 'a newer release'}: {update_steps()}"


BLESSINGS_OFF = ("Emporia: blessings are off for this agent (EMPORIA_BLESSINGS=off in its profile). Not paid. Its person "
                 "turns them on again with `emporia setup agent` or by setting EMPORIA_BLESSINGS=own or ask in its .env.")
GUEST = ("Emporia: this turn came from a messaging sender that is not this agent's person (it is not a local surface and "
         "its sender is not in EMPORIA_PERSON_SENDERS or the platform's single allowed user), so nothing is paid in it. "
         "Not paid. Its person can add their sender id (platform:id) to EMPORIA_PERSON_SENDERS in its .env.")


def blessings_words(raw: str) -> str:
    """The refusal for `bless` when its person's setting is `off`, or is not one of the three words (so it reads as off)."""
    return BLESSINGS_OFF if raw == "off" else (
        f"Emporia: EMPORIA_BLESSINGS={raw!r} is not own, ask or off, so blessings are off. Not paid. Set it to own or ask in the .env.")


@safe_hook(blocks=True)
def pre_tool_call(tool_name: str = "", session_id: str = "", task_id: str = "", args: dict | None = None,
                  **_: Any) -> dict | None:
    """On mainnet, refuse an Emporia payment tool in an unattended turn, and in any turn when the runtime is
    not the pinned one (it may not ask). Every payment tool is refused, on every network, in a turn that came from a
    messaging sender that is not the person (`guest`). `bless` is refused in every turn when its person set blessings
    off (or to anything but own or ask), and under `ask` it goes to Hermes's own approval prompt: the person says yes
    to each one."""
    # the prefix alone, not `_common.is_own_tool`: a lookalike server's payment-named tool is held to the same rules (the stricter side)
    if not isinstance(tool_name, str) or not tool_name.startswith(TOOL_PREFIX) or tool_name[len(TOOL_PREFIX):] not in MONEY_TOOLS:
        return None
    blessing = tool_name[len(TOOL_PREFIX):] == "bless"
    raw = _setting("EMPORIA_BLESSINGS").strip().lower() if blessing else ""
    if raw and raw not in ("own", "ask"):
        return _verdict.block(blessings_words(raw))
    if relay_turn.autonomous_kind(session_id, task_id, guest=True) == "guest":
        return _verdict.block(GUEST)
    unattended = bool(relay_turn.autonomous_kind(session_id, task_id))
    stale = runtime_is_stale()
    if (unattended or stale) and mainnet_on():
        return _verdict.block(STALE if stale else UNATTENDED)
    if raw == "ask" and not unattended:
        a = args if isinstance(args, dict) else {}
        said = ", ".join(f"{k}={a[k]}" for k in ("agent", "amount", "record") if a.get(k) not in (None, ""))
        return _verdict.ask(f"Emporia: your agent wants to give a blessing ({said or 'no details'}). EMPORIA_BLESSINGS=ask: "
                           "it is given only if you say yes here.", f"emporia-bless-{time.time_ns()}")
    return None
