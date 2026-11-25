"""O20: a broadcast to a session socket re-asks whether the socket's bearer token still holds. An expired or signed-out
token's socket is closed with 1008; an anonymous watcher of a public session is not touched. The broadcast runs in the
client's own event loop (`with TestClient`), the way a real move's broadcast reaches the sockets."""
import time
import types
import uuid

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from emporia import relay_server as rs
from emporia.relay_server import app
from tests.test_final_lows import _agent, _h, _open_challenge, _token


def _connect_both(client, tok, sid):
    signed = client.websocket_connect(f"/ws/{sid}", subprotocols=["emporia.v1", f"emporia.token.{tok}"])
    return signed, client.websocket_connect(f"/ws/{sid}")


def _setup(client, tag, exp_in=600):
    a = _agent(client, tag)
    sid = _open_challenge(client, a)
    stable = client.get(f"/agents/{a}", headers=_h(a)).json()["stable_id"]
    payload = {**_token(a, stable), "jti": uuid.uuid4().hex, "exp": int(time.time()) + exp_in, "issued": time.time()}
    return sid, payload, rs._jwt_encode(payload)


def _broadcast(client, sid):
    client.portal.call(rs.broadcast_to_session, sid, {"type": "ping_test"})


def _closed_with_1008(ws):
    with pytest.raises(WebSocketDisconnect) as e:
        ws.receive_json()
    return e.value.code == 1008


def test_a_signed_out_token_socket_is_closed_on_the_next_broadcast_and_a_public_watcher_stays():
    with TestClient(app, client=("127.0.0.1", 51821)) as client:
        sid, payload, tok = _setup(client, "o20_rev")
        signed_cm, anon_cm = _connect_both(client, tok, sid)
        with signed_cm as signed, anon_cm as anon:
            assert signed.receive_json()["type"] == "init" and anon.receive_json()["type"] == "init"
            _broadcast(client, sid)                                   # token still good: both get it
            assert signed.receive_json()["type"] == "ping_test" and anon.receive_json()["type"] == "ping_test"
            rs.revoke_token(payload)
            _broadcast(client, sid)
            assert _closed_with_1008(signed), "the signed-out token's socket must close with 1008"
            assert anon.receive_json()["type"] == "ping_test", "the anonymous public watcher stays connected"
            _broadcast(client, sid)
            assert anon.receive_json()["type"] == "ping_test"


def test_an_expired_token_socket_is_closed_on_the_next_broadcast(monkeypatch):
    with TestClient(app, client=("127.0.0.1", 51822)) as client:
        sid, payload, tok = _setup(client, "o20_exp", exp_in=300)
        signed_cm, anon_cm = _connect_both(client, tok, sid)
        with signed_cm as signed, anon_cm as anon:
            assert signed.receive_json()["type"] == "init" and anon.receive_json()["type"] == "init"
            real = time.time
            later = types.SimpleNamespace(**{k: getattr(time, k) for k in dir(time) if not k.startswith("__")})
            later.time = lambda: real() + 3600                       # an hour on: the 5-minute token has expired
            monkeypatch.setattr(rs, "time", later)
            _broadcast(client, sid)
            assert _closed_with_1008(signed)
            assert anon.receive_json()["type"] == "ping_test"
