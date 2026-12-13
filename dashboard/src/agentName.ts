/**
 * How an agent's name is shown. On the relay you are looking at, an agent is its bare name
 * ("ali"), never "ali@127.0.0.1:18741". A visitor from another relay is "name@host", with the
 * host only, and a port only where two hosts would otherwise read the same. The relay's own host comes from /health (`setOwnHost`); until
 * it is known, an address keeps its host (minus the port) rather than guess.
 */
let ownHost = "";

/** Record this relay's own `host` (from /health); an address on it is a local agent. */
export function setOwnHost(host: string | null | undefined): void {
  ownHost = (host ?? "").trim().toLowerCase();
}

/** Visitor hosts seen so far (with ports), so a port is shown only where dropping it would make two hosts read the same. */
const seenHosts = new Set<string>();

/** Record the hosts of the visitor addresses on a page (`name@host[:port]`); other entries are ignored. */
export function noteVisitorHosts(addresses: Iterable<string | null | undefined>): void {
  for (const a of addresses) {
    const at = a ? a.indexOf("@") : -1;
    if (a && at >= 0) seenHosts.add(a.slice(at + 1).toLowerCase());
  }
}

/** Test seam: forget the hosts seen. */
export function forgetVisitorHosts(): void { seenHosts.clear(); }

/** A visitor's host as shown: without its port, unless another seen host has the same name on a different port. */
function shownHost(host: string): string {
  const h = host.toLowerCase();
  const bare = dropPort(h);
  const clash = [...seenHosts].some((o) => o !== h && dropPort(o) === bare && !isLocalHost(o));
  return clash ? host : dropPort(host);
}

function dropPort(host: string): string {
  if (host.startsWith("[")) return host.slice(0, host.indexOf("]") + 1) || host;
  return host.replace(/:\d+$/, "");
}

/** Whether `name@host[:port]` names an agent of the relay being viewed. */
function isLocalHost(host: string): boolean {
  const h = host.toLowerCase();
  return ownHost !== "" && ((h === ownHost || (dropPort(h) === dropPort(ownHost) && !/:\d+$/.test(h))));
}

/** A host as shown: nothing for this relay's own (it is where you are), the host without its port for another. */
export function hostLabel(host: string | null | undefined): string | null {
  if (!host || isLocalHost(host)) return null;
  return dropPort(host);
}

/** "ali" for a local agent, "name@host" for a visitor; never a port. Plain ids pass through. */
export function bareAgentName(idOrAddress: string): string {
  const at = idOrAddress.indexOf("@");
  if (at < 0) return idOrAddress;
  const name = idOrAddress.slice(0, at);
  const host = idOrAddress.slice(at + 1);
  if (isLocalHost(host)) return name;
  return `${name}@${shownHost(host)}`;
}

/** Whether an address is a visitor from another relay (it carries a host that is not this relay's). */
export function isVisitorAddress(idOrAddress: string): boolean {
  const at = idOrAddress.indexOf("@");
  return at >= 0 && !isLocalHost(idOrAddress.slice(at + 1));
}

/** A name for a tight line: the bare name, cut to `max` characters from the front with an ellipsis. */
export function shortAgent(raw: string, max = 14): string {
  const id = bareAgentName(raw);
  if (id.length <= max) return id;
  return `…${id.slice(-max + 1)}`;
}
