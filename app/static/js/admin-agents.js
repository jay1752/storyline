/* Platform admin -> Trading agents. Talks only to /admin/agents/* (admin-gated proxy to the TradingAgents service). */
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var form = $("ag-form");
  if (!form) return;

  var opts = null, runId = null, timer = null, activeTab = "overview", last = null;
  var STEPS = [["analysts", "Analysts"], ["debate", "Bull vs Bear"], ["trader", "Trader plan"], ["risk", "Risk debate"], ["done", "Decision"]];
  var TABS = [["overview", "Overview"], ["analysts", "Analysts"], ["debate", "Debate"], ["trader", "Trader"], ["risk", "Risk"], ["decision", "Decision"], ["activity", "Activity"]];

  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
  function api(path, init) {
    return fetch(path, init).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) throw new Error(j.detail || j.error || ("Request failed (" + r.status + ")"));
        return j;
      });
    });
  }
  function say(el, text, bad) { el.textContent = text || ""; el.style.color = bad ? "var(--neg)" : "var(--muted)"; }

  /* ---- markdown: escape first, then add structure, so nothing a model writes can become markup ---- */
  function inline(t) {
    return esc(t).replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>").replace(/(^|[\s(])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>");
  }
  function md(src) {
    if (!src || !String(src).trim()) return '<p class="ag-empty">Not produced yet.</p>';
    var lines = String(src).replace(/\r/g, "").split("\n"), out = [], i = 0;
    while (i < lines.length) {
      var l = lines[i], m;
      if (!l.trim()) { i++; continue; }
      if ((m = /^(#{1,4})\s+(.*)$/.exec(l))) { out.push("<h" + m[1].length + ">" + inline(m[2]) + "</h" + m[1].length + ">"); i++; continue; }
      if (/^\s*(-{3,}|\*{3,})\s*$/.test(l)) { out.push("<hr>"); i++; continue; }
      if (/^\s*\|.*\|\s*$/.test(l) && i + 1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
        var cells = function (row) { return row.trim().replace(/^\||\|$/g, "").split("|").map(function (c) { return c.trim(); }); };
        var t = "<table><thead><tr>" + cells(l).map(function (c) { return "<th>" + inline(c) + "</th>"; }).join("") + "</tr></thead><tbody>";
        i += 2;
        while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) { t += "<tr>" + cells(lines[i]).map(function (c) { return "<td>" + inline(c) + "</td>"; }).join("") + "</tr>"; i++; }
        out.push(t + "</tbody></table>"); continue;
      }
      if (/^\s*([-*•]|\d+[.)])\s+/.test(l)) {
        var ordered = /^\s*\d/.test(l), items = [];
        while (i < lines.length && /^\s*([-*•]|\d+[.)])\s+/.test(lines[i])) { items.push("<li>" + inline(lines[i].replace(/^\s*([-*•]|\d+[.)])\s+/, "")) + "</li>"); i++; }
        out.push((ordered ? "<ol>" : "<ul>") + items.join("") + (ordered ? "</ol>" : "</ul>")); continue;
      }
      var para = [];
      while (i < lines.length && lines[i].trim() && !/^(#{1,4}\s|\s*([-*•]|\d+[.)])\s+|\s*\|)/.test(lines[i])) { para.push(lines[i]); i++; }
      out.push("<p>" + inline(para.join(" ")) + "</p>");
    }
    return '<div class="ag-md">' + out.join("") + "</div>";
  }

  /* ---- form ---- */
  function fillSelect(sel, items, keep) {
    var prev = keep ? sel.value : null;
    sel.innerHTML = items.map(function (o) { return '<option value="' + esc(o.value) + '">' + esc(o.label) + "</option>"; }).join("");
    if (prev && items.some(function (o) { return o.value === prev; })) sel.value = prev;
  }
  function fillModels() {
    var p = $("ag-provider").value, m = (opts.models[p] || { quick: [], deep: [] });
    fillSelect($("ag-quick"), m.quick, true);
    fillSelect($("ag-deep"), m.deep, true);
    customToggle();
  }
  function customToggle() {
    [["ag-quick", "ag-quick-custom"], ["ag-deep", "ag-deep-custom"]].forEach(function (p) { $(p[1]).hidden = $(p[0]).value !== "custom"; });
  }
  function today() { var d = new Date(), z = d.getTimezoneOffset() * 60000; return new Date(d - z).toISOString().slice(0, 10); }

  function loadOptions() {
    return api("/admin/agents/options").then(function (o) {
      opts = o;
      fillSelect($("ag-provider"), o.providers.map(function (p) { return { value: p, label: p }; }));
      $("ag-provider").value = o.providers.indexOf("google") >= 0 ? "google" : o.providers[0];
      fillModels();
      fillSelect($("ag-language"), o.languages.map(function (l) { return { value: l, label: l }; }));
      $("ag-analysts").innerHTML = o.analysts.map(function (a) {
        return '<label class="inline-check"><input type="checkbox" name="analyst" value="' + esc(a.key) + '" checked> ' + esc(a.label) + "</label>";
      }).join("");
      var b = $("ag-data-badge");
      if (o.tenetfolio_data != null) { b.hidden = false; b.textContent = o.tenetfolio_data ? "Tenetfolio data: on" : "Tenetfolio data: off"; b.className = "badge " + (o.tenetfolio_data ? "pos" : "neutral"); }
      say($("ag-msg"), "");
    }).catch(function (e) { say($("ag-msg"), e.message, true); $("ag-run").disabled = true; });
  }

  $("ag-provider").addEventListener("change", fillModels);
  $("ag-quick").addEventListener("change", customToggle);
  $("ag-deep").addEventListener("change", customToggle);
  $("ag-date").value = today(); $("ag-date").max = today();

  /* ---- ticker suggestions ---- */
  var sgTimer = null, sg = $("ag-suggest"), tk = $("ag-ticker");
  function closeSg() { sg.hidden = true; sg.innerHTML = ""; }
  tk.addEventListener("input", function () {
    clearTimeout(sgTimer);
    var q = tk.value.trim();
    if (q.length < 2) return closeSg();
    sgTimer = setTimeout(function () {
      api("/admin/agents/stocks?q=" + encodeURIComponent(q)).then(function (rows) {
        if (!rows.length || tk.value.trim() !== q) return closeSg();
        sg.innerHTML = rows.map(function (r) { return '<li role="option" data-t="' + esc(r.ticker) + '"><b>' + esc(r.ticker) + '</b><span class="ag-sg-name">' + esc(r.name) + "</span></li>"; }).join("");
        sg.hidden = false;
      }).catch(closeSg);
    }, 200);
  });
  sg.addEventListener("mousedown", function (e) { var li = e.target.closest("li"); if (li) { tk.value = li.dataset.t; closeSg(); } });
  tk.addEventListener("blur", function () { setTimeout(closeSg, 120); });
  tk.addEventListener("keydown", function (e) { if (e.key === "Escape") closeSg(); });

  /* ---- portfolio ---- */
  $("ag-holdings").addEventListener("click", function () {
    var msg = $("ag-portfolio-msg");
    api("/admin/agents/holdings").then(function (p) {
      if (!p.positions.length) return say(msg, "You have no held positions in Tenetfolio.");
      $("ag-portfolio").value = JSON.stringify(p, null, 2);
      say(msg, p.positions.length + " position" + (p.positions.length > 1 ? "s" : "") + " loaded. Add cash and currency if you want them used.");
    }).catch(function (e) { say(msg, e.message, true); });
  });
  $("ag-portfolio-clear").addEventListener("click", function () { $("ag-portfolio").value = ""; say($("ag-portfolio-msg"), ""); });

  /* ---- start a run ---- */
  form.addEventListener("submit", function (e) {
    e.preventDefault();
    var msg = $("ag-msg"), analysts = Array.prototype.map.call(form.querySelectorAll('input[name="analyst"]:checked'), function (c) { return c.value; });
    if (!analysts.length) return say(msg, "Pick at least one analyst.", true);
    var quick = $("ag-quick").value === "custom" ? $("ag-quick-custom").value.trim() : $("ag-quick").value;
    var deep = $("ag-deep").value === "custom" ? $("ag-deep-custom").value.trim() : $("ag-deep").value;
    if (!quick || !deep) return say(msg, "Enter the custom model id.", true);
    var portfolio = null, raw = $("ag-portfolio").value.trim();
    if (raw) { try { portfolio = JSON.parse(raw); } catch (_) { return say(msg, "The portfolio is not valid JSON.", true); } }
    var body = { ticker: tk.value.trim(), date: $("ag-date").value, analysts: analysts, depth: +$("ag-depth").value, provider: $("ag-provider").value,
                 quick_model: quick, deep_model: deep, language: $("ag-language").value, portfolio: portfolio };
    $("ag-run").disabled = true; say(msg, "Starting…");
    api("/admin/agents/runs", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
      .then(function (r) { say(msg, ""); open(r.id); loadHistory(); })
      .catch(function (err) { say(msg, err.message, true); })
      .then(function () { $("ag-run").disabled = false; });
  });

  /* ---- run view ---- */
  function open(id) {
    runId = id; clearTimeout(timer); activeTab = "overview"; last = null;
    $("ag-live").hidden = false;
    $("ag-live").scrollIntoView({ behavior: "smooth", block: "start" });
    poll();
  }
  function poll() {
    if (!runId) return;
    var id = runId;
    api("/admin/agents/runs/" + id).then(function (r) {
      if (id !== runId) return;
      last = r; render();
      if (r.status === "running") timer = setTimeout(poll, 3000); else loadHistory();
    }).catch(function (e) {
      if (id !== runId) return;
      $("ag-error").hidden = false; $("ag-error").textContent = e.message;
      timer = setTimeout(poll, 6000);
    });
  }
  function ratingBadge(r) { var c = /buy|overweight/i.test(r) ? "pos" : /sell|underweight/i.test(r) ? "neg" : "neutral"; return '<span class="badge ' + c + '">' + esc(r) + "</span>"; }
  function fmtTime(s) { s = Math.round(s || 0); return s >= 60 ? Math.floor(s / 60) + "m " + (s % 60) + "s" : s + "s"; }

  function render() {
    var r = last, snap = r.snapshot || {};
    $("ag-run-title").textContent = r.ticker + " · " + r.date;
    $("ag-run-note").textContent = r.provider + " · " + (r.models || []).join(" / ") + " · depth " + r.depth + " · " + fmtTime(r.elapsed);
    var badge = $("ag-run-badge");
    badge.className = "badge " + (r.status === "done" ? "pos" : r.status === "error" ? "neg" : "accent");
    badge.textContent = r.status === "running" ? "running" : r.status === "error" ? "failed" : (r.rating || "done");

    var cur = Math.max(0, STEPS.findIndex(function (s) { return s[0] === r.stage; }));
    $("ag-stepper").innerHTML = STEPS.map(function (s, i) {
      var cls = r.status === "done" ? "done" : i < cur ? "done" : i === cur ? (r.status === "error" ? "failed" : "now") : "";
      return '<li class="' + cls + '">' + (cls === "done" ? "✓ " : "") + esc(s[1]) + "</li>";
    }).join("");

    var err = $("ag-error");
    if (r.status === "error") { err.hidden = false; err.textContent = r.error || "The run failed."; } else err.hidden = true;

    $("ag-tabs").innerHTML = TABS.map(function (t) {
      return '<button type="button" role="tab" class="admin-tab ' + (t[0] === activeTab ? "on" : "") + '" data-t="' + t[0] + '" aria-selected="' + (t[0] === activeTab) + '">' + t[1] + "</button>";
    }).join("");
    $("ag-pane").innerHTML = pane(activeTab, r, snap);
  }

  function fold(title, body, open, skipped) { return '<details class="ag-fold"' + (open ? " open" : "") + "><summary>" + esc(title) + (skipped ? ' <span class="badge neutral">not run</span>' : "") + "</summary>" + (skipped ? '<p class="ag-empty">This analyst was not selected for this analysis.</p>' : md(body)) + "</details>"; }
  function pane(tab, r, s) {
    if (tab === "overview") {
      var head = r.rating ? '<p class="ag-rating">' + ratingBadge(r.rating) + "</p>" : "";
      var facts = '<p class="ag-facts"><span>' + esc(r.created || "") + "</span><span>analysts: " + esc((r.analysts || []).join(", ")) + "</span><span>" + fmtTime(r.elapsed) + "</span>" + (r.report_path ? "<span>saved on the service</span>" : "") + "</p>";
      var body = s.final_trade_decision ? md(s.final_trade_decision) : (r.status === "running" ? '<p class="ag-empty">The analysts are still working. This page updates by itself.</p>' : "");
      return head + facts + body;
    }
    if (tab === "analysts") {
      var on = function (k) { return (r.analysts || []).indexOf(k) < 0; };
      return fold("Market", s.market_report, !on("market"), on("market")) + fold("Sentiment", s.sentiment_report, false, on("social")) + fold("News", s.news_report, false, on("news")) + fold("Fundamentals", s.fundamentals_report, !on("fundamentals"), on("fundamentals"));
    }
    if (tab === "debate") return '<div class="ag-cols"><div class="ag-col"><h3>Bull</h3>' + md(s.bull_history) + '</div><div class="ag-col"><h3>Bear</h3>' + md(s.bear_history) + "</div></div>";
    if (tab === "trader") return '<h3 class="ag-h">Research manager’s plan</h3>' + md(s.investment_plan) + '<h3 class="ag-h">Trader’s proposal</h3>' + md(s.trader_investment_plan);
    if (tab === "risk") return '<div class="ag-cols"><div class="ag-col"><h3>Aggressive</h3>' + md(s.aggressive_history) + '</div><div class="ag-col"><h3>Conservative</h3>' + md(s.conservative_history) + '</div><div class="ag-col"><h3>Neutral</h3>' + md(s.neutral_history) + "</div></div>";
    if (tab === "decision") return md(s.final_trade_decision);
    var ev = r.events || [];
    return ev.length ? '<ul class="ag-events">' + ev.slice().reverse().map(function (x) {
      return '<li><span class="ag-t">' + esc(x.t) + 's</span><span class="ag-k">' + esc(x.kind) + "</span><span>" + esc(x.text || "") + ((x.tools && x.tools.length) ? ' <i>→ ' + esc(x.tools.join(", ")) + "</i>" : "") + "</span></li>";
    }).join("") + "</ul>" : '<p class="ag-empty">No activity yet.</p>';
  }
  $("ag-tabs").addEventListener("click", function (e) { var b = e.target.closest("button[data-t]"); if (b && last) { activeTab = b.dataset.t; render(); } });

  /* ---- history ---- */
  function loadHistory() {
    api("/admin/agents/runs").then(function (rows) {
      var tb = $("ag-history").querySelector("tbody");
      if (!rows.length) { tb.innerHTML = '<tr><td colspan="7" class="stub">No analyses yet.</td></tr>'; return; }
      tb.innerHTML = rows.slice(0, 25).map(function (r) {
        var st = r.status === "done" ? '<span class="badge pos">done</span>' : r.status === "error" ? '<span class="badge neg">failed</span>' : '<span class="badge accent">running</span>';
        return '<tr data-id="' + esc(r.id) + '"><td><b>' + esc(r.ticker) + "</b></td><td>" + esc(r.date) + "</td><td>" + (r.rating ? ratingBadge(r.rating) : '<span class="stub">—</span>') + "</td><td>" + st +
               "</td><td>" + esc(r.provider) + "</td><td>" + esc(r.depth) + "</td><td>" + (r.elapsed ? fmtTime(r.elapsed) : "—") + "</td></tr>";
      }).join("");
    }).catch(function () {});
  }
  $("ag-history").addEventListener("click", function (e) { var tr = e.target.closest("tr[data-id]"); if (tr) open(tr.dataset.id); });
  $("ag-refresh").addEventListener("click", loadHistory);

  loadOptions().then(loadHistory);
})();
