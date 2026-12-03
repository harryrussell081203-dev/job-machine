// The sign-up, one screen at a time (templates/start.html, stage "steps").
//
// Underneath it is one ordinary form posting to /start, and with this file
// blocked every question is on one page and still works. This only:
//   - shows one step at a time, with Back, Next and the phone's own back;
//   - checks a step's boxes before moving on, so nobody finds out on the
//     last screen that the first was empty;
//   - turns job pills into the job box's text, radius taps into miles, and
//     the pay slider into the pay box, which is what the server reads;
//   - reads a CV the moment one is chosen (POST /start/cv), fills in every
//     box it can - never over something already typed - and says what it
//     filled and what is left. The file itself goes with the finished form.
// The server checks everything again with the same Profile as before.
(function () {
  var form = document.getElementById("flow");
  if (!form) return;
  var steps = [].slice.call(form.querySelectorAll(".fstep"));
  var total = steps.length;
  var cur = 1;

  form.classList.add("on");
  // Our own checks, step by step. The browser's would try to point at a box
  // on a hidden step and, finding it hidden, refuse to send without a word.
  form.noValidate = true;

  function pulseLater(name) {
    // pulse.js loads after this file; the first step's events can wait.
    if (window.rcPulse) return window.rcPulse(name);
    setTimeout(function () { window.rcPulse && window.rcPulse(name); }, 600);
  }

  function firstBad(step) {
    var boxes = step.querySelectorAll("input[required]");
    for (var i = 0; i < boxes.length; i++) {
      if (!boxes[i].checkValidity()) return boxes[i];
    }
    return null;
  }

  function complain(box) {
    var step = box.closest(".fstep");
    // The pay box is behind the slider; an unreadable figure needs it.
    if (box.name === "min_pay" && step) step.classList.add("typed");
    box.reportValidity();
    try { box.focus({ preventScroll: true }); } catch (e) {}
  }

  function show(n, how) {
    how = how || {};
    n = Math.max(1, Math.min(total, n));
    steps.forEach(function (s, i) { s.hidden = (i + 1 !== n); });
    cur = n;
    window.rcStep = n;
    window.rcSection && window.rcSection("start-" + n);
    if (n > 1) pulseLater("start:step:" + n);
    if (how.push) {
      try { history.pushState({ step: n, pushed: true }, "", "#step-" + n); } catch (e) {}
    }
    if (!how.stay) window.scrollTo(0, 0);
    if (how.focus) {
      var box = steps[n - 1].querySelector("input[type=text], input[type=tel], input[type=email]");
      if (box && !box.value && box.offsetParent) {
        try { box.focus({ preventScroll: true }); } catch (e) {}
      }
    }
  }

  function next() {
    var bad = firstBad(steps[cur - 1]);
    if (bad) return complain(bad);
    if (cur === 1) pulseLater("start:next");
    show(cur + 1, { push: true, focus: true });
  }

  form.addEventListener("click", function (ev) {
    if (ev.target.closest("[data-next]")) {
      ev.preventDefault();
      next();
    } else if (ev.target.closest("[data-back]")) {
      ev.preventDefault();
      // The phone's back and this one agree: a step this page added to the
      // history is undone there; otherwise (reopened on a refused answer)
      // it would leave the page, so step back in place instead.
      var st = history.state;
      if (st && st.pushed && st.step === cur) return history.back();
      show(cur - 1);
      try { history.replaceState({ step: cur }, ""); } catch (e) {}
    }
  });

  window.addEventListener("popstate", function (ev) {
    show((ev.state && ev.state.step) || 1);
  });

  // Return in a box moves on, as the button would, instead of sending a
  // half-filled form.
  form.addEventListener("keydown", function (ev) {
    if (ev.key !== "Enter" || ev.isComposing) return;
    if (ev.target.tagName !== "INPUT" || cur >= total) return;
    ev.preventDefault();
    next();
  });

  // Capture, so this runs before anything else listening for the submit
  // (the busy button, the counters) and they can see it was stopped.
  form.addEventListener("submit", function (ev) {
    for (var i = 0; i < steps.length; i++) {
      var bad = firstBad(steps[i]);
      if (bad) {
        ev.preventDefault();
        show(i + 1);
        complain(bad);
        return;
      }
    }
  }, true);

  // --- step 1: job pills write the job box --------------------------------
  var roleBox = form.querySelector('input[name="target_roles"]');
  var picks = [].slice.call(form.querySelectorAll("[data-pick]"));
  var countLine = document.getElementById("pickcount");
  var MOST = 3;

  function items() {
    return roleBox.value.split(",").map(function (s) { return s.trim(); })
                  .filter(Boolean);
  }
  function lower(s) { return s.toLowerCase(); }

  function syncPicks(full) {
    var have = items().map(lower);
    picks.forEach(function (p) {
      var on = have.indexOf(lower(p.getAttribute("data-pick"))) >= 0;
      p.classList.toggle("on", on);
      p.setAttribute("aria-pressed", on ? "true" : "false");
    });
    if (!countLine) return;
    countLine.classList.toggle("full", !!full);
    countLine.textContent = full ? "Three is plenty. Untap one to swap it."
      : have.length ? have.length + " of " + MOST + " picked" : "";
  }

  var pickBox = document.getElementById("picks");
  if (roleBox && pickBox) {
    pickBox.addEventListener("click", function (ev) {
      var p = ev.target.closest("[data-pick]");
      if (!p) return;
      var title = p.getAttribute("data-pick");
      var list = items();
      var at = list.map(lower).indexOf(lower(title));
      if (at >= 0) list.splice(at, 1);
      else if (list.length >= MOST) return syncPicks(true);
      else list.push(title);
      roleBox.value = list.join(", ");
      roleBox.dispatchEvent(new Event("input", { bubbles: true }));
    });
    roleBox.addEventListener("input", function () { syncPicks(false); });
    syncPicks(false);
  }

  // Titles a CV suggested go first in the pills, ready to tap.
  function addPicks(titles) {
    if (!pickBox) return;
    var have = picks.map(function (p) { return lower(p.getAttribute("data-pick")); });
    titles.slice().reverse().forEach(function (t) {
      if (!t || have.indexOf(lower(t)) >= 0) return;
      var b = document.createElement("button");
      b.type = "button";
      b.className = "pill lav fromcv";
      b.setAttribute("data-pick", t);
      b.setAttribute("aria-pressed", "false");
      b.textContent = t;
      pickBox.insertBefore(b, pickBox.firstChild);
      picks.unshift(b);
    });
    syncPicks(false);
  }

  // --- step 2: the CV ----------------------------------------------------
  var cvInput = document.getElementById("cvfile");
  var cvState = document.getElementById("cvstate");
  var cvLabel = document.getElementById("cvlabel");

  function fill(name, value) {
    var el = form.querySelector('input[name="' + name + '"]');
    if (!el || !value || el.value.trim()) return false;
    el.value = value;
    el.classList.add("fromcv");
    el.dispatchEvent(new Event("input", { bubbles: true }));
    return true;
  }

  function list(id, lines) {
    var ul = document.getElementById(id);
    if (!ul) return;
    ul.textContent = "";
    lines.forEach(function (line) {
      var li = document.createElement("li");
      li.textContent = line;
      ul.appendChild(li);
    });
  }

  function useReading(data) {
    var f = data.fields || {};
    ["name", "email", "phone", "location", "target_roles",
     "last_title", "last_org"].forEach(function (k) { fill(k, f[k]); });
    if (f.level && !form.querySelector('input[name="level"]:checked')) {
      var lvl = form.querySelector('input[name="level"][value="' + f.level + '"]');
      if (lvl) lvl.checked = true;
    }
    if (data.history && data.history.length) {
      document.getElementById("cv_history").value = JSON.stringify(data.history);
    }
    if (data.qualifications && data.qualifications.length) {
      document.getElementById("cv_quals").value = JSON.stringify(data.qualifications);
    }
    addPicks(data.roles || []);
    list("cvfilled", data.filled && data.filled.length ? data.filled
                                                        : ["Nothing we could read"]);
    list("cvleft", data.left || []);
    var box = document.getElementById("cvresult");
    if (box) box.hidden = false;
  }

  if (cvInput) cvInput.addEventListener("change", function () {
    var file = cvInput.files && cvInput.files[0];
    if (!file) return;
    if (cvLabel) cvLabel.textContent = file.name;
    cvState.className = "cvstate";
    cvState.textContent = "Reading your CV\u2026 about ten seconds.";
    var body = new FormData();
    body.append("cv", file);
    fetch("/start/cv", { method: "POST", body: body, credentials: "same-origin" })
      .then(function (r) { return r.json().then(function (d) { return [r.ok, d]; }); })
      .then(function (res) {
        var ok = res[0], data = res[1] || {};
        if (!ok) {
          cvState.className = "cvstate bad";
          cvState.textContent = data.error || "That file could not be used.";
          cvInput.value = "";
          if (cvLabel) cvLabel.textContent = "Upload my CV";
          return;
        }
        useReading(data);
        cvState.textContent = data.read
          ? "Done. Check each step: anything wrong, just change it."
          : "Your CV is kept and goes with every letter, but we couldn't read it just now. Fill in the next steps.";
      })
      .catch(function () {
        cvState.className = "cvstate bad";
        cvState.textContent = "Couldn't send it just now. Try again, or type it in instead.";
      });
  });

  // --- step 2: the miles chosen change what the town line says ------------
  var place = form.querySelector('input[name="location"]');
  form.querySelectorAll('input[name="radius"]').forEach(function (r) {
    r.addEventListener("change", function () {
      if (place && place.value.trim()) {
        place.dispatchEvent(new Event("input", { bubbles: true }));
      }
    });
  });

  // --- step 4: the pay slider writes the pay box --------------------------
  var payBox = form.querySelector('input[name="min_pay"]');
  var slide = document.getElementById("payslide");
  var big = document.getElementById("paybig");
  var per = document.getElementById("payper");
  var lo = document.getElementById("paylo");
  var hi = document.getElementById("payhi");
  var units = [].slice.call(form.querySelectorAll("[data-unit]"));
  // Whole pounds an hour: the floor is kept in whole pounds, rounded up, so
  // a slider offering £12.50 would quietly mean £13.
  var RANGE = {
    year: { min: 15000, max: 100000, step: 1000, start: 25000,
            lo: "£15k", hi: "£100k", per: "a year, ideally" },
    hour: { min: 11, max: 40, step: 1, start: 13,
            lo: "£11", hi: "£40", per: "an hour, ideally" }
  };
  var unit = "year";

  function money(v) { return "£" + Number(v).toLocaleString("en-GB"); }

  function paint(write) {
    var r = RANGE[unit], v = Number(slide.value);
    big.textContent = money(v);
    per.textContent = r.per;
    slide.style.setProperty("--f", ((v - r.min) / (r.max - r.min) * 100) + "%");
    slide.setAttribute("aria-valuetext", money(v) + (unit === "year" ? " a year" : " an hour"));
    if (write) {
      payBox.value = String(v);
      payBox.dispatchEvent(new Event("input", { bubbles: true }));
    }
  }

  function setUnit(u, value, write) {
    unit = u;
    var r = RANGE[u];
    slide.min = r.min; slide.max = r.max; slide.step = r.step;
    slide.value = value != null ? value : r.start;
    lo.textContent = r.lo; hi.textContent = r.hi;
    units.forEach(function (b) {
      b.setAttribute("aria-pressed", b.getAttribute("data-unit") === u ? "true" : "false");
    });
    paint(write);
  }

  // The same reading as app/understood.py: under 200 is an hourly rate.
  function payValue(raw) {
    var t = (raw || "").toLowerCase().replace(/£|,/g, "")
      .replace(/per hour|an hour|per year|a year|p\.a\.|\/hr|\/h|p\/h|ph|pa/g, "").trim();
    var k = /k$/.test(t);
    t = t.replace(/k+$/, "").trim();
    if (!/^\d+(\.\d+)?$/.test(t)) return 0;
    return parseFloat(t) * (k ? 1000 : 1);
  }

  if (payBox && slide) {
    var had = payValue(payBox.value);
    if (!payBox.value.trim()) {
      setUnit("year", null, true);
    } else if (had) {
      var u = had < 200 ? "hour" : "year", r = RANGE[u];
      var fits = had >= r.min && had <= r.max && (had - r.min) % r.step === 0;
      setUnit(u, fits ? had : null, false);
      if (!fits) slide.closest(".fstep").classList.add("typed");
    } else {
      setUnit("year", null, false);
      slide.closest(".fstep").classList.add("typed");
    }
    slide.addEventListener("input", function () { paint(true); });
    units.forEach(function (b) {
      b.addEventListener("click", function () {
        setUnit(b.getAttribute("data-unit"), null, true);
      });
    });
    var exact = form.querySelector("[data-paytype]");
    if (exact) exact.addEventListener("click", function () {
      exact.closest(".fstep").classList.add("typed");
      try { payBox.focus(); payBox.select(); } catch (e) {}
    });
  }

  // --- where to open ------------------------------------------------------
  // A refused answer reopens on its own step (the server says which);
  // coming back to the page reopens where it was left.
  var open = parseInt(form.getAttribute("data-open"), 10) || 1;
  if (open === 1 && history.state && history.state.step) open = history.state.step;
  try { history.replaceState({ step: open }, ""); } catch (e) {}
  show(open, { stay: true });
})();
