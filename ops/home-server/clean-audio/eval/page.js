// Keyboard shortcuts, and protection against a double tap that would answer the next question too.
"use strict";
(function () {
  const opened = Date.now();
  document.addEventListener("submit", function (event) {
    if (Date.now() - opened < 350 || document.body.dataset.sent) {
      event.preventDefault();
      return;
    }
    document.body.dataset.sent = "1";
    // After this event, or the pressed button's own value wouldn't be sent.
    setTimeout(function () {
      document.querySelectorAll("button").forEach(function (b) { b.disabled = true; });
    }, 0);
  });
  window.addEventListener("pageshow", function (event) {
    if (event.persisted) { location.reload(); }  // the back button must show what was saved
  });
  document.addEventListener("keydown", function (event) {
    if (event.ctrlKey || event.metaKey || event.altKey || event.repeat) { return; }
    if (/^(TEXTAREA|SELECT)$/.test(event.target.tagName) ||
        (event.target.tagName === "INPUT" && event.target.type !== "checkbox")) { return; }
    const key = event.key.toLowerCase();
    const wanted = Array.from(document.querySelectorAll("[data-key]")).find(function (el) {
      return el.dataset.key.toLowerCase() === key;
    });
    if (wanted) {
      event.preventDefault();
      wanted.click();
    }
  });
})();
