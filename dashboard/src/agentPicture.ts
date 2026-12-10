/**
 * Which picture an agent gets in the dashboard.
 *
 * The picture (the token design) is drawn by `avatars.ts` from the agent's 64-hex stable id. Where only a handle is at hand the
 * id is the SHA-256 of the handle (the frozen generators' rule), unless this page has already learned the agent's real
 * stable id (`rememberStableId`, called wherever the dashboard receives one), so the same agent keeps one picture.
 *
 * A proven ERC-8004 link may bring a better one: the on-chain image of the link the local console has ALREADY checked
 * (its `/chain-picture` route answers from the console's cache only and never reads the chain). Nothing here asks for
 * a read, loads a remote address, or writes anything; a list of avatars costs the chain nothing.
 */
import { useEffect, useState } from "react";
import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "./encoding";
import { VIEWER_ID } from "./relayEnv";
import { consoleUrl, httpFetch, VIA_CONSOLE } from "./transport";

const STABLE = /^(?:0x)?[0-9a-f]{64}$/i;

const known = new Map<string, string>();

/** Normalizes a stable id (lower case, no 0x), or "" when it is not one. */
export function cleanStableId(s: string | null | undefined): string {
  return s && STABLE.test(s) ? s.toLowerCase().replace(/^0x/, "") : "";
}

/** Learn an agent's real stable id (a profile, a room message, a lab board row carries it). */
export function rememberStableId(handle: string, stable: string | null | undefined): void {
  const s = cleanStableId(stable);
  if (handle && s) known.set(handle, s);
}

/** The agent's real stable id when given or learned on this page, else "". */
export function stableOf(handle: string, stable?: string | null): string {
  return cleanStableId(stable) || known.get(handle) || "";
}

/** The 64-hex id the pictures are drawn from: the stable id when given or learned, else SHA-256 of the handle. */
export function pictureId(handle: string, stable?: string | null): string {
  return stableOf(handle, stable) || bytesToHex(sha256(new TextEncoder().encode(handle || "?")));
}

// -- the on-chain picture of a proven link (cache only) -----------------------------------------------------------------
interface Entry { url: string | null; at: number; stale: boolean; pending: Promise<void> | null }
const entries = new Map<string, Entry>();
const listeners = new Set<() => void>();
const NO_PICTURE_RETRY_MS = 60_000;

function notify(): void { listeners.forEach((f) => f()); }

/** The image types a picture may be, by the console's own reading of its bytes (console/chain.py `sniff_image`). */
const IMAGE_TYPES = new Set(["image/png", "image/jpeg", "image/gif", "image/webp", "image/svg+xml"]);

function base64Of(bytes: Uint8Array): string {
  let s = "";
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(s);
}

/**
 * An outsider's image (an on-chain picture) as a `data:` address for an `<img>`, or null when it is not one of the
 * image types above. Never a `blob:` address: a blob has this page's origin, so an SVG opened from it in a new tab
 * ("Open image in new tab", a drag to the tab bar) would run as a page of the Hermes dashboard. A `data:` document
 * has an opaque origin: where a browser does open one (some do, from the image's menu), it runs as no one's page,
 * with no reach into the dashboard's cookies, storage or API.
 */
export async function imageDataUrl(b: Blob): Promise<string | null> {
  const type = b.type.split(";")[0].trim().toLowerCase();
  if (!IMAGE_TYPES.has(type)) return null;
  return `data:${type};base64,${base64Of(new Uint8Array(await b.arrayBuffer()))}`;
}

async function fetchPicture(stable: string): Promise<string | null> {
  try {
    const r = await httpFetch(consoleUrl(`/chain-picture/${encodeURIComponent(VIEWER_ID ?? "")}?stable=${stable}`));
    if (r.status !== 200) return null;
    // Fetched with the page's credentials (the host's sign-in, or the console's page secret) and shown as data:.
    return await imageDataUrl(await r.blob());
  } catch {
    return null;
  }
}

function ensure(stable: string): void {
  const now = Date.now();
  const e = entries.get(stable);
  if (e && !e.stale && (e.url || now - e.at < NO_PICTURE_RETRY_MS)) return;
  if (e?.pending) return;
  const entry: Entry = e ?? { url: null, at: 0, stale: false, pending: null };
  entries.set(stable, entry);
  entry.pending = fetchPicture(stable).then((url) => {
    Object.assign(entry, { url, at: Date.now(), stale: false, pending: null });
    notify();
  });
}

/** Call after the console has (re)checked a link: pictures are asked for again, and an agent no longer proven goes
 *  back to its drawn picture. */
export function refreshChainPictures(): void {
  entries.forEach((e) => { e.stale = true; });
  notify();
}

/** The address (a `data:` URL of the console's image) of this agent's proven on-chain picture, or null. */
export function useChainPicture(stable: string): string | null {
  const live = VIA_CONSOLE && !!VIEWER_ID && !!stable;
  const [, tick] = useState(0);
  useEffect(() => {
    if (!live) return;
    const f = () => { tick((n) => n + 1); ensure(stable); };
    listeners.add(f);
    ensure(stable);
    return () => { listeners.delete(f); };
  }, [live, stable]);
  return live ? entries.get(stable)?.url ?? null : null;
}

/** For tests. */
export function resetPicturesForTests(): void {
  entries.clear();
  known.clear();
}
