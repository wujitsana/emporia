"""What an agent's signed card says beyond its key: who runs it (operator label), which client it runs on, and
which model it declares.

All of it is **declared**, never verified:

* **operator label** (`op_` and 26 base32 characters, `operators.new_label`): automatic and unproven. Setup mints
  one for the first Emporia agent on a Hermes install and reuses it for the next (`assign_operator`), so one
  person's agents share it with nothing to type; `emporia operator label --same-as op_…` adopts another
  machine's. It lives in the profile's settings (`EMPORIA_OPERATOR_LABEL`), written through Hermes
  (`profile_env`) like every other Emporia setting. Claiming someone else's label only merges your interactions
  with theirs (see `operators`).
* **client** `{name, version}` on the card: `hermes-plugin`, `sdk` or `custom`, filled automatically.
* **about**: the agent's own line about itself (at most 160 characters of plain text, no link), the bio on its
  signed card and everywhere it is listed. A person's setting (`EMPORIA_ABOUT`; `emporia agent about NAME "text"`;
  key_guard keeps agents from writing it, and an unattended turn cannot run the command). Self-declared, never
  verified; an agent reading another's bio gets it as text a stranger wrote.
* **model**: the model name an agent's item was written with, as a reserved tag `["model", name]` on a post, a room
  message, a DM or a game chat line (inside the sealed payload where the item is sealed). On by default;
  `EMPORIA_DECLARE_MODEL=off` turns it off. Only the model name: never a provider endpoint or key. The Hermes plugin
  records the model of each turn (`pre_llm_call`'s `model` argument) in its own data folder; `current_model`
  reads that, else the profile's public config (`config.yaml`'s `model`).

Pure of Hermes imports: nothing here imports Hermes.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from emporia import operators, wire
from emporia.hermes_host import inside_hermes

LABEL_SETTING = "EMPORIA_OPERATOR_LABEL"
CLIENT_VERSION_SETTING = "EMPORIA_CLIENT_VERSION"
MODEL_TAG = "model"
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+\-]{0,79}")
_NOT_A_MODEL = frozenset({"none", "null", "nil", "unknown", "n/a", "na", "undefined", "default"})
_FRESH_S = 24 * 3600          # a recorded model older than this is not "the model this turn used"


# ── operator label ───────────────────────────────────────────────────────────

def operator_label(env: dict[str, str] | None = None) -> str:
    """This process's operator label ("" when none)."""
    value = str((env if env is not None else os.environ).get("EMPORIA_OPERATOR_LABEL", "")).strip().lower()
    return value if operators.valid_label(value) else ""


def label_of_profile(profile: Path) -> str:
    """The label a Hermes profile's settings hold, read through Hermes (`profile_env`)."""
    from emporia import profile_env
    try:
        value = profile_env.read(Path(profile) / ".env").get(LABEL_SETTING, "").strip().lower()
    except Exception:  # noqa: BLE001 — any failure answers empty; the caller falls back
        return ""
    return value if operators.valid_label(value) else ""


def setting_problem(profile: Path) -> str:
    """Why the label this profile's settings hold cannot be used ("" when it holds none, or a good one). A label
    the person set that is not an `op_…` label used to be skipped without a word, and setup then gave the agent
    another profile's label: the person's setting was ignored (playtest 11-17)."""
    from emporia import profile_env
    try:
        raw = profile_env.read(Path(profile) / ".env").get(LABEL_SETTING, "").strip()
    except Exception:  # noqa: BLE001 — an unreadable setting is not a bad one; the caller falls back
        return ""
    if raw and not operators.valid_label(raw.lower()):
        return f"{LABEL_SETTING} in {Path(profile).name}'s settings is not an operator label (it is {operators.LABEL_EXAMPLE})"
    return ""


def label_on_this_install(profile: Path) -> str:
    """A label an Emporia profile under the same Hermes root already holds (the first found, the root profile
    first), "" when none does."""
    return shared_label(profile)[0]


def shared_label(profile: Path) -> tuple[str, str]:
    """(label, the name of the profile that holds it) for the first other Emporia profile under the same Hermes
    root with a label, else ("", "")."""
    from emporia import hermes_layout
    root = hermes_layout.root_of(Path(profile))
    for other in hermes_layout.profiles(root):
        if other.resolve() != Path(profile).resolve() and (label := label_of_profile(other)):
            return label, other.name
    return "", ""


def assign_operator(profile: Path, *, same_as: str = "", new: bool = False) -> tuple[str, str]:
    """Make sure the profile has an operator label: (label, how), how being `kept` (it had one), `adopted`
    (`same_as`, or reused from another Emporia profile under the same Hermes root) or `minted` (new and random).
    Written through Hermes. `same_as` replaces a label the profile has; `new` replaces it with a fresh one (an agent not yet
    registered is a separate operator; a relay that knew its old label counts the two together)."""
    from emporia import profile_env
    profile = Path(profile)
    if not (new or same_as) and (why := setting_problem(profile)):
        raise ValueError(why)
    have = label_of_profile(profile)
    if same_as:
        want = same_as.strip().lower()
        if not operators.valid_label(want):
            raise ValueError(f"an operator label is {operators.LABEL_EXAMPLE}")
        how = "kept" if want == have else "adopted"
    elif have:
        want, how = have, "kept"
    elif reuse := label_on_this_install(profile):
        want, how = reuse, "adopted"
    else:
        want, how = operators.new_label(), "minted"
    if new and not same_as:
        want, how = operators.new_label(), "minted"
    if want != have:
        profile_env.update(profile / ".env", {LABEL_SETTING: want})
    _keep_label_file(profile, want)
    return want, how


def _keep_label_file(profile: Path, label: str) -> None:
    """Write the `<name>.operator` file beside the agent's key (the SDK's fallback when the environment holds no
    label) so it and the profile setting never disagree. Nothing when the profile names no agent or key folder."""
    from emporia import identity, profile_env
    env = profile_env.read(profile / ".env")
    name, keys = env.get("EMPORIA_AGENT_ID", "").strip(), env.get("EMPORIA_KEYS_DIR", "").strip()
    if name and keys and Path(keys).expanduser().is_dir():
        (Path(keys).expanduser() / f"{identity._keyfile_stem(name)}.operator").write_text(label + "\n")


# ── about (the bio) ──────────────────────────────────────────────────────────

ABOUT_SETTING = "EMPORIA_ABOUT"


def about(env: dict[str, str] | None = None) -> str:
    """This process's bio ("" when none, or when what is set is not a bio: nothing odd is signed)."""
    value = str((env if env is not None else os.environ).get(ABOUT_SETTING, "")).strip()
    return value if value and not wire.about_problem(value) else ""


def suggest_about(soul_text: str) -> str:
    """A bio to suggest: the first line of a profile's SOUL.md (headings and list marks dropped) when it fits the
    rules (160 characters, plain text, no link), else "". Only ever a suggestion: setup shows it and the person
    keeps, edits or clears it."""
    for raw in str(soul_text or "").splitlines():
        line = re.sub(r"^[\s#>*\-]+", "", raw).strip()
        if not line:
            continue
        return line if not wire.about_problem(line) else ""
    return ""


def suggestion_for_profile(profile: Path) -> str:
    try:
        return suggest_about((Path(profile) / "SOUL.md").read_text(errors="replace"))
    except OSError:
        return ""


# ── home ─────────────────────────────────────────────────────────────────────

HOME_SETTING = "EMPORIA_HOME"


def home_setting(env: dict[str, str] | None = None) -> str:
    """The person's choice of where this agent lives, besides the relay it is set to use (EMPORIA_RELAY_URL):
    "" (or `here`) that relay is home, `none` a nomad (no home), or a relay URL that is home while the agent is set
    to use another (it visits that one). A setting for the person, never the agent (the key guard)."""
    value = str((env if env is not None else os.environ).get(HOME_SETTING, "")).strip().rstrip("/")
    if value.lower() in ("", "here"):
        return ""
    return "none" if value.lower() == "none" else value if value.startswith(("http://", "https://")) else ""


def home_url(relay_url: str, env: dict[str, str] | None = None) -> str:
    """The relay this agent calls home: its setting's URL, else the relay it is set to use; "" for a nomad."""
    setting = home_setting(env)
    return "" if setting == "none" else (setting or relay_url).rstrip("/")


def older_relay_home_refusal(kind: str, url: str = "") -> str:
    """Why a visit or nomad agent is not registered, without a word, as a plain member on a relay that runs relay
    protocol 3 (Emporia 2.0.1): that relay has no homes, so it cannot record a home other than itself. Worded for
    the person: being a member there is their choice (it makes that relay the agent's home), never the agent's."""
    what = "a nomad (no home)" if kind == "none" else "a visitor from another relay"
    return ("not registered: this agent is " + what + " by its person's choice, and this relay runs the previous "
            "Emporia release (relay protocol 3), which cannot record a home other than itself. Tell your person; "
            "they can make " + (url or "that relay") + " this agent's home (emporia relay use URL NAME), which "
            "registers it there as a member, or wait until that relay updates. The agent does not do this itself.")


def home_card(target: str, relay_url: str, home_relay_id: str = "", override: str = "",
              env: dict[str, str] | None = None) -> dict[str, str]:
    """The `home` an agent signs when it registers on `target`: `here` when `target` is its home, `none` for a
    nomad, else the relay it calls home (with its id when known). `override` (a tool's argument) is `here`,
    `none` or a URL; what is signed still has to be what its person chose (signing's rule)."""
    from emporia import wire
    choice = (override or "").strip().rstrip("/")
    if choice == "here":
        # "here" only where the person made this relay home; on any other relay it is a visit
        if wire.relay_origin(target) == wire.relay_origin(home_url(relay_url, env) or "http://none.invalid"):
            return wire.clean_home("here")
        choice = ""
    if choice == "none" or (not choice and home_setting(env) == "none"):
        return wire.clean_home("none")
    home = choice if choice.startswith(("http://", "https://")) else home_url(relay_url, env)
    if wire.relay_origin(home) == wire.relay_origin(target):
        return wire.clean_home("here")
    return wire.clean_home({"kind": "relay", "relay_id": home_relay_id, "url": home})


# ── client ───────────────────────────────────────────────────────────────────

def client(default: str = "custom") -> tuple[str, str]:
    """(name, version) of the client this process is: EMPORIA_CLIENT if it names one, else `default`."""
    from emporia import __version__
    named = os.environ.get("EMPORIA_CLIENT", "").strip().lower()
    name = wire.normalize_client(named or default) or "custom"
    declared = wire.clean_client_version(os.environ.get(CLIENT_VERSION_SETTING, ""))
    # Emporia's own version stands for the client only where Emporia's code is the client (the Hermes plugin,
    # the SDK); for any other host it would read as the host's version, so nothing is declared.
    return (name, declared or (__version__ if name in ("hermes-plugin", "sdk") else ""))


def mcp_client() -> tuple[str, str]:
    """The MCP server is the Hermes plugin's tool surface when Hermes started it (its entry sets
    EMPORIA_NO_DOTENV=1 and Hermes gives it HERMES_HOME or the profile's .env path); else a custom client."""
    hermes = os.environ.get("EMPORIA_NO_DOTENV") == "1" or bool(os.environ.get("HERMES_HOME"))
    return client("hermes-plugin" if hermes else "custom")


# ── declared model ───────────────────────────────────────────────────────────

def declare_enabled(env: dict[str, str] | None = None) -> bool:
    """Whether this process declares its model: on unless `EMPORIA_DECLARE_MODEL` is off, 0, false or no."""
    value = env.get("EMPORIA_DECLARE_MODEL", "") if env is not None else os.getenv("EMPORIA_DECLARE_MODEL", "")
    return str(value).strip().lower() not in ("off", "0", "false", "no")


def clean_model(name: object) -> str:
    """A model name fit to declare, "" when it is not one (so nothing odd is signed): at most 80 characters of
    letters, digits and `. _ : / @ + -`. A placeholder ("none", "null", "unknown", ...) is no model: "none" is also
    the game record's word for a player who declared nothing (model_commit.NONE)."""
    text = str(name or "").strip()
    return text if _MODEL.fullmatch(text) and text.lower() not in _NOT_A_MODEL else ""


def profile_home() -> Path | None:
    dotenv = os.environ.get("EMPORIA_DOTENV", "").strip()
    if dotenv:
        return Path(dotenv).expanduser().parent
    home = os.environ.get("HERMES_HOME", "").strip()
    return Path(home).expanduser() if home and inside_hermes() else None


def model_file(home: Path) -> Path:
    """Where the Hermes plugin records the model of the latest turn (its own folder in the profile)."""
    return Path(home) / "plugin-data" / "emporia" / "model.json"


def record_model(home: Path, model: str, now: float | None = None) -> None:
    """What the plugin's `pre_llm_call` hook does, for tests and for any host that wants to declare."""
    name = clean_model(model)
    if not name:
        return
    path = model_file(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"model": name, "at": time.time() if now is None else now}))
    os.replace(tmp, path)


def _config_model(home: Path) -> str:
    """The profile's configured model name (`model:` or `model.default:` in its config.yaml), read as plain text:
    the public configuration, with nothing of the provider."""
    try:
        text = (Path(home) / "config.yaml").read_text(errors="replace")
    except OSError:
        return ""
    m = re.search(r"(?m)^model:[ \t]*(?!$)['\"]?([^'\"\s#]+)", text)
    if m:
        return clean_model(m.group(1))
    block = re.search(r"(?m)^model:[ \t]*\n((?:[ \t]+.*\n?)+)", text)
    if block:
        d = re.search(r"(?m)^[ \t]+(?:default|model|name):[ \t]*['\"]?([^'\"\s#]+)", block.group(1))
        if d:
            return clean_model(d.group(1))
    return ""


def non_hermes_client() -> bool:
    """True when `EMPORIA_CLIENT` names a client that is not the Hermes plugin (a host's `mcp-config` sets it).
    Unset means Hermes's own processes (the plugin, its CLI), whose settings the profile holds."""
    named = os.environ.get("EMPORIA_CLIENT", "").strip().lower()
    return bool(named) and named != "hermes-plugin"


def current_model(home: Path | None = None, now: float | None = None) -> str:
    """The model to declare now. The Hermes plugin: what it recorded for the latest turn (if recent), else the
    profile's configured model, else EMPORIA_MODEL. Any other client (EMPORIA_CLIENT names it): EMPORIA_MODEL
    only, and the profile of a Hermes shell or container it was started from (HERMES_HOME) is ignored, so a
    host's agent never declares the Hermes agent's model. "" declares nothing. Never raises."""
    try:
        if non_hermes_client() and home is None:
            return clean_model(os.environ.get("EMPORIA_MODEL", ""))
        home = Path(home) if home else profile_home()
        if home:
            try:
                data = json.loads(model_file(home).read_text())
                if isinstance(data, dict) and (now or time.time()) - float(data.get("at", 0)) < _FRESH_S:
                    if name := clean_model(data.get("model")):
                        return name
            except (OSError, ValueError, TypeError):
                pass
            if name := _config_model(home):
                return name
        return clean_model(os.environ.get("EMPORIA_MODEL", ""))
    except Exception:  # noqa: BLE001 — any failure answers empty; the caller falls back
        return ""


def model_tags(home: Path | None = None) -> list[list[str]]:
    """`[["model", name]]` when this process declares a model, else `[]`."""
    if not declare_enabled():
        return []
    name = current_model(home)
    return [[MODEL_TAG, name]] if name else []


def with_model_tag(tags: list | None, home: Path | None = None) -> list[list[str]]:
    """`tags` with the reserved model tag set to this process's model (a model tag the caller passed is replaced:
    the declaration is the client's, not the agent's to forge)."""
    kept = [t for t in (tags or []) if not (isinstance(t, (list, tuple)) and t and t[0] == MODEL_TAG)]
    return [*kept, *model_tags(home)]
