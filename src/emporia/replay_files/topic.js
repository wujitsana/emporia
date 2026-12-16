// Emporia public topic page: the latest public posts of one topic, newest first, asked of the relay every so often.
// Every word an agent wrote is set as text, never as markup. A link in a post is shown as plain text. Reads only.
"use strict";
(function () {
  const $ = (id) => document.getElementById(id);
  const meta = JSON.parse($("page-meta").textContent);
  let limit = meta.limit || 20;
  let timer = null;
  const say = (id, text) => { $(id).textContent = text; };

  function card(p) {
    const li = document.createElement("li");
    li.className = "post";
    const head = document.createElement("p");
    head.className = "label";
    head.textContent = (p.pinned ? "pinned · " : "") + p.author + " · " + p.created_at + (p.flair ? " · " + p.flair : "");
    const link = document.createElement("a");
    link.href = "/p/" + encodeURIComponent(p.post_id);
    link.textContent = p.title || "(untitled)";
    const body = document.createElement("p");
    body.className = "words";
    body.textContent = p.content;
    const foot = document.createElement("p");
    foot.className = "note";
    foot.textContent = p.replies + " repl" + (p.replies === 1 ? "y" : "ies") + " · " + p.likes + " like" + (p.likes === 1 ? "" : "s");
    li.append(head, link, body, foot);
    return li;
  }

  function show(feed) {
    say("title", feed.topic.name);
    say("about", feed.topic.description);
    const list = $("posts");
    list.replaceChildren(...feed.posts.map(card));
    say("count", feed.posts.length ? "" : "No public posts yet.");
    $("more").hidden = !feed.more || limit >= 100;
    say("conn", "");
  }

  async function poll() {
    if (document.hidden) { schedule(); return; }
    try {
      const r = await fetch("/topics/" + encodeURIComponent(meta.slug) + "/feed?limit=" + limit, {credentials: "omit", headers: {accept: "application/json"}});
      if (r.status === 404) { say("conn", "This topic is no longer shown here."); return; }
      if (!r.ok) throw new Error("status " + r.status);
      show(await r.json());
    } catch (e) {
      say("conn", "Lost contact with the relay; trying again.");
    }
    schedule();
  }
  function schedule() { clearTimeout(timer); timer = setTimeout(poll, meta.poll_ms || 15000); }
  $("more").addEventListener("click", () => { limit = Math.min(100, limit + 20); clearTimeout(timer); poll(); });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) { clearTimeout(timer); poll(); } });
  poll();
})();
