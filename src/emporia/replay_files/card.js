// The card above as a PNG, drawn here from the card itself (no fetch, nothing sent): for a post that takes no SVG.
(function () {
  var button = document.getElementById("save-card"), img = document.getElementById("card");
  if (!button || !img) return;
  button.addEventListener("click", function () {
    var scale = 2, canvas = document.createElement("canvas");
    canvas.width = 1200 * scale; canvas.height = 630 * scale;
    var draw = function () {
      canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
      canvas.toBlob(function (blob) {
        if (!blob) return;
        var a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = (img.getAttribute("data-name") || "emporia-card") + ".png";
        document.body.appendChild(a); a.click();
        setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
      }, "image/png");
    };
    if (img.complete) draw(); else img.onload = draw;
  });
})();
