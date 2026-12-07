// Template form: Tab / Shift+Tab indent in the template textarea (no inline JS: CSP).
(function () {
  "use strict";
  const ta = document.getElementById("text");
  if (!ta) return;

  function insert(text) {
    if (!document.execCommand || !document.execCommand("insertText", false, text)) {
      ta.setRangeText(text, ta.selectionStart, ta.selectionEnd, "end");
    }
  }

  ta.addEventListener("keydown", function (ev) {
    if (ta.readOnly || ev.key !== "Tab" || ev.ctrlKey || ev.altKey || ev.metaKey) return;
    ev.preventDefault();
    if (ev.shiftKey) {
      const start = ta.value.lastIndexOf("\n", ta.selectionStart - 1) + 1;
      const m = ta.value.slice(start).match(/^ {1,4}|^\t/);
      if (m) {
        ta.setSelectionRange(start, start + m[0].length);
        insert("");
      }
    } else {
      insert("    ");
    }
  });
})();
