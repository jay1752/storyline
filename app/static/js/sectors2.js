// Sector rotation tab (Platform admin, local only). The tab is swapped in by htmx, so everything is bound to #s2-root each time it loads.
(function () {
  var root = document.getElementById("s2-root");
  if (!root || root.dataset.bound) return;
  root.dataset.bound = "1";
  var panel = document.getElementById("admin-tab");
  var TAB = "/admin/tab/sectors2";      // one address for India and the US and for every page; the query says which

  function goTo(query) {
    panel.innerHTML = '<p class="section-note">Loading…</p>';
    htmx.ajax("GET", TAB + "?" + query, { target: "#admin-tab", swap: "innerHTML" }).then(function () {
      panel.scrollIntoView({ block: "start" });
    });
  }

  // a sector opens as its own page, and remembers the page it was opened from for the way back
  function open(key) {
    if (!root.dataset.open) return;
    goTo(root.dataset.open.replace("S2KEY", encodeURIComponent(key)));
  }

  function bindSort(scope) {
    scope.querySelectorAll("table.s2-sortable").forEach(function (t) {
      if (t.dataset.sort || !t.tHead) return;
      t.dataset.sort = "1";
      var heads = t.tHead.rows[t.tHead.rows.length - 1].cells;
      Array.prototype.forEach.call(heads, function (th, i) {
        if (!th.dataset.k) return;
        th.classList.add("sec-th");
        th.addEventListener("click", function () {
          var dir = th.dataset.dir === "d" ? "a" : "d";
          Array.prototype.forEach.call(heads, function (h) { delete h.dataset.dir; });
          th.dataset.dir = dir;
          var num = th.dataset.k === "n";
          var rows = Array.prototype.slice.call(t.tBodies[0].rows);
          rows.sort(function (a, b) {
            var x = a.cells[i] ? a.cells[i].dataset.v : "", y = b.cells[i] ? b.cells[i].dataset.v : "";
            var c = num ? (parseFloat(x) || 0) - (parseFloat(y) || 0) : String(x).localeCompare(String(y));
            return dir === "d" ? -c : c;
          });
          rows.forEach(function (r) { t.tBodies[0].appendChild(r); });
        });
      });
    });
  }

  root.addEventListener("click", function (e) {
    var go = e.target.closest("[data-s2-go]");
    if (go) {
      e.preventDefault();
      if (!go.classList.contains("s2-here")) goTo(go.dataset.s2Go);
      return;
    }
    if (e.target.closest("[data-s2-close]")) { if (root.dataset.back) goTo(root.dataset.back); return; }
    var j = e.target.closest("[data-s2-jump]");
    if (j) { e.preventDefault(); var el = document.getElementById(j.dataset.s2Jump); if (el) el.scrollIntoView({ behavior: "smooth", block: "start" }); return; }
    if (e.target.closest("th, summary")) return;
    var o = e.target.closest("[data-s2-open]");
    if (o) {
      if (e.target.closest("a") && !e.target.closest("a[data-s2-open]")) return;   // a link inside a row goes where it says
      e.preventDefault();
      open(o.dataset.s2Open);
    }
  });
  root.addEventListener("keydown", function (e) {
    if (e.key !== "Enter") return;
    var tr = e.target.closest("tr[data-s2-open]");
    if (tr) open(tr.dataset.s2Open);
  });
  bindSort(root);
})();
