/* Platform admin -> Trading agents. Talks only to /admin/agents/* (admin-gated proxy to the TradingAgents service). */
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var form = $("ag-form");
  if (!form) return;

  var opts = null, runId = null, timer = null, activeTab = "overview", last = null, mode = "quick", combo = null, session = 0;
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

  /* ---- ticker: a searchable dropdown ---- */
  var tk = $("ag-ticker"), sg = $("ag-suggest"), chosen = $("ag-ticker-name"), sgTimer = null, items = [], hi = -1, seq = 0;
  var MARKET = { IN: "NSE", US: "US" };
  function setHi(i) {
    hi = i;
    Array.prototype.forEach.call(sg.querySelectorAll('li[role="option"]'), function (li) { li.setAttribute("aria-selected", +li.dataset.i === i ? "true" : "false"); });
    if (i >= 0) { tk.setAttribute("aria-activedescendant", "ag-opt-" + i); var el = $("ag-opt-" + i); if (el) el.scrollIntoView({ block: "nearest" }); } else tk.removeAttribute("aria-activedescendant");
  }
  function closeSg() { sg.hidden = true; tk.setAttribute("aria-expanded", "false"); setHi(-1); }
  function paint(list, q) {
    items = list.slice();
    var typed = q.toUpperCase();
    if (q && !items.some(function (r) { return r.ticker.toUpperCase() === typed; })) items.push({ ticker: typed, name: "Use as typed (any Yahoo Finance ticker)", market: "", group: "Other", typed: true });
    var html = "", lastGroup = null;
    items.forEach(function (r, i) {
      if (r.group !== lastGroup) { html += '<li class="ag-sg-group" role="presentation">' + esc(r.group) + "</li>"; lastGroup = r.group; }
      html += '<li id="ag-opt-' + i + '" role="option" aria-selected="false" data-i="' + i + '"' + (r.typed ? ' class="ag-sg-typed"' : "") + "><b>" + esc(r.ticker) + '</b><span class="ag-sg-name">' + esc(r.name) + "</span>" +
              (r.market ? '<span class="badge neutral">' + esc(MARKET[r.market] || r.market) + "</span>" : "") + "</li>";
    });
    sg.innerHTML = html || '<li class="ag-sg-group" role="presentation">No matches</li>';
    sg.hidden = false; tk.setAttribute("aria-expanded", "true"); hi = -1;
  }
  function loadSg() {
    var q = tk.value.trim(), mine = ++seq;
    api("/admin/agents/stocks?q=" + encodeURIComponent(q)).then(function (rows) { if (mine === seq) paint(rows, q); }).catch(function () { if (mine === seq) closeSg(); });
  }
  function pick(r) {
    tk.value = r.ticker;
    chosen.textContent = r.typed ? "" : r.name + (r.market ? " · " + (MARKET[r.market] || r.market) : "");
    closeSg();
  }
  tk.addEventListener("focus", loadSg);
  tk.addEventListener("input", function () { chosen.textContent = ""; clearTimeout(sgTimer); sgTimer = setTimeout(loadSg, 150); });
  $("ag-ticker-toggle").addEventListener("mousedown", function (e) { e.preventDefault(); if (sg.hidden) { tk.focus(); loadSg(); } else closeSg(); });
  sg.addEventListener("mousedown", function (e) { var li = e.target.closest('li[role="option"]'); e.preventDefault(); if (li) pick(items[+li.dataset.i]); });
  tk.addEventListener("blur", function () { setTimeout(closeSg, 120); });
  tk.addEventListener("keydown", function (e) {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (sg.hidden) return loadSg();
      if (!items.length) return;
      setHi(e.key === "ArrowDown" ? (hi + 1) % items.length : (hi <= 0 ? items.length - 1 : hi - 1));
    } else if (e.key === "Enter" && !sg.hidden && hi >= 0) { e.preventDefault(); pick(items[hi]); }
    else if (e.key === "Escape" || e.key === "Tab") closeSg();
  });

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

  /* ---- mode: quick analysis, or Deep research + trading view ---- */
  function setMode(m) {
    mode = m;
    Array.prototype.forEach.call(document.querySelectorAll(".ag-mode-btn"), function (b) { var on = b.dataset.mode === m; b.classList.toggle("on", on); b.setAttribute("aria-selected", on ? "true" : "false"); });
    $("ag-mode-note").hidden = m !== "combined";
    $("ag-date").disabled = m === "combined";
    if (m === "combined") $("ag-date").value = today();
    $("ag-date-hint").textContent = m === "combined" ? "Deep research reads today's data, so the date is today." : "A past date uses only what was known then (prices, and Tenetfolio results public by that day).";
    $("ag-run").textContent = m === "combined" ? "Run research + trading view" : "Run analysis";
  }
  Array.prototype.forEach.call(document.querySelectorAll(".ag-mode-btn"), function (b) { b.addEventListener("click", function () { setMode(b.dataset.mode); }); });

  /* ---- start ---- */
  function readForm() {
    var analysts = Array.prototype.map.call(form.querySelectorAll('input[name="analyst"]:checked'), function (c) { return c.value; });
    if (!analysts.length) throw new Error("Pick at least one analyst.");
    var quick = $("ag-quick").value === "custom" ? $("ag-quick-custom").value.trim() : $("ag-quick").value;
    var deep = $("ag-deep").value === "custom" ? $("ag-deep-custom").value.trim() : $("ag-deep").value;
    if (!quick || !deep) throw new Error("Enter the custom model id.");
    var portfolio = null, raw = $("ag-portfolio").value.trim();
    if (raw) { try { portfolio = JSON.parse(raw); } catch (_) { throw new Error("The portfolio is not valid JSON."); } }
    return { ticker: tk.value.trim(), date: $("ag-date").value, analysts: analysts, depth: +$("ag-depth").value, provider: $("ag-provider").value,
             quick_model: quick, deep_model: deep, language: $("ag-language").value, portfolio: portfolio };
  }
  function post(path, body) { return api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }); }
  function showLive() { $("ag-live").hidden = false; $("ag-live").scrollIntoView({ behavior: "smooth", block: "start" }); }

  form.addEventListener("submit", function (e) {
    e.preventDefault();
    var msg = $("ag-msg"), body;
    try { body = readForm(); } catch (err) { return say(msg, err.message, true); }
    $("ag-run").disabled = true; say(msg, "Starting…");
    var go = mode === "combined" ? startCombined(body) : post("/admin/agents/runs", body).then(function (r) { open(r.id); });
    go.then(function () { say(msg, ""); loadHistory(); }).catch(function (err) { say(msg, err.message, true); }).then(function () { $("ag-run").disabled = false; });
  });

  function reset() { clearTimeout(timer); session++; runId = null; last = null; combo = null; activeTab = "overview"; return session; }

  function open(id) {
    var mine = reset(); runId = id;
    showLive(); poll(mine);
  }

  /* ---- combined: Deep research first, then the trading view with its numbers, then the cross-check ---- */
  function startCombined(body) {
    return post("/admin/agents/research", { ticker: body.ticker }).then(function (r) {
      var mine = reset();
      combo = { id: r.report_id, symbol: r.symbol, ticker: body.ticker, body: body, research: { status: "queued" }, check: null };
      showLive(); render(); pollResearch(mine);
    });
  }
  function pollResearch(mine) {
    var c = combo;
    api("/admin/agents/research/" + c.id).then(function (r) {
      if (mine !== session) return;
      c.research = r; render();
      if (r.status === "success") return startTradingView(mine);
      if (r.status === "failed") return;
      timer = setTimeout(function () { pollResearch(mine); }, 4000);
    }).catch(function (e) { if (mine !== session) return; showError(e.message); timer = setTimeout(function () { pollResearch(mine); }, 8000); });
  }
  function startTradingView(mine) {
    var b = combo.body; b.date = today(); b.tenetfolio_report_id = combo.id;
    post("/admin/agents/runs", b).then(function (r) { if (mine !== session) return; runId = r.id; loadHistory(); poll(mine); })
      .catch(function (e) { if (mine !== session) return; combo.runError = e.message; render(); });
  }
  function loadCombo(mine, reportId) {
    combo = { id: reportId, research: { status: "queued" }, check: null };
    api("/admin/agents/research/" + reportId).then(function (r) { if (mine !== session) return; combo.research = r; combo.symbol = r.symbol; render(); }).catch(function () {});
  }
  function loadCheck(mine) {
    if (!combo || combo.check || combo.checking || combo.research.status !== "success") return;
    combo.checking = true;
    api("/admin/agents/crosscheck?report=" + combo.id + "&run=" + encodeURIComponent(runId)).then(function (c) { if (mine !== session) return; combo.check = c; combo.checking = false; render(); })
      .catch(function (e) { if (mine !== session) return; combo.checking = false; combo.check = { error: e.message }; render(); });
  }

  /* ---- run view ---- */
  function showError(text) { var el = $("ag-error"); el.hidden = !text; el.textContent = text || ""; }
  function poll(mine) {
    if (!runId) return;
    var id = runId;
    api("/admin/agents/runs/" + id).then(function (r) {
      if (mine !== session || id !== runId) return;
      last = r;
      if (r.report_id && !combo) loadCombo(mine, r.report_id);
      render();
      if (r.status === "running") timer = setTimeout(function () { poll(mine); }, 3000);
      else { loadHistory(); if (r.status === "done") loadCheck(mine); }
    }).catch(function (e) { if (mine !== session || id !== runId) return; showError(e.message); timer = setTimeout(function () { poll(mine); }, 6000); });
  }
  function ratingBadge(r) { var c = /buy|overweight/i.test(r) ? "pos" : /sell|underweight/i.test(r) ? "neg" : "neutral"; return '<span class="badge ' + c + '">' + esc(r) + "</span>"; }
  function fmtTime(s) { s = Math.round(s || 0); return s >= 60 ? Math.floor(s / 60) + "m " + (s % 60) + "s" : s + "s"; }
  function num(n) { return n == null ? "n/a" : Number(n).toLocaleString("en-IN", { maximumFractionDigits: 2 }); }

  function steps() {
    var list = STEPS.slice();
    if (combo) list = [["research", "Deep research"]].concat(list, [["check", "Cross-check"]]);
    return list;
  }
  function currentStep() {
    var list = steps(), key;
    if (combo && !last) key = "research";
    else if (last && last.status === "done") key = combo && !(combo.check) ? "check" : "done";
    else key = last ? last.stage : "analysts";
    var i = list.findIndex(function (x) { return x[0] === key; });
    return Math.max(0, i);
  }
  function failed() { return (combo && combo.research.status === "failed") || (combo && combo.runError) || (last && last.status === "error"); }
  function tabs() {
    var t = TABS.slice();
    if (combo) { t.splice(1, 0, ["research", "Research"]); t.splice(t.length - 1, 0, ["check", "Cross-check"]); }
    return t;
  }

  function render() {
    var r = last, snap = (r && r.snapshot) || {};
    var title = r ? r.ticker + " · " + r.date : (combo ? (combo.ticker || combo.symbol) + " · Deep research" : "");
    $("ag-run-title").textContent = title;
    $("ag-run-note").textContent = r ? r.provider + " · " + (r.models || []).join(" / ") + " · depth " + r.depth + " · " + fmtTime(r.elapsed) : "";
    var badge = $("ag-run-badge");
    var fin = r && r.status === "done" && (!combo || combo.check);
    badge.className = "badge " + (fin ? "pos" : failed() ? "neg" : "accent");
    badge.textContent = fin ? (r.rating || "done") : failed() ? "failed" : "running";

    var list = steps(), cur = currentStep();
    $("ag-stepper").innerHTML = list.map(function (s, i) {
      var cls = fin ? "done" : i < cur ? "done" : i === cur ? (failed() ? "failed" : "now") : "";
      return '<li class="' + cls + '">' + (cls === "done" ? "✓ " : "") + esc(s[1]) + "</li>";
    }).join("");

    var err = (combo && combo.research.status === "failed" && (combo.research.error || "Deep research failed.")) || (combo && combo.runError) || (r && r.status === "error" && (r.error || "The run failed.")) || "";
    showError(err);

    renderVerdict();
    var tl = tabs();
    if (!tl.some(function (t) { return t[0] === activeTab; })) activeTab = "overview";
    $("ag-tabs").innerHTML = tl.map(function (t) {
      return '<button type="button" role="tab" class="admin-tab ' + (t[0] === activeTab ? "on" : "") + '" data-t="' + t[0] + '" aria-selected="' + (t[0] === activeTab) + '">' + t[1] + "</button>";
    }).join("");
    $("ag-pane").innerHTML = pane(activeTab, r, snap);
  }

  function renderVerdict() {
    var el = $("ag-verdict");
    if (!combo) { el.hidden = true; return; }
    var rep = combo.research.report, r = last, chk = combo.check, html = "";
    html += '<div><span class="ag-v-label">Trading view</span><span class="ag-v-main">' + (r && r.rating ? ratingBadge(r.rating) : (r ? "in progress" : "waiting for research")) + "</span>" +
            '<span class="ag-v-sub">' + (r ? esc(r.provider) + " · depth " + esc(r.depth) : "starts when the research is done") + "</span></div>";
    html += '<div><span class="ag-v-label">Deep research</span><span class="ag-v-main">' + (rep ? "done" : combo.research.status === "failed" ? "failed" : "writing…") + "</span>" +
            '<span class="ag-v-sub">' + (rep ? esc(rep.meta && rep.meta.name || combo.symbol || "") + " · " + (rep.sources || []).length + " sources" : "built from Tenetfolio's own data") + "</span></div>";
    if (chk && !chk.error) {
      var bad = (chk.levels || []).filter(function (l) { return l.flag; }).length;
      html += '<div><span class="ag-v-label">Fundamentals numbers</span><span class="ag-v-main">' + (chk.in_dossier_pct == null ? "n/a" : chk.in_dossier_pct + "% verified") + "</span>" +
              '<span class="ag-v-sub">' + (chk.counted ? (chk.counted - chk.not_in_dossier.length) + " of " + chk.counted + " found in the research dossier" : "no figures to check") + "</span></div>";
      html += '<div><span class="ag-v-label">Price levels</span><span class="ag-v-main">' + (!chk.levels.length ? "none stated" : bad ? bad + " look off" : "look sensible") + "</span>" +
              '<span class="ag-v-sub">' + (chk.last_price ? "last price " + num(chk.last_price) + (chk.last_price_date ? " on " + esc(chk.last_price_date) : "") : "no price on file") + "</span></div>";
    } else if (r && r.status === "done") {
      html += '<div><span class="ag-v-label">Cross-check</span><span class="ag-v-main">' + (chk && chk.error ? "unavailable" : "checking…") + '</span><span class="ag-v-sub">' + esc(chk && chk.error || "") + "</span></div>";
    }
    el.innerHTML = html; el.hidden = false;
  }

  function fold(title, body, open, skipped) { return '<details class="ag-fold"' + (open ? " open" : "") + "><summary>" + esc(title) + (skipped ? ' <span class="badge neutral">not run</span>' : "") + "</summary>" + (skipped ? '<p class="ag-empty">This analyst was not selected for this analysis.</p>' : md(body)) + "</details>"; }
  function list(items) { return items && items.length ? '<ul class="ag-list">' + items.map(function (x) { return "<li>" + inline(x) + "</li>"; }).join("") + "</ul>" : ""; }

  function researchPane(c) {
    var s = c.research;
    if (s.status === "failed") return '<p class="ag-empty">Deep research failed: ' + esc(s.error || "unknown error") + "</p>";
    if (s.status !== "success" || !s.report) return '<p class="ag-empty">Deep research is ' + esc(s.status === "queued" ? "queued" : "being written") + ". This takes a few minutes; the page updates by itself.</p>";
    var rep = s.report, out = '<p class="ag-md"><strong>' + inline(rep.dek) + "</strong></p>" + list(rep.takeaways);
    (rep.sections || []).forEach(function (sec) {
      var pts = list(sec.points), lead = sec.lead ? "<p>" + inline(sec.lead) + "</p>" : "";
      var figs = (sec.figures || []).length ? '<div class="ag-figs">' + sec.figures.map(function (f) { return '<span class="ag-fig"><b>' + esc(f.label) + "</b>" + esc(f.value) + "</span>"; }).join("") + "</div>" : "";
      var body = (!pts && !lead) ? md(sec.body) : '<div class="ag-md">' + lead + "</div>" + pts;
      out += '<details class="ag-fold" open><summary>' + esc(sec.title) + "</summary>" + body + figs + ((sec.cites || []).length ? '<p class="ag-cites">' + esc(sec.cites.join(", ")) + "</p>" : "") + "</details>";
    });
    if (rep.valuation_read) out += '<details class="ag-fold" open><summary>Valuation read</summary><div class="ag-md"><p>' + inline(rep.valuation_read) + "</p></div></details>";
    if ((rep.upgrade_if || []).length || (rep.downgrade_if || []).length) out += '<div class="ag-cols"><div class="ag-col"><h3>Upgrade if</h3>' + list(rep.upgrade_if) + '</div><div class="ag-col"><h3>Downgrade if</h3>' + list(rep.downgrade_if) + "</div></div>";
    if ((rep.unknowns || []).length) out += '<h3 class="ag-h">What we do not know</h3>' + list(rep.unknowns);
    if ((rep.guidance || []).length) {
      out += '<h3 class="ag-h">What management said and what happened</h3><table class="ag-table"><thead><tr><th>Said on</th><th>Topic</th><th>Outcome</th><th>Status</th></tr></thead><tbody>' +
             rep.guidance.map(function (g) { return "<tr><td>" + esc(g.said_on) + "</td><td>" + esc(g.topic) + "</td><td>" + esc(g.outcome) + "</td><td>" + esc(g.status) + "</td></tr>"; }).join("") + "</tbody></table>";
    }
    var src = (rep.sources || []).map(function (x) { return "<li><b>" + esc(x.id) + "</b> " + esc(x.title) + " · " + esc(x.publisher) + (x.as_of ? " · as of " + esc(x.as_of) : "") + "</li>"; }).join("");
    if (src) out += '<details class="ag-fold"><summary>Sources (' + rep.sources.length + ')</summary><ul class="ag-list">' + src + "</ul></details>";
    var ck = rep.checks || {};
    out += '<p class="ag-note">Written by ' + esc(s.model || "an AI model") + ". Automatic checks: " + esc(ck.numbers_not_in_sources_pct == null ? "n/a" : ck.numbers_not_in_sources_pct) + "% of figures not found in the sources; " +
           esc((ck.missing_sections || []).length) + " missing sections. " + esc(ck.note || "") + " " + esc(rep.disclaimer || "") + "</p>";
    return out;
  }

  function checkPane(c) {
    var k = c.check;
    if (!k) return '<p class="ag-empty">The cross-check runs when the trading view is done.</p>';
    if (k.error) return '<p class="ag-empty">The cross-check could not run: ' + esc(k.error) + "</p>";
    var out = "<h3 class=\"ag-h\">Fundamentals analyst against the research dossier</h3>";
    out += k.counted ? "<p class=\"ag-md\">" + (k.counted - k.not_in_dossier.length) + " of " + k.counted + " figures the Fundamentals analyst wrote appear in the verified dossier (" + k.in_dossier_pct + "%).</p>" : '<p class="ag-empty">The Fundamentals analyst wrote no figures to check (it may not have been selected).</p>';
    if (k.not_in_dossier.length) out += '<p class="ag-note">Not found in the dossier. They may come from Yahoo, be derived by the analyst, or be wrong, so read these against the research:</p><div class="ag-chips">' + k.not_in_dossier.map(function (x) { return '<span class="ag-chip">' + esc(x) + "</span>"; }).join("") + "</div>";
    out += '<h3 class="ag-h">Price levels in the trader’s plan and the final decision</h3>';
    if (!k.levels.length) out += '<p class="ag-empty">No entry, stop or target prices were found in the text.</p>';
    else out += '<table class="ag-table"><thead><tr><th>Level</th><th>Value</th><th>Versus last price</th><th></th></tr></thead><tbody>' + k.levels.map(function (l) {
      return "<tr><td>" + esc(l.kind) + " <span class=\"row-sub\">" + esc(l.where) + "</span></td><td>" + num(l.value) + "</td><td>" + (l.vs_last_pct == null ? "n/a" : (l.vs_last_pct > 0 ? "+" : "") + l.vs_last_pct + "%") + "</td><td>" + (l.flag ? '<span class="badge neg">check</span>' : '<span class="badge pos">ok</span>') + "</td></tr>";
    }).join("") + "</tbody></table>" + '<p class="ag-note">Last price ' + num(k.last_price) + (k.last_price_date ? " on " + esc(k.last_price_date) : "") + ". A level is flagged when it is more than 15% from the last price, which usually means the analyst had no live price.</p>";
    return out;
  }

  function pane(tab, r, s) {
    if (tab === "research") return combo ? researchPane(combo) : "";
    if (tab === "check") return combo ? checkPane(combo) : "";
    if (tab === "overview") {
      if (combo && !r) return researchPane(combo);
      var head = r && r.rating ? '<p class="ag-rating">' + ratingBadge(r.rating) + "</p>" : "";
      var facts = r ? '<p class="ag-facts"><span>' + esc(r.created || "") + "</span><span>analysts: " + esc((r.analysts || []).join(", ")) + "</span><span>" + fmtTime(r.elapsed) + "</span>" + (r.report_path ? "<span>saved on the service</span>" : "") + "</p>" : "";
      var body = s.final_trade_decision ? md(s.final_trade_decision) : (r && r.status === "running" ? '<p class="ag-empty">The analysts are still working. This page updates by itself.</p>' : "");
      if (combo && combo.research.report) {
        var rep = combo.research.report;
        return '<div class="ag-cols"><div class="ag-col"><h3>What the business says</h3><p class="ag-md"><strong>' + inline(rep.dek) + "</strong></p>" + list(rep.takeaways) + (rep.valuation_read ? '<div class="ag-md"><p>' + inline(rep.valuation_read) + "</p></div>" : "") + '</div><div class="ag-col"><h3>What the market says</h3>' + head + body + "</div></div>" + facts;
      }
      return head + facts + body;
    }
    if (!r) return '<p class="ag-empty">The trading view starts when Deep research is done.</p>';
    if (tab === "analysts") {
      var off = function (k) { return (r.analysts || []).indexOf(k) < 0; };
      return fold("Market", s.market_report, !off("market"), off("market")) + fold("Sentiment", s.sentiment_report, false, off("social")) + fold("News", s.news_report, false, off("news")) + fold("Fundamentals", s.fundamentals_report, !off("fundamentals"), off("fundamentals"));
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
  $("ag-tabs").addEventListener("click", function (e) { var b = e.target.closest("button[data-t]"); if (b && (last || combo)) { activeTab = b.dataset.t; render(); } });

  /* ---- history ---- */
  function loadHistory() {
    api("/admin/agents/runs").then(function (rows) {
      var tb = $("ag-history").querySelector("tbody");
      if (!rows.length) { tb.innerHTML = '<tr><td colspan="7" class="stub">No analyses yet.</td></tr>'; return; }
      tb.innerHTML = rows.slice(0, 25).map(function (r) {
        var st = r.status === "done" ? '<span class="badge pos">done</span>' : r.status === "error" ? '<span class="badge neg">failed</span>' : '<span class="badge accent">running</span>';
        return '<tr data-id="' + esc(r.id) + '"><td><b>' + esc(r.ticker) + "</b>" + (r.report_id ? ' <span class="badge accent">+ research</span>' : "") + "</td><td>" + esc(r.date) + "</td><td>" + (r.rating ? ratingBadge(r.rating) : '<span class="stub">—</span>') + "</td><td>" + st +
               "</td><td>" + esc(r.provider) + "</td><td>" + esc(r.depth) + "</td><td>" + (r.elapsed ? fmtTime(r.elapsed) : "—") + "</td></tr>";
      }).join("");
    }).catch(function () {});
  }
  $("ag-history").addEventListener("click", function (e) { var tr = e.target.closest("tr[data-id]"); if (tr) open(tr.dataset.id); });
  $("ag-refresh").addEventListener("click", loadHistory);

  loadOptions().then(loadHistory);
})();
