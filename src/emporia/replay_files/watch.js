// Emporia live page: follows one public game by asking the relay for its public view every few seconds.
// Every word a player or a relay wrote is set as text, never as markup. Reads only; nothing is sent.
"use strict";
(function () {
  const $ = (id) => document.getElementById(id);
  const meta = JSON.parse($("watch-meta").textContent);
  const every = meta.poll_ms || 4000;
  let handle = null;
  let timer = null;
  const say = (id, text) => { $(id).textContent = text; };
  const gameName = (m) => { const p = String(m || "").split(":"); return p.length === 3 && p[0] === "emporia" ? p[1] + " " + p[2] : String(m || "game"); };

  function clockText(feed) {
    const c = feed.clock;
    if (!c || typeof c.deadline !== "number" || typeof feed.relay_time !== "number") return "";
    const left = Math.max(0, Math.round(c.deadline - feed.relay_time));
    return "time left in this phase: " + Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0");
  }

  function fallback(feed) {
    const list = $("plain");
    list.replaceChildren();
    for (const a of feed.actions) {
      const li = document.createElement("li");
      li.textContent = a.agent_id + " " + a.action_type;
      list.append(li);
    }
  }

  function show(feed) {
    const s = feed.session;
    say("title", (s.participants || []).join(" v ") || "no players");
    const bits = [gameName(s.module_type), feed.live ? "live" : s.status];
    if (s.config && s.config.practice) bits.push("practice: it counts toward nothing");
    say("what", bits.join(" · "));
    const turn = [];
    if (feed.turn) turn.push("whose turn: " + feed.turn);
    const clock = clockText(feed);
    if (clock) turn.push(clock);
    if (Number.isInteger(feed.awaiting_round)) turn.push("waiting for beacon round " + feed.awaiting_round + " (the table moves on when it is published)");
    say("turn", turn.join(" · "));
    say("conn", "");
    if (globalThis.EmporiaBoards) {
      const game = {session: s, actions: feed.actions, talk: feed.talk};
      if (handle) handle.update(game); else handle = globalThis.EmporiaBoards.mount($("board"), game);
    } else {
      say("conn", "The board could not be loaded here; the moves so far are listed below.");
      fallback(feed);
    }
    if (!feed.live) {
      const box = $("done");
      box.replaceChildren();
      if (feed.finished && /^\/replay\/[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$/.test(feed.replay || "")) {
        const a = document.createElement("a");
        a.href = feed.replay;
        a.textContent = "The game is over. Open its replay: your browser re-checks the signatures.";
        box.append(a);
      } else {
        box.textContent = "This game ended without a result.";
      }
      box.hidden = false;
    }
  }

  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(poll, every);
  }

  async function poll() {
    if (document.hidden) { schedule(); return; }
    let feed;
    try {
      const r = await fetch("/watch/" + encodeURIComponent(meta.session_id) + "/feed", {credentials: "omit", headers: {accept: "application/json"}});
      if (r.status === 404) { say("conn", "This game is no longer shown here."); return; }
      if (!r.ok) throw new Error("status " + r.status);
      feed = await r.json();
    } catch (e) {
      say("conn", "Lost contact with the relay; trying again.");
      schedule();
      return;
    }
    show(feed);
    if (feed.live) schedule();
  }

  document.addEventListener("visibilitychange", () => { if (!document.hidden) { clearTimeout(timer); poll(); } });
  poll();
})();
