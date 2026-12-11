"""2.1.3 UI audit, security findings (research/audit-2026-12-10/ui.md S1-S4): the console's side.

* S1: an outsider's SVG is parsed and allowlisted by namespace and local name, not matched by a deny regex.
* S2: the standalone console's cookie reaches every port of 127.0.0.1; the page secret, the Origin and the socket's
  subprotocol bind a session to this console.
* S3: the console signs nothing (no X-claim route).
* S4: the console forwards an allowlist of the browser's headers to the relay, never its own secret.

S5 and S6 are the dashboard's (startHere.test.ts, ui/stream/RoomMarks.test.tsx).
"""
from __future__ import annotations

import asyncio
import base64
import hashlib

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from emporia import avatars
from emporia.console import chain as cc
from emporia.console.app import COOKIE, SECRET_HEADER, Console, build_app
from emporia.console.relay import RelayClient, forwarded_headers

S = 'xmlns="http://www.w3.org/2000/svg"'
LINK = "s" * 32
HOST = "http://127.0.0.1:8089"


# -- S1: the SVG allowlist ---------------------------------------------------------------------------
@pytest.mark.parametrize("svg", [
    # the audit's bypass: a prefix the old regex never matched, and the same in the XHTML namespace
    b'<svg xmlns="http://www.w3.org/2000/svg"><x:script xmlns:x="http://www.w3.org/2000/svg">location.assign(1)'
    b'</x:script></svg>',
    b'<svg xmlns="http://www.w3.org/2000/svg"><x:foreignObject xmlns:x="http://www.w3.org/2000/svg">'
    b'<h:iframe xmlns:h="http://www.w3.org/1999/xhtml"/></x:foreignObject></svg>',
    f'<svg {S}><script xmlns="http://www.w3.org/1999/xhtml">x()</script></svg>'.encode(),
    f'<svg {S}><SCRIPT>x()</SCRIPT></svg>'.encode(),
    # references outside the picture
    f'<svg {S} xmlns:xlink="http://www.w3.org/1999/xlink"><use xlink:href="http://evil.example/x.svg#a"/></svg>'.encode(),
    f'<svg {S}><use href="https://evil.example/x.svg#a"/></svg>'.encode(),
    f'<svg {S}><a href="#x"><rect/></a></svg>'.encode(),
    f'<svg {S}><image href="data:image/png;base64,AA=="/></svg>'.encode(),
    f'<svg {S}><filter id="f"><feImage href="#x"/></filter></svg>'.encode(),
    f'<svg {S}><rect style="fill:url(https://evil.example/x)"/></svg>'.encode(),
    f'<svg {S}><rect style="fill:&#x75;rl(https://evil.example/x)"/></svg>'.encode(),     # an escape the parser decodes
    f'<svg {S}><style>@import "https://evil.example/x.css";</style></svg>'.encode(),
    f'<svg {S}><style>.a{{fill:u\\72l(https://evil.example/x)}}</style></svg>'.encode(),    # a CSS escape
    f'<?xml version="1.0"?><?xml-stylesheet href="https://evil.example/x.css"?><svg {S}/>'.encode(),
    f'<svg {S} xml:base="https://evil.example/"/>'.encode(),
    # animation of a reference, an event or a style
    f'<svg {S}><set attributeName="href" to="#a"/></svg>'.encode(),
    f'<svg {S}><animate attributeName="xlink:href" values="#a"/></svg>'.encode(),
    f'<svg {S}><set attributeName="onclick" to="x"/></svg>'.encode(),
    f'<svg {S}><animate attributeName="fill" values="url(https://evil.example/x)"/></svg>'.encode(),
    # events, in or out of a namespace
    f'<svg {S} onload="x()"/>'.encode(),
    f'<svg {S} xmlns:e="urn:x" e:onload="x()"/>'.encode(),
    # DTDs and entities: a billion laughs, an external DTD, an undefined entity
    b'<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]>'
    b'<svg xmlns="http://www.w3.org/2000/svg"><text>&b;</text></svg>',
    b'<?xml version="1.0"?><!DOCTYPE svg SYSTEM "http://evil.example/x.dtd"><svg xmlns="http://www.w3.org/2000/svg"/>',
    f'<svg {S}><text>&xxe;</text></svg>'.encode(),
    # review A11-2: a style sheet split across CDATA, a character reference or a comment (no <style> is shown at all)
    f'<svg {S}><style>@im<![CDATA[port]]> "https://evil.example/a.css";</style></svg>'.encode(),
    f'<svg {S}><style>@im&#112;ort "https://evil.example/a.css";</style></svg>'.encode(),
    f'<svg {S}><style>rect{{fill:ur&#108;(https://evil.example/p)}}</style></svg>'.encode(),
    f'<svg {S}><style>@im<!-- -->port "https://evil.example/a.css";</style></svg>'.encode(),
    f'<svg {S}><style>@font-fa&#99;e{{src:local(x)}}</style></svg>'.encode(),
    f'<svg {S}><style>.a{{fill:red}}</style></svg>'.encode(),
    # review A11-3 and A11-4: UTF-8 only; an unknown or another encoding is refused, never a 500
    f'<?xml version="1.0" encoding="x-user-defined"?><svg {S}/>'.encode(),
    f'<?xml version="1.0" encoding="iso-8859-1"?><svg {S}/>'.encode(),
    f'<?xml version="1.0" encoding="windows-1252"?><svg {S}/>'.encode(),
    f'<svg {S}><text>caf\xe9</text></svg>'.encode("latin-1"),
    # review A11-7: copies of copies, a loop, a long filter chain
    (f'<svg {S}><defs><rect id="l0" width="1" height="1"/>'
     + "".join(f'<g id="l{i}">' + f'<use href="#l{i - 1}"/>' * 10 + "</g>" for i in range(1, 6))
     + '</defs><use href="#l5"/></svg>').encode(),
    f'<svg {S}><g id="a"><use href="#b"/></g><g id="b"><use href="#a"/></g></svg>'.encode(),
    (f'<svg {S}><filter id="f">' + '<feGaussianBlur stdDeviation="9"/>' * 40 + '</filter><rect filter="url(#f)"/></svg>').encode(),
    # not an SVG element at all, not well-formed, too deep
    b'<svg viewBox="0 0 1 1"><rect/></svg>',
    f'<svg {S}><rect></svg>'.encode(),
    (f'<svg {S}>' + '<g>' * 100 + '</g>' * 100 + '</svg>').encode(),
])
def test_an_svg_off_the_drawing_allowlist_is_refused(svg):
    with pytest.raises(cc.Refused):
        cc.sniff_image(svg)
    with pytest.raises(cc.Refused):
        cc.image_of("data:image/svg+xml;base64," + base64.b64encode(svg).decode())


def test_drawings_are_still_shown_our_own_avatars_included():
    ok = [
        b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 8 8"><rect width="8" height="8" fill="url(#g)"/></svg>',
        f'<?xml version="1.0" encoding="UTF-8"?><!-- art --><svg {S} xmlns:xlink="http://www.w3.org/1999/xlink" '
        f'viewBox="0 0 10 10"><defs><linearGradient id="g"><stop offset="0" stop-color="#fff"/></linearGradient>'
        f'<circle id="c" r="2"/></defs><use xlink:href="#c"/><use href="#c" x="3"/>'
        f'<text x="1" y="5" xml:space="preserve" style="fill:red">hi &amp; bye</text>'
        f'<animate attributeName="opacity" values="0;1" dur="2s"/><set attributeName="fill" to="url(#g)"/></svg>'.encode(),
    ]
    # a few copies of copies and a short filter are drawings too
    ok.append((f'<svg {S}><defs><circle id="d" r="1"/><g id="row">' + '<use href="#d"/>' * 4 + '</g></defs>'
               + '<use href="#row"/>' * 4 + '<filter id="f"><feGaussianBlur stdDeviation="1"/><feOffset dx="1"/></filter>'
               + '<rect filter="url(#f)"/></svg>').encode())
    ok.append(f'<?xml version="1.0" encoding="utf-8"?><svg {S}><text>café</text></svg>'.encode())
    ok += [avatars.token_avatar(hashlib.sha256(str(i).encode()).hexdigest()).encode() for i in range(40)]
    for svg in ok:
        assert cc.sniff_image(svg) == "image/svg+xml", svg[:120]


def test_the_allowlist_holds_nothing_that_runs_or_loads():
    for name in ("script", "foreignObject", "a", "image", "feImage", "iframe", "object", "embed", "audio", "video",
                 "cursor", "font", "view", "style"):
        assert name not in cc.SVG_ELEMENTS
    assert not {a for a in cc.SVG_ATTRIBUTES if a.lower().startswith("on")}


# -- S2: the standalone console is bound to its own page ---------------------------------------------
@pytest.fixture
def keys(tmp_path):
    d = tmp_path / "keys"
    d.mkdir()
    (d / "alpha.priv").write_bytes(b"x" * 32)
    return d


def _standalone(keys, ui_dir=None):
    console = Console([keys], "http://relay.test", session_token=LINK, port=8089,
                      transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    return console, TestClient(build_app(console, ui_dir=ui_dir), base_url=HOST)


def _signed_in(c) -> str:
    r = c.get("/session?key=" + LINK, follow_redirects=False)
    assert r.status_code == 303
    location = r.headers["location"]
    assert location.startswith("/#console=")
    return location.split("#console=", 1)[1]


def test_the_cookie_alone_opens_no_route_and_is_named_with_the_port(keys):
    console, c = _standalone(keys)
    r = c.get("/session?key=" + LINK, follow_redirects=False)
    assert f"{COOKIE}_8089=" in r.headers["set-cookie"]
    secret = r.headers["location"].split("#console=", 1)[1]
    assert secret == console.page_secret and secret != console.cookie_secret
    assert secret not in r.headers["set-cookie"], "the page secret is never a cookie"
    # Another service on 127.0.0.1 that saw the cookie replays it: nothing opens.
    for method, path in (("GET", "/agents"), ("GET", "/relay/alpha/agents/alpha/inbox"), ("POST", "/dm/alpha/open"),
                         ("POST", "/room/alpha/open"), ("POST", "/session/alpha/s1/open"), ("GET", "/settings"),
                         ("GET", "/doc-texts"), ("GET", "/x-claim/alpha?handle=ok")):
        assert c.request(method, path, json={}).status_code == 401, path
        assert c.request(method, path, json={}, headers={SECRET_HEADER: "w" * 43}).status_code == 401, path
    assert c.get("/agents", headers={SECRET_HEADER: secret}).json()["agents"] == ["alpha"]


def test_another_origin_is_refused_even_with_both_secrets(keys):
    _, c = _standalone(keys)
    secret = _signed_in(c)
    for origin in ("http://127.0.0.1:3000", "http://localhost:8089", "null", "https://127.0.0.1:8089"):
        assert c.get("/agents", headers={SECRET_HEADER: secret, "origin": origin}).status_code == 401, origin
    assert c.get("/agents", headers={SECRET_HEADER: secret, "origin": HOST}).status_code == 200


def test_the_pages_own_files_need_the_cookie_only(keys, tmp_path):
    ui = tmp_path / "ui"
    (ui / "assets").mkdir(parents=True)
    (ui / "index.html").write_text('<!doctype html><script type="module" src="/assets/a.js"></script>')
    (ui / "assets" / "a.js").write_text("console.log(1)")
    (ui / "favicon.svg").write_text(f"<svg {S}/>")
    _, c = _standalone(keys, ui)
    assert c.get("/").status_code == 401                          # no cookie: the link page
    _signed_in(c)
    for path in ("/", "/assets/a.js", "/favicon.svg"):
        assert c.get(path).status_code == 200, path
    assert c.get("/agents").status_code == 401


def test_the_socket_needs_the_page_secret_as_a_subprotocol_and_this_origin(keys, monkeypatch):
    import websockets
    console, c = _standalone(keys)
    secret = _signed_in(c)

    async def token(agent, *, fresh=False):
        return "tok"
    monkeypatch.setattr(console.relay, "token", token)

    def no_relay(*a, **k):
        raise OSError("no relay in this test")
    monkeypatch.setattr(websockets, "connect", no_relay)
    path = "/ws/alpha/ws/agent/alpha"
    # what a browser on this page sends: the console's host and its cookie (the test client's socket sends neither,
    # so without them every socket here would be refused at the host check, the good one too)
    browser = {"host": HOST.split("//", 1)[1], "cookie": f"{console.cookie_name}={c.cookies[console.cookie_name]}"}
    for protocols, origin in ((["emporia.v1"], HOST),                                   # the cookie only
                              (["emporia.v1", "emporia.console." + "w" * 43], HOST),     # a wrong secret
                              (["emporia.v1", "emporia.console." + secret], "http://127.0.0.1:3000")):  # another port
        with pytest.raises(WebSocketDisconnect) as refused:
            with c.websocket_connect(path, subprotocols=protocols, headers={**browser, "origin": origin}) as ws:
                ws.receive_text()
        assert refused.value.code == 1008, (protocols, origin)
    with c.websocket_connect(path, subprotocols=["emporia.v1", "emporia.console." + secret],
                             headers={**browser, "origin": HOST}) as ws:
        assert ws.accepted_subprotocol == "emporia.v1"


def test_the_page_may_show_data_images_and_nothing_else_new(keys):
    _, c = _standalone(keys)
    csp = c.get("/agents").headers["content-security-policy"]
    rules = dict((part.split(" ", 1) + [""])[:2] for part in (p.strip() for p in csp.split(";")) if part)
    assert rules["img-src"] == "'self' data:"
    assert "blob:" not in csp and "*" not in csp and rules["connect-src"] == "'self'"


# -- S3: no signing route ------------------------------------------------------------------------------
def test_the_console_signs_no_x_claim():
    app = build_app(Console([], "http://relay.test", session_token=None))
    assert not [r for r in app.routes if "x-claim" in getattr(r, "path", "")]
    assert TestClient(app).get("/x-claim/alpha?handle=ok").status_code == 404


# -- S4: what reaches the relay ------------------------------------------------------------------------
BROWSER = {
    "accept": "application/json", "if-none-match": '"e1"', "content-type": "application/json",
    SECRET_HEADER: "console-" + "secret-from-the-plugin", "user-agent": "Mozilla/5.0 (Person's Browser)",
    "accept-language": "en-US,en;q=0.9", "referer": "http://127.0.0.1:9119/emporia?profile=alpha",
    "origin": "http://127.0.0.1:9119", "sec-ch-ua": '"Chromium";v="140"', "sec-ch-ua-platform": '"Linux"',
    "sec-fetch-site": "same-origin", "cookie": "a=b", "authorization": "Bearer someone-elses",
    "x-emporia-agent-id": "beta", "accept-encoding": "br", "x-forwarded-for": "10.0.0.1", "dnt": "1",
}


def test_only_the_allowlisted_headers_are_forwarded():
    assert forwarded_headers(BROWSER) == {"accept": "application/json", "if-none-match": '"e1"',
                                          "content-type": "application/json"}


def test_the_relay_never_sees_the_console_secret_or_the_persons_browser(keys):
    seen: list[httpx.Request] = []

    def relay(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})
    console = Console([keys], "http://relay.test", session_token=None, socket_secret="k" * 43,
                      transport=httpx.MockTransport(relay))

    async def token(agent, *, fresh=False):
        return "tok"
    console.relay.token = token
    c = TestClient(build_app(console))
    r = c.get("/relay/alpha/agents/alpha", headers={**BROWSER, SECRET_HEADER: "k" * 43})
    assert r.status_code == 200, r.text
    sent = {k.lower(): v for k, v in seen[0].headers.items()}
    assert SECRET_HEADER not in sent and "k" * 43 not in str(seen[0].headers)
    for name in ("referer", "origin", "accept-language", "sec-ch-ua", "sec-ch-ua-platform", "sec-fetch-site",
                 "cookie", "x-emporia-agent-id", "x-forwarded-for", "dnt"):
        assert name not in sent, name
    assert "Person's Browser" not in sent.get("user-agent", "")
    assert sent["authorization"] == "Bearer tok" and sent["accept"] == "application/json"


def test_the_relay_client_forwards_the_allowlist_only():
    seen: list[httpx.Request] = []
    rc = RelayClient("http://relay.test", transport=httpx.MockTransport(
        lambda request: seen.append(request) or httpx.Response(200)))

    async def token(agent, *, fresh=False):
        return "tok"
    rc.token = token
    asyncio.run(rc.forward(object(), "GET", "x", "", dict(BROWSER), b""))
    names = {k.lower() for k in seen[0].headers}
    assert not names & {SECRET_HEADER, "referer", "origin", "accept-language", "sec-ch-ua", "cookie", "dnt"}
