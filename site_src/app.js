(function () {
  "use strict";
  var store = {
    get: function (k, d) { try { var v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
    set: function (k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* private mode */ } }
  };
  var tz = Intl.DateTimeFormat().resolvedOptions().timeZone;

  function tzName(d) {
    try {
      var p = new Intl.DateTimeFormat("en-AU", { timeZoneName: "short" }).formatToParts(d);
      for (var i = 0; i < p.length; i++) if (p[i].type === "timeZoneName") return p[i].value;
    } catch (e) {}
    return tz;
  }
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }
  function monday(d) { var x = new Date(d.getFullYear(), d.getMonth(), d.getDate()); var w = (x.getDay() + 6) % 7; x.setDate(x.getDate() - w); return x; }
  function addDays(d, n) { var x = new Date(d); x.setDate(x.getDate() + n); return x; }
  function dayKey(d) { return d.getFullYear() + "-" + (d.getMonth() + 1) + "-" + d.getDate(); }
  var fTime = new Intl.DateTimeFormat("en-AU", { hour: "numeric", minute: "2-digit" });
  var fDay = new Intl.DateTimeFormat("en-AU", { weekday: "long", day: "numeric", month: "long" });
  var fShort = new Intl.DateTimeFormat("en-AU", { day: "numeric", month: "short" });

  // Event pages: show times in the viewer's own timezone.
  var fFull = new Intl.DateTimeFormat("en-AU", { weekday: "long", day: "numeric", month: "long", year: "numeric", hour: "numeric", minute: "2-digit" });
  Array.prototype.forEach.call(document.querySelectorAll("time.lt"), function (el) {
    var d = new Date(el.getAttribute("datetime"));
    if (!isNaN(d)) el.textContent = fFull.format(d) + " " + tzName(d);
  });
  Array.prototype.forEach.call(document.querySelectorAll("button.copy"), function (b) {
    b.addEventListener("click", function () {
      var t = b.getAttribute("data-copy");
      var done = function () { var o = b.textContent; b.textContent = "Copied"; setTimeout(function () { b.textContent = o; }, 1400); };
      if (navigator.clipboard) navigator.clipboard.writeText(t).then(done, function () { window.prompt("Copy this link", t); });
      else window.prompt("Copy this link", t);
    });
  });

  var days = document.getElementById("days");
  if (!days) return;

  var state = {
    week: monday(new Date()),
    regions: store.get("regions", ["US", "AU", "CN", "UK", "EA"]),
    impact: store.get("impact", 2)
  };
  var events = [];

  function syncControls() {
    Array.prototype.forEach.call(document.querySelectorAll(".chip"), function (c) {
      var on = state.regions.indexOf(c.getAttribute("data-region")) >= 0;
      c.classList.toggle("on", on); c.setAttribute("aria-pressed", on);
    });
    Array.prototype.forEach.call(document.querySelectorAll(".seg button"), function (b) {
      var on = Number(b.getAttribute("data-impact")) === state.impact;
      b.classList.toggle("on", on); b.setAttribute("aria-pressed", on);
    });
  }

  function render() {
    syncControls();
    var start = state.week, end = addDays(start, 7), now = new Date();
    var thisWeek = monday(now).getTime() === start.getTime();
    document.getElementById("week-label").textContent = thisWeek ? "This week" :
      fShort.format(start) + " – " + fShort.format(addDays(start, 6)) + " " + addDays(start, 6).getFullYear();
    document.getElementById("tz-label").textContent = "Times in your timezone (" + tzName(now) + ")";
    var list = events.filter(function (e) {
      return e.when >= start && e.when < end && state.regions.indexOf(e.r) >= 0 && e.m >= state.impact;
    });
    if (!list.length) { days.innerHTML = '<p class="empty">No releases match this week.</p>'; return; }
    var nextUid = null;
    for (var i = 0; i < list.length; i++) if (list[i].when > now) { nextUid = list[i].u; break; }
    var groups = {}, order = [];
    list.forEach(function (e) { var k = dayKey(e.when); if (!groups[k]) { groups[k] = []; order.push(k); } groups[k].push(e); });
    var html = "";
    order.forEach(function (k) {
      var g = groups[k], d = g[0].when, isToday = dayKey(now) === k;
      html += '<section class="day' + (isToday ? " today" : "") + '"><h2>' + esc(fDay.format(d)) + (isToday ? '<span class="muted">Today</span>' : "") + '</h2>';
      html += '<div class="head" aria-hidden="true"><span>Time</span><span>Release</span><span></span><span>Actual</span><span>Forecast</span><span>Previous</span></div><ul class="rows">';
      g.forEach(function (e) {
        var cls = "row" + (e.when < now ? " past" : "") + (e.a ? " has" : "") + (e.u === nextUid ? " next" : "");
        var imp = '<span class="imp" title="' + (e.m === 3 ? "High" : "Medium") + ' impact">' + [0, 1, 2].map(function (i) { return i < e.m ? '<i class="on"></i>' : "<i></i>"; }).join("") + "</span>";
        var status = e.st === "pending" ? "…" : e.st === "unconfirmed" ? "?" : "";
        html += '<li><a class="' + cls + '" href="e/' + esc(e.u) + '.html">' +
          '<span class="tm">' + esc(fTime.format(e.when)) + "</span>" +
          '<span class="ev"><span class="dot r-' + e.r.toLowerCase() + '"></span><span class="t">' + esc(e.t) + "</span>" + (e.e ? '<span class="est">est.</span>' : "") + "</span>" +
          imp + '<span class="nums">' +
          '<span class="n a ' + (e.d ? "v-" + e.d : "") + '" data-l="Actual">' + esc(e.a || status) + "</span>" +
          '<span class="n" data-l="Fcst">' + esc(e.f || "") + "</span>" +
          '<span class="n" data-l="Prev">' + esc(e.p || "") + "</span></span></a></li>";
      });
      html += "</ul></section>";
    });
    days.innerHTML = html;
  }

  document.getElementById("prev").addEventListener("click", function () { state.week = addDays(state.week, -7); render(); });
  document.getElementById("next").addEventListener("click", function () { state.week = addDays(state.week, 7); render(); });
  document.getElementById("today").addEventListener("click", function () { state.week = monday(new Date()); render(); });
  document.addEventListener("keydown", function (ev) {
    if (ev.target.closest && ev.target.closest("input, textarea")) return;
    if (ev.key === "ArrowLeft") { state.week = addDays(state.week, -7); render(); }
    if (ev.key === "ArrowRight") { state.week = addDays(state.week, 7); render(); }
  });
  Array.prototype.forEach.call(document.querySelectorAll(".chip"), function (c) {
    c.addEventListener("click", function () {
      var r = c.getAttribute("data-region"), i = state.regions.indexOf(r);
      if (i >= 0) state.regions.splice(i, 1); else state.regions.push(r);
      store.set("regions", state.regions); render();
    });
  });
  Array.prototype.forEach.call(document.querySelectorAll(".seg button"), function (b) {
    b.addEventListener("click", function () { state.impact = Number(b.getAttribute("data-impact")); store.set("impact", state.impact); render(); });
  });

  fetch("events.json", { cache: "no-cache" }).then(function (r) { return r.json(); }).then(function (rows) {
    events = rows.map(function (e) { e.when = new Date(e.s); return e; }).sort(function (a, b) { return a.when - b.when || b.m - a.m; });
    render();
  }).catch(function () { days.innerHTML = '<p class="empty">Could not load the calendar. Refresh to try again.</p>'; });
})();
