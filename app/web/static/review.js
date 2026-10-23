// The joint review page, and test mode, which looks and works the same.
// Everything shown is rendered by the server; this
// switches what is visible, zooms and rotates photos, manages the findings
// rows, asks the server what a typed line means, loads the sheets ahead of
// time, and guards against double submits and lost edits. Every form also
// works without it.
(function () {
  "use strict";

  function $(sel, root) { return (root || document).querySelector(sel); }
  function $all(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }
  function idle(fn) { (window.requestIdleCallback || function (f) { return setTimeout(f, 200); })(fn); }

  document.documentElement.classList.add("js");

  // Every form asks first and refuses a second submit: app.js, on every page.
  var guard = window.riserGuard || function () {};

  // ---- photos fade in rather than pop ----------------------------------------
  $all("img").forEach(function (img) {
    if (img.complete) { img.classList.add("is-loaded"); return; }
    img.addEventListener("load", function () { img.classList.add("is-loaded"); });
    img.addEventListener("error", function () { img.classList.add("is-loaded"); });
  });

  // ---- photo types ------------------------------------------------------------
  var order = $all("[data-type-tab]").map(function (b) { return b.getAttribute("data-type-tab"); });
  var shownField = $("[data-shown-type]");
  function showType(type) {
    $all("[data-type-tab]").forEach(function (b) {
      var on = b.getAttribute("data-type-tab") === type;
      b.classList.toggle("is-active", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
    $all("[data-type-panel]").forEach(function (p) {
      p.hidden = p.getAttribute("data-type-panel") !== type;
    });
    $all("[data-shown-type]").forEach(function (f) { f.value = type; });
    var url = new URL(window.location.href);
    url.searchParams.set("type", type);
    url.searchParams.delete("notice");
    url.searchParams.delete("error");
    history.replaceState(null, "", url);
  }
  $all("[data-type-tab]").forEach(function (b) {
    b.addEventListener("click", function () { showType(b.getAttribute("data-type-tab")); });
  });
  $all("[data-step]").forEach(function (b) {
    b.addEventListener("click", function () {
      var panel = b.closest("[data-type-panel]").getAttribute("data-type-panel");
      var i = order.indexOf(panel) + parseInt(b.getAttribute("data-step"), 10);
      showType(order[(i + order.length) % order.length]);
    });
  });

  // ---- sheets: all fetched in the background as soon as the page is up, so
  // switching between them is instant and nothing on the page jumps. Each is
  // shown as its fields, or as Excel draws it; the Excel drawing is fetched
  // only when someone asks for it. The choice is remembered. --------------
  var sheetMode = "fields";
  try { sheetMode = localStorage.getItem("sheet-mode") === "excel" ? "excel" : "fields"; } catch (e) { /* private window */ }

  function fill(box, url, panel) {
    if (!box || !url || box.getAttribute("data-loaded")) return Promise.resolve();
    box.setAttribute("data-loaded", "1");
    return fetch(url, { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.text() : Promise.reject(r.status); })
      .then(function (html) { box.innerHTML = html; panel.classList.add("is-ready"); fitSheet(panel); })
      .catch(function () {
        box.removeAttribute("data-loaded");
        box.innerHTML = '<p class="alert card-alert">The sheet could not be loaded from Drive. Select its tab again to retry.</p>';
      });
  }
  function loadSheet(panel) {
    if (!panel) return Promise.resolve();
    // Sheets drawn with the page (test mode) are there already.
    if (panel.getAttribute("data-loaded")) return Promise.resolve();
    var fields = $("[data-sheet-fields]", panel) || panel;
    var work = fill(fields, panel.getAttribute("data-load-url"), panel);
    if (sheetMode === "excel") work = work.then(function () { return fill($("[data-sheet-excel]", panel), panel.getAttribute("data-excel-url"), panel); });
    return work;
  }
  function showMode() {
    $all("[data-sheet-mode]").forEach(function (b) { b.classList.toggle("is-active", b.getAttribute("data-sheet-mode") === sheetMode); });
    $all(".sheets").forEach(function (card) { card.classList.toggle("is-excel", sheetMode === "excel"); });
    $all("[data-sheet-panel]").forEach(function (p) { if (!p.hidden) loadSheet(p); });
  }
  $all("[data-sheet-mode]").forEach(function (b) {
    b.addEventListener("click", function () {
      sheetMode = b.getAttribute("data-sheet-mode");
      try { localStorage.setItem("sheet-mode", sheetMode); } catch (e) { /* ignore */ }
      showMode();
    });
  });
  $all("[data-sheet-tab]").forEach(function (b) {
    b.addEventListener("click", function () {
      var type = b.getAttribute("data-sheet-tab");
      $all("[data-sheet-tab]").forEach(function (x) { x.classList.toggle("is-active", x === b); });
      $all("[data-sheet-panel]").forEach(function (p) {
        p.hidden = p.getAttribute("data-sheet-panel") !== type;
        if (!p.hidden) loadSheet(p);
      });
    });
  });

  // As in Excel: each template has its own column widths, so the drawing is
  // fitted to the card's width; small print is a download away.
  function fitSheet(panel) {
    var wrap = panel && $(".excel-grid-wrap", panel);
    var table = wrap && $("table", wrap);
    if (!table || panel.hidden || sheetMode !== "excel") return;
    table.style.zoom = "1";
    var natural = table.scrollWidth;
    var room = wrap.clientWidth - 2;
    table.style.zoom = natural > 0 ? String(Math.min(1.4, room / natural)) : "1";
  }
  function fitAll() { $all("[data-sheet-panel]").forEach(fitSheet); }
  var resizeTimer = null;
  window.addEventListener("resize", function () { clearTimeout(resizeTimer); resizeTimer = setTimeout(fitAll, 120); });
  new MutationObserver(function () { fitAll(); }).observe(document.body, { subtree: true, attributes: true, attributeFilter: ["hidden", "class"] });

  showMode();
  var panels = $all("[data-sheet-panel]");
  // The visible one first, then the rest one at a time.
  panels.sort(function (a, b) { return (a.hidden ? 1 : 0) - (b.hidden ? 1 : 0); });
  panels.reduce(function (chain, p) { return chain.then(function () { return loadSheet(p); }); },
                Promise.resolve());

  // ---- the other types' full-size photos, warmed while nothing else happens --
  idle(function () {
    $all('[data-type-panel][hidden] img[loading="lazy"]').forEach(function (img) {
      var warm = new Image();
      warm.src = img.currentSrc || img.src;
    });
  });

  // ---- photo viewer: zoom, drag, rotate ---------------------------------------
  $all("[data-viewer]").forEach(function (viewer) {
    var img = $("img", viewer);
    var panel = viewer.closest("[data-type-panel]");
    var rotationField = panel ? $("[data-rotation]", panel) : null;
    var s = { scale: 1, x: 0, y: 0, rot: 0 };
    function apply() {
      img.style.transform = "translate(" + s.x + "px," + s.y + "px) scale(" + s.scale + ") rotate(" + s.rot + "deg)";
      viewer.classList.toggle("is-zoomed", s.scale > 1);
      if (rotationField) rotationField.value = String(s.rot);
    }
    function zoom(factor) {
      s.scale = Math.min(8, Math.max(1, s.scale * factor));
      if (s.scale === 1) { s.x = 0; s.y = 0; }
      apply();
    }
    viewer.addEventListener("wheel", function (e) {
      e.preventDefault();
      zoom(e.deltaY < 0 ? 1.2 : 1 / 1.2);
    }, { passive: false });
    var drag = null;
    viewer.addEventListener("pointerdown", function (e) {
      if (e.target.closest("button")) return;
      drag = { x: e.clientX - s.x, y: e.clientY - s.y };
      viewer.setPointerCapture(e.pointerId);
      viewer.classList.add("is-dragging");
    });
    viewer.addEventListener("pointermove", function (e) {
      if (!drag || s.scale === 1) return;
      s.x = e.clientX - drag.x; s.y = e.clientY - drag.y; apply();
    });
    viewer.addEventListener("pointerup", function () { drag = null; viewer.classList.remove("is-dragging"); });
    viewer.addEventListener("dblclick", function () { s.scale = 1; s.x = 0; s.y = 0; apply(); });
    $all("[data-zoom]", viewer).forEach(function (b) {
      b.addEventListener("click", function () {
        var what = b.getAttribute("data-zoom");
        if (what === "in") zoom(1.4);
        else if (what === "out") zoom(1 / 1.4);
        else if (what === "left") { s.rot = (s.rot + 270) % 360; apply(); }
        else if (what === "right") { s.rot = (s.rot + 90) % 360; apply(); }
        else if (what === "reset") { s = { scale: 1, x: 0, y: 0, rot: s.rot }; apply(); }
        else if (what === "full") {
          if (document.fullscreenElement) document.exitFullscreen();
          else if (viewer.requestFullscreen) viewer.requestFullscreen();
        }
      });
    });
  });

  // ---- the joint form: what changed, and the save bar ------------------------
  var jointForm = $("[data-joint-form]");
  var saveState = $("[data-save-state]");
  var discard = $("[data-discard]");
  var saveBar = $("[data-save-bar]");
  var dirty = new Set();

  function typeOf(el) {
    var name = el.getAttribute("name") || "";
    var i = name.indexOf("::");
    if (i > 0) return name.slice(0, i);
    var record = el.closest("[data-record]");
    return record ? record.getAttribute("data-record") : null;
  }
  function refreshSaveBar() {
    $all("[data-unsaved]").forEach(function (dot) { dot.hidden = !dirty.has(dot.getAttribute("data-unsaved")); });
    if (!saveState) return;
    if (dirty.size) {
      saveState.textContent = "Unsaved changes in " + Array.from(dirty).join(", ");
      saveState.classList.add("is-dirty");
      if (saveBar) saveBar.classList.add("is-dirty");
      if (discard) discard.hidden = false;
    } else {
      saveState.textContent = "All changes saved";
      saveState.classList.remove("is-dirty");
      if (saveBar) saveBar.classList.remove("is-dirty");
      if (discard) discard.hidden = true;
    }
  }
  // ---- claiming: automatic on the first edit -------------------------------
  // The joint is claimed the moment its first change is made, so others see
  // who is working on it without anyone remembering to say so. Saving
  // releases it on the server; discarding or leaving releases it from here.
  var presence = $("[data-presence]");
  // Test mode has the form but no joint to claim.
  var claimUrl = jointForm && jointForm.getAttribute("data-claim-url");
  var claimed = !!claimUrl && jointForm.getAttribute("data-claimed") === "1";
  var claimAsked = claimed;
  var submitting = false;
  function post(url, keepalive) {
    return fetch(url, { method: "POST", credentials: "same-origin", keepalive: !!keepalive,
                        headers: { "X-Requested-With": "fetch" } });
  }
  function claimNow() {
    if (claimAsked || !claimUrl) return;
    claimAsked = true;
    post(claimUrl)
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (answer) {
        if (!answer) return;
        if (answer.granted) {
          claimed = true;
          if (presence) { presence.textContent = "You are working on this joint"; presence.classList.remove("is-other"); }
        } else if (presence) {
          presence.textContent = (answer.held_by || "Someone else") +
            " is also working on this joint. If they save first, you will be asked to reload.";
          presence.classList.add("is-other");
        }
      })
      .catch(function () { claimAsked = false; });
  }
  function releaseNow(keepalive) {
    if (!claimed || !jointForm) return Promise.resolve();
    claimed = false;
    return post(jointForm.getAttribute("data-release-url"), keepalive).catch(function () {});
  }

  function markDirty(type) {
    if (!type) return;
    dirty.add(type);
    refreshSaveBar();
    claimNow();
  }

  window.addEventListener("beforeunload", function (e) {
    if (dirty.size) { e.preventDefault(); e.returnValue = ""; }
  });
  // Leaving after confirming, or with a claim but nothing changed: free it.
  window.addEventListener("pagehide", function () { if (!submitting) releaseNow(true); });
  if (jointForm) jointForm.addEventListener("submit", function () { dirty.clear(); submitting = true; });
  if (discard) {
    discard.addEventListener("click", function () {
      if (!window.confirm("Discard your unsaved changes to this joint?")) return;
      dirty.clear();
      releaseNow(false).then(function () { window.location.reload(); });
    });
  }

  $all("[data-record]").forEach(function (record) {
    var type = record.getAttribute("data-record");
    var rows = $("[data-rows]", record);
    var template = $("[data-row-template]", record);
    var timer = null;
    if (!rows) return;

    function setCell(row, name, text, cls) {
      var cell = $('[data-cell="' + name + '"]', row);
      cell.textContent = "";
      if (text === null || text === undefined || text === "") return cell;
      var span = document.createElement("span");
      if (cls) span.className = cls;
      span.textContent = String(text);
      cell.appendChild(span);
      return cell;
    }

    function preview() {
      var url = record.getAttribute("data-preview-url");
      var body = new FormData();
      $all('input[name="' + type + '::lines"]', record).forEach(function (input) { body.append("lines", input.value); });
      fetch(url, { method: "POST", body: body, credentials: "same-origin" })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (results) {
          if (!results) return;
          $all("[data-row]", rows).forEach(function (row, i) {
            var r = results[i];
            if (!r) { setCell(row, "component", ""); setCell(row, "condition", ""); setCell(row, "notes", ""); return; }
            if (r.error) {
              setCell(row, "component", "Unreadable", "unknown");
              setCell(row, "condition", "");
              setCell(row, "notes", r.error, "row-warn");
              return;
            }
            setCell(row, "component", r.recognised ? r.component_name : "Unrecognised", r.recognised ? "" : "unknown");
            setCell(row, "condition", r.condition, r.condition !== null ? "cond cond-" + r.condition : "");
            // One line per condition, as on the sheet.
            var notes = setCell(row, "notes", "");
            String(r.notes || "").split("\n").forEach(function (line) {
              if (!line) return;
              var span = document.createElement("span");
              span.className = "note-line";
              span.textContent = line;
              notes.appendChild(span);
            });
            (r.warnings || []).forEach(function (w) {
              var span = document.createElement("span");
              span.className = "row-warn";
              span.textContent = w;
              notes.appendChild(span);
            });
          });
        })
        .catch(function () { /* the preview is a convenience; saving still works */ });
    }

    record.addEventListener("input", function (e) {
      markDirty(type);
      if ((e.target.name || "").slice(-7) === "::lines") { clearTimeout(timer); timer = setTimeout(preview, 450); }
    });
    record.addEventListener("change", function (e) { if (e.target.tagName === "SELECT") markDirty(type); });
    record.addEventListener("click", function (e) {
      var remove = e.target.closest("[data-remove-row]");
      if (remove) { remove.closest("[data-row]").remove(); markDirty(type); preview(); }
    });
    var add = $("[data-add-row]", record);
    if (add && template) {
      add.addEventListener("click", function () {
        rows.appendChild(template.content.firstElementChild.cloneNode(true));
        var inputs = $all("input[name$='::lines']", rows);
        inputs[inputs.length - 1].focus();
        markDirty(type);
      });
    }
    // Enter in a marking moves to the next one rather than saving half done.
    record.addEventListener("keydown", function (e) {
      if (e.key === "Enter" && (e.target.name || "").slice(-7) === "::lines") {
        e.preventDefault();
        var inputs = $all("input[name$='::lines']", rows);
        var next = inputs[inputs.indexOf(e.target) + 1];
        if (next) next.focus(); else if (add) add.click();
      }
    });
  });

  // ---- Drive, checked as soon as the page opens -------------------------------
  // The page was built from the database; this asks Drive what is in the
  // joint's folder right now. The server records any difference and answers
  // with the banner to show.
  var driveBox = $("[data-drive-check]");
  // What Drive's check says goes where the page says everything else: as the
  // first line of the attention panel when it asks something of someone, as
  // a quiet word in the property row when it doesn't.
  function showDrive(html) {
    var t = document.createElement("template");
    t.innerHTML = html.trim();
    var answer = t.content.firstElementChild;
    if (!answer) return;
    var kind = answer.getAttribute("data-kind") || "quiet";
    var item = $("[data-drive-item]");
    var panel = $("[data-attention]");
    var target = driveBox;
    if (kind === "warn" && item && panel) {
      target = $("[data-drive-item-body]", item);
      item.hidden = false;
      if (window.refreshAttention) window.refreshAttention(panel);
      driveBox.className = "drive-check is-warn";
      driveBox.innerHTML = '<span class="small">Drive changed: see below</span>';
    } else {
      driveBox.className = "drive-check is-" + kind;
    }
    target.replaceChildren.apply(target, Array.prototype.slice.call(answer.childNodes));
    var reload = $("[data-reload]", target);
    if (reload) reload.addEventListener("click", function () { window.location.reload(); });
    var form = $("form", target);
    if (form) {
      form.addEventListener("submit", function () {
        var copy = $("[data-shown-copy]", form);
        if (copy && shownField) copy.value = shownField.value;
      });
      guard(form);
    }
  }
  function whenShown(fn) {
    // A page pre-loaded on hover is not being looked at yet: check Drive
    // when it is actually opened, not for every joint the pointer passes.
    if (document.prerendering) document.addEventListener("prerenderingchange", fn, { once: true });
    else fn();
  }
  if (driveBox) whenShown(function () {
    post(driveBox.getAttribute("data-drive-check"))
      .then(function (r) { return r.ok ? r.text() : Promise.reject(r.status); })
      .then(function (html) {
        var t = document.createElement("template");
        t.innerHTML = html.trim();
        var after = t.content.firstElementChild && t.content.firstElementChild.getAttribute("data-after");
        showDrive(html);
        // Listen for what lands after this check: what it found, it said.
        if (after) listen(after);
      })
      .catch(function () {
        driveBox.className = "drive-check is-quiet";
        driveBox.innerHTML = '<span class="small">Could not check Drive just now. What you see is from the last check.</span>';
      });
  });

  // ---- Drive, while the page stays open ----------------------------------------
  // Every half minute, while the tab is visible, ask the database whether the
  // joint has changed after the page's own check: the five-minute Drive check
  // and other people's pages find the changes; this only hears of them, by
  // the joint's id, so a rename meanwhile is heard of too. What it hears is a
  // line of its own, and stays said until the page is reloaded.
  function listen(after) {
    var url = driveBox.getAttribute("data-drive-changes");
    var later = $("[data-drive-later]");
    var panel = $("[data-attention]");
    if (!url || !later || !panel) return;
    var timer = setInterval(function () {
      if (document.hidden) return;
      fetch(url + "&after=" + encodeURIComponent(after), {
        credentials: "same-origin", headers: { "X-Requested-With": "refresh" }
      })
        .then(function (r) { return r.ok ? r.text() : ""; })
        .then(function (html) {
          var t = document.createElement("template");
          t.innerHTML = html.trim();
          var answer = t.content.firstElementChild;
          if (!answer) return;
          clearInterval(timer);
          var body = $("[data-drive-later-body]", later);
          body.replaceChildren.apply(body, Array.prototype.slice.call(answer.childNodes));
          later.hidden = false;
          if (window.refreshAttention) window.refreshAttention(panel);
          var reload = $("[data-reload]", body);
          if (reload) reload.addEventListener("click", function () { window.location.reload(); });
        })
        .catch(function () { /* the next tick asks again */ });
    }, 30000);
  }

  // ---- history: show one kind of event at a time ---------------------------
  $all("[data-history-filter]").forEach(function (b) {
    b.addEventListener("click", function () {
      var kind = b.getAttribute("data-history-filter");
      $all("[data-history-filter]").forEach(function (x) { x.classList.toggle("is-active", x === b); });
      var shown = 0;
      $all("[data-history-day]").forEach(function (day) {
        var any = false;
        $all("[data-history-group]", day).forEach(function (item) {
          item.hidden = kind !== "all" && item.getAttribute("data-history-group") !== kind;
          if (!item.hidden) any = true;
        });
        day.hidden = !any;
        if (any) shown++;
      });
      var none = $("[data-history-none]");
      if (none) none.hidden = shown > 0;
    });
  });

  // ---- joint list filter -------------------------------------------------------
  // ---- what a re-read photo changed: shown until the reviewer has seen it ----
  $all("[data-change-note]").forEach(function (note) {
    var key = "change-seen:" + note.getAttribute("data-change-note");
    try { if (localStorage.getItem(key)) note.hidden = true; } catch (e) { /* private window */ }
    var done = $("[data-change-dismiss]", note);
    if (done) done.addEventListener("click", function () {
      note.hidden = true;
      try { localStorage.setItem(key, "1"); } catch (e) { /* ignore */ }
    });
  });

  var filter = $("[data-rail-filter]");
  if (filter) {
    filter.addEventListener("input", function () {
      var q = filter.value.trim().toLowerCase();
      $all("[data-rail-item]").forEach(function (li) {
        li.hidden = q && li.getAttribute("data-rail-item").indexOf(q) === -1;
      });
    });
    // The current joint brought into view inside the list only, never by
    // scrolling the page past the joint's header.
    var current = $(".rail-link.is-current");
    var list = $(".rail-list");
    if (current && list) list.scrollTop = current.offsetTop - list.clientHeight / 2;
  }
})();
