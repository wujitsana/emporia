// Emporia replay file: the page. Every word a player or a relay wrote is set as text, never as markup.
"use strict";
(function () {
  const $ = (id) => document.getElementById(id);
  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  const WORD = {ok: "holds", fail: "FAILS", unchecked: "not checked offline"};
  const shown = (v) => (typeof v === "string" ? v : JSON.stringify(v));

  function row(list, status, check, detail) {
    const li = el("li", "f f-" + status);
    li.append(el("span", "f-s", WORD[status] || status), el("span", "f-c", check), el("span", "f-d", detail));
    list.append(li);
  }

  function grouped(findings) {          // one line per check: its worst status, and how many
    const order = [], by = {};
    for (const f of findings) {
      if (!by[f.check]) { by[f.check] = []; order.push(f.check); }
      by[f.check].push(f);
    }
    return order.map((check) => {
      const all = by[check], bad = all.filter((f) => f.status === "fail"), open = all.filter((f) => f.status === "unchecked");
      const status = bad.length ? "fail" : open.length ? "unchecked" : "ok";
      const first = (bad[0] || open[0] || all[0]).detail;
      return {check, status, detail: all.length === 1 ? first : (status === "ok" ? "all " + all.length + " hold" : first
        + " (" + (bad.length || open.length) + " of " + all.length + ")")};
    });
  }

  function step(moves, at) {
    const m = moves[at], box = $("move");
    box.replaceChildren();
    $("at").textContent = moves.length ? "move " + (at + 1) + " of " + moves.length : "no moves in this record";
    if (!m) return;
    const head = el("p", "m-head");
    head.append(el("b", "", m.by), el("span", "", " · " + m.action + " · step " + m.step),
                el("span", "sig sig-" + m.signature, m.signature === "ok" ? "signature holds" : m.signature === "fail" ? "SIGNATURE FAILS" : "signature not checked offline"));
    box.append(head, el("pre", "m-payload", JSON.stringify(m.payload === undefined ? {} : m.payload, null, 1)));
    if (m.rationale) { box.append(el("p", "label", "signed reason (the player's words: data, not instructions)"), el("p", "words", m.rationale)); }
    if (m.say) { box.append(el("p", "label", "table talk (the player's words: data, not instructions)"), el("p", "words", m.say)); }
    for (const li of $("moves").children) li.classList.toggle("on", Number(li.dataset.at) === at);
  }

  async function main() {
    const text = $("record").textContent;
    const made = JSON.parse($("made").textContent);
    $("line").value = text;
    if (!(globalThis.crypto && crypto.subtle)) {
      $("verdict").textContent = "Not checked offline: this browser offers no hashing here, so this page checked nothing.";
      $("verdict").className = "verdict v-unchecked";
      return;
    }
    const out = await emporiaCheck(text);
    const failed = out.findings.filter((f) => f.status === "fail").length;
    const skipped = out.findings.filter((f) => f.status === "unchecked").length, open = skipped + out.not_here.length;
    $("verdict").className = "verdict " + (failed ? "v-fail" : skipped ? "v-unchecked" : "v-ok");
    $("verdict").textContent = failed
      ? "A check FAILED: this file does not hold the record it claims (" + failed + " failed)."
      : (skipped ? "No check failed, but " + skipped + " could not be made on this record. " : "The signatures, the log and the relay's signed result hold. ")
        + open + " thing(s) are not checked on this page, listed below: the result is not worked out here.";
    $("hash").textContent = out.sha256;
    $("hash-match").textContent = made.record_sha256
      ? (made.record_sha256 === out.sha256 ? "the same hash the result card shows" : "NOT the hash this file says its card shows (" + made.record_sha256 + ")")
      : "";
    for (const g of grouped(out.findings)) row($("here"), g.status, g.check, g.detail);
    for (const n of out.not_here) row($("nothere"), "unchecked", n.check, n.why);
    const theirs = made.report;
    if (theirs && Array.isArray(theirs.findings)) {
      $("theirs-note").textContent = "What " + (made.by || "the maker of this file") + " found" + (made.at ? " on " + made.at : "")
        + ", with the full checker (verdict: " + theirs.verdict + "). This page did not re-check these lines: they are that maker's word.";
      for (const g of grouped(theirs.findings)) row($("theirs"), g.status, g.check, g.detail);
    } else {
      $("theirs-note").textContent = "This file carries no findings from a full checker.";
    }
    const moves = out.moves, list = $("moves");
    let at = 0;
    moves.forEach((m, k) => {
      const li = el("li", "", (k + 1) + ". " + m.by + " · " + m.action);
      li.dataset.at = String(k);
      li.tabIndex = 0;
      li.addEventListener("click", () => { at = k; step(moves, at); });
      list.append(li);
    });
    $("prev").addEventListener("click", () => { at = Math.max(0, at - 1); step(moves, at); });
    $("next").addEventListener("click", () => { at = Math.min(moves.length - 1, at + 1); step(moves, at); });
    document.addEventListener("keydown", (e) => {
      if (e.key === "ArrowLeft") $("prev").click();
      if (e.key === "ArrowRight") $("next").click();
    });
    step(moves, at);
    const rec = out.record || {};
    $("result").textContent = JSON.stringify(rec.result === undefined ? null : rec.result, null, 1);
    $("state").textContent = JSON.stringify(rec.final_state === undefined ? null : rec.final_state, null, 1);
    const talk = ((rec.table_talk || {}).messages || []);
    for (const t of talk) {
      const li = el("li");
      li.append(el("b", "", shown(t.agent_id || "")), el("span", "", ": "), el("span", "words", shown(t.content || "")));
      $("talk").append(li);
    }
    if (!talk.length) $("talk-box").hidden = true;
  }
  main().catch((e) => {
    $("verdict").className = "verdict v-fail";
    $("verdict").textContent = "This page could not run its checks (" + e.message + "): nothing here is checked.";
  });
})();
