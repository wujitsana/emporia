"""The local console's own look at an agent's ERC-8004 link (docs/protocol.md §3.20, plan §6).

The relay's card says what the relay read. This reads the chain itself, from this machine, over the RPCs in
`networks.py` (or `EMPORIA_RPC_<CHAINID>`), at one pinned block, and cached for ten minutes: "checked by you at block
N" is the one status the viewer need not take on anyone's word. It also shows the agent's registration text and image
-- both a stranger's, so both are treated as hostile:

* text: capped, NFKC-normalised, control and format characters removed, flagged by the injection firewall; it is
  never the agent's name and never an instruction;
* image: only an on-chain `data:` URI (the bound token's art when it is held by the signer, else the registration's own
  image); caps of 64 KB (registration), 1 MB (token JSON) and 256 KB (image); the type decided by the bytes' magic
  number, never the declared one; an SVG is parsed (no DTD, no entity) and shown only when every element and attribute,
  by namespace and local name, is on a drawing allowlist (`SVG_ELEMENTS`, `SVG_ATTRIBUTES`; references only to `#id`);
  a remote URL (https, ipfs) is never fetched. The route that serves it sets `Content-Security-Policy: sandbox;
  default-src 'none'` and `nosniff`; the page shows it in an `<img>`, never inline, and never an `animation_url`.

Reads only. Nothing here signs, writes or sends anything to the relay.
"""
from __future__ import annotations

import base64
import binascii
import json
import re
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any
from collections.abc import Callable
from urllib.parse import unquote_to_bytes

from emporia import erc8004, networks
from emporia.erc8004_register import names_agent
from emporia.chain_read import ChainRevert, ChainUnknown, PinnedReader

CACHE_SECONDS = 600
CACHE_MAX = 64                      # looks remembered at once (oldest dropped first)
REGISTRATION_CAP = 64 * 1024
TOKEN_JSON_CAP = 1024 * 1024
IMAGE_CAP = 256 * 1024
NAME_CAP, DESCRIPTION_CAP = 80, 400
SEL_TOKEN_URI = bytes.fromhex("c87b56dd")      # tokenURI(uint256)
RESPONSE_CAP = 4 * 1024 * 1024                 # a token's `data:` JSON arrives hex-encoded and base64-inflated


class Refused(Exception):
    """Not shown, and why (the words are the viewer's)."""


# -- text ------------------------------------------------------------------------------------------
def clean_text(value: Any, cap: int) -> str:
    """A stranger's text as shown: a string only, NFKC-normalised, no control or format characters (no bidi tricks,
    no zero-width), whitespace collapsed, cut at `cap` with an ellipsis."""
    if not isinstance(value, str):
        return ""
    text = unicodedata.normalize("NFKC", value)
    text = "".join(" " if c.isspace() else c for c in text if unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co", "Cn")
                   or c.isspace())
    text = re.sub(r" +", " ", text).strip()
    return text if len(text) <= cap else text[: cap - 1].rstrip() + "…"


def stranger_text(value: Any, cap: int) -> tuple[str, list[str]]:
    """(the cleaned text, its injection flags)."""
    from emporia.engine.guardrails import injection_flags
    text = clean_text(value, cap)
    return text, (injection_flags(text) if text else [])


# -- data: URIs and images ---------------------------------------------------------------------------
def parse_data_uri(uri: Any, cap: int) -> tuple[str, bytes]:
    """(declared media type, bytes) of a `data:` URI, at most `cap` bytes decoded; anything else is refused. A
    remote URL is never fetched: it is refused here."""
    if not isinstance(uri, str) or not uri[:5].lower() == "data:":
        raise Refused("not an on-chain data: URI (a remote image is not loaded)")
    head, sep, body = uri[5:].partition(",")
    if not sep:
        raise Refused("a malformed data: URI")
    params = [p.strip() for p in head.split(";")]
    mime = params[0].lower() or "text/plain"
    if len(body) > cap * 4 + 16:
        raise Refused(f"larger than {cap // 1024} KB")
    try:
        if any(p.lower() == "base64" for p in params[1:]):
            data = base64.b64decode(re.sub(r"\s+", "", body), validate=True)
        else:
            data = unquote_to_bytes(body)
    except (binascii.Error, ValueError):
        raise Refused("a malformed data: URI") from None
    if len(data) > cap:
        raise Refused(f"larger than {cap // 1024} KB")
    return mime, data


SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
XML_NS = "http://www.w3.org/XML/1998/namespace"

#: The SVG elements a picture may hold (local names in the SVG namespace, nothing else): shapes, text, paint servers,
#: clips, masks, markers, filters without feImage, and animation of drawing attributes. Never script, foreignObject,
#: a, image, feImage, use of an outside file, any <style> sheet (the `style` attribute stays: it is checked whole),
#: or any element of another namespace.
SVG_ELEMENTS = frozenset({
    "svg", "g", "defs", "symbol", "use", "title", "desc", "switch",
    "path", "rect", "circle", "ellipse", "line", "polyline", "polygon",
    "text", "tspan", "textPath",
    "linearGradient", "radialGradient", "stop", "pattern", "clipPath", "mask", "marker",
    "filter", "feBlend", "feColorMatrix", "feComponentTransfer", "feComposite", "feConvolveMatrix",
    "feDiffuseLighting", "feDisplacementMap", "feDistantLight", "feDropShadow", "feFlood", "feFuncA", "feFuncB",
    "feFuncG", "feFuncR", "feGaussianBlur", "feMerge", "feMergeNode", "feMorphology", "feOffset", "fePointLight",
    "feSpecularLighting", "feSpotLight", "feTile", "feTurbulence",
    "animate", "animateTransform", "animateMotion", "mpath", "set",
})
#: Drawing attributes (no namespace). Event attributes (on…), `xml:base`, `href` to anything but `#id`, and every
#: attribute of another namespace are refused.
SVG_ATTRIBUTES = frozenset({
    "id", "class", "style", "transform", "viewBox", "preserveAspectRatio", "width", "height", "version", "baseProfile",
    "x", "y", "x1", "y1", "x2", "y2", "cx", "cy", "r", "rx", "ry", "fx", "fy", "fr", "d", "points", "pathLength",
    "fill", "fill-opacity", "fill-rule", "stroke", "stroke-width", "stroke-opacity", "stroke-linecap",
    "stroke-linejoin", "stroke-dasharray", "stroke-dashoffset", "stroke-miterlimit", "opacity", "color", "display",
    "visibility", "overflow", "clip", "clip-path", "clip-rule", "mask", "filter", "marker-start", "marker-mid",
    "marker-end", "paint-order", "vector-effect", "shape-rendering", "text-rendering", "image-rendering",
    "color-interpolation", "color-interpolation-filters", "mix-blend-mode", "isolation",
    "font-family", "font-size", "font-weight", "font-style", "font-variant", "font-stretch", "text-anchor",
    "dominant-baseline", "alignment-baseline", "baseline-shift", "letter-spacing", "word-spacing", "text-decoration",
    "writing-mode", "direction", "unicode-bidi", "dx", "dy", "rotate", "textLength", "lengthAdjust", "startOffset",
    "method", "spacing", "side",
    "offset", "stop-color", "stop-opacity", "gradientUnits", "gradientTransform", "spreadMethod",
    "patternUnits", "patternContentUnits", "patternTransform", "clipPathUnits", "maskUnits", "maskContentUnits",
    "markerUnits", "markerWidth", "markerHeight", "refX", "refY", "orient",
    "filterUnits", "primitiveUnits", "in", "in2", "result", "stdDeviation", "mode", "operator", "k1", "k2", "k3", "k4",
    "type", "values", "tableValues", "slope", "intercept", "amplitude", "exponent", "baseFrequency", "numOctaves",
    "seed", "stitchTiles", "scale", "xChannelSelector", "yChannelSelector", "radius", "order", "kernelMatrix",
    "divisor", "bias", "targetX", "targetY", "edgeMode", "preserveAlpha", "surfaceScale", "diffuseConstant",
    "specularConstant", "specularExponent", "azimuth", "elevation", "pointsAtX", "pointsAtY", "pointsAtZ",
    "limitingConeAngle", "flood-color", "flood-opacity", "lighting-color",
    "attributeName", "attributeType", "begin", "dur", "end", "min", "max", "restart", "repeatCount", "repeatDur",
    "calcMode", "keyTimes", "keySplines", "keyPoints", "from", "to", "by", "additive", "accumulate", "path",
    "requiredFeatures", "systemLanguage", "lang", "href",
})
#: Only these may carry `href` / `xlink:href`, and only to `#id` in the same picture.
_HREF_ELEMENTS = frozenset({"use", "textPath", "linearGradient", "radialGradient", "pattern", "filter", "mpath",
                            "animate", "animateTransform", "animateMotion", "set"})
#: What an animation may change: drawing attributes only, never a reference, a style or an event.
_ANIMATED_NOT = frozenset({"href", "style", "class", "id", "attributeName", "begin", "end"})
_SVG_MAX_ELEMENTS, _SVG_MAX_DEPTH = 20_000, 64
#: A drawing-only picture can still stall the page: `use` copies of copies (ten of ten, ten levels deep) and long
#: filter chains. The picture is every avatar of its agent, so keep both small.
_SVG_MAX_USE_COPIES, _SVG_USE_DEPTH, _SVG_MAX_FILTER_STEPS = 512, 8, 32

#: In an attribute value: a reference anywhere but this picture (`url(#id)` is fine), a script
#: scheme, a sheet or font loaded from elsewhere, an old engine's script hook, or a CSS escape that could hide any of them.
_CSS_BAD = re.compile(
    r"url\s*\(\s*['\"]?\s*(?!#)|@import|@font-face|@namespace|image-set|\bimage\s*\(|\bsrc\s*\(|"
    r"expression\s*\(|-moz-binding|\bbehavior\b|javascript\s*:|vbscript\s*:|data\s*:|\\", re.I)


def _svg_refusal(data: bytes) -> str:
    """Why this SVG is not shown, or "" when every element and attribute is on the drawing allowlist. Parsed as XML
    (what a browser does with image/svg+xml), by namespace and local name, so a prefix (`<x:script xmlns:x=svg>`)
    hides nothing. UTF-8 only; no DTD, no entity, no processing instruction (no outside style sheet), no <style>
    element (its text arrives in pieces; the `style` attribute arrives whole and is checked), no external reference,
    and a cap on `use` copies and filter steps."""
    from xml.parsers import expat

    class _Stop(Exception):
        pass

    def stop(why: str):
        raise _Stop(why)

    # UTF-8 only (A11-4): the browser decodes the bytes with its own tables; one encoding both read the same way.
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return "an SVG that is not UTF-8 is not shown"
    # Each open element: its local name, its id, and the `use` targets in its subtree so far (for the copy count).
    stack: list[tuple[str, str, list[str]]] = []
    uses_under: dict[str, list[str]] = {}       # id -> the `use` targets inside that element
    root_uses: list[str] = []
    count = filter_steps = 0
    # The encoding is fixed here, whatever the document declares (an unknown name never reaches a codec lookup);
    # a declaration of anything but UTF-8 is refused in `xml_decl`.
    p = expat.ParserCreate(encoding="UTF-8", namespace_separator=" ")
    p.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)

    def start(name: str, attrs: dict[str, str]) -> None:
        nonlocal count, filter_steps
        ns, _, local = name.rpartition(" ")
        if ns != SVG_NS or local not in SVG_ELEMENTS:
            stop(f"an SVG with a <{local}> element{'' if ns == SVG_NS else ' outside the SVG namespace'} is not shown")
        if not stack and local != "svg":
            stop("an SVG whose root is not <svg> is not shown")
        count += 1
        filter_steps += local.startswith("fe") and not local.startswith(("feFunc", "feMergeNode"))
        if count > _SVG_MAX_ELEMENTS or len(stack) >= _SVG_MAX_DEPTH or filter_steps > _SVG_MAX_FILTER_STEPS:
            stop("an SVG this large or this deep is not shown")
        for key, value in attrs.items():
            ans, _, attr = key.rpartition(" ")
            if attr == "href" and ans in ("", XLINK_NS):
                if local not in _HREF_ELEMENTS or not re.fullmatch(r"#[A-Za-z_][\w.:-]*", value.strip()):
                    stop("an SVG that refers outside itself is not shown")
                continue
            if ans == XML_NS and attr in ("space", "lang"):
                continue
            if ans or attr not in SVG_ATTRIBUTES:
                stop(f"an SVG with a {attr!r} attribute is not shown")
            if _CSS_BAD.search(value):
                stop("an SVG that can run or load something is not shown")
        if local in ("animate", "set", "animateTransform", "animateMotion"):
            target = attrs.get("attributeName", "")
            if target and (target not in SVG_ATTRIBUTES or target in _ANIMATED_NOT):
                stop("an SVG that animates a reference or an event is not shown")
        refs: list[str] = []
        if local == "use":
            refs.append((attrs.get("href") or attrs.get(f"{XLINK_NS} href") or "").strip().removeprefix("#"))
        stack.append((local, attrs.get("id", ""), refs))

    def end(_name: str) -> None:
        _, own_id, refs = stack.pop()
        if own_id:
            uses_under.setdefault(own_id, []).extend(refs)
        (stack[-1][2] if stack else root_uses).extend(refs)

    def xml_decl(_version, encoding, _standalone) -> None:
        if encoding and encoding.strip().lower() not in ("utf-8", "utf8"):
            stop("an SVG that is not UTF-8 is not shown")

    def refuse_doctype(*_a) -> None:
        stop("an SVG with a document type or an entity is not shown")

    def refuse_pi(*_a) -> None:
        stop("an SVG with a processing instruction is not shown")

    p.StartElementHandler, p.EndElementHandler, p.XmlDeclHandler = start, end, xml_decl
    p.StartDoctypeDeclHandler = p.EntityDeclHandler = p.UnparsedEntityDeclHandler = refuse_doctype
    p.NotationDeclHandler = p.ExternalEntityRefHandler = p.SkippedEntityHandler = refuse_doctype
    p.ProcessingInstructionHandler = refuse_pi
    try:
        p.Parse(data, True)
    except _Stop as e:
        return str(e)
    except Exception:  # noqa: BLE001 — anything the parser raises (a codec lookup included) is "not shown", never a 500
        return "an SVG that is not well-formed XML is not shown"
    return "" if _use_copies(root_uses, uses_under) <= _SVG_MAX_USE_COPIES else "an SVG this large or this deep is not shown"


def _use_copies(targets: list[str], uses_under: dict[str, list[str]]) -> int:
    """How many copies the `use` elements make, each copy counting the copies inside what it copies; a loop, or a
    copy of a copy more than `_SVG_USE_DEPTH` levels down, counts as too many. Memoized, so a wide document costs one
    pass, and the depth bound keeps the recursion short."""
    done: dict[str, int] = {}
    visiting: set[str] = set()
    too_many = _SVG_MAX_USE_COPIES + 1

    def copies(target: str) -> int:
        if target in done:
            return done[target]
        if target in visiting or len(visiting) >= _SVG_USE_DEPTH:
            return too_many
        visiting.add(target)
        n = min(too_many, sum(1 + copies(t) for t in uses_under.get(target, [])))
        visiting.discard(target)
        done[target] = n
        return n
    return min(too_many, sum(1 + copies(t) for t in targets))


def sniff_image(data: bytes) -> str:
    """The image type by its first bytes (never the declared type): png, jpeg, gif, webp or svg; else Refused.
    An SVG is accepted only when nothing in it can run, load or reference anything outside itself."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    head = data.lstrip(b"\xef\xbb\xbf \t\r\n")[:512].lower()
    if head.startswith((b"<svg", b"<?xml", b"<!--")) and b"<svg" in data[:2048].lower():
        if why := _svg_refusal(data):
            raise Refused(why)
        return "image/svg+xml"
    raise Refused("not a PNG, JPEG, GIF, WebP or plain SVG image")


def image_of(uri: Any) -> tuple[str, bytes]:
    mime, data = parse_data_uri(uri, IMAGE_CAP)
    return sniff_image(data), data


# -- the read ------------------------------------------------------------------------------------------
@dataclass
class Loaded:
    status: str                                  # checked | not-proven | unknown | not-checked
    reason: str = ""
    tier: str = ""
    owner: str = ""
    binding: dict | None = None
    block_number: int | None = None
    block_hash: str = ""
    checked_at: int = 0
    registration: dict | None = None
    image_source: str = "none"                  # bound-token | registration | none
    image_note: str = ""
    image: tuple[str, bytes] | None = field(default=None, repr=False)
    signature_checked: bool = False             # the wallet's signature was verified here too, not only the chain
    two_way: bool = False                       # the on-chain registration's Emporia service names this agent
    agent_wallet: str = ""                      # the registry's getAgentWallet (lowercase; '' unset or unread)
    paid_at_own_wallet: bool | None = None      # agent_wallet is the agent's own registered EVM wallet (None: unknown)

    def view(self) -> dict[str, Any]:
        return {"status": self.status, "reason": self.reason, "tier": self.tier,
                "tier_wording": erc8004.TIER_WORDING.get(self.tier, ""), "owner": self.owner, "binding": self.binding,
                "block_number": self.block_number, "block_hash": self.block_hash, "checked_at": self.checked_at,
                "signature_checked": self.signature_checked, "two_way": self.two_way, "agent_wallet": self.agent_wallet,
                "paid_at_own_wallet": self.paid_at_own_wallet, "registration": self.registration,
                "image": {"source": self.image_source, "available": self.image is not None, "note": self.image_note,
                          "type": self.image[0] if self.image else ""}}


class ChainViews:
    """One per console. `reader(caip2)` gives a pinned reader (a test puts an in-memory chain there)."""

    def __init__(self, reader: Callable[[str], Any] | None = None, clock: Callable[[], float] = time.time):
        self._reader = reader or (lambda caip2: PinnedReader(caip2, max_response_bytes=RESPONSE_CAP))
        self._clock = clock
        self._cache: dict[tuple[str, str, str, str, str], tuple[float, Loaded]] = {}

    def load(self, caip2: str, agent_id: str, signer: str, signed: dict | None = None,
             pay_to: str = "", deadline: float | None = None) -> tuple[Loaded, bool]:
        """(the look, whether it came from the cache). Blocking: run it in a thread. `signed` is the card's
        `{stable_id, issued_at, agent_name, wallet_sig}`: with it the wallet's signature is verified here as well as the
        chain's control (`erc8004.verify`); without it only the chain is read (`erc8004.preview`). `pay_to` is the agent's
        registered EVM wallet: with it the answer says whether the identity's `agentWallet` is that wallet (visibility
        only; `agentWallet` is never proof of control)."""
        key = (caip2, str(int(agent_id)), signer.lower(),
               "" if not signed else f"{signed['stable_id']}/{signed['issued_at']}/{signed['wallet_sig']}/"
                                     f"{signed['agent_name']}",
               pay_to.lower())
        hit = self._cache.get(key)
        now = self._clock()
        if hit and now - hit[0] < CACHE_SECONDS:
            return hit[1], True
        got = self._read(caip2, key[1], signer, int(now), signed, pay_to, deadline)
        if got.status != "unknown":             # an RPC error is not remembered: the next look tries again
            if len(self._cache) >= CACHE_MAX:   # one process-wide instance serves agents' verify calls: keep it small
                self._cache = {k: v for k, v in self._cache.items() if now - v[0] < CACHE_SECONDS}
                while len(self._cache) >= CACHE_MAX:
                    self._cache.pop(min(self._cache, key=lambda k: self._cache[k][0]))
            self._cache[key] = (now, got)
        return got, False

    def cached_image(self, stable: str) -> tuple[str, bytes] | None:
        """The on-chain image of the proven link this console has ALREADY checked for the agent with this stable id,
        or None. Cache only: it never reads the chain, so a list of avatars costs nothing. "Proven" is a signed look
        (the card's wallet signature verified here) whose status is `checked`; the newest such look wins."""
        want = stable.lower().removeprefix("0x")
        now = self._clock()
        best: tuple[float, Loaded] | None = None
        for key, (at, got) in self._cache.items():
            if (now - at < CACHE_SECONDS and key[3].lower().removeprefix("0x").startswith(want + "/") and got.status == "checked"
                    and got.signature_checked and got.image is not None and (best is None or at > best[0])):
                best = (at, got)
        return best[1].image if best else None

    def _read(self, caip2: str, agent_id: str, signer: str, now: int, signed: dict | None = None,
              pay_to: str = "", deadline: float | None = None) -> Loaded:
        if not erc8004.available():
            return Loaded("not-checked", "no signature library is installed here", checked_at=now)
        try:
            reader = self._reader(caip2)
            if deadline is not None:
                reader.hard_deadline = deadline     # every request in this read stops at the caller's overall limit
            if signed:
                link = {"agent_registry": erc8004.registry_string(int(caip2.split(":", 1)[1]),
                                                                   networks.ERC8004_REGISTRIES[caip2]),
                        "agent_id": agent_id, "signer": signer, **signed}
                v = erc8004.verify(link, reader, now=now)
                if v["status"] in ("unknown", "not-checked"):
                    return Loaded(v["status"], v["reason"], checked_at=now)
                ok = v["status"] == "proven"
                got = Loaded("checked" if ok else "not-proven", "" if ok else v["reason"], v["tier"] if ok else "",
                             v["owner"], v.get("binding"), v["block_number"], v["block_hash"], v["checked_at"],
                             signature_checked=True)
                if not ok:
                    return got
                try:
                    self._show(reader, caip2, agent_id, signer, got, signed["stable_id"], pay_to)
                except ChainUnknown:
                    got.image_note = "the registration could not be read now"
                return got
            pv = erc8004.preview(agent_id, signer, reader, now=now)
        except ChainUnknown as e:
            return Loaded("unknown", f"the chain could not be read ({e})", checked_at=now)
        got = Loaded("checked" if pv["tier"] else "not-proven", pv.get("reason", ""), pv["tier"], pv["owner"],
                     pv.get("binding"), pv["block_number"], pv["block_hash"], pv["checked_at"])
        if not pv["tier"]:
            return got
        try:
            self._show(reader, caip2, agent_id, signer, got, "", pay_to)
        except ChainUnknown:
            got.image_note = "the registration could not be read now"
        return got

    # -- what the agent says of itself (a stranger's words, and its picture) ---------------------------
    def _token_uri(self, reader: Any, to: str, token: int) -> str:
        from eth_abi import decode, encode
        try:
            raw = reader.call(to, SEL_TOKEN_URI + encode(["uint256"], [token]))
            (uri,) = decode(["string"], raw)
        except ChainRevert:
            raise Refused("no token URI") from None
        except ChainUnknown:
            raise
        except Exception:  # noqa: BLE001 — any parse failure becomes Refused, the one answer the caller handles
            raise Refused("an unreadable token URI") from None
        return uri

    def _token_json(self, reader: Any, to: str, token: int, cap: int, uri: str | None = None) -> dict:
        if uri is None:
            uri = self._token_uri(reader, to, token)
        mime, data = parse_data_uri(uri, cap)
        try:
            doc = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise Refused("not JSON") from None
        if not isinstance(doc, dict):
            raise Refused("not a JSON object")
        return doc

    def _wallet(self, reader: Any, registry: str, agent_id: int, got: Loaded, pay_to: str) -> None:
        """`getAgentWallet` at the same pinned block, and whether it is the agent's own registered wallet."""
        from emporia import erc8004_wallet as W
        try:
            got.agent_wallet = W.decode_address(reader.call(registry, W.get_wallet_calldata(agent_id)))
        except (ChainRevert, ChainUnknown, W.WalletError):
            return                      # not read: the registration below is still shown, and says nothing of the wallet
        if got.agent_wallet == W.ZERO:
            got.agent_wallet = ""
        if pay_to:
            got.paid_at_own_wallet = W.same(got.agent_wallet, pay_to)

    def _show(self, reader: Any, caip2: str, agent_id: str, signer: str, got: Loaded, stable: str = "",
              pay_to: str = "") -> None:
        self._wallet(reader, networks.ERC8004_REGISTRIES[caip2], int(agent_id), got, pay_to)
        reg_image: Any = None
        try:
            registry = networks.ERC8004_REGISTRIES[caip2]
            uri = self._token_uri(reader, registry, int(agent_id))
            # two-way: the registration, read at the same pinned block, names this agent's stable id. Only an
            # on-chain data: URI counts; a remote URL is never fetched.
            got.two_way = bool(stable) and names_agent(uri, stable)
            doc = self._token_json(reader, registry, int(agent_id), REGISTRATION_CAP, uri)
            name, nflags = stranger_text(doc.get("name"), NAME_CAP)
            desc, dflags = stranger_text(doc.get("description"), DESCRIPTION_CAP)
            got.registration = {"name": name, "description": desc, "flags": sorted(set(nflags + dflags)),
                                "active": doc.get("active") if isinstance(doc.get("active"), bool) else None,
                                "stranger_text": True}
            reg_image = doc.get("image")
        except Refused as e:
            got.registration = {"note": f"the registration is not shown: {e}"}
        # (a) the bound token's art, only when this machine's read says the signer holds it
        b = got.binding
        if got.tier == "bound-owner" and b and b.get("standard") == "erc721" and "token_id" in b:
            try:
                art = self._token_json(reader, b["address"], int(b["token_id"]), TOKEN_JSON_CAP)
                got.image, got.image_source = image_of(art.get("image")), "bound-token"     # never `animation_url`
                return
            except Refused as e:
                got.image_note = f"the bound token's image is not shown: {e}"
        # (b) the registration's own, only when it is on-chain
        if reg_image:
            try:
                got.image, got.image_source = image_of(reg_image), "registration"
                return
            except Refused as e:
                got.image_note = ("image hosted off-chain" if isinstance(reg_image, str) and reg_image[:5].lower() != "data:"
                                  else f"the registration's image is not shown: {e}")
        elif not got.image_note:
            got.image_note = "no image"
