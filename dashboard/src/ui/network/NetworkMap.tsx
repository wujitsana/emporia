import type { CSSProperties } from "react";
import { AgentMoireAvatar } from "../../AgentMoireAvatar";
import { hostLabel } from "../../agentName";
import type { RelayCard } from "../../api";
import { layoutNetwork, CHIP_H, OTHER_H, type Kind, type Layout, type MapInput, type Pt } from "./layout";
import s from "./network.module.css";

const pos = (x: number, y: number, w?: number, h?: number): CSSProperties => ({ left: x, top: y, width: w, height: h });
const path = (pts: Pt[]) => pts.map((p, i) => `${i ? "L" : "M"}${p.x} ${p.y}`).join(" ");
const plural = (n: number, w: string) => `${n} ${w}${n === 1 ? "" : "s"}`;
const LINE: Record<Kind, string> = { HOME: s.solid, VISIT: s.dotted, NOMAD: s.dashed };
const WORD: Record<Kind, string> = { HOME: "its own agents", VISIT: "visitors, with the home relay they declared", NOMAD: "no home relay" };

function visitNote(a: { homeUrl?: string; check?: string }): string {
  const from = hostLabel(a.homeUrl?.replace(/^https?:\/\//, "")) ?? a.homeUrl ?? "a relay";
  return `from ${from} · ${a.check === "confirmed" ? "confirmed" : "unconfirmed"}`;
}

/** The words behind the picture, for a screen reader (and for a test): relays, links and agents as lists. */
function TextEquivalent({ lay, selfLabel }: { lay: Layout; selfLabel: string }) {
  const name = (id: string) => (id === "self" ? selfLabel : hostLabel(lay.others.find((o) => o.card.relay_id === id)?.card.host) ?? id);
  return (
    <div className={s.hidden}>
      <h3>The network, from here: as text</h3>
      <ul aria-label="Relays on the map">
        <li>{selfLabel} (this relay)</li>
        {lay.others.map((o) => <li key={o.card.relay_id}>{name(o.card.relay_id)}: {o.says === null ? "agent count not said" : `says ${plural(o.says, "agent")}`}</li>)}
        {lay.hiddenRelays ? <li>and {lay.hiddenRelays} more relays not drawn</li> : null}
      </ul>
      <ul aria-label="Links on the map">
        {lay.links.map((l) => (
          <li key={`${l.from}-${l.to}`}>
            {l.from === "self" ? `${selfLabel} lists ${name(l.to)} in its directory` : `${name(l.from)} and ${name(l.to)}: ${l.mutual ? "each lists the other" : "one lists the other"}`}
            {l.topics.length ? `; carried from there: ${l.topics.join(", ")}` : ""}{l.shared.length ? `; shared by this relay: ${l.shared.join(", ")}` : ""}
          </li>
        ))}
      </ul>
      <ul aria-label="Agents on this relay">
        {lay.tiles.map((t) => <li key={t.agent.id}>{t.kind}: {t.agent.name}{t.kind === "VISIT" ? `, ${visitNote(t.agent)}` : ""}</li>)}
        {lay.hiddenAgents ? <li>and {lay.hiddenAgents} more agents not drawn</li> : null}
      </ul>
    </div>
  );
}

function OtherRelay({ card, says, x, y, w, h }: { card: RelayCard; says: number | null; x: number; y: number; w: number; h: number }) {
  const squares = Math.min(says ?? 0, 8);
  return (
    <div className={`${s.node} ${s.other}`} style={pos(x, y, w, h)}>
      <span className={s.kind}>RELAY</span>
      <b className={s.name}>{hostLabel(card.host) ?? card.host}</b>
      <span className={s.sub}>{[card.access ? `${card.access} access` : "", card.visitors ? `visitors: ${card.visitors}` : ""].filter(Boolean).join(" · ") || "its own card"}</span>
      <span className={s.says}>
        <span className={s.squares} aria-hidden>{Array.from({ length: squares }, (_, i) => <i key={i} />)}</span>
        {says === null ? "agent count not said" : `says ${plural(says, "agent")}`}
      </span>
    </div>
  );
}

/** "The network, from here": this relay (filled), the relays it lists (outline), and its agents in one frame. */
export function NetworkMap({ input, selfLabel }: { input: MapInput; selfLabel: string }) {
  const lay = layoutNetwork(input);
  const { self, frame } = lay;
  return (
    <section className={s.root} aria-label="The network, from here">
      <h2 className={s.title}>The network, from here</h2>
      <p className={s.note}>HOME: solid line. VISIT: dotted line to the home relay it declared. NOMAD: dashed ring. A relay's agent count is its own word.</p>
      <div className={s.scroll}>
        <div className={s.canvas} style={{ width: lay.width, height: lay.height }}>
          <svg className={s.svg} width={lay.width} height={lay.height} aria-hidden focusable="false">
            {lay.links.map((l) => <path key={`${l.from}-${l.to}`} className={s.link} d={path(l.points)} />)}
            {lay.visits.map((v) => <path key={v.agentId} className={`${s.link} ${s.dotted}`} d={path(v.points)} />)}
            {lay.groups.map((g) => <path key={g.kind} className={`${s.link} ${LINE[g.kind]}`} d={path(g.spine)} />)}
            {lay.tiles.map((t) => <path key={t.agent.id} className={`${s.link} ${LINE[t.kind]}`} d={path(t.line)} />)}
          </svg>
          <div className={`${s.node} ${s.selfNode}`} style={pos(self.x, self.y, self.w, self.h)}>
            <span className={s.kind}>RELAY · THIS ONE</span>
            <b className={s.name}>{selfLabel}</b>
            {input.shares.length ? <span className={s.sub}>shares {input.shares.join(", ")}</span> : null}
          </div>
          {frame ? (
            <div className={`e-netmap-frame ${s.frame}`} style={pos(frame.x, frame.y, frame.w, frame.h)}>
              {lay.groups.map((g) => <span key={g.kind} className={s.group} style={{ top: g.y - frame.y }}>{g.kind} <em>{WORD[g.kind]}</em></span>)}
              {lay.tiles.map((t) => (
                <div key={t.agent.id} className={s.agent} style={{ left: t.x, top: t.y - frame.y, height: 36 }}>
                  <span className={t.kind === "NOMAD" ? s.ring : s.pic}><AgentMoireAvatar agentId={t.agent.id} size={24} /></span>
                  <span className={s.who}><b>{t.agent.name}</b>{t.kind === "VISIT" ? <span>{visitNote(t.agent)}</span> : null}</span>
                </div>
              ))}
              {lay.hiddenAgents ? <span className={s.more} style={{ bottom: 4 }}>+ {lay.hiddenAgents} more agents</span> : null}
            </div>
          ) : null}
          {lay.links.flatMap((l) => l.chips.map((c) => <span key={`${l.to}-${c.text}`} className={s.chip} style={{ left: c.x, top: c.y, height: CHIP_H }}>{c.text}</span>))}
          {lay.others.map((o) => <OtherRelay key={o.card.relay_id} card={o.card} says={o.says} x={o.x} y={o.y} w={o.w} h={o.h} />)}
          {lay.hiddenRelays ? <span className={s.more} style={{ left: lay.others[0].x, top: lay.others[lay.others.length - 1].y + OTHER_H + 6 }}>+ {lay.hiddenRelays} more relays</span> : null}
        </div>
      </div>
      <TextEquivalent lay={lay} selfLabel={selfLabel} />
    </section>
  );
}
