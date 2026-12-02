// Anonymous counts from the landing and sign-up pages: how far down people
// get, which button they tap, which step they leave on. Each is a fixed name
// added to a tally (see app/pulse.py); nothing identifies the reader, and a
// browser that blocks this changes nothing about how the page works.
(function () {
  var sent = {};
  function pulse(name) {
    if (sent[name]) return;
    sent[name] = true;
    var body = JSON.stringify({ e: name });
    try {
      if (navigator.sendBeacon) {
        navigator.sendBeacon("/pulse", new Blob([body], { type: "application/json" }));
      } else {
        fetch("/pulse", { method: "POST", body: body, keepalive: true,
                          headers: { "Content-Type": "application/json" } });
      }
    } catch (e) {}
  }
  window.rcPulse = pulse;

  var page = document.body.getAttribute("data-pulse-page") || "";

  // Buttons and links marked data-pulse="land:cta:hero" and so on.
  document.addEventListener("click", function (ev) {
    var el = ev.target.closest && ev.target.closest("[data-pulse]");
    if (el) pulse(el.getAttribute("data-pulse"));
  }, true);

  // For visitors who accepted the cookie only: which section was on screen
  // when they left, and after how long. Nothing is sent for anybody else.
  var started = Date.now(), current = (page === "landing") ? "hero"
      : page === "start-steps" ? "start-" + (window.rcStep || 1)
      : page.indexOf("start") === 0 ? (page === "start-check" ? "start-check" : "start")
      : "other";
  // The sign-up's steps say which one is on screen (static/flow.js).
  window.rcSection = function (s) { current = s; };
  function consented() { return document.body.getAttribute("data-consent") === "yes"; }
  if ("IntersectionObserver" in window) {
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (en) {
        if (en.isIntersecting) current = en.target.getAttribute("data-section");
      });
    }, { rootMargin: "-40% 0px -55% 0px" });
    document.querySelectorAll("[data-section]").forEach(function (el) { io.observe(el); });
  }
  var leftSent = false;
  window.addEventListener("pagehide", function () {
    if (leftSent || !consented()) return;
    leftSent = true;
    var body = JSON.stringify({ k: "left", s: current, p: location.pathname,
                                t: Math.round((Date.now() - started) / 1000) });
    try { navigator.sendBeacon("/j", new Blob([body], { type: "application/json" })); } catch (e) {}
  });

  if (page === "landing") {
    var marks = [25, 50, 75, 100];
    var onScroll = function () {
      var doc = document.documentElement;
      var seen = (window.scrollY + window.innerHeight) / Math.max(1, doc.scrollHeight);
      marks.forEach(function (m) {
        if (seen * 100 >= m - 2) pulse("land:scroll:" + m);
      });
    };
    window.addEventListener("scroll", onScroll, { passive: true });
    var finder = document.querySelector("form[action='/find']");
    if (finder) finder.addEventListener("focusin", function () { pulse("land:try"); });
  }

  if (page === "start-describe" || page === "start-check" || page === "start-steps") {
    var submitted = false;
    document.querySelectorAll("form").forEach(function (f) {
      f.addEventListener("submit", function (ev) {
        if (ev.defaultPrevented) return;   // stopped: a box still to fill
        submitted = true;
        if ((f.getAttribute("action") || "").indexOf("/start/read") === 0) pulse("start:next");
      });
    });
    var about = document.getElementById("about");
    if (about) about.addEventListener("input", function () { pulse("start:typing"); });
    var steps = document.getElementById("flow");
    if (steps) steps.addEventListener("input", function () { pulse("start:typing"); });
    // Leaving without sending it: on a phone this is the tab being switched
    // or closed, which is exactly when pagehide fires.
    window.addEventListener("pagehide", function () {
      if (submitted) return;
      if (page === "start-check") return pulse("start:left:check");
      if (page === "start-steps") return pulse("start:left:step-" + (window.rcStep || 1));
      pulse(about && about.value.trim() ? "start:left:describe-typed"
                                        : "start:left:describe-empty");
    });
  }
})();
