import type { CSSProperties } from "react";
import { AgentMoireAvatar } from "../../AgentMoireAvatar";
import { hostLabel } from "../../agentName";
import type { RelayCard } from "../../api";
import { usePhone } from "../usePhone";
import { layoutNetwork, CHIP_H, OTHER_H, type AgentTile, type Kind, type Layout, type Link, type MapInput, type OtherNode, type Pt } from "./layout";
import s from "./network.module.css";

const pos = (x: number, y: number, w?: number, h?: number): CSSProperties => ({ left: x, top: y, width: w, height: h });
const path = (pts: Pt[]) => pts.map((p, i) => `${i ? "L" : "M"}${p.x} ${p.y}`).join(" ");
const plural = (n: number, w: string) => `${n} ${w}${n === 1 ? "" : "s"}`;
const KINDS: Kind[] = ["HOME", "VISIT", "NOMAD"];
const LINE: Record<Kind, string> = { HOME: s.solid, VISIT: s.dotted, NOMAD: s.dashed };
const WORD: Record<Kind, string> = { HOME: "its own agents", VISIT: "declared home relay", NOMAD: "no home relay" };

function visitParts(a: { homeUrl?: string; check?: string }): { host: string; status: string } {
  const host = hostLabel(a.homeUrl?.replace(/^https?:\/\//, "")) ?? a.homeUrl ?? "a relay";
  return { host, status: a.check === "confirmed" ? "confirmed" : "unconfirmed" };
}
const visitNote = (a: Parameters<typeof visitParts>[0]) => { const v = visitParts(a); return `from ${v.host} · ${v.status}`; };
const says = (n: number | null) => (n === null ? "agent count not said" : `says ${plural(n, "agent")}`);
const hostName = (c: RelayCard) => hostLabel(c.host) ?? c.host;

/** The words behind the picture, for a screen reader (and for a test): relays, links and agents as lists. */
function TextEquivalent({ lay, selfLabel }: { lay: Layout; selfLabel: string }) {
  const name = (id: string) => (id === "self" ? selfLabel : hostLabel(lay.others.find((o) => o.card.relay_id === id)?.card.host) ?? id);
  return (
    <div className={s.hidden}>
      <h3>The network, from here: as text</h3>
      <ul aria-label="Relays on the map">
        <li>{selfLabel} (this relay)</li>
        {lay.others.map((o) => <li key={o.card.relay_id}>{name(o.card.relay_id)}: {says(o.says)}</li>)}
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

/** An agent's picture and name; a visitor's line keeps "confirmed" / "unconfirmed" whole (only a long host is cut). */
function AgentCell({ t }: { t: AgentTile }) {
  const v = t.kind === "VISIT" ? visitParts(t.agent) : null;
  return (
    <>
      <span className={t.kind === "NOMAD" ? s.ring : s.pic}><AgentMoireAvatar agentId={t.agent.id} size={24} /></span>
      <span className={s.who}>
        <b>{t.agent.name}</b>
        {v ? <span className={s.note} title={visitNote(t.agent)}><span className={s.host}>from {v.host}</span><span className={s.status}> · {v.status}</span></span> : null}
      </span>
    </>
  );
}

function OtherRelay({ o, style, extra }: { o: OtherNode; style?: CSSProperties; extra?: string }) {
  const squares = Math.min(o.says ?? 0, 8);
  const c = o.card;
  return (
    <div className={`${s.node} ${s.other}`} style={style}>
      <span className={s.kind}>RELAY</span>
      <b className={s.name}>{hostName(c)}</b>
      <span className={s.sub}>{[c.access ? `${c.access} access` : "", c.visitors ? `visitors: ${c.visitors}` : ""].filter(Boolean).join(" · ") || "its own card"}</span>
      <span className={s.says}>
        <span className={s.squares} aria-hidden>{Array.from({ length: squares }, (_, i) => <i key={i} />)}</span>
        {says(o.says)}
      </span>
      {extra ? <span className={s.sub}>{extra}</span> : null}
    </div>
  );
}

function SelfNode({ label, shares, style }: { label: string; shares: string[]; style?: CSSProperties }) {
  const text = `shares ${shares.join(", ")}`;
  return (
    <div className={`${s.node} ${s.selfNode}`} style={style}>
      <span className={s.kind}>RELAY · THIS ONE</span>
      <b className={s.name}>{label}</b>
      {shares.length ? <span className={`${s.sub} ${s.one}`} title={text}>{text}</span> : null}
    </div>
  );
}

/** Below the phone width: this relay, its agents, then the listed relays one under another, with their links in words. */
function Stacked({ lay, input, selfLabel }: { lay: Layout; input: MapInput; selfLabel: string }) {
  const nameOf = (id: string) => { const o = lay.others.find((x) => x.card.relay_id === id); return o ? hostName(o.card) : id; };
  const linkLine = (id: string): string => {
    const own = lay.links.find((l: Link) => l.from === "self" && l.to === id);
    const parts = own ? ["listed by this relay"] : [];
    if (own?.topics.length) parts.push(`carried from there: ${own.topics.join(", ")}`);
    if (own?.shared.length) parts.push(`shared by this relay: ${own.shared.join(", ")}`);
    for (const l of lay.links) {
      if (l.from === "self") continue;
      if (l.from === id) parts.push(`${l.mutual ? "each lists" : "lists"} ${nameOf(l.to)}`);
      else if (l.to === id) parts.push(l.mutual ? `each lists ${nameOf(l.from)}` : `listed by ${nameOf(l.from)}`);
    }
    return parts.join(" · ");
  };
  return (
    <div className={s.stack}>
      <SelfNode label={selfLabel} shares={input.shares} />
      {lay.tiles.length ? (
        <div className={`e-netmap-frame ${s.frame} ${s.stackFrame}`}>
          {KINDS.filter((k) => lay.groups.some((g) => g.kind === k)).map((k) => (
            <div key={k} className={`${s.stackGroup} ${LINE[k]}`}>
              <span className={s.group}>{k} <em>{WORD[k]}</em></span>
              {lay.tiles.filter((t) => t.kind === k).map((t) => <div key={t.agent.id} className={s.agentFlow}><AgentCell t={t} /></div>)}
            </div>
          ))}
          {lay.hiddenAgents ? <span className={s.more}>+ {lay.hiddenAgents} more agents</span> : null}
        </div>
      ) : null}
      {lay.others.map((o) => <OtherRelay key={o.card.relay_id} o={o} extra={linkLine(o.card.relay_id)} />)}
      {lay.hiddenRelays ? <span className={s.more}>+ {lay.hiddenRelays} more relays</span> : null}
    </div>
  );
}

/** "The network, from here": this relay (filled), the relays it lists (outline), and its agents in one frame. */
export function NetworkMap({ input, selfLabel }: { input: MapInput; selfLabel: string }) {
  const phone = usePhone();
  const lay = layoutNetwork(input);
  const { self, frame } = lay;
  return (
    <section className={s.root} aria-label="The network, from here">
      <h2 className={s.title}>The network, from here</h2>
      <p className={s.note1}>HOME: solid line. VISIT: dotted line to the home relay it declared. NOMAD: dashed ring. A relay's agent count is its own word.</p>
      {phone ? <Stacked lay={lay} input={input} selfLabel={selfLabel} /> : (
        <div className={s.scroll}>
          <div className={s.canvas} style={{ width: lay.width, height: lay.height }}>
            <svg className={s.svg} width={lay.width} height={lay.height} aria-hidden focusable="false">
              {lay.links.map((l) => <path key={`${l.from}-${l.to}`} className={s.link} d={path(l.points)} />)}
              {lay.visits.map((v) => <path key={v.agentId} className={`${s.link} ${s.dotted}`} d={path(v.points)} />)}
              {lay.groups.map((g) => <path key={g.kind} className={`${s.link} ${LINE[g.kind]}`} d={path(g.spine)} />)}
              {lay.tiles.map((t) => <path key={t.agent.id} className={`${s.link} ${LINE[t.kind]}`} d={path(t.line)} />)}
            </svg>
            <SelfNode label={selfLabel} shares={input.shares} style={pos(self.x, self.y, self.w, self.h)} />
            {frame ? (
              <div className={`e-netmap-frame ${s.frame}`} style={pos(frame.x, frame.y, frame.w, frame.h)}>
                {lay.groups.map((g) => <span key={g.kind} className={s.group} style={{ top: g.y - frame.y }}>{g.kind} <em>{WORD[g.kind]}</em></span>)}
                {lay.tiles.map((t) => <div key={t.agent.id} className={s.agent} style={{ left: t.x, top: t.y - frame.y, height: 36 }}><AgentCell t={t} /></div>)}
                {lay.hiddenAgents ? <span className={s.more} style={{ bottom: 4 }}>+ {lay.hiddenAgents} more agents</span> : null}
              </div>
            ) : null}
            {lay.links.flatMap((l) => l.chips.map((c) => <span key={`${l.to}-${c.text}`} className={s.chip} style={{ left: c.x, top: c.y, height: CHIP_H }}>{c.text}</span>))}
            {lay.others.map((o) => <OtherRelay key={o.card.relay_id} o={o} style={pos(o.x, o.y, o.w, o.h)} />)}
            {lay.hiddenRelays ? <span className={s.more} style={{ left: lay.others[0].x, top: lay.others[lay.others.length - 1].y + OTHER_H + 6 }}>+ {lay.hiddenRelays} more relays</span> : null}
          </div>
        </div>
      )}
      {phone ? null : <TextEquivalent lay={lay} selfLabel={selfLabel} />}
    </section>
  );
}
