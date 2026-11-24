/**
 * The network map's layout: pure and fixed (no physics). This relay is the left node with its agents in one frame
 * under it; the relays its directory lists stand in one column on the right, with square-elbow links. All numbers are
 * pixels in the map's own box. A relay's own claims (`says N agents`) are drawn as counts, never as faces.
 */
import type { CarriedTopic, RelayCard } from "../../api";
import { hostLabel } from "../../agentName";

export const SELF_W = 340;
export const NODE_W = 280;
export const NODE_H = 52;
export const OTHER_H = 84;
export const ROW_H = 40;
export const GROUP_H = 22;
export const CHIP_H = 18;
export const FRAME_GAP = 16;
export const COL_GAP = 360;
/** This relay's node: a name line, plus a line for the topics it shares when there are any. */
export const SELF_H = 52;
export const SELF_H_SHARES = 72;
export const MAX_RELAYS = 8;
export const MAX_AGENTS = 12;
const ROW_GAP = 24;
const BUS_X = SELF_W + 72;
const LANE_PAD = 14;
const MAX_CHIPS = 2;

/** One agent as the map needs it (a `/agents` row reduced to what is drawn). */
export interface MapAgent {
  id: string;
  name: string;
  standing: "member" | "visitor" | "nomad";
  /** The home relay a visitor declared (its id, and the url its card gave). */
  homeRelayId?: string;
  homeUrl?: string;
  check?: "confirmed" | "unconfirmed" | "unchecked";
}

export interface MapInput {
  agents: MapAgent[];
  relays: RelayCard[];
  shares: string[];
  carried: CarriedTopic[];
  /** This relay's own id and url: the directory lists it too, and it is the left node, not a listed one. */
  self?: { id?: string; url?: string };
}

export type Kind = "HOME" | "VISIT" | "NOMAD";
const KIND: Record<MapAgent["standing"], Kind> = { member: "HOME", visitor: "VISIT", nomad: "NOMAD" };
const ORDER: Kind[] = ["HOME", "VISIT", "NOMAD"];

export interface Pt { x: number; y: number }
export interface Chip { text: string; x: number; y: number }
export interface OtherNode { card: RelayCard; x: number; y: number; w: number; h: number; says: number | null }
export interface Link {
  /** "self" or a relay id. */
  from: string;
  to: string;
  points: Pt[];
  chips: Chip[];
  /** Between two listed relays: both cards list each other. A link from this relay is its directory entry (false). */
  mutual: boolean;
  topics: string[];
  shared: string[];
}
export interface AgentTile { agent: MapAgent; kind: Kind; x: number; y: number; line: Pt[] }
export interface Group { kind: Kind; y: number; spine: Pt[] }
export interface VisitLine { agentId: string; to: string; points: Pt[] }
export interface Layout {
  width: number;
  height: number;
  self: { x: number; y: number; w: number; h: number };
  frame: { x: number; y: number; w: number; h: number } | null;
  groups: Group[];
  tiles: AgentTile[];
  hiddenAgents: number;
  others: OtherNode[];
  hiddenRelays: number;
  links: Link[];
  visits: VisitLine[];
}

const hostOf = (u: string) => { try { return new URL(/^[a-z]+:\/\//i.test(u) ? u : `http://${u}`).host.toLowerCase(); } catch { return u.toLowerCase(); } };

/** Whether a directory card is this relay itself: by id, else by url or host. */
export function isSelfCard(c: RelayCard, self: MapInput["self"]): boolean {
  if (!self) return false;
  if (self.id && c.relay_id === self.id) return true;
  return !!self.url && (hostOf(c.relay_url || c.host) === hostOf(self.url));
}

/** A carried topic belongs to the card it is hosted by (by relay id, else by host). */
function carriedFrom(t: CarriedTopic, c: RelayCard): boolean {
  return (!!t.host_relay_id && t.host_relay_id === c.relay_id) || (hostLabel(t.hosted_by) ?? t.hosted_by) === (hostLabel(c.host) ?? c.host);
}

function chipsFor(carried: string[], shared: string[], cy: number, x: number): Chip[] {
  const all = [...carried.map((s) => `carried from there: ${s}`), ...shared.map((s) => `shared by this relay: ${s}`)];
  const shown = all.slice(0, MAX_CHIPS).concat(all.length > MAX_CHIPS ? [`+ ${all.length - MAX_CHIPS} more topics`] : []);
  return shown.map((text, i) => ({ text, x, y: cy - (shown.length - i) * (CHIP_H + 2) - 2 }));
}

/** The whole map for one set of readings. Same input, same boxes. */
export function layoutNetwork(inp: MapInput): Layout {
  const listed = inp.relays.filter((c) => !isSelfCard(c, inp.self));
  const shownCards = listed.slice(0, MAX_RELAYS);
  const hiddenRelays = listed.length - shownCards.length;
  const selfH = inp.shares.length ? SELF_H_SHARES : SELF_H;
  const x2 = SELF_W + COL_GAP;
  const others: OtherNode[] = shownCards.map((card, i) => ({
    card, x: x2, y: i * (OTHER_H + ROW_GAP), w: NODE_W, h: OTHER_H, says: typeof card.agents === "number" ? card.agents : null,
  }));
  const byId = new Map(others.map((o) => [o.card.relay_id, o]));

  // This relay's agents in one frame under its node: HOME, then VISIT, then NOMAD.
  const shownAgents = inp.agents.slice(0, MAX_AGENTS);
  const hiddenAgents = inp.agents.length - shownAgents.length;
  const frameY = selfH + FRAME_GAP;
  let y = frameY + 8;
  const groups: Group[] = [];
  const tiles: AgentTile[] = [];
  for (const kind of ORDER) {
    const rows = shownAgents.filter((a) => KIND[a.standing] === kind);
    if (!rows.length) continue;
    const top = y;
    y += GROUP_H;
    const spineTop = y;
    for (const agent of rows) {
      tiles.push({ agent, kind, x: 28, y, line: [{ x: 12, y: y + ROW_H / 2 }, { x: 26, y: y + ROW_H / 2 }] });
      y += ROW_H;
    }
    groups.push({ kind, y: top, spine: [{ x: 12, y: spineTop }, { x: 12, y: y - ROW_H / 2 }] });
  }
  const frame = tiles.length || hiddenAgents ? { x: 0, y: frameY, w: SELF_W, h: y - frameY + 8 + (hiddenAgents ? 20 : 0) } : null;
  const selfBottom = frame ? frame.y + frame.h : selfH;

  // Links: every listed relay is in this relay's directory, so it is linked from here; between listed relays a link
  // is drawn when either card lists the other.
  const sharedHere = new Set(inp.shares);
  const links: Link[] = others.map((o) => {
    const cy = o.y + NODE_H / 2;
    const topics = inp.carried.filter((t) => carriedFrom(t, o.card)).map((t) => t.slug);
    const shared = (o.card.shared_topics ?? []).map((t) => t.slug).filter((s) => sharedHere.has(s));
    return {
      from: "self", to: o.card.relay_id, mutual: false, topics, shared,
      points: [{ x: SELF_W, y: selfH / 2 }, { x: BUS_X, y: selfH / 2 }, { x: BUS_X, y: cy }, { x: o.x, y: cy }],
      chips: chipsFor(topics, shared, cy, BUS_X + 8),
    };
  });
  const seen = new Set<string>();
  let lane = 0;
  for (const o of others) {
    for (const id of o.card.links ?? []) {
      const p = byId.get(id);
      const key = [o.card.relay_id, id].sort().join("|");
      if (!p || p === o || seen.has(key)) continue;
      seen.add(key);
      const lx = x2 + NODE_W + LANE_PAD + 8 * lane++;
      const ya = o.y + NODE_H / 2;
      const yb = p.y + NODE_H / 2;
      links.push({ from: o.card.relay_id, to: id, mutual: (p.card.links ?? []).includes(o.card.relay_id), topics: [], shared: [], chips: [],
        points: [{ x: x2 + NODE_W, y: ya }, { x: lx, y: ya }, { x: lx, y: yb }, { x: x2 + NODE_W, y: yb }] });
    }
  }

  // A visitor's dotted line runs to the home relay it declared, when that relay is listed here.
  const visits: VisitLine[] = [];
  tiles.forEach((t, i) => {
    const home = t.kind === "VISIT" && t.agent.homeRelayId ? byId.get(t.agent.homeRelayId) : undefined;
    if (!home) return;
    const ty = t.y + ROW_H / 2;
    const lx = SELF_W + 14 + 6 * (i % 6);
    visits.push({ agentId: t.agent.id, to: home.card.relay_id,
      points: [{ x: SELF_W, y: ty }, { x: lx, y: ty }, { x: lx, y: home.y + NODE_H - 8 }, { x: home.x, y: home.y + NODE_H - 8 }] });
  });

  const othersBottom = others.length ? others[others.length - 1].y + OTHER_H + (hiddenRelays ? 28 : 0) : 0;
  return {
    width: x2 + NODE_W + LANE_PAD * 2 + 8 * lane,
    height: Math.max(selfBottom, othersBottom),
    self: { x: 0, y: 0, w: SELF_W, h: selfH },
    frame, groups, tiles, hiddenAgents, others, hiddenRelays, links, visits,
  };
}

interface AgentRow {
  agent_id: string;
  display_name?: string;
  presence?: { standing: MapAgent["standing"]; home: { relay_id: string; url: string }; check?: { status: NonNullable<MapAgent["check"]> } };
}

/** The agents of `GET /agents`, reduced to what the map draws. */
export function mapAgents(rows: AgentRow[]): MapAgent[] {
  return rows.map((r) => ({
    id: r.agent_id, name: r.display_name || r.agent_id, standing: r.presence?.standing ?? "member",
    homeRelayId: r.presence?.home?.relay_id || undefined, homeUrl: r.presence?.home?.url || undefined, check: r.presence?.check?.status,
  }));
}
