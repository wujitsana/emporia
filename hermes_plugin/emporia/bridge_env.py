"""What the bridge process is given: its environment, from an allowlist of the host's and this profile's own values.

Imports nothing from Emporia and nothing of the host's: the host hands in how one of the profile's settings is read.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from typing import Any

from ._wake_table import DEFAULT_THREAD_LIMIT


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


def profile_values(names: set[str], get: Callable[[str, str], Any]) -> dict[str, str]:
    """This profile's Emporia settings and keys, and its vault variables, out of `names` (every name the profile's
    scope holds), each read through `get` (the host's scoped read of one name)."""
    out: dict[str, str] = {}
    for name in sorted(n for n in names if n.startswith("EMPORIA_") and n not in _NOT_THE_BRIDGES
                       and not n.startswith("EMPORIA_NEMO_")):
        value = get(name, "")
        if value not in (None, ""):
            out[name] = str(value)
    if fam := _vault_families(out):
        for name in sorted(n for n in names if n.startswith(fam)):
            value = get(name, "")
            if value not in (None, ""):
                out[name] = str(value)
    for name in sorted(_linked_names(out) - set(out)):
        value = get(name, "")
        if value not in (None, ""):
            out[name] = str(value)
    return out


def child_env(profile_values: dict[str, str], profile_home: str, dotenv: str, thread_limit: int,
              wake_listed: frozenset[str]) -> dict[str, str]:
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
    env.update(profile_values)
    if profile_home:
        env["HERMES_HOME"] = profile_home
    # Which of these are the agent's, so a relay the bridge restarts gets none of them.
    env["EMPORIA_HANDED_NAMES"] = ",".join(sorted(profile_values))
    if dotenv:
        env["EMPORIA_DOTENV"] = dotenv
    env["EMPORIA_NO_DOTENV"] = "1"
    if thread_limit != DEFAULT_THREAD_LIMIT:     # also one set in the gateway's config: the bridge
        env["EMPORIA_THREAD_LIMIT"] = str(thread_limit)     # leaves unread what is past the same limit
    if wake_listed and "EMPORIA_ALLOWED_USERS" not in env:      # likewise: the bridge is the judge
        env["EMPORIA_ALLOWED_USERS"] = ",".join(sorted(wake_listed))
    return env
