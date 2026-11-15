/* Futures tracker (Platform admin, local only): the Pull button, the Add stock search, the hover readout that follows the pointer down every chart,
   and the Run trade agents form. The charts themselves are drawn on the server. Listeners are attached to elements inside #fut-root, which is
   replaced when the list is re-rendered, so nothing is left behind on the document. */
(function () {
  var FUT = (window.FUT = window.FUT || {});

  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
  function json(url, opts) {
    return fetch(url, opts).then(function (r) {
      return r.text().then(function (t) {
        var d = {}; try { d = t ? JSON.parse(t) : {}; } catch (e) { d = { detail: t.slice(0, 200) }; }
        if (!r.ok) { var err = new Error(d.error || d.detail || ("Request failed (" + r.status + ")")); err.status = r.status; throw err; }
        return d;
      });
    });
  }
  function store(key, val) { try { if (val === undefined) return JSON.parse(localStorage.getItem(key)); localStorage.setItem(key, JSON.stringify(val)); } catch (e) { return null; } }
  var DOW = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"], MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  function fmtDay(iso) { var d = new Date(String(iso || "").slice(0, 10) + "T00:00:00"); return isNaN(d) ? String(iso || "") : DOW[d.getDay()] + " " + d.getDate() + " " + MON[d.getMonth()]; }
  function debounce(fn, ms) { var t; return function () { var a = arguments, self = this; clearTimeout(t); t = setTimeout(function () { fn.apply(self, a); }, ms); }; }

  /* ---- Pull latest ---- */
  function bindPull(root) {
    var btn = root.querySelector("#fut-pull");
    if (!btn) return;
    var msg = document.createElement("span");
    msg.className = "rule-msg"; msg.setAttribute("role", "status");
    btn.parentNode.insertBefore(msg, btn.nextSibling);
    var timer = null;

    function done(ok, text) {
      clearInterval(timer); btn.disabled = false; msg.className = "rule-msg" + (ok ? "" : " bad"); msg.textContent = text || "";
      if (ok) {
        if (root.dataset.symbol) location.reload();
        else if (window.htmx && document.getElementById("admin-tab")) htmx.ajax("GET", "/admin/tab/futures", { target: "#admin-tab", swap: "innerHTML" });
      }
    }
    function poll() {
      json("/admin/futures/pull/status").then(function (s) {
        if (s.state === "queued" || s.state === "running") { btn.disabled = true; msg.className = "rule-msg"; msg.textContent = "Pulling NSE files… " + (s.rows ? s.rows.toLocaleString() + " rows so far" : "starting"); }
        else if (s.state === "success") done(true, "Done: stored to " + (s.last_session || "the latest session") + ".");
        else if (s.state === "never") { clearInterval(timer); }
        else if (btn.dataset.started) { done(false, s.error || "The pull did not finish. See Admin → Data ingestion → Ingestion runs."); }
        else { clearInterval(timer); }
      }).catch(function () { /* keep polling; the app may be busy */ });
    }
    btn.addEventListener("click", function () {
      btn.disabled = true; msg.className = "rule-msg"; msg.textContent = "Starting…";
      json("/admin/futures/pull", { method: "POST" }).then(function () {
        btn.dataset.started = "1"; clearInterval(timer); timer = setInterval(poll, 2500); setTimeout(poll, 600);
      }).catch(function (e) {
        if (e.status === 409) { btn.dataset.started = "1"; clearInterval(timer); timer = setInterval(poll, 2500); poll(); }
        else done(false, e.message);
      });
    });
    json("/admin/futures/pull/status").then(function (s) { if (s.state === "queued" || s.state === "running") { btn.dataset.started = "1"; timer = setInterval(poll, 2500); poll(); } }).catch(function () {});
  }

  /* ---- Add stock ---- */
  function bindAdd(root) {
    var tg = root.querySelector("#fut-add-toggle"), form = root.querySelector("#fut-add"), q = root.querySelector("#fut-add-q"), ul = root.querySelector("#fut-add-list");
    if (!tg || !form) return;
    var items = [], hi = -1, seq = 0;
    tg.addEventListener("click", function () { form.hidden = !form.hidden; tg.setAttribute("aria-expanded", String(!form.hidden)); if (!form.hidden) q.focus(); });
    function close() { ul.hidden = true; ul.innerHTML = ""; items = []; hi = -1; q.setAttribute("aria-expanded", "false"); }
    function mark() { Array.prototype.forEach.call(ul.children, function (li, i) { li.setAttribute("aria-selected", i === hi ? "true" : "false"); }); }
    function render(rows) {
      items = rows; hi = -1;
      if (!rows.length) return close();
      ul.innerHTML = rows.map(function (r) { return '<li role="option" data-s="' + esc(r.symbol) + '"><b>' + esc(r.symbol) + "</b><span>" + esc(r.name) + (r.tracked ? " · tracked" : "") + "</span></li>"; }).join("");
      ul.hidden = false; q.setAttribute("aria-expanded", "true");
    }
    var search = debounce(function () {
      var n = ++seq;
      json("/admin/futures/search/stocks?q=" + encodeURIComponent(q.value.trim())).then(function (rows) { if (n === seq) render(rows); }).catch(close);
    }, 160);
    q.addEventListener("input", search);
    q.addEventListener("focus", search);
    q.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown") { e.preventDefault(); if (items.length) { hi = Math.min(items.length - 1, hi + 1); mark(); } }
      else if (e.key === "ArrowUp") { e.preventDefault(); if (items.length) { hi = Math.max(0, hi - 1); mark(); } }
      else if (e.key === "Enter" && hi >= 0) { e.preventDefault(); q.value = items[hi].symbol; close(); }
      else if (e.key === "Escape") close();
    });
    ul.addEventListener("mousedown", function (e) { var li = e.target.closest("li"); if (li) { e.preventDefault(); q.value = li.dataset.s; close(); } });
    q.addEventListener("blur", function () { setTimeout(close, 120); });
    form.addEventListener("submit", function () { q.value = q.value.trim().toUpperCase(); });
  }

  /* ---- the hover readout down every chart ---- */
  function bindCharts(root) {
    var host = root.querySelector("#fut-charts"), tipsEl = root.querySelector("#fut-tips"), tip = root.querySelector("#fut-tip");
    if (!host || !tipsEl || !tip) return;
    var tips = JSON.parse(tipsEl.textContent), dayUrl = host.dataset.dayUrl, svgs = host.querySelectorAll("svg.fut-svg"), NS = "http://www.w3.org/2000/svg";
    function idxAt(svg, e) {
      var r = svg.getBoundingClientRect(), x = (e.clientX - r.left) / r.width * (+svg.dataset.vw);
      var i = Math.floor((x - +svg.dataset.l) / +svg.dataset.slot);
      return i >= 0 && i < +svg.dataset.n ? i : -1;
    }
    function cross(svg, i) {
      var c = svg._cross;
      if (!c) { c = document.createElementNS(NS, "rect"); c.setAttribute("class", "fut-cross"); svg.appendChild(c); svg._cross = c; }
      if (i < 0) { c.style.display = "none"; return; }
      c.style.display = ""; c.setAttribute("x", +svg.dataset.l + +svg.dataset.slot * i); c.setAttribute("width", svg.dataset.slot);
      c.setAttribute("y", 0); c.setAttribute("height", svg.viewBox.baseVal.height);
    }
    function hide() { svgs.forEach(function (s) { cross(s, -1); }); tip.hidden = true; }
    svgs.forEach(function (svg) {
      svg.addEventListener("mousemove", function (e) {
        var i = idxAt(svg, e);
        if (i < 0) return hide();
        svgs.forEach(function (s) { cross(s, i); });
        var t = tips[i]; if (!t) return;
        tip.innerHTML = "<b>" + esc(t.label) + "</b>" + t.rows.map(function (r) { return "<div><span>" + esc(r[0]) + "</span><span>" + esc(r[1]) + "</span></div>"; }).join("") + '<div><span></span><span style="color:var(--muted)">click to open the day</span></div>';
        tip.hidden = false;
        var w = tip.offsetWidth, x = e.clientX + 16;
        if (x + w > window.innerWidth - 8) x = e.clientX - w - 16;
        tip.style.left = Math.max(8, x) + "px"; tip.style.top = Math.min(window.innerHeight - tip.offsetHeight - 8, Math.max(8, e.clientY - 20)) + "px";
      });
      svg.addEventListener("mouseleave", hide);
      svg.addEventListener("click", function (e) { var i = idxAt(svg, e); if (i >= 0 && tips[i]) location.href = dayUrl + tips[i].date; });
    });
  }

  /* ---- Open interest by contract: tap a contract in the legend to show or hide it ---- */
  /* The server stacks the months still open and hides an expired one. Each bar carries its contract (data-con), day (data-i) and lots (data-v); the <svg> carries the
     scale (data-hi, data-y0, data-span), so stacking the bars again here gives the same drawing the server would for the months chosen. */
  function bindOi(root) {
    var svg = root.querySelector("svg.fut-svg[data-oi]");
    if (!svg) return;
    var panel = svg.closest(".fut-panel"), btns = panel ? panel.querySelectorAll(".fut-lgt[data-con]") : [];
    if (!btns.length) return;
    var bars = svg.querySelectorAll("rect[data-con]"), hi = +svg.dataset.hi, y0 = +svg.dataset.y0, span = +svg.dataset.span;
    function Y(v) { return y0 + (hi - v) / hi * span; }
    function restack() {
      var on = {}, acc = {};
      btns.forEach(function (b) { on[b.dataset.con] = b.getAttribute("aria-pressed") === "true"; });
      bars.forEach(function (r) {      // drawn day by day, oldest contract first, so each day stacks in expiry order
        var c = r.dataset.con, i = r.dataset.i;
        r.classList.toggle("fut-off", !on[c]);
        if (!on[c]) return;
        var a = acc[i] || 0, v = +r.dataset.v, top = Y(a + v);
        r.setAttribute("y", top.toFixed(1)); r.setAttribute("height", Math.max(Y(a) - top, 0.6).toFixed(1));
        acc[i] = a + v;
      });
    }
    btns.forEach(function (b) {
      b.addEventListener("click", function () {
        var now = b.getAttribute("aria-pressed") !== "true";
        b.setAttribute("aria-pressed", now ? "true" : "false"); b.classList.toggle("off", !now);
        restack();
      });
    });
  }

  /* ---- Run trade agents ---- */
  function bindRun(root) {
    var form = root.querySelector("#fut-run-form");
    if (!form) return;
    var sym = form.dataset.symbol, svc = root.querySelector("#fut-svc"), runs = root.querySelector("#fut-runs"), msg = root.querySelector("#fut-run-msg"), btn = root.querySelector("#fut-run-btn");
    var checks = root.querySelector("#fut-an-checks"), depth = root.querySelector("#fut-depth"), prov = root.querySelector("#fut-provider"), quick = root.querySelector("#fut-quick"), deep = root.querySelector("#fut-deep");
    var opts = null, timer = null;

    function setSvc(ok, text) { svc.innerHTML = '<i class="fut-dotl ' + (ok ? "live" : "err") + '"></i>' + esc(text); }
    function fillModels() {
      var m = (opts.models[prov.value] || { quick: [], deep: [] });
      function put(sel, list, key) {
        sel.innerHTML = list.map(function (o) { return '<option value="' + esc(o.value) + '">' + esc(o.label) + "</option>"; }).join("");
        var saved = store("fut.run." + prov.value + "." + key);
        if (saved && list.some(function (o) { return o.value === saved; })) sel.value = saved;
      }
      put(quick, m.quick, "quick"); put(deep, m.deep, "deep");
    }
    function loadOptions() {
      json("/admin/agents/options").then(function (o) {
        opts = o;
        setSvc(true, "TradingAgents service connected");
        var saved = store("fut.run.analysts");
        checks.innerHTML = o.analysts.map(function (a) { return '<label><input type="checkbox" value="' + esc(a.key) + '"' + (!saved || saved.indexOf(a.key) >= 0 ? " checked" : "") + "> " + esc(a.label) + "</label>"; }).join("");
        prov.innerHTML = o.providers.map(function (p) { return '<option value="' + esc(p) + '">' + esc(p) + "</option>"; }).join("");
        var sp = store("fut.run.provider"); if (sp && o.providers.indexOf(sp) >= 0) prov.value = sp;
        var sd = store("fut.run.depth"); if (sd) depth.value = sd;
        fillModels(); btn.disabled = false;
      }).catch(function (e) { setSvc(false, e.message); btn.disabled = true; checks.innerHTML = '<span class="fut-mut">Not available while the service is not connected. You can still copy the command below.</span>'; });
    }
    prov.addEventListener("change", fillModels);

    function renderRuns(list) {
      if (!list.length) return;
      var r = list[0], running = r.status === "running";
      runs.innerHTML = '<div class="fut-lat"><span class="fut-fl">Latest run · ' + esc(fmtDay(r.trade_date || r.started_at)) + '</span><div class="fut-rate">' +
        esc(r.rating || (running ? "running…" : r.status || "started")) + ' <span class="badge neutral">' + (r.source === "fno-4agent" ? "Claude session" : "service") + "</span></div>" +
        (running ? '<p class="fut-p">Running on the TradingAgents service. Progress is in <a href="/admin?tab=agents">the Trading agents tab</a>; the rating appears here when it finishes.</p>' : "") + "</div>";
    }
    function refresh() {
      json("/admin/futures/" + encodeURIComponent(sym) + "/runs").then(function (d) {
        renderRuns(d.runs);
        var running = d.runs.some(function (r) { return r.status === "running"; });
        if (running && !timer) timer = setInterval(refresh, 8000);
        if (!running && timer) { clearInterval(timer); timer = null; }
      }).catch(function () {});
    }
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var an = Array.prototype.filter.call(checks.querySelectorAll("input"), function (i) { return i.checked; }).map(function (i) { return i.value; });
      if (!an.length) { msg.className = "rule-msg bad"; msg.textContent = "Pick at least one analyst."; return; }
      store("fut.run.analysts", an); store("fut.run.provider", prov.value); store("fut.run.depth", depth.value);
      store("fut.run." + prov.value + ".quick", quick.value); store("fut.run." + prov.value + ".deep", deep.value);
      btn.disabled = true; msg.className = "rule-msg"; msg.textContent = "Starting…";
      json("/admin/futures/" + encodeURIComponent(sym) + "/run", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ analysts: an, depth: +depth.value, provider: prov.value, quick_model: quick.value, deep_model: deep.value }) })
        .then(function (d) { msg.textContent = "Started " + d.run_id + " dated " + d.date + "."; btn.disabled = false; refresh(); })
        .catch(function (err) { msg.className = "rule-msg bad"; msg.textContent = err.message; btn.disabled = false; });
    });
    var copy = root.querySelector("#fut-copy");
    if (copy) copy.addEventListener("click", function () {
      var text = copy.dataset.text;
      (navigator.clipboard ? navigator.clipboard.writeText(text) : Promise.reject()).then(function () { msg.className = "rule-msg"; msg.textContent = "Copied. Paste it into a Claude Code session."; },
        function () { msg.className = "rule-msg"; msg.textContent = "Copy this: " + text; });
    });
    loadOptions(); refresh();
  }

  FUT.initList = function (root) { if (!root) return; bindPull(root); bindAdd(root); };
  FUT.initStock = function (root) { if (!root) return; bindPull(root); bindCharts(root); bindOi(root); bindRun(root); if (location.hash) { var t = document.querySelector(location.hash); if (t && t.scrollIntoView) t.scrollIntoView(); } };

  /* The list is swapped in by htmx, which runs this file after the markup is there but not before the page's own inline script, so the script starts
     itself: whichever page it finds (#fut-root with a data-symbol is a stock page), once. */
  FUT.auto = function () {
    var root = document.getElementById("fut-root");
    if (!root || root.dataset.futInit) return;
    root.dataset.futInit = "1";
    if (root.dataset.symbol) FUT.initStock(root); else FUT.initList(root);
  };
  FUT.auto();
})();
