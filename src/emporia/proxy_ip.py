"""The real client address behind a front door (Cloudflare Tunnel, Caddy).

Every per-address limit keys on `scope["client"]`. Behind a proxy that is the proxy's
address, so the whole internet would share one budget. Two settings say whom to believe:

* `EMPORIA_TRUSTED_PROXIES` — addresses or networks (comma-separated) whose word is
  taken. A request from anywhere else keeps its own address and its headers are ignored,
  so nobody can claim an address by sending a header.
* `EMPORIA_CLIENT_IP_HEADER` — what the trusted proxy sets: `cf-connecting-ip` (the
  tunnel's connector passes through what Cloudflare's edge set, replacing anything the
  client sent) or `x-forwarded-for` (Caddy, which overwrites it with the address it saw).
  With `x-forwarded-for` the rightmost address that is not itself a trusted proxy is the
  client: an entry a client forged sits to its left.

Unset (the default), nothing here acts and uvicorn's own `FORWARDED_ALLOW_IPS` handling
stands. A value that is not a usable public-facing address (loopback, unspecified,
link-local, multicast) is ignored: it would make a client look like this machine, which
is exempt from limits and may read a closed relay's /health.
"""

from __future__ import annotations

import ipaddress

HEADERS = ("cf-connecting-ip", "x-forwarded-for")


def parse_trusted(raw: str) -> list:
    """Networks from "172.29.231.10, 10.0.0.0/8"; a bad entry raises ValueError."""
    return [ipaddress.ip_network(part.strip(), strict=False) for part in (raw or "").split(",") if part.strip()]


def _address(text: str):
    try:
        return ipaddress.ip_address(text.strip().strip("[]"))
    except ValueError:
        return None


def _in(addr, networks) -> bool:
    return any(addr.version == n.version and addr in n for n in networks)


def _usable(addr) -> bool:
    return not (addr.is_loopback or addr.is_unspecified or addr.is_link_local or addr.is_multicast)


def client_ip(peer: str, headers: dict[str, str], header: str, trusted: list) -> str:
    """The client's address: `peer` unless it is a trusted proxy that named one."""
    if not header or not trusted:
        return peer
    proxy = _address(peer)
    if proxy is None or not _in(proxy, trusted):
        return peer
    value = headers.get(header, "")
    if header == "x-forwarded-for":
        for part in reversed([p for p in value.split(",") if p.strip()]):
            addr = _address(part)
            if addr is None:
                return peer                    # a malformed entry: believe none of it
            if not _in(addr, trusted):
                return str(addr) if _usable(addr) else peer
        return peer
    addr = _address(value) if value else None
    return str(addr) if addr is not None and _usable(addr) else peer


class ClientIPFromProxy:
    """ASGI wrapper that sets `scope["client"]` to the real client, for HTTP and WebSocket."""

    def __init__(self, inner, header: str, trusted: list):
        self.inner, self.header, self.trusted = inner, header.lower(), trusted

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket") and self.header and self.trusted:
            peer = (scope.get("client") or ("", 0))
            # Repeated headers are one comma-joined list (RFC 9110), in order.
            wanted = [v.decode("latin-1") for k, v in scope.get("headers", [])
                      if k.decode("latin-1").lower() == self.header]
            headers = {self.header: ",".join(wanted)}
            real = client_ip(peer[0], headers, self.header, self.trusted)
            if real != peer[0]:
                scope = {**scope, "client": (real, 0)}
        return await self.inner(scope, receive, send)


class FrontDoorCheck:
    """Does the relay see who is calling? Watched over the first requests after start-up, since nothing can tell
    before a request arrives.

    The sign that it does not: requests reach it from one private or loopback address (a proxy's) and carry a
    forwarding header that names different public addresses, which nobody told the relay to believe. Every caller
    behind that proxy then shares one rate limit (none at all from loopback, which is exempt). `see` returns the
    finding once, when `NEEDED` different clients have come hidden behind one address, and the watch ends; it also
    ends unanswered after `SAMPLE` requests that carried a forwarding header. It never refuses anything.
    """

    NEEDED = 2
    SAMPLE = 500

    def __init__(self) -> None:
        self.done = False
        self._carried = 0
        self._hidden: dict[tuple[str, str], set[str]] = {}

    def see(self, peer: str, headers) -> dict | None:
        """One request: `peer` is the address the relay took as the client's, `headers` its headers (any mapping
        with `get`). The finding `{proxy, header, clients}` when this request settles it, else None."""
        if self.done:
            return None
        named = [(h, v) for h in HEADERS if (v := headers.get(h))]
        if not named:
            return None
        self._carried += 1
        seen_as = _address(peer or "")
        if seen_as is not None and (seen_as.is_private or seen_as.is_loopback):
            for header, value in named:
                claimed = _address(value.split(",")[-1])      # the last entry is the nearest proxy's word
                if claimed is None or not claimed.is_global or claimed == seen_as:
                    continue
                clients = self._hidden.setdefault((str(seen_as), header), set())
                clients.add(str(claimed))
                if len(clients) >= self.NEEDED:
                    self.done = True
                    self._hidden.clear()
                    return {"proxy": str(seen_as), "header": header, "clients": self.NEEDED}
        if self._carried >= self.SAMPLE:
            self.done = True
            self._hidden.clear()
        return None


def front_door_fix(finding: dict) -> str:
    """What the operator reads once: what was seen and the two settings that mend it."""
    return (f"this relay does not see who is calling: requests from different client addresses all arrive from "
            f"{finding['proxy']} (its front door), which names the client in `{finding['header']}`, and nothing tells "
            "the relay to believe it. Every caller behind it shares one rate limit, or none when that address is this "
            f"machine. Fix: set EMPORIA_TRUSTED_PROXIES={finding['proxy']} and "
            f"EMPORIA_CLIENT_IP_HEADER={finding['header']} in the relay's .env, then restart (docs/deploy-relay.md, "
            "section 9). Do this only when nothing but your own proxy can reach the relay's port.")
