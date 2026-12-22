// Emporia replay file: the checks this page makes by itself, with no network and no library.
// Pure (no page access): `emporiaCheck(recordText)` answers {record, sha256, findings, moves}.
// What it re-computes: the record's own hash, the log's hash chain, each seat's stable id from its key, each move's
// Ed25519 signature, the signed commitments and the revealed secrets of a game that draws, and the relay's signed
// referee result. What it does not: listed under `not_here`, each with the reason (the command that wrote this file
// checked those with emporia.game_export.verify_line, and its findings are carried beside this script).
"use strict";

// ---- JSON, read so a number keeps the text it was written with (a signature covers bytes) ----
function Num(src) { this.src = src; }
Num.prototype.toString = function () { return this.src; };
Num.prototype.toJSON = function () { return Number(this.src); };

function parseRecord(text) {
  let i = 0;
  const ws = () => { while (i < text.length && " \t\n\r".includes(text[i])) i++; };
  const fail = (what) => { throw new Error("not JSON at " + i + ": " + what); };
  function value() {
    ws();
    const c = text[i];
    if (c === "{") {
      i++; const out = Object.create(null); ws();
      if (text[i] === "}") { i++; return out; }
      for (;;) {
        ws(); if (text[i] !== '"') fail("a key");
        const k = string(); ws(); if (text[i++] !== ":") fail("a colon");
        out[k] = value(); ws();
        if (text[i] === ",") { i++; continue; }
        if (text[i] === "}") { i++; return out; }
        fail("a comma or the end of an object");
      }
    }
    if (c === "[") {
      i++; const out = []; ws();
      if (text[i] === "]") { i++; return out; }
      for (;;) {
        out.push(value()); ws();
        if (text[i] === ",") { i++; continue; }
        if (text[i] === "]") { i++; return out; }
        fail("a comma or the end of a list");
      }
    }
    if (c === '"') return string();
    if (text.startsWith("true", i)) { i += 4; return true; }
    if (text.startsWith("false", i)) { i += 5; return false; }
    if (text.startsWith("null", i)) { i += 4; return null; }
    const m = /^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?|^-?Infinity|^NaN/.exec(text.slice(i, i + 400));
    if (!m) fail("a value");
    i += m[0].length;
    return /^-?[0-9]{1,15}$/.test(m[0]) && m[0] !== "-0" ? Number(m[0]) : new Num(m[0]);
  }
  function string() {
    let j = i + 1;
    for (;;) {
      if (j >= text.length) fail("an open string");
      if (text[j] === "\\") { j += 2; continue; }
      if (text[j] === '"') break;
      j++;
    }
    const out = JSON.parse(text.slice(i, j + 1));
    i = j + 1;
    return out;
  }
  const out = value(); ws();
  if (i !== text.length) fail("text after the record");
  return out;
}

// ---- Python's json.dumps(sort_keys=True), byte for byte: `spaced` is its default separators ----
function byCodePoint(a, b) {
  const x = Array.from(a), y = Array.from(b);
  for (let k = 0; k < x.length && k < y.length; k++) {
    const d = x[k].codePointAt(0) - y[k].codePointAt(0);
    if (d) return d;
  }
  return x.length - y.length;
}
function quote(s) {
  return JSON.stringify(s).replace(/[\u007f-￿]/g, (c) => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0"));
}
function canonical(v, spaced) {
  const comma = spaced ? ", " : ",", colon = spaced ? ": " : ":";
  if (v === null || v === undefined) return "null";
  if (v === true) return "true";
  if (v === false) return "false";
  if (v instanceof Num) return v.src;
  if (typeof v === "number") return String(v);
  if (typeof v === "string") return quote(v);
  if (Array.isArray(v)) return "[" + v.map((x) => canonical(x, spaced)).join(comma) + "]";
  return "{" + Object.keys(v).sort(byCodePoint).map((k) => quote(k) + colon + canonical(v[k], spaced)).join(comma) + "}";
}

// ---- bytes and hashes ----
const utf8 = (s) => new TextEncoder().encode(s);
const hex = (b) => Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
function unhex(s) {
  if (typeof s !== "string" || s.length % 2 || /[^0-9a-fA-F]/.test(s)) return null;
  const out = new Uint8Array(s.length / 2);
  for (let k = 0; k < out.length; k++) out[k] = parseInt(s.substr(2 * k, 2), 16);
  return out;
}
function fromBase64(s) {
  if (typeof s !== "string" || /[^A-Za-z0-9_=-]/.test(s)) return null;
  try {
    const bin = atob(s.replace(/-/g, "+").replace(/_/g, "/").replace(/=+$/, ""));
    return Uint8Array.from(bin, (c) => c.charCodeAt(0));
  } catch (e) { return null; }
}
function joined(...parts) {
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let at = 0;
  for (const p of parts) { out.set(p, at); at += p.length; }
  return out;
}
async function digest(name, bytes) { return new Uint8Array(await crypto.subtle.digest(name, bytes)); }
const sha256hex = async (bytes) => hex(await digest("SHA-256", bytes));

// ---- Ed25519 verification (RFC 8032), whole numbers only: public data, so no secret to keep from a clock ----
const P = (1n << 255n) - 19n;
const L = (1n << 252n) + 27742317777372353535851937790883648493n;
const mod = (a) => { const r = a % P; return r < 0n ? r + P : r; };
function power(b, e) { let r = 1n; b = mod(b); while (e > 0n) { if (e & 1n) r = mod(r * b); b = mod(b * b); e >>= 1n; } return r; }
const inverse = (a) => power(a, P - 2n);
const D = mod(-121665n * inverse(121666n));
const ROOT_M1 = power(2n, (P - 1n) / 4n);
const little = (b) => { let n = 0n; for (let k = b.length - 1; k >= 0; k--) n = (n << 8n) | BigInt(b[k]); return n; };
function point(bytes) {            // a compressed point -> [X, Y, Z, T], or null when it is none
  if (!bytes || bytes.length !== 32) return null;
  let y = little(bytes);
  const sign = y >> 255n;
  y &= (1n << 255n) - 1n;
  if (y >= P) return null;
  const y2 = mod(y * y), u = mod(y2 - 1n), v = mod(D * y2 + 1n);
  let x = power(mod(u * inverse(v)), (P + 3n) / 8n);
  if (mod(v * x * x) !== u) x = mod(x * ROOT_M1);
  if (mod(v * x * x) !== u) return null;
  if (x === 0n && sign === 1n) return null;
  if ((x & 1n) !== sign) x = P - x;
  return [x, y, 1n, mod(x * y)];
}
function add(p, q) {
  const a = mod((p[1] - p[0]) * (q[1] - q[0])), b = mod((p[1] + p[0]) * (q[1] + q[0]));
  const c = mod(2n * D * p[3] * q[3]), d = mod(2n * p[2] * q[2]);
  const e = b - a, f = d - c, g = d + c, h = b + a;
  return [mod(e * f), mod(g * h), mod(f * g), mod(e * h)];
}
function times(n, p) { let r = [0n, 1n, 1n, 0n]; while (n > 0n) { if (n & 1n) r = add(r, p); p = add(p, p); n >>= 1n; } return r; }
function packed(p) {
  const zi = inverse(p[2]), x = mod(p[0] * zi);
  let y = mod(p[1] * zi) | ((x & 1n) << 255n);
  const out = new Uint8Array(32);
  for (let k = 0; k < 32; k++) { out[k] = Number(y & 255n); y >>= 8n; }
  return out;
}
const BASE = point(unhex("5866666666666666666666666666666666666666666666666666666666666666"));
async function ed25519(message, signature, key) {
  if (!signature || signature.length !== 64 || !key || key.length !== 32) return false;
  const a = point(key), r = signature.slice(0, 32), s = little(signature.slice(32));
  if (!a || s >= L) return false;
  const k = little(await digest("SHA-512", joined(r, key, message))) % L;
  const neg = [mod(-a[0]), a[1], a[2], mod(-a[3])];
  return hex(packed(add(times(s, BASE), times(k, neg)))) === hex(r);
}

// ---- the record's checks ----
const OK = "ok", FAIL = "fail", UNCHECKED = "unchecked";
const TABLE = "table";          // the sender of a table act (a leave, a round proof, a confirmation): not a move
const isMove = (e) => e && !e.genesis && e.side !== true && e.sender !== TABLE && "step_number" in e;

function signedMove(e, sessionId) {       // wire.signed_action_payload
  const say = e.say || "";
  const out = {stable_id: e.stable_id || "", action_type: e.action || "", payload: e.payload === undefined ? {} : e.payload,
               peer_text_rationale: e.rationale || "", session_id: sessionId, step_number: e.step_number};
  if (say) out.say = say;
  if (e.model_commit) out.model_commit = e.model_commit;
  if (say && e.say_tags && e.say_tags.length) out.say_tags = e.say_tags;
  return out;
}

async function emporiaCheck(recordText) {
  const findings = [];
  const note = (check, status, detail) => findings.push({check, status, detail});
  const sha256 = await sha256hex(utf8(recordText));
  let line;
  try { line = parseRecord(recordText); } catch (e) {
    note("format", FAIL, "the record in this file cannot be read (" + e.message + ")");
    return {record: null, sha256, findings, moves: [], not_here: []};
  }
  if (!line || line.format !== "emporia:game-export:v1" || !Array.isArray(line.seats) || !Array.isArray(line.moves)) {
    note("format", FAIL, "the record in this file is not an emporia:game-export:v1 line");
    return {record: line, sha256, findings, moves: [], not_here: []};
  }
  const sid = String(line.session_id || "");
  const notHere = [];

  // the log's hash chain (session_audit.verify_chain_entries)
  let prev = "GENESIS", broken = "", blocks = 0;
  for (const e of line.moves) {
    if (!e || e.side === true) continue;
    if (e.genesis) { prev = "GENESIS"; continue; }
    const frame = prev + ":" + (e.sender || "") + ":" + (e.action || "") + ":"
      + canonical(e.payload === undefined ? {} : e.payload, true) + ":" + (e.signature || "");
    if (await sha256hex(utf8(frame)) !== e.block_hash) { broken = "entry " + blocks + " does not hash to its block"; break; }
    prev = e.block_hash; blocks++;
  }
  note("log_chain", broken ? FAIL : OK, broken || "the log's hash chain holds (" + blocks + " entries)");

  // each seat's key: its stable id is the hash of its first key
  const keys = Object.create(null), rotated = Object.create(null);
  for (const s of line.seats) {
    const name = String(s.agent_id || ""), key = unhex(String(s.public_key_hex || ""));
    if (Array.isArray(s.key_log) && s.key_log.length) {
      rotated[name] = true;
      note("seat_key", UNCHECKED, name + " has changed keys: this page does not read a key log");
      continue;
    }
    if (!key || key.length !== 32) { note("seat_key", UNCHECKED, name + ": the record carries no key for this seat"); continue; }
    const stable = await sha256hex(joined(utf8("emporia:agent:v2:"), key));
    if (stable !== s.stable_id) { note("seat_key", FAIL, name + ": the key does not hash to its stable id"); continue; }
    keys[name] = key;
    note("seat_key", OK, name + ": the key hashes to its stable id");
  }
  const byStable = Object.create(null);
  for (const s of line.seats) byStable[String(s.stable_id || "")] = String(s.agent_id || "");

  // each move's signature (beacon_game.move_signed)
  const moves = [];
  let tableActs = 0;
  for (const e of line.moves) {
    if (!e || e.genesis) continue;
    if (!isMove(e)) { tableActs++; continue; }
    const who = keys[e.sender] || rotated[e.sender] ? e.sender : (byStable[String(e.stable_id || "")] || e.sender || "");
    const row = {step: e.step_number, by: who, action: e.action || "", payload: e.payload, rationale: e.rationale || "",
                 say: e.say || "", timestamp: e.timestamp, signature: UNCHECKED};
    moves.push(row);
    if (!("rationale" in e)) { note("move_signature", UNCHECKED, "step " + e.step_number + ": logged without the reason its signature covers"); continue; }
    if (!keys[who]) { note("move_signature", UNCHECKED, "step " + e.step_number + " (" + who + "): no key checked here for this player"); continue; }
    const good = await ed25519(utf8(canonical(signedMove(e, sid), false)), fromBase64(e.signature), keys[who]);
    row.signature = good ? OK : FAIL;
    note("move_signature", good ? OK : FAIL, "step " + e.step_number + " (" + who + " " + row.action + "): "
      + (good ? "signed by its player" : "the signature does not match what is logged"));
  }
  if (tableActs) notHere.push({check: "table_acts", why: tableActs + " table act(s) (a leave, a round proof, a confirmation) are not read by this page"});

  // a game that draws: the signed commitments, and that each revealed secret hashes to its commitment
  const rand = line.rand;
  if (rand && rand.commits) {
    for (const name of Object.keys(rand.commits).sort(byCodePoint)) {
      const c = rand.commits[name] || {};
      if (keys[name]) {
        const signed = {type: "emporia:rand-commit:v1", session_id: sid, stable_id: c.stable_id, seat: c.seat,
                        hash: c.hash, beacon_round: c.beacon_round, at: c.at};
        const good = await ed25519(utf8(canonical(signed, false)), fromBase64(c.signature), keys[name]);
        note("commit_signature", good ? OK : FAIL, name + ": the commitment is " + (good ? "" : "NOT ") + "signed by its player");
      } else note("commit_signature", UNCHECKED, name + ": no key checked here for this player");
      const r = (rand.reveals || {})[name];
      if (!r) { note("reveal_hash", UNCHECKED, name + ": no revealed secret in the record"); continue; }
      const s = unhex(String(r.s || "")), nonce = unhex(String(r.nonce || ""));
      const good = !!s && !!nonce && await sha256hex(joined(s, nonce)) === c.hash;
      note("reveal_hash", good ? OK : FAIL, name + ": the revealed secret " + (good ? "hashes" : "does NOT hash") + " to the commitment");
    }
    if (rand.beacon_sig || rand.beacons) notHere.push({check: "beacon_bls", why: "the drand round's BLS signature needs a pairing library this file does not carry"});
    notHere.push({check: "rand", why: "the dice, signals or values are not recomputed from the secrets and the round in this page"});
  }

  // the relay's signed referee result (game_export.referee_body / referee_bytes)
  const ref = line.referee || {}, result = line.result || {};
  const body = {session_id: sid, module: String(line.module), winner: result.winner === undefined ? null : result.winner,
                outcome_type: result.outcome_type === undefined ? null : result.outcome_type,
                termination: result.termination === undefined ? null : result.termination,
                result_sha256: await sha256hex(utf8(canonical(result, false)))};
  if (!ref.body || !ref.signature || !ref.relay_public_key) note("referee", FAIL, "no signed referee result");
  else if (canonical(ref.body, false) !== canonical(body, false)) note("referee", FAIL, "the signed referee result is not about this result");
  else if (!await ed25519(joined(utf8("emporia-referee-result:v1:"), utf8(canonical(body, false))), unhex(ref.signature), unhex(ref.relay_public_key)))
    note("referee", FAIL, "the referee signature does not verify");
  else note("referee", OK, "the relay signed this result (under the key the record carries: compare it with the relay's own)");

  notHere.push({check: "result", why: "the game's rules are not in this file, so the result is not recomputed from the moves here"});
  notHere.push({check: "join_signature", why: "the players' signed entries, and the settings they agreed to, are not read by this page"});
  notHere.push({check: "times", why: "when each move was sent: the times in a record are the relay's clock"});
  return {record: line, sha256, findings, moves, not_here: notHere};
}

if (typeof module !== "undefined" && module.exports) module.exports = {emporiaCheck, parseRecord, canonical, ed25519};
