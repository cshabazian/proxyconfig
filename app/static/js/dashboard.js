// Confirmation dialog for destructive / outward-facing actions (no inline JS: CSP).
(function () {
  "use strict";
  const dialog = document.getElementById("confirm-dialog");
  document.querySelectorAll("[data-confirm]").forEach(function (btn) {
    const form = btn.closest("form");
    form.addEventListener("submit", function (ev) {
      if (form.dataset.confirmed === "1" || !dialog || typeof dialog.showModal !== "function") {
        if (!dialog && !window.confirm(btn.dataset.confirm)) ev.preventDefault();
        return;
      }
      ev.preventDefault();
      document.getElementById("confirm-text").textContent = btn.dataset.confirm;
      const ok = document.getElementById("confirm-ok");
      ok.textContent = btn.dataset.confirmOk || "OK";
      ok.className = "btn " + (btn.dataset.confirmDanger ? "btn-danger" : "btn-primary");
      dialog.returnValue = "";
      dialog.showModal();
      dialog.addEventListener("close", function onClose() {
        dialog.removeEventListener("close", onClose);
        if (dialog.returnValue === "ok") {
          form.dataset.confirmed = "1";
          btn.disabled = true;
          if (btn.dataset.busy) btn.textContent = btn.dataset.busy;
          form.submit();
        }
      });
    });
  });
})();
