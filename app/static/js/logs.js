/* Logs page: refresh the live part every 5 s while the tab is visible.
   The server renders the HTML (one template for the first load and every refresh); this file only swaps it in,
   keeping the chosen tab and the run blocks you opened or closed. Without JavaScript the page still works. */
(function () {
  "use strict";
  var root = document.getElementById("logs-live");
  if (!root) return;
  var note = document.getElementById("logs-live-note");
  var tabs = document.querySelectorAll("[data-tab]");
  var active = (location.hash || "").slice(1) || "tab-activity";
  var touched = false;   // until you open/close a run block, the newest run stays open

  function show(id) {
    if (!document.getElementById(id)) id = "tab-activity";
    active = id;
    tabs.forEach(function (t) {
      var on = t.getAttribute("data-tab") === id;
      t.classList.toggle("active", on);
      t.setAttribute("aria-selected", on ? "true" : "false");
    });
    root.querySelectorAll(".tab-pane-live").forEach(function (p) { p.hidden = p.id !== id; });
  }

  tabs.forEach(function (t) {
    t.addEventListener("click", function (e) {
      e.preventDefault();
      show(t.getAttribute("data-tab"));
      history.replaceState(null, "", "#" + active);
    });
  });
  root.addEventListener("toggle", function (e) { if (e.isTrusted) touched = true; }, true);

  var busy = false;
  function refresh() {
    if (busy || document.visibilityState !== "visible") return;
    busy = true;
    var open = [];
    root.querySelectorAll("details[data-group]").forEach(function (d) { if (d.open) open.push(d.getAttribute("data-group")); });
    var raw = root.querySelector("#tab-raw .console");
    var rawScroll = raw ? raw.scrollTop : 0;
    fetch(root.getAttribute("data-src"), { credentials: "same-origin" })
      .then(function (r) {
        if (!r.ok || r.redirected) throw new Error("HTTP " + r.status);  // signed out: login page
        return r.text();
      })
      .then(function (html) {
        root.innerHTML = html;
        if (touched) {
          root.querySelectorAll("details[data-group]").forEach(function (d) {
            d.open = open.indexOf(d.getAttribute("data-group")) !== -1;
          });
        }
        var rawNow = root.querySelector("#tab-raw .console");
        if (rawNow) rawNow.scrollTop = rawScroll;
        show(active);
        if (note) note.hidden = true;
      })
      .catch(function () { if (note) note.hidden = false; })
      .then(function () { busy = false; });
  }

  show(active);
  setInterval(refresh, 5000);
  document.addEventListener("visibilitychange", function () { if (document.visibilityState === "visible") refresh(); });
})();
