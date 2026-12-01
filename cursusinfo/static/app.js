// Student UI enhancements. Everything works without JavaScript; this only makes it faster.
// 1. Filters update the results as you type (one small HTML fragment from the server, debounced).
// 2. A compare tray kept in localStorage, with a shareable /compare?c=... link.
(function () {
  "use strict";
  document.documentElement.classList.add("js");

  // ---------- instant filtering ----------
  var form = document.getElementById("filters");
  var results = document.getElementById("results");
  if (form && results) {
    var timer = null, controller = null;
    var update = function () {
      var params = new URLSearchParams(new FormData(form));
      Array.from(params.keys()).forEach(function (k) { if (!params.get(k)) params.delete(k); });
      var url = "/?" + params.toString();
      if (controller) controller.abort();
      controller = new AbortController();
      fetch(url, { headers: { "X-Partial": "1" }, signal: controller.signal })
        .then(function (r) { return r.text(); })
        .then(function (html) {
          results.innerHTML = html;
          history.replaceState(null, "", url);
          markCompare();
        })
        .catch(function (e) { if (e.name !== "AbortError") form.submit(); });
    };
    form.addEventListener("input", function (e) {
      clearTimeout(timer);
      timer = setTimeout(update, e.target.type === "search" ? 150 : 0);
    });
    form.addEventListener("submit", function (e) { e.preventDefault(); clearTimeout(timer); update(); });
  }

  // ---------- compare tray ----------
  var KEY = "cursusinfo.compare", MAX = 4;
  var load = function () { try { return JSON.parse(localStorage.getItem(KEY)) || []; } catch (e) { return []; } };
  var save = function (list) { try { localStorage.setItem(KEY, JSON.stringify(list)); } catch (e) {} };

  // Opening a compare link adopts its selection, so shared links work.
  if (location.pathname === "/compare") {
    var fromUrl = new URLSearchParams(location.search).getAll("c");
    if (fromUrl.length) save(fromUrl.slice(0, MAX));
  }

  function markCompare() {
    var list = load();
    document.querySelectorAll("[data-compare]").forEach(function (btn) {
      var on = list.indexOf(btn.dataset.compare) !== -1;
      btn.setAttribute("aria-pressed", on ? "true" : "false");
      btn.textContent = on ? "✓ In comparison" : "+ Compare";
    });
    var count = document.getElementById("compare-count");
    var link = document.getElementById("compare-link");
    if (count) { count.textContent = list.length; count.hidden = list.length === 0; }
    if (link) link.href = "/compare" + (list.length ? "?" + list.map(function (c) { return "c=" + encodeURIComponent(c); }).join("&") : "");
  }

  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-compare]");
    if (!btn) return;
    var list = load(), code = btn.dataset.compare, i = list.indexOf(code);
    if (i !== -1) list.splice(i, 1);
    else if (list.length >= MAX) { alert("You can compare up to " + MAX + " courses. Remove one first."); return; }
    else list.push(code);
    save(list);
    markCompare();
  });

  var diffBtn = document.getElementById("diff-only");
  if (diffBtn) diffBtn.addEventListener("click", function () {
    var t = document.querySelector("table.compare");
    var on = t.classList.toggle("diff-only");
    diffBtn.textContent = on ? "Show all rows" : "Show only differences";
  });

  // Small screens: fold the filters away unless some are in use.
  var panel = document.querySelector(".filter-panel");
  if (panel && window.matchMedia("(max-width: 600px)").matches && !/\(\d+ active\)/.test(panel.querySelector("summary").textContent)) {
    panel.open = false;
  }

  // Course timeline: on narrow screens it scrolls sideways; start at the teaching period.
  var tl = document.querySelector(".timeline-scroll");
  if (tl && tl.scrollWidth > tl.clientWidth) {
    var bar = tl.querySelector(".teach, .enrol");
    if (bar) {
      var svg = tl.querySelector("svg");
      var scale = svg.getBoundingClientRect().width / svg.viewBox.baseVal.width;
      tl.scrollLeft = Math.max(0, bar.x.baseVal.value * scale - 24);
    }
  }

  // Keep the tray in sync when "Remove" links on the compare page change the URL.
  markCompare();
})();
