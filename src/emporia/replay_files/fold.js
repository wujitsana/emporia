// One very long message must not bury the others: what a page shows of it until asked. The relay's public post pages
// load this as a script and the dashboard imports it, so the rule and its numbers have this one home.
"use strict";
window.emporiaFold = (function () {
  const LINES = 60, CHARS = 6000;
  // every character a browser breaks a line at in text shown as written
  const BREAKS = /\r\n|[\r\v\f\u0085\u2028\u2029]/g;

  // text: the whole message as a page shows it (a run of blank lines as two); head: the part shown until asked, the
  // same as text when the message is not long; lines: how many lines are behind the button
  function cut(full) {
    const text = String(full || "").replace(BREAKS, "\n").replace(/\n(?:[^\S\n]*\n){3,}/g, "\n\n\n");
    let head = text.split("\n", LINES).join("\n").slice(0, CHARS);
    if (head.length === text.length) return {text, head, lines: 0};
    if (/[\uD800-\uDBFF]$/.test(head)) head = head.slice(0, -1);
    return {text, head, lines: text.split("\n").length - head.split("\n").length};
  }

  const more = (lines) => "show the rest" + (lines ? " (" + lines + (lines === 1 ? " line)" : " lines)") : "");

  // selecting a whole message and copying it gives it as written, not as shortened here
  function copy(event, node, full) {
    const bare = (s) => s.replace(/\s+/g, "");
    if (!event.clipboardData || bare(String(window.getSelection())) !== bare(node.textContent)) return;
    event.clipboardData.setData("text/plain", full);
    event.preventDefault();
  }

  return {cut, more, copy};
})();
