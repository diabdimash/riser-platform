// The joint review page. Everything shown is rendered by the server; this
// only switches what is visible, zooms and rotates photos, manages the rows
// of each photo's form, asks the server what a typed line means, and guards
// against double submits and lost edits. Every form also works without it.
(function () {
  "use strict";

  function $(sel, root) { return (root || document).querySelector(sel); }
  function $all(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }

  // ---- every form: confirm first if asked, then refuse a second submit --
  $all("form").forEach(function (form) {
    form.addEventListener("submit", function (e) {
      var question = form.getAttribute("data-confirm");
      if (question && !window.confirm(question)) { e.preventDefault(); return; }
      if (form.getAttribute("data-submitting")) { e.preventDefault(); return; }
      form.setAttribute("data-submitting", "1");
      var button = e.submitter || $("button[type=submit]", form);
      if (button) {
        var busy = button.getAttribute("data-busy");
        if (busy) button.textContent = busy;
        // Disabled after the browser has taken the click, so the button's
        // own value is still sent.
        setTimeout(function () { button.disabled = true; }, 0);
      }
    });
  });

  // ---- angles -------------------------------------------------------------
  var order = $all("[data-angle-tab]").map(function (b) { return b.getAttribute("data-angle-tab"); });
  function showAngle(type) {
    $all("[data-angle-tab]").forEach(function (b) {
      var on = b.getAttribute("data-angle-tab") === type;
      b.classList.toggle("is-active", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
    $all("[data-angle-panel]").forEach(function (p) {
      p.hidden = p.getAttribute("data-angle-panel") !== type;
    });
    var url = new URL(window.location.href);
    url.searchParams.set("angle", type);
    url.searchParams.delete("notice");
    url.searchParams.delete("error");
    history.replaceState(null, "", url);
  }
  $all("[data-angle-tab]").forEach(function (b) {
    b.addEventListener("click", function () { showAngle(b.getAttribute("data-angle-tab")); });
  });
  $all("[data-step]").forEach(function (b) {
    b.addEventListener("click", function () {
      var panel = b.closest("[data-angle-panel]").getAttribute("data-angle-panel");
      var i = order.indexOf(panel) + parseInt(b.getAttribute("data-step"), 10);
      showAngle(order[(i + order.length) % order.length]);
    });
  });

  // ---- sheets: fetched the first time each is shown -----------------------
  function loadSheet(panel) {
    if (!panel || panel.getAttribute("data-loaded")) return;
    panel.setAttribute("data-loaded", "1");
    fetch(panel.getAttribute("data-load-url"), { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.text() : Promise.reject(r.status); })
      .then(function (html) { panel.innerHTML = html; })
      .catch(function () {
        panel.removeAttribute("data-loaded");
        panel.innerHTML = '<p class="alert">The sheet could not be loaded from Drive. Select the tab again to retry.</p>';
      });
  }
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
  loadSheet($("[data-sheet-panel]:not([hidden])"));

  // ---- photo viewer: zoom at the cursor, drag, rotate ----------------------
  $all("[data-viewer]").forEach(function (viewer) {
    var img = $("img", viewer);
    var workspace = viewer.closest("[data-angle-panel]");
    var rotationField = workspace ? $("[data-rotation]", workspace) : null;
    var s = { scale: 1, x: 0, y: 0, rot: 0 };
    function apply() {
      img.style.transform = "translate(" + s.x + "px," + s.y + "px) scale(" + s.scale + ") rotate(" + s.rot + "deg)";
      img.style.transformOrigin = "center center";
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
    });
    viewer.addEventListener("pointermove", function (e) {
      if (!drag || s.scale === 1) return;
      s.x = e.clientX - drag.x; s.y = e.clientY - drag.y; apply();
    });
    viewer.addEventListener("pointerup", function () { drag = null; });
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

  // ---- each photo's form: details + findings ---------------------------------
  var dirtyForms = new Set();
  window.addEventListener("beforeunload", function (e) {
    if (dirtyForms.size) { e.preventDefault(); e.returnValue = ""; }
  });

  $all("form.record-form").forEach(function (form) {
    var rows = $("[data-rows]", form);
    var template = $("[data-row-template]", form);
    var dirtyNote = $("[data-dirty]", form);
    var discard = $("[data-discard]", form);
    var timer = null;

    function markDirty(previewToo) {
      dirtyForms.add(form);
      if (dirtyNote) dirtyNote.hidden = false;
      if (discard) discard.hidden = false;
      if (previewToo) { clearTimeout(timer); timer = setTimeout(preview, 450); }
    }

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
      var url = form.getAttribute("data-preview-url");
      if (!url) return;
      fetch(url, { method: "POST", body: new FormData(form), credentials: "same-origin" })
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
            var notes = setCell(row, "notes", r.notes);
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

    form.addEventListener("input", function (e) { markDirty(e.target.name === "lines"); });
    form.addEventListener("change", function (e) { if (e.target.tagName === "SELECT") markDirty(false); });
    form.addEventListener("click", function (e) {
      var remove = e.target.closest("[data-remove-row]");
      if (remove) { remove.closest("[data-row]").remove(); markDirty(true); }
    });
    var add = $("[data-add-row]", form);
    if (add && template) {
      add.addEventListener("click", function () {
        rows.appendChild(template.content.firstElementChild.cloneNode(true));
        var inputs = $all("input[name=lines]", rows);
        inputs[inputs.length - 1].focus();
        markDirty(false);
      });
    }
    if (discard) {
      discard.addEventListener("click", function (e) {
        e.preventDefault();
        if (!window.confirm("Discard your changes to this photo?")) return;
        dirtyForms.delete(form);
        window.location.reload();
      });
    }
    form.addEventListener("submit", function () { dirtyForms.delete(form); });
    // Enter in a marking moves to the next one rather than saving half done.
    form.addEventListener("keydown", function (e) {
      if (e.key === "Enter" && e.target.name === "lines") {
        e.preventDefault();
        var inputs = $all("input[name=lines]", rows);
        var next = inputs[inputs.indexOf(e.target) + 1];
        if (next) next.focus(); else if (add) add.click();
      }
    });
  });

  // ---- joint list filter --------------------------------------------------------
  var filter = $("[data-rail-filter]");
  if (filter) {
    filter.addEventListener("input", function () {
      var q = filter.value.trim().toLowerCase();
      $all("[data-rail-item]").forEach(function (li) {
        li.hidden = q && li.getAttribute("data-rail-item").indexOf(q) === -1;
      });
    });
    // The current joint brought into view inside the list only: scrolling it
    // into view would scroll the whole page past the joint's header.
    var current = $(".rail-link.is-current");
    var list = $(".rail-list");
    if (current && list) list.scrollTop = current.offsetTop - list.clientHeight / 2;
  }
})();
