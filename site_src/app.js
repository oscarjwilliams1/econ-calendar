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

  function money(v) { if (v == null) return ""; var n = Number(v); return (n < 0 ? "−$" : "$") + Math.abs(n).toFixed(2); }
  function pct(v) { if (v == null) return ""; return (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(1) + "%"; }

  function renderEarnings() {
    weekLabel();
    var end = keyAdd(state.week, 7);
    var list = items.filter(function (e) { return e.key >= state.week && e.key < end; });
    if (!list.length) { earn.innerHTML = '<p class="empty">No large companies report this week.</p>'; return; }
    var html = "";
    group(list).forEach(function (g) {
      html += dayHead(g[0]);
      html += '<div class="ehead" aria-hidden="true"><span>Company</span><span>Time</span><span>EPS est.</span><span>EPS</span><span>Surprise</span><span>Move</span></div><ul class="erows">';
      g[1].sort(function (a, b) { return (a.when || 0) - (b.when || 0) || b.cap - a.cap; }).forEach(function (e) {
        var when = e.when ? time(e.when) : "TBC";
        var label = e.time === "pre" ? "Before open" : e.time === "post" ? "After close" : "Time not confirmed";
        var sc = e.sur == null ? "" : e.sur > 0 ? "pos" : e.sur < 0 ? "neg" : "";
        var mc = e.mv == null ? "" : e.mv > 0 ? "pos" : e.mv < 0 ? "neg" : "";
        html += '<li class="erow"><span class="co"><b>' + esc(e.sym) + "</b><span>" + esc(e.name) + "</span></span>" +
          '<span class="et"><span>' + esc(when) + '</span><small>' + esc(label) + "</small></span>" +
          '<span class="n" data-l="Est">' + esc(money(e.est)) + "</span>" +
          '<span class="n a ' + sc + '" data-l="EPS">' + esc(money(e.eps)) + "</span>" +
          '<span class="n ' + sc + '" data-l="Surprise">' + esc(pct(e.sur)) + "</span>" +
          '<span class="n ' + mc + '" data-l="Move">' + esc(pct(e.mv)) + "</span></li>";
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
  fetch(days ? "events.json" : "earnings.json", { cache: "no-cache" }).then(function (r) { return r.json(); }).then(function (rows) {
    items = rows.map(function (e) {
      if (e.k === "hol") { e.key = e.date; e.when = null; return e; }
      if (e.s) { e.when = new Date(e.s); e.key = keyOf(e.when); } else { e.when = null; e.key = e.date; }
      return e;
    }).sort(function (a, b) { return a.key < b.key ? -1 : a.key > b.key ? 1 : ((a.when || 0) - (b.when || 0)) || ((b.m || 0) - (a.m || 0)); });
    render();
  }).catch(function () { target.innerHTML = '<p class="empty">Could not load the calendar. Refresh to try again.</p>'; });
})();
