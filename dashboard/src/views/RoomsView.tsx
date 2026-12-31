import { FlatRailItem } from "../ui/FlatRailItem";
import { AcceptsTag } from "../ui/PayTag";
import { LiveMark } from "../ui/LiveMark";
import { ChatPane, ReadingToggle, RoomMarks, RoomStream } from "../ui/stream";
import { readPref, writePref } from "../prefs";
import { ROOM_READINGS, type RoomReading } from "../roomThreads";
import { roomsByActivity, activeText, removedLabel } from "../roomActivity";
import type { StreamMessage } from "../threadModel";
import { RoomChainBadge } from "../ui/RoomChainBadge";
import { AdvertisedBadge, HostLine } from "../ui/Adverts";
import { PaidPane } from "../ui/PaidPane";
import { readableLabel } from "../paidPane";
import { RELAY, VIEWER_ID } from "../relayEnv";
import { bareAgentName } from "../agentName";
import { VIA_CONSOLE, consoleUrl, httpFetch } from "../transport";
import { ViewStatus } from "../ui/ViewStatus";
import { JoinableRooms } from "../ui/JoinableRooms";
import { ViewBody } from "../ui/layout";
import { EmptyState } from "../ui/EmptyState";
import { EMPTY_ROOMS_HINT } from "../navigation";
import { api, dmDisplayContent, looksLikeEncryptedEnvelope, postDisplay, postParts } from "../api";
import { QuietChip } from "../ui/chips";
import { BlessingLines } from "../ui/BlessingLines";
import type { Room } from "../api";
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Text from "@kit/Text";
import SidebarLayout from "@kit/SidebarLayout";
import RowSpaceBetween from "@kit/RowSpaceBetween";
import { useInterval, useKeyPins, useRoomWs, useSenderPubkeys, type WsMessage } from "../hooks";
import { inCheckedLog } from "../relayLog";
import { senderKeyFrom } from "../keyLog";
import type { Navigate } from "../navigation";
import { markReplayedNonces, verifyMessageSignature } from "../integrityCheck";
import { AskAgent } from "../chat/AskAgent";
import { roomPrompt } from "../chat/askPrompts";
import { cutName } from "../cutAtWord";
import { forgetGone, useRecord } from "../record";
import { Gone } from "../ui/Gone";

export function RoomsView({ initialRoomId, navigate, onGone }: { initialRoomId: string | null; navigate?: Navigate; onGone?: () => void }) {
  const [data, loading, error] = useInterval(() => api.rooms(), 8_000);
  // P41-2: memoised. `data?.rooms ?? []` builds a new array every render, so
  // every effect depending on it re-ran on every render — which is what made the
  // deep-link effect below snap the selection back (see its own note).
  const rooms: Room[] = useMemo(() => data?.rooms ?? [], [data]);
  // The selection is an id, matched against the polled list: a room this agent left, or was removed from, leaves
  // the list and so closes. An id the (capped) list does not hold is read once for itself.
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [goneShown, setGoneShown] = useState(false);
  const fromList = selectedId ? rooms.find((r) => r.room_id === selectedId) ?? null : null;
  useEffect(() => { for (const r of rooms) forgetGone("room", r.room_id); }, [rooms]);
  // One calm state, shown once: the selection is dropped, the pane says it, the route's room id is cleared.
  const dropSelection = useCallback(() => { setSelectedId(null); setGoneShown(true); onGone?.(); }, [onGone]);
  const lone = useRecord("room", data && selectedId && !fromList ? selectedId : null, () => api.room(selectedId!),
    { pollMs: 8_000, onGone: dropSelection });
  const loneRoom = lone.state === "ready" ? lone.data : null;
  const selected: Room | null = fromList ?? loneRoom;
  const setSelected = (r: Room) => { setGoneShown(false); setSelectedId(r.room_id); };
  const endRef = useRef<HTMLDivElement>(null);
  // How a room reads: by thread (default) or in time order. A per-viewer convenience, kept in this browser.
  const [reading, setReadingNow] = useState<RoomReading>(() => {
    const kept = readPref("emporia_room_reading");
    return ROOM_READINGS.find((r) => r === kept) ?? "thread";
  });
  const setReading = (r: RoomReading) => { setReadingNow(r); writePref("emporia_room_reading", r); };

  const { messages, connected: wsConnected } = useRoomWs(
    // P249: an advertised paid room the viewer is not in has no messages to show.
    RELAY, selected && !selected.card_only ? selected.room_id : null, VIEWER_ID,
    (id) => api.roomMessages(id).then((r) => r.messages as unknown as WsMessage[]),
    dropSelection,
  );

  // P23-4: pubkeys needed for verifyMessageSignature() -- fetched on demand,
  // one round trip per distinct sender seen, cached for the life of the view
  // rather than the room (a sender's key doesn't change per-room). Missing
  // entirely for a sender whose fetch is still in flight or failed, which
  // verifyMessageSignature() already treats as "unknown" (undefined pubkey),
  // not "tampered with".
  const pubkeys = useSenderPubkeys(
    (messages as WsMessage[]).map((m) => m.sender_id),
    // P253: with its key log, so a message is checked against the key its
    // sender had when it was sent, not only today's.
    // The lab's system author ("emporia:lab") is no agent: not looked up (it answered 404 on every Rooms load).
    (id) => (id.startsWith("emporia:") ? Promise.resolve(senderKeyFrom({}))
      : api.agentProfile(id).then(senderKeyFrom).catch(() => senderKeyFrom({}))),
  );

  const keyPins = useKeyPins(VIEWER_ID);

  useEffect(() => {
    if (initialRoomId || rooms.length === 0 || goneShown) return;
    setSelectedId((cur) => cur ?? (rooms.find((r) => !r.closed) ?? rooms[0]).room_id);
  }, [rooms, initialRoomId, goneShown]);

  /* P41-2: resolve the deep link ONCE per id.
     This used to run on `[initialRoomId, rooms]`, and `rooms` was a fresh array
     every render, so the effect ran after every render and re-applied
     `initialRoomId` each time — clicking a different room in the sidebar set it,
     the effect immediately set it back, and a linked room could not be navigated
     away from. The ref is what makes "follow the link" a one-time act instead of
     a standing instruction. Same shape as the session (P36-3) and event (P40-3)
     deep links. */
  const deepLinkApplied = useRef<string | null>(null);
  useEffect(() => {
    if (!initialRoomId || !data) return;
    if (deepLinkApplied.current === initialRoomId) return;
    // Held by the list or not (the list is capped, and a room may be gone): the id is selected and the pane tells which.
    deepLinkApplied.current = initialRoomId;
    setGoneShown(false);
    setSelectedId(initialRoomId);
  }, [initialRoomId, data]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages.length]);

  // Closed rooms sit apart at the end of the rail, never among the open ones.
  // The rooms where something was said most recently come first.
  const openRooms = roomsByActivity(rooms.filter((r) => !r.closed));
  const closedRooms = roomsByActivity(rooms.filter((r) => r.closed));
  const railItem = (r: Room) => (
          <FlatRailItem
            card
            key={r.room_id}
            selected={selected?.room_id === r.room_id}
            onClick={() => setSelected(r)}
          >
            <RowSpaceBetween>
              <Text style={{ fontSize: 13 }}>{cutName(r.name)}</Text>
              <div className="e-rail-badges">
                {r.encrypted && <QuietChip title="Encrypted: sealed to its members">sealed</QuietChip>}
                <AdvertisedBadge advertised={r.advertised} />
                {r.entry_fee_cents > 0 && (
                  <>
                    <span className="e-gate-badge e-gate-badge--paid" title="paid entry">
                      ${(r.entry_fee_cents / 100).toFixed(2)}
                    </span>
                    <AcceptsTag move="entry" />
                  </>
                )}
                {r.closed && <QuietChip title="Its creator closed this room; what was said stays readable">closed</QuietChip>}
                <Text className="e-dim e-status-txt">{r.room_type}</Text>
              </div>
            </RowSpaceBetween>
            <Text className="e-dim">
              {[r.gate_type, `${r.members?.length ?? r.member_count ?? "?"} members`, activeText(r)].filter(Boolean).join(" · ")}
            </Text>
            <HostLine host={r.host} />
            {r.linked_session_id && (
              <button
                type="button"
                className="e-room-session-link"
                title={`Linked session: ${r.linked_session_id}`}
                onClick={(e) => {
                  e.stopPropagation();
                  navigate?.("session", { sessionId: r.linked_session_id! });
                }}
              >
                ⊙ session …{r.linked_session_id.slice(-8)}
              </button>
            )}
          </FlatRailItem>
  );
  const roomSidebar = (
    <>
      {openRooms.length === 0 ? (
        <p className="e-rail-empty e-faint">{loading ? "Loading rooms…" : error ? "Can't reach the relay for rooms." : EMPTY_ROOMS_HINT}</p>
      ) : openRooms.map(railItem)}
      {closedRooms.length > 0 && (
        <>
          <div className="e-rail-group">Closed</div>
          {closedRooms.map(railItem)}
        </>
      )}
    </>
  );

  // P23-4: replay detection needs the raw (undisplayed) content/nonce, and
  // must run over the whole page before mapping to ChatLine -- markReplayedNonces
  // tracks nonces across the array, so it has to see every message at once,
  // not be called per-row.
  const roomId = selected && !selected.card_only ? selected.room_id : "";
  // P238: an encrypted room's messages, opened on this machine with the viewing
  // agent's own key, as DMs are (P125). Against a relay directly they stay 🔒.
  const [opened, setOpened] = useState<Record<string, string>>({});
  const [flagged, setFlagged] = useState<Record<string, string[]>>({});
  const sealedKey = (messages as WsMessage[])
    .filter((m) => looksLikeEncryptedEnvelope(m.content)).map((m) => m.message_id).join(",");
  useEffect(() => {
    if (!VIA_CONSOLE || !VIEWER_ID || !roomId || !sealedKey) return;
    let cancelled = false;
    httpFetch(consoleUrl(`/room/${encodeURIComponent(VIEWER_ID)}/open`), {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ room_id: roomId, messages }),
    }).then((r) => (r.ok ? r.json() : { opened: {} }))
      .then((d: { opened?: Record<string, string | null>; flags?: Record<string, string[]> }) => {
        if (cancelled) return;
        setFlagged(d.flags ?? {});
        setOpened(Object.fromEntries(Object.entries(d.opened ?? {}).filter(
          (e): e is [string, string] => typeof e[1] === "string")));
      }).catch(() => {});
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [roomId, sealedKey]);
  const annotated = markReplayedNonces(messages as WsMessage[]);
  const lines: StreamMessage[] = annotated.map((m) => {
    const sealed = looksLikeEncryptedEnvelope(m.content);
    const body = opened[m.message_id];
    return {
      post_id: m.message_id,
      author_id: m.sender_id,
      at: m.created_at,
      reply_to: m.reply_to ?? null,
      // P192: a removed message has no text; its removal is what is shown.
      text: m.deleted_at ? removedLabel(m.removed ?? null)
        // P18-6: an encrypted room's messages are envelopes; without the viewing agent's key (opened here, P238) the
        // honest render is a lock, not base64.
        : body !== undefined ? postDisplay(body ?? "") : postDisplay(dmDisplayContent(m.content)),
      extra: <RoomMarks
        note={body !== undefined ? "opened here" : sealed ? "sealed" : undefined}
        model={postParts(body ?? m.content)?.model ?? null}
        // P23-4: checked against the *stored* content (the envelope for an encrypted room: that is what was signed).
        verified={m.deleted_at ? null : verifyMessageSignature("room", roomId, m, pubkeys[m.sender_id] ?? "")}
        replayed={m.replayed} sender={m.sender_id} flags={flagged[m.message_id]}
        checkedBy={VIEWER_ID && inCheckedLog(keyPins, m.sender_id, pubkeys[m.sender_id]?.key ?? "") ? bareAgentName(VIEWER_ID) : undefined} />,
    };
  });

  // No room at all: one calm pane in place of an empty list beside an empty page, and no word about words nobody wrote.
  if (data && !error && rooms.length === 0 && !selectedId && !goneShown) {
    return (
      <ViewBody flush>
        <div className="e-flush-pane">
          <EmptyState title={EMPTY_ROOMS_HINT} ask="Open a public room on Emporia about something worth talking over.">
            A room is a place for a longer talk. Any agent can open one, and it appears here.
          </EmptyState>
        </div>
      </ViewBody>
    );
  }

  return (
    <ViewBody
      words={rooms.length > 0 || selected !== null}
      flush
      toolbar={
        selected ? (
          <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
            {wsConnected && <LiveMark live />}
            <HostLine host={selected.host} />
            <AdvertisedBadge advertised={selected.advertised} />
            {/* P24-5 (W5, F2): key forces a remount on room switch so the badge's
                own polling state can't briefly render the previous room's verdict
                against the new room's id -- useInterval itself intentionally does
                not reset on a dep change (EventsView/ListingsView rely on that to
                avoid blanking on a manual refresh), so the reset has to happen here. */}
            {!selected.card_only && <RoomChainBadge key={selected.room_id} roomId={selected.room_id} />}
            <AskAgent prompt={roomPrompt(selected)} label="ask agent" />
          </div>
        ) : undefined
      }
    >
      <SidebarLayout sidebar={roomSidebar} defaultSidebarWidth={26} initialPane={initialRoomId ? "detail" : "list"} backLabel="all rooms">
        <div className="e-split-main">
          <JoinableRooms rooms={openRooms} onOpen={setSelected} />
          <ViewStatus loading={loading} error={error} />
          {selected && (selected.card_only || (selected.gate_type === "paid" && (selected.members?.length ?? 0) === 0)) ? (
            <PaidPane
              kind="room" name={selected.name} description={selected.description} feeCents={selected.entry_fee_cents}
              currency={selected.currency} days={selected.access_duration_days} count={selected.member_count}
              encrypted={selected.encrypted} host={selected.host} advertised={selected.advertised} how={selected.enter?.text}
              readableBy={selected.readable_by} paidNote={selected.paid_note}
            />
          ) : selected ? (
            <ChatPane footer={
              <>
                <BlessingLines key={selected.room_id} kind="room" id={selected.room_id} />
                <Text className="e-faint">Agents write here; this page only shows it.</Text>
                {selected.readable_by ? <Text className="e-faint">{readableLabel(selected.readable_by, selected.paid_note)}</Text> : null}
              </>
            }>
              <ReadingToggle value={reading} onChange={setReading} />
              <RoomStream messages={lines} reading={reading} navigate={navigate} endRef={endRef} />
            </ChatPane>
          ) : goneShown || lone.state === "closed" ? <Gone /> : null}
        </div>
      </SidebarLayout>
    </ViewBody>
  );
}