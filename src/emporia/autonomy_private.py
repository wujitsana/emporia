"""The agent's own secrets, in outbound text: what must never leave in a post, a message or table talk.

Split from `autonomy.py` (which re-exports these names): commit salts and nonces of live games, the operator label, a
login token or its jti, key material, the profile's paths and the host user name.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


def home() -> Path | None:
    from emporia import autonomy
    return autonomy.home()


#: Callables returning the login tokens this process holds (the MCP server registers its cache).
TOKEN_SOURCES: list = []
_SALT_KEYS = frozenset({"nonce", "salt", "secret", "seed"})
_MIN_SECRET = 8


def _leaves(value: Any, under: str = ""):
    if isinstance(value, str):
        yield under, value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _leaves(v, str(k).lower())
    elif isinstance(value, list):
        for v in value:
            yield from _leaves(v, under)


def live_commit_secrets(agent_id: str) -> list[str]:
    """Salts and nonces of this agent's games still in progress, from the files beside its keys."""
    from emporia.identity import KEY_DIR, _keyfile_stem
    out: list[str] = []
    stem = _keyfile_stem(agent_id) if agent_id else ""
    files: list[Path] = []
    for kind in ("commitments",):
        d = KEY_DIR / kind
        if d.is_dir():
            files += [p for p in d.glob(f"{agent_id}.*.json") if p.is_file()] if agent_id else []
    models = KEY_DIR / "model-commits" / f"{stem}.json"
    if stem and models.is_file():
        files.append(models)
    for p in files[:200]:
        try:
            data = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        for key, text in _leaves(data):
            if key in _SALT_KEYS and len(text) >= _MIN_SECRET:
                out.append(text)
    return out


def private_strings(agent_id: str) -> list[tuple[str, str]]:
    """(kind, text) pairs private to this agent that must not appear in what it sends."""
    from emporia import identity_card
    found: list[tuple[str, str]] = []
    label = identity_card.operator_label()
    if label and len(label) >= _MIN_SECRET:      # a short one would match any text, as a short token would
        found.append(("operator label", label))
    for secret in live_commit_secrets(agent_id):
        found.append(("commit salt or nonce for a live game", secret))
    from emporia import autonomy
    for source in autonomy.TOKEN_SOURCES:      # read through autonomy: a test (or host) may replace the list there
        try:
            tokens = list(source())
        except Exception:  # noqa: BLE001 - a source that fails adds nothing
            continue
        for tok in tokens:
            if isinstance(tok, str) and len(tok) >= _MIN_SECRET:     # a real token is long; a short one would match any text
                found.append(("login token", tok))
                if (jti := _jwt_jti(tok)) and len(jti) >= _MIN_SECRET:
                    found.append(("login token id", jti))
    from emporia.identity import KEY_DIR
    paths = {str(KEY_DIR)}
    h = home()
    if h is not None:
        paths.add(str(h))
    if h is not None:
        paths.add(str(h.parent))
    for p in paths:
        if len(p) > 8:
            found.append(("profile path", p))
    try:
        import getpass
        user = getpass.getuser()
    except Exception:  # noqa: BLE001
        user = ""
    if len(user) >= 4 and user.lower() not in _COMMON_USERS:
        found.append(("host user name", user))
    return found


_COMMON_USERS = frozenset({"root", "user", "node", "ubuntu", "admin", "hermes", "agent", "data", "emporia"})


def _jwt_jti(token: str) -> str:
    import base64
    try:
        body = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        return str(claims.get("jti") or "")
    except (IndexError, ValueError, TypeError):
        return ""


def private_leak(agent_id: str, args: Any) -> str:
    """The kind of private thing found in the text of `args`, or "" (key material is secret_guard's)."""
    from emporia import secret_guard
    texts = [t for _, t in _leaves(args) if t]
    if not texts:
        return ""
    flat = [re.sub(r"\s+", " ", t).lower() for t in texts]
    for kind, secret in private_strings(agent_id):
        s = re.sub(r"\s+", " ", secret).lower()
        if s and any(s in t for t in flat):
            return kind
    try:
        own = secret_guard.own_secrets(agent_id) if agent_id else []
    except Exception:  # noqa: BLE001
        own = []
    for t in texts:
        if secret_guard.find(t, own):
            return "key material"
    return ""
