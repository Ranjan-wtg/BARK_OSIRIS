// Back-office edit form: live completeness and "still missing" list, and a warning
// before leaving with unsaved changes. The server repeats every check on save.
(function () {
  "use strict";
  var form = document.getElementById("edit-form");
  if (!form) return;
  var meter = document.querySelector("#completeness-panel meter");
  var meterText = document.querySelector("#completeness-panel .meter-text");
  var list = document.getElementById("missing-list");
  var dirty = false;

  function filled(field) {
    var boxes = field.querySelectorAll("input[type=checkbox]");
    if (boxes.length) return Array.from(boxes).some(function (b) { return b.checked; });
    var el = field.querySelector("input, textarea, select");
    return !!(el && el.value.trim());
  }

  function update() {
    var fields = Array.from(form.querySelectorAll(".field[data-counts='1']"));
    var missing = fields.filter(function (f) { return !filled(f); });
    var pct = fields.length ? Math.round(100 * (fields.length - missing.length) / fields.length) : 100;
    if (meter) { meter.value = pct; meter.setAttribute("aria-label", pct + "% complete"); }
    if (meterText) meterText.textContent = pct + "%";
    list.textContent = "";
    if (!missing.length) {
      var ok = document.createElement("p");
      ok.className = "ok";
      ok.textContent = "Everything is filled in. You can publish.";
      list.appendChild(ok);
      return;
    }
    var p = document.createElement("p");
    p.textContent = "Still missing:";
    var ul = document.createElement("ul");
    missing.forEach(function (f) {
      var li = document.createElement("li");
      var a = document.createElement("a");
      a.href = "#f-" + f.dataset.key;
      a.textContent = f.dataset.label;
      li.appendChild(a);
      if (f.dataset.required === "1") {
        var tag = document.createElement("span");
        tag.className = "req";
        tag.textContent = "Required";
        li.appendChild(document.createTextNode(" "));
        li.appendChild(tag);
      }
      ul.appendChild(li);
    });
    list.appendChild(p);
    list.appendChild(ul);
  }

  form.addEventListener("input", function () { dirty = true; update(); });
  form.addEventListener("submit", function () { dirty = false; });
  window.addEventListener("beforeunload", function (e) { if (dirty) { e.preventDefault(); e.returnValue = ""; } });

  var summary = document.getElementById("error-summary");
  if (summary) summary.focus();
  update();
})();
