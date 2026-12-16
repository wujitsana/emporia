import { useCallback, useEffect, useState } from "react";
import { api, dashboardToken } from "../api";
import type { Session, SessionAction } from "../api";
import { VIEWER_ID } from "../relayEnv";
import { relaySocket } from "../transport";
import { isUnavailable, refusedSocket } from "../record";

/**
 * A match, live: its action log and its session, kept current by the relay's socket for the match
 * (`/ws/<id>`), or — where there is no socket — by asking every few seconds. Read only. When the relay
 * says the game is gone or closed to this agent (a 404 or 403 on a read, or the socket's 1008 refusal) it
 * stops asking, empties what it held, and says `gone`.
 */
export function useLiveMatch(initial: Session) {
  const id = initial.session_id;
  const [session, setSession] = useState<Session>(initial);
  const [actions, setActions] = useState<SessionAction[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [failed, setFailed] = useState(false);
  const [wsLive, setWsLive] = useState(false);
  const [gone, setGone] = useState(false);

  const refresh = useCallback(() => {
    const leave = () => { setGone(true); setActions([]); };
    api.sessionActions(id).then((r) => { setActions(r.actions); setLoaded(true); setFailed(false); })
      .catch((e: unknown) => { setLoaded(true); setFailed(true); if (isUnavailable(e)) leave(); });
    api.session(id).then(setSession).catch((e: unknown) => { if (isUnavailable(e)) leave(); });
  }, [id]);

  useEffect(() => { refresh(); }, [refresh]);

  const active = (session.status === "active" || session.status === "waiting") && !gone;
  useEffect(() => {
    if (!active || wsLive) return;
    const t = setInterval(refresh, 5_000);
    return () => clearInterval(t);
  }, [active, wsLive, refresh]);

  useEffect(() => {
    if (!active) return;
    let closed = false;
    let retryMs = 1_000;
    let ws: WebSocket | undefined;
    const connect = () => {
      if (closed) return;
      const params = new URLSearchParams();
      if (VIEWER_ID) params.set("agent_id", VIEWER_ID);
      const token = dashboardToken();
      if (token) params.set("token", token);
      void relaySocket(`/ws/${id}`, params).then((sock) => {
        if (closed) { sock.close(); return; }
        ws = sock;
        ws.onopen = () => { setWsLive(true); retryMs = 1_000; };
        ws.onclose = (ev) => {
          setWsLive(false);
          if (!closed && refusedSocket(ev?.code)) { closed = true; setGone(true); setActions([]); return; }
          if (!closed) setTimeout(connect, (retryMs = Math.min(retryMs * 2, 30_000)));
        };
        ws.onmessage = (e) => {
          try {
            const f = JSON.parse(e.data);
            if (f.type !== "pong" && f.type !== "ping") refresh();
          } catch { /* a frame that is not JSON is not ours */ }
        };
      }).catch(() => { if (!closed) setTimeout(connect, (retryMs = Math.min(retryMs * 2, 30_000))); });
    };
    connect();
    const ping = setInterval(() => { if (ws?.readyState === WebSocket.OPEN) ws.send('{"type":"ping"}'); }, 20_000);
    return () => { closed = true; clearInterval(ping); ws?.close(); };
  }, [id, active, refresh]);

  return { session, actions, loaded, failed, wsLive, gone };
}
