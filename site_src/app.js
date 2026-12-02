(function () {
  "use strict";
  // Everything is shown in AEST (Brisbane, no daylight saving), wherever the page is opened.
  var TZ = "Australia/Brisbane";
  var store = {
    get: function (k, d) { try { var v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
    set: function (k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* private mode */ } }
  };
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }
  var fKey = new Intl.DateTimeFormat("en-CA", { timeZone: TZ, year: "numeric", month: "2-digit", day: "2-digit" });
  var fTime = new Intl.DateTimeFormat("en-AU", { timeZone: TZ, hour: "numeric", minute: "2-digit" });
  var fDay = new Intl.DateTimeFormat("en-AU", { timeZone: "UTC", weekday: "long", day: "numeric", month: "long" });
  var fShort = new Intl.DateTimeFormat("en-AU", { timeZone: "UTC", day: "numeric", month: "short" });
  // Day keys are "YYYY-MM-DD" strings in AEST; date maths runs on UTC midnights so it never drifts.
  function keyOf(date) { return fKey.format(date); }
  function utcOf(key) { var p = key.split("-"); return new Date(Date.UTC(+p[0], +p[1] - 1, +p[2])); }
  function keyAdd(key, n) { var d = utcOf(key); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); }
  function mondayOf(key) { var d = utcOf(key); return keyAdd(key, -((d.getUTCDay() + 6) % 7)); }
  function time(d) { return fTime.format(d).replace(" ", " ").toLowerCase(); }
  function imp(m) { return '<span class="imp" title="' + (m === 3 ? "High" : "Medium") + ' impact">' + [0, 1, 2].map(function (i) { return i < m ? '<i class="on"></i>' : "<i></i>"; }).join("") + "</span>"; }

  Array.prototype.forEach.call(document.querySelectorAll("button.copy"), function (b) {
    b.addEventListener("click", function () {
      var t = b.getAttribute("data-copy");
      var done = function () { var o = b.textContent; b.textContent = "Copied"; setTimeout(function () { b.textContent = o; }, 1400); };
      if (navigator.clipboard) navigator.clipboard.writeText(t).then(done, function () { window.prompt("Copy this link", t); });
      else window.prompt("Copy this link", t);
    });
  });

  var days = document.getElementById("days");
  var earn = document.getElementById("earn");
  if (!days && !earn) return;

  var todayKey = keyOf(new Date());
  var state = {
    week: mondayOf(todayKey),
    regions: store.get("regions2", ["US", "AU", "CN", "UK", "EA", "HOL"]),
    impact: store.get("impact", 2)
  };
  var items = [];

  function weekLabel() {
    var thisWeek = state.week === mondayOf(todayKey);
    var end = keyAdd(state.week, 6);
    document.getElementById("week-label").textContent = thisWeek ? "This week" :
      fShort.format(utcOf(state.week)) + " – " + fShort.format(utcOf(end)) + " " + end.slice(0, 4);
  }

  function group(list) {
    var groups = {}, order = [];
    list.forEach(function (e) { if (!groups[e.key]) { groups[e.key] = []; order.push(e.key); } groups[e.key].push(e); });
    order.sort();
    return order.map(function (k) { return [k, groups[k]]; });
  }

  function dayHead(k) {
    var isToday = k === todayKey;
    return '<section class="day' + (isToday ? " today" : "") + '"><h2>' + esc(fDay.format(utcOf(k))) + (isToday ? '<span class="muted">Today</span>' : "") + "</h2>";
  }

  function renderCalendar() {
    Array.prototype.forEach.call(document.querySelectorAll(".chip"), function (c) {
      var on = state.regions.indexOf(c.getAttribute("data-region")) >= 0;
      c.classList.toggle("on", on); c.setAttribute("aria-pressed", on);
    });
    Array.prototype.forEach.call(document.querySelectorAll(".seg button"), function (b) {
      var on = Number(b.getAttribute("data-impact")) === state.impact;
      b.classList.toggle("on", on); b.setAttribute("aria-pressed", on);
    });
    weekLabel();
    var end = keyAdd(state.week, 7), now = new Date();
    var list = items.filter(function (e) {
      if (e.key < state.week || e.key >= end) return false;
      if (e.k === "hol") return state.regions.indexOf("HOL") >= 0 && state.regions.indexOf(e.r) >= 0;
      return state.regions.indexOf(e.r) >= 0 && e.m >= state.impact;
    });
    if (!list.length) { days.innerHTML = '<p class="empty">No releases match this week.</p>'; return; }
    var nextU = null;
    for (var i = 0; i < list.length; i++) if (list[i].when && list[i].when > now) { nextU = list[i].u; break; }
    var html = "";
    group(list).forEach(function (g) {
      html += dayHead(g[0]);
      html += '<div class="head" aria-hidden="true"><span>Time</span><span>Release</span><span></span><span>Actual</span><span>Forecast</span><span>Previous</span></div><ul class="rows">';
      g[1].forEach(function (e) {
        if (e.k === "hol") {
          html += '<li><div class="row hol"><span class="tm">All day</span><span class="ev"><span class="dot r-' + e.r.toLowerCase() + '"></span><span class="t">' +
            esc(e.t) + '</span></span><span></span><span class="nums"><span class="n note" data-l="">' + (e.kind === "early" ? "Early close" : "Closed") + "</span></span></div></li>";
          return;
        }
        var cls = "row" + (e.when < now ? " past" : "") + (e.a ? " has" : "") + (e.u === nextU ? " next" : "");
        var status = e.st === "pending" ? "…" : e.st === "unconfirmed" ? "?" : "";
        var odds = e.o ? '<span class="olead o-t-' + e.o[0] + '">' + esc(e.o[0].charAt(0).toUpperCase() + e.o[0].slice(1)) + " " + e.o[1] + "%</span>" : "";
        html += '<li><a class="' + cls + '" href="e/' + esc(e.u) + '.html">' +
          '<span class="tm">' + esc(time(e.when)) + "</span>" +
          '<span class="ev"><span class="dot r-' + e.r.toLowerCase() + '"></span><span class="t">' + esc(e.t) + (e.p ? ' <span class="per">' + esc(e.p) + "</span>" : "") + "</span>" + (e.e ? '<span class="est">est.</span>' : "") + odds + "</span>" +
          imp(e.m) + '<span class="nums">' +
          '<span class="n a ' + (e.d ? "v-" + e.d : "") + '" data-l="Actual">' + esc(e.a || status) + "</span>" +
          '<span class="n" data-l="Fcst">' + esc(e.f || "") + "</span>" +
          '<span class="n" data-l="Prev">' + esc(e.pv || "") + "</span></span></a></li>";
      });
      html += "</ul></section>";
    });
    days.innerHTML = html;
  }

  function money(v) { if (v == null || v === "") return ""; var n = Number(v); return (n < 0 ? "−$" : "$") + Math.abs(n).toFixed(2); }
  function pct(v, dp) { if (v == null) return ""; return (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(dp == null ? 1 : dp) + "%"; }
  function cls(v) { return v == null ? "" : v > 0 ? "pos" : v < 0 ? "neg" : ""; }
  function big(v) { return v >= 1e9 ? "$" + (v / 1e9).toFixed(1) + "B" : "$" + Math.round(v / 1e6) + "M"; }
  function dash(v, f) { return v == null ? '<span class="na">–</span>' : f(v); }

  var seasons = [];
  var seasonBox = document.getElementById("season");
  function renderSeason() {
    if (!seasonBox || !seasons.length) return;
    var c = seasons.filter(function (x) { return x.key === state.season; })[0] || seasons[0];
    var tabs = seasons.length > 1 ? '<div class="seg" role="group" aria-label="Season">' + seasons.slice(0, 3).map(function (x) {
      return '<button data-season="' + esc(x.key) + '" class="' + (x.key === c.key ? "on" : "") + '">' + esc(x.key) + "</button>";
    }).join("") + "</div>" : "";
    var done = c.total ? Math.round(100 * c.reported / c.total) : 0;
    var html = '<div class="shead"><div><h2>' + esc(c.key) + ' earnings season</h2><p class="muted small">' +
      c.reported + " of " + c.total + " companies on this page have reported" + (c.reported < c.total ? ", the rest are scheduled" : "") +
      '.</p></div>' + tabs + '</div><div class="prog" aria-hidden="true"><span style="width:' + done + '%"></span></div>';
    var beatBar = c.reported ? '<div class="obar sbar" aria-hidden="true"><span class="o-cut" style="flex:' + c.beat + '"></span><span class="o-hold" style="flex:' + c.inline + '"></span><span class="o-hike" style="flex:' + c.miss + '"></span></div>' : "";
    html += '<ul class="stiles">' +
      '<li><span class="ml">Beat EPS estimates</span><b>' + dash(c.beat, function (v) { return v + "%"; }) + "</b>" + beatBar +
        '<span class="mv2">' + (c.reported ? c.inline + "% in line, " + c.miss + "% missed" : "None reported yet") + "</span></li>" +
      '<li><span class="ml">Median EPS surprise</span><b class="' + cls(c.surprise) + '">' + dash(c.surprise, pct) + '</b><span class="mv2">Actual vs analyst estimate</span></li>' +
      '<li><span class="ml">EPS growth, year on year</span><b class="' + cls(c.growth) + '">' + dash(c.growth, pct) + '</b><span class="mv2">Median, results plus estimates for the rest (' + c.growth_n + ")</span></li>" +
      '<li><span class="ml">Revenue growth, year on year</span><b class="' + cls(c.rev_growth) + '">' + dash(c.rev_growth, pct) + '</b><span class="mv2">Median of reported (' + c.rev_n + ")</span></li>" +
      '<li><span class="ml">Average stock move on the report</span><b class="pair"><span class="' + cls(c.move_beat) + '">' + dash(c.move_beat, pct) + '</span><span class="' + cls(c.move_miss) + '">' + dash(c.move_miss, pct) + "</span></b>" +
        '<span class="mv2 pair"><span>Beats</span><span>Misses</span></span></li></ul>';
    if (c.sectors && c.sectors.length > 1) {
      html += '<details class="sectors"><summary>By sector</summary><div class="tscroll"><table class="grid"><thead><tr><th>Sector</th><th>Reported</th><th>Beat</th><th>Surprise</th><th>EPS growth</th><th>Revenue growth</th></tr></thead><tbody>' +
        c.sectors.map(function (x) {
          return "<tr><th>" + esc(x.name) + "</th><td>" + x.reported + " of " + x.total + "</td><td>" + (x.beat == null ? "–" : x.beat + "%") +
            '</td><td class="' + cls(x.surprise) + '">' + (pct(x.surprise) || "–") + '</td><td class="' + cls(x.growth) + '">' + (pct(x.growth) || "–") +
            '</td><td class="' + cls(x.rev_growth) + '">' + (pct(x.rev_growth) || "–") + "</td></tr>";
        }).join("") + "</tbody></table></div></details>";
    }
    seasonBox.innerHTML = html;
    Array.prototype.forEach.call(seasonBox.querySelectorAll("[data-season]"), function (b) {
      b.addEventListener("click", function () { state.season = b.getAttribute("data-season"); renderSeason(); });
    });
  }

  function track(h) {
    if (!h || !h.length) return "";
    return '<span class="trk" title="Last ' + h.length + ' quarters, newest first">' + h.map(function (q) {
      return '<i class="' + (q[1] > 0 ? "b" : q[1] < 0 ? "m" : "") + '"></i>';
    }).join("") + "</span>";
  }

  function detail(e) {
    var items = [];
    function add(k, v) { if (v) items.push("<div><dt>" + k + "</dt><dd>" + v + "</dd></div>"); }
    add("Fiscal quarter", esc((e.fq || "").replace("/", " ")) + (e.sn ? ' <small>' + esc(e.sn) + " season</small>" : ""));
    add("Analyst estimate", e.est != null ? money(e.est) + (e.lo != null && e.hi != null ? ' <small>range ' + money(e.lo) + " to " + money(e.hi) + "</small>" : "") + (e.n ? " <small>" + esc(e.n) + " analysts</small>" : "") : "");
    if (e.eps == null && e.up != null) add("Revisions, last 4 weeks", '<span class="pos">' + e.up + ' up</span>, <span class="neg">' + e.dn + " down</span>");
    add("Same quarter last year", e.ly != null ? money(e.ly) + (e.g != null ? ' <small class="' + cls(e.g) + '">' + (e.eps == null ? "estimate implies " : "") + pct(e.g) + "</small>" : "") : "");
    if (e.eps != null) add("Revenue", e.rev ? big(e.rev) + (e.rg != null ? ' <small class="' + cls(e.rg) + '">' + pct(e.rg) + " vs a year ago</small>" : "") : '<span class="na">Not posted yet</span>');
    add("Sector", e.sec ? esc(e.sec) + (e.ind ? " <small>" + esc(e.ind) + "</small>" : "") : "");
    if (e.mv != null) add("Stock move", '<span class="' + cls(e.mv) + '">' + pct(e.mv) + "</span> <small>" + (e.time === "pre" || e.time === "post" ? "next session" : "close before to close after the report day") + "</small>");
    add("Market cap", e.cap ? "US$" + e.cap + "B" : "");
    var hist = (e.h || []).length ? '<div class="hist"><dt>Last ' + e.h.length + ' quarters</dt><dd><ol>' + e.h.map(function (q) {
      return '<li class="' + cls(q[1]) + '"><small>' + esc(q[0]) + "</small>" + (q[1] > 0 ? "Beat " : q[1] < 0 ? "Missed " : "Met ") + pct(q[1]) + "</li>";
    }).join("") + "</ol></dd></div>" : "";
    return '<dl class="edl">' + items.join("") + hist + "</dl>";
  }

  function renderEarnings() {
    weekLabel();
    renderSeason();
    var end = keyAdd(state.week, 7);
    var list = items.filter(function (e) { return e.key >= state.week && e.key < end; });
    if (!list.length) { earn.innerHTML = '<p class="empty">No big companies report this week.</p>'; return; }
    var html = "";
    group(list).forEach(function (g) {
      html += dayHead(g[0]);
      html += '<div class="ehead" aria-hidden="true"><span>Company</span><span>Time</span><span>EPS est.</span><span>EPS</span><span>Surprise</span><span>Growth</span><span>Move</span></div><ul class="erows">';
      g[1].sort(function (a, b) { return (a.when || 0) - (b.when || 0) || b.cap - a.cap; }).forEach(function (e) {
        var when = e.when ? time(e.when) : "TBC";
        var label = e.time === "pre" ? "Before open" : e.time === "post" ? "After close" : "Time not confirmed";
        var sc = cls(e.sur), rep = e.eps != null;
        html += '<li><details class="erow"><summary class="eline"><span class="co"><b>' + esc(e.sym) + track(e.h) + "</b><span>" + esc(e.name) + "</span></span>" +
          '<span class="et"><span>' + esc(when) + '</span><small>' + esc(label) + "</small></span>" +
          '<span class="n" data-l="Est">' + esc(money(e.est)) + "</span>" +
          '<span class="n a ' + sc + '" data-l="EPS">' + esc(money(e.eps)) + "</span>" +
          '<span class="n ' + sc + '" data-l="Surprise">' + esc(pct(e.sur)) + "</span>" +
          '<span class="n ' + (rep ? cls(e.g) : "est") + '" data-l="Growth">' + esc(pct(e.g, 0)) + "</span>" +
          '<span class="n ' + cls(e.mv) + '" data-l="Move">' + esc(pct(e.mv)) + "</span></summary>" + detail(e) + "</details></li>";
      });
      html += "</ul></section>";
    });
    earn.innerHTML = html;
  }

  var render = days ? renderCalendar : renderEarnings;
  function go(n) { state.week = n === 0 ? mondayOf(todayKey) : keyAdd(state.week, 7 * n); render(); }
  document.getElementById("prev").addEventListener("click", function () { go(-1); });
  document.getElementById("next").addEventListener("click", function () { go(1); });
  document.getElementById("today").addEventListener("click", function () { go(0); });
  document.addEventListener("keydown", function (ev) {
    if (ev.target.closest && ev.target.closest("input, textarea")) return;
    if (ev.key === "ArrowLeft") go(-1);
    if (ev.key === "ArrowRight") go(1);
  });
  Array.prototype.forEach.call(document.querySelectorAll(".chip"), function (c) {
    c.addEventListener("click", function () {
      var r = c.getAttribute("data-region"), i = state.regions.indexOf(r);
      if (i >= 0) state.regions.splice(i, 1); else state.regions.push(r);
      store.set("regions2", state.regions); render();
    });
  });
  Array.prototype.forEach.call(document.querySelectorAll(".seg button"), function (b) {
    b.addEventListener("click", function () { state.impact = Number(b.getAttribute("data-impact")); store.set("impact", state.impact); render(); });
  });

  var target = days || earn;
  fetch(days ? "events.json" : "earnings.json", { cache: "no-cache" }).then(function (r) { return r.json(); }).then(function (data) {
    var rows = Array.isArray(data) ? data : (data.rows || []);
    if (!Array.isArray(data)) {
      seasons = data.seasons || [];
      var def = seasons.filter(function (x) { return x.default; })[0];
      state.season = def ? def.key : (seasons[0] && seasons[0].key);
    }
    items = rows.map(function (e) {
      if (e.k === "hol") { e.key = e.date; e.when = null; return e; }
      if (e.s) { e.when = new Date(e.s); e.key = keyOf(e.when); } else { e.when = null; e.key = e.date; }
      return e;
    }).sort(function (a, b) { return a.key < b.key ? -1 : a.key > b.key ? 1 : ((a.when || 0) - (b.when || 0)) || ((b.m || 0) - (a.m || 0)); });
    render();
  }).catch(function () { target.innerHTML = '<p class="empty">Could not load the calendar. Refresh to try again.</p>'; });
})();
