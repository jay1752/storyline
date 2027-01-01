// Sector rotation tab (Platform admin, local only). The tab is swapped in by htmx, so everything is bound to #s2-root each time it loads.
(function () {
  var root = document.getElementById("s2-root");
  if (!root || root.dataset.bound) return;
  root.dataset.bound = "1";
  var panel = document.getElementById("admin-tab");
  var TAB = root.dataset.tab || "/admin/tab/sectors2", DETAIL = root.dataset.detail || "/admin/sectors2/";

  function mark(key) {
    root.querySelectorAll("[data-s2-open].on").forEach(function (x) { x.classList.remove("on"); });
    if (key) root.querySelectorAll('[data-s2-open="' + key + '"]').forEach(function (x) { x.classList.add("on"); });
  }

  function open(key) {
    var box = document.getElementById("s2-detail");
    if (!box) return;
    mark(key);
    box.innerHTML = '<p class="section-note">Loading…</p>';
    htmx.ajax("GET", DETAIL + encodeURIComponent(key), { target: "#s2-detail", swap: "innerHTML" }).then(function () {
      bindSort(box);
      box.scrollIntoView({ behavior: "smooth", block: "start" });
    });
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
      panel.innerHTML = '<p class="section-note">Loading…</p>';
      htmx.ajax("GET", TAB + "?" + go.dataset.s2Go, { target: "#admin-tab", swap: "innerHTML" });
      return;
    }
    if (e.target.closest("[data-s2-close]")) { document.getElementById("s2-detail").innerHTML = ""; mark(null); return; }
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
