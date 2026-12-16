// Emporia replay page: draws the game's board from the data block beside it (the bundle boards.js, served by the relay).
"use strict";
(function () {
  const box = document.getElementById("board");
  const data = document.getElementById("board-data");
  if (!box || !data) return;
  try {
    if (!globalThis.EmporiaBoards) throw new Error("the board bundle did not load");
    globalThis.EmporiaBoards.mount(box, JSON.parse(data.textContent));
  } catch (e) {
    const p = document.createElement("p");
    p.className = "note";
    p.textContent = "The board could not be drawn here (" + e.message + "); the move list below still shows the game.";
    box.append(p);
  }
})();
