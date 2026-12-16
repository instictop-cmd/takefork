/* Marlow mock waitlist — staged sample (fictional product, no network). */
(function () {
  "use strict";

  var PROGRESS_MS = 1060;
  var RESET_NOTE_MS = 3200;
  var EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
  var TYPED_EMAIL = "demo@example.test";

  var root = document.documentElement;
  var app = document.getElementById("app");
  var form = document.getElementById("waitlist-form");
  var emailInput = document.getElementById("email");
  var joinBtn = document.getElementById("join-btn");
  var retryBtn = document.getElementById("retry-btn");
  var resetNote = document.getElementById("reset-note");
  var formSub = document.getElementById("form-sub");
  var progressEl = document.getElementById("progress");
  var progressFill = document.getElementById("progress-fill");
  var progressPct = document.getElementById("progress-pct");
  var progressEmail = document.getElementById("progress-email");
  var successEmail = document.getElementById("success-email");
  var steps = Array.prototype.slice.call(document.querySelectorAll("#steps .step"));
  var views = {
    form: document.querySelector('[data-view="form"]'),
    progress: document.querySelector('[data-view="progress"]'),
    error: document.querySelector('[data-view="error"]'),
    success: document.querySelector('[data-view="success"]')
  };

  var state = "email";
  var attempt = 1;
  var t0 = null;
  var events = [];
  var progressStartedAt = 0;
  var progressTimer = null;
  var progressRaf = null;
  var resetNoteTimer = null;

  function record(name, detail) {
    var item = {
      name: name,
      detail: detail || null,
      timeline_ms: t0 === null ? null : Math.round((performance.now() - t0) * 10) / 10,
      wall_ms: Math.round(performance.now() * 10) / 10
    };
    events.push(item);
  }

  function showView(name) {
    Object.keys(views).forEach(function (key) {
      views[key].classList.toggle("is-active", key === name);
    });
  }

  function showResetNote(visible) {
    resetNote.hidden = !visible;
    formSub.hidden = visible;
  }

  function setSteps(list) {
    // list: array of 3 strings among "", "is-active", "is-done", "is-error", "is-success"
    steps.forEach(function (step, index) {
      step.classList.remove("is-active", "is-done", "is-error", "is-success");
      var cls = list[index] || "";
      if (cls) {
        cls.split(" ").forEach(function (name) {
          step.classList.add(name);
        });
      }
    });
  }

  function stopProgressLoop() {
    if (progressTimer !== null) {
      clearTimeout(progressTimer);
      progressTimer = null;
    }
    if (progressRaf !== null) {
      cancelAnimationFrame(progressRaf);
      progressRaf = null;
    }
  }

  function paintProgress(fraction) {
    var pct = Math.max(0, Math.min(100, Math.round(fraction * 100)));
    progressFill.style.width = pct + "%";
    progressPct.textContent = pct + "%";
    progressEl.setAttribute("aria-valuenow", String(pct));
  }

  function tickProgress() {
    var elapsed = performance.now() - progressStartedAt;
    paintProgress(Math.min(1, elapsed / PROGRESS_MS));
    if (elapsed < PROGRESS_MS) {
      progressRaf = requestAnimationFrame(tickProgress);
    }
  }

  function startSubmit() {
    if (state !== "email") {
      return;
    }
    var email = emailInput.value.trim();
    if (!EMAIL_RE.test(email)) {
      emailInput.focus();
      return;
    }
    stopProgressLoop();
    state = "submitting";
    app.dataset.state = "submitting";
    app.dataset.attempt = String(attempt);
    if (resetNoteTimer !== null) {
      clearTimeout(resetNoteTimer);
      resetNoteTimer = null;
    }
    showResetNote(false);
    progressEmail.textContent = email;
    paintProgress(0);
    setSteps(["is-done", "is-active", ""]);
    showView("progress");
    record("join_clicked", { attempt: attempt, email: email });
    record("progress_started", { attempt: attempt });
    progressStartedAt = performance.now();
    progressRaf = requestAnimationFrame(tickProgress);
    progressTimer = setTimeout(finishProgress, PROGRESS_MS);
  }

  function finishProgress() {
    stopProgressLoop();
    paintProgress(1);
    if (attempt === 1) {
      state = "error";
      app.dataset.state = "error";
      setSteps(["is-done", "is-error", ""]);
      showView("error");
      record("error_shown", { attempt: attempt });
    } else {
      state = "success";
      app.dataset.state = "success";
      successEmail.textContent = emailInput.value.trim() || TYPED_EMAIL;
      setSteps(["is-done", "is-done", "is-success"]);
      showView("success");
      record("success_shown", { attempt: attempt });
    }
  }

  function resetToStart() {
    stopProgressLoop();
    state = "email";
    attempt = 2;
    app.dataset.state = "email";
    app.dataset.attempt = "2";
    emailInput.value = "";
    paintProgress(1);
    setSteps(["is-active", "", ""]);
    showView("form");
    showResetNote(true);
    record("reset_clicked", { next_attempt: attempt });
    if (resetNoteTimer !== null) {
      clearTimeout(resetNoteTimer);
    }
    resetNoteTimer = setTimeout(function () {
      showResetNote(false);
      resetNoteTimer = null;
      record("reset_notice_hidden", null);
    }, RESET_NOTE_MS);
    if (document.activeElement && document.activeElement.blur) {
      document.activeElement.blur();
    }
  }

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    startSubmit();
  });

  retryBtn.addEventListener("click", function () {
    if (state !== "error") {
      return;
    }
    resetToStart();
  });

  emailInput.addEventListener("focus", function () {
    record("email_focus", { attempt: attempt });
  });

  emailInput.addEventListener("blur", function () {
    record("email_blur", { attempt: attempt });
  });

  // ---------- Capture hooks ----------
  window.__events = events;
  window.__getEvents = function () {
    return events.slice();
  };
  window.__getState = function () {
    return { state: state, attempt: attempt, t0: t0 };
  };
  window.__recordEvent = function (name, detail) {
    record(name, detail || null);
  };
  window.__beginStage = function () {
    events.length = 0;
    t0 = performance.now();
    root.dataset.phase = "running";
    record("stage_begin", null);
    return t0;
  };
  window.__now = function () {
    return t0 === null ? null : performance.now() - t0;
  };

  // ---------- Custom cursor overlay driven by real mouse events ----------
  var cursor = document.getElementById("cursor");
  var CURSOR_TIP_X = 4;
  var CURSOR_TIP_Y = 2.5;
  var cursorX = 0;
  var cursorY = 0;

  function moveCursorTo(x, y) {
    cursorX = x;
    cursorY = y;
    cursor.style.transform =
      "translate3d(" + (x - CURSOR_TIP_X) + "px, " + (y - CURSOR_TIP_Y) + "px, 0)";
  }

  function spawnRipple(x, y) {
    var ripple = document.createElement("div");
    ripple.className = "ripple";
    ripple.style.left = x + "px";
    ripple.style.top = y + "px";
    document.body.appendChild(ripple);
    window.setTimeout(function () {
      if (ripple.parentNode) {
        ripple.parentNode.removeChild(ripple);
      }
    }, 520);
  }

  document.addEventListener(
    "mousemove",
    function (event) {
      moveCursorTo(event.clientX, event.clientY);
    },
    { passive: true }
  );

  document.addEventListener(
    "mousedown",
    function (event) {
      moveCursorTo(event.clientX, event.clientY);
      cursor.classList.add("is-down");
      spawnRipple(event.clientX, event.clientY);
    },
    true
  );

  document.addEventListener(
    "mouseup",
    function (event) {
      moveCursorTo(event.clientX, event.clientY);
      cursor.classList.remove("is-down");
    },
    true
  );

  document.addEventListener("dragstart", function (event) {
    event.preventDefault();
  });

  window.addEventListener("blur", function () {
    cursor.classList.remove("is-down");
  });

  // Initialize.
  moveCursorTo(980, 610);
  app.dataset.state = state;
  app.dataset.attempt = String(attempt);
})();
