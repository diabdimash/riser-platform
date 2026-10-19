// Keeps marked regions fresh without reloading the page.
//
// An element with data-refresh-url is re-fetched every data-refresh-seconds
// and replaced by what the server returns — the server renders it, this only
// swaps it in. Paused while the tab is hidden. If the session has ended, the
// server redirects to the sign-in page, and so does this.
(function () {
  // ---- every form: confirm first if asked, then refuse a second submit -------
  // On every page, so a form written to ask first always asks. A form that
  // answers with a download (data-download) leaves the page where it is, so
  // it is unlocked again a moment later for the next one.
  function guard(form) {
    if (form.getAttribute("data-guarded")) return;
    form.setAttribute("data-guarded", "1");
    form.addEventListener("submit", function (e) {
      // The button pressed may ask its own question; else the form's.
      var asker = e.submitter && e.submitter.hasAttribute("data-confirm") ? e.submitter : form;
      var question = asker.getAttribute("data-confirm");
      if (question && !window.confirm(question)) { e.preventDefault(); return; }
      if (form.getAttribute("data-submitting")) { e.preventDefault(); return; }
      form.setAttribute("data-submitting", "1");
      var button = e.submitter || form.querySelector("button[type=submit]");
      var label = button ? button.textContent : "";
      if (button) {
        var busy = button.getAttribute("data-busy");
        if (busy) button.textContent = busy;
        // Disabled after the browser has taken the click, so its value is sent.
        setTimeout(function () { button.disabled = true; }, 0);
      }
      if (form.hasAttribute("data-download")) {
        setTimeout(function () { unlock(form, button, label); }, 3000);
      }
    });
  }
  function unlock(form, button, label) {
    form.removeAttribute("data-submitting");
    if (button) { button.disabled = false; if (label) button.textContent = label; }
  }
  window.riserGuard = guard;
  document.querySelectorAll("form").forEach(guard);
  // A page brought back by the Back button is as it was left: free its forms.
  window.addEventListener("pageshow", function (e) {
    if (!e.persisted) return;
    document.querySelectorAll("form[data-submitting]").forEach(function (form) {
      unlock(form, form.querySelector("button[type=submit]"), "");
    });
  });

  // ---- ticking joints for a bulk action ------------------------------------
  // The bar appears with the first tick and counts them. The boxes live in
  // the table, which refreshes itself; it waits while anything is ticked
  // (see watch), so a selection is never wiped under the pointer.
  function ticked() { return document.querySelectorAll("[data-bulk-item]:checked"); }
  function updateBulk() {
    var bar = document.querySelector("[data-bulk-bar]");
    if (!bar) return;
    var n = ticked().length;
    bar.hidden = n === 0;
    var count = bar.querySelector("[data-bulk-count]");
    if (count) count.textContent = String(n);
    var items = document.querySelectorAll("[data-bulk-item]");
    document.querySelectorAll("[data-bulk-all]").forEach(function (all) {
      all.checked = n > 0 && n === items.length;
      all.indeterminate = n > 0 && n < items.length;
    });
    // Each question names how many it is about.
    bar.querySelectorAll("button[data-confirm]").forEach(function (b) {
      if (!b.hasAttribute("data-question")) b.setAttribute("data-question", b.getAttribute("data-confirm"));
      b.setAttribute("data-confirm", b.getAttribute("data-question").replace("the selected joints", n === 1 ? "the 1 selected joint" : "the " + n + " selected joints"));
    });
  }
  document.addEventListener("change", function (e) {
    if (!e.target.matches) return;
    if (e.target.matches("[data-bulk-all]")) {
      document.querySelectorAll("[data-bulk-item]").forEach(function (box) { box.checked = e.target.checked; });
    }
    if (e.target.matches("[data-bulk-all], [data-bulk-item]")) updateBulk();
  });
  document.addEventListener("click", function (e) {
    if (!e.target.closest || !e.target.closest("[data-bulk-clear]")) return;
    document.querySelectorAll("[data-bulk-item]:checked").forEach(function (box) { box.checked = false; });
    updateBulk();
  });
  // Back to a page whose boxes the browser kept ticked: show the bar for them.
  window.addEventListener("pageshow", updateBulk);
  document.addEventListener("DOMContentLoaded", updateBulk);

  // ---- a file picker says what was picked -----------------------------------
  document.addEventListener("change", function (e) {
    if (!e.target.matches || !e.target.matches("[data-file-pick]")) return;
    var names = e.target.closest("label").querySelector("[data-file-names]");
    if (!names) return;
    var files = Array.prototype.map.call(e.target.files || [], function (f) { return f.name; });
    names.textContent = files.length ? files.join(", ") : "No photos chosen";
  });

  // ---- the sidebar: collapsed to icons or open, as it was left -------------
  document.querySelectorAll("[data-sidebar-toggle]").forEach(function (button) {
    button.addEventListener("click", function () {
      var collapsed = document.documentElement.classList.toggle("sidebar-collapsed");
      try { localStorage.setItem("sidebar", collapsed ? "collapsed" : "open"); } catch (e) { /* private window */ }
    });
  });

  // ---- a click on a page link answers at once ----------------------------
  // A page built ahead of time appears immediately. One that is not takes a
  // moment, and the old page must not look frozen meanwhile: the link that
  // was clicked is marked straight away, and a bar shows the page is coming.
  document.addEventListener("click", function (e) {
    var link = e.target.closest && e.target.closest("a[data-prerender]");
    if (!link || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    document.documentElement.classList.add("is-navigating");
    if (link.classList.contains("rail-link")) {
      document.querySelectorAll(".rail-link.is-current").forEach(function (a) { a.classList.remove("is-current"); });
      link.classList.add("is-current");
    }
    // If leaving is cancelled (unsaved changes), stop saying a page is coming.
    setTimeout(function () { document.documentElement.classList.remove("is-navigating"); }, 8000);
  });
  window.addEventListener("pageshow", function () {
    document.documentElement.classList.remove("is-navigating");
  });

  // ---- banners the server writes, asked for as the page opens -----------------
  // An element with data-banner-url is filled with what the server answers,
  // if anything; data-kind on the answer sets its colour. Not while the page
  // is only being built ahead of a click: then when it is shown.
  function fillBanner(box) {
    fetch(box.getAttribute("data-banner-url"), {
      method: "POST", credentials: "same-origin", headers: { "X-Requested-With": "fetch" }
    })
      .then(function (r) { return r.ok ? r.text() : ""; })
      .then(function (html) {
        var t = document.createElement("template");
        t.innerHTML = html.trim();
        var answer = t.content.firstElementChild;
        if (!answer) return;
        box.className = "drive-check is-" + (answer.getAttribute("data-kind") || "quiet");
        box.replaceChildren.apply(box, Array.prototype.slice.call(answer.childNodes));
        box.hidden = false;
        var reload = box.querySelector("[data-reload]");
        if (reload) reload.addEventListener("click", function () { window.location.reload(); });
      })
      .catch(function () { /* nothing to say is better than a wrong thing */ });
  }
  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-banner-url]").forEach(function (box) {
      if (document.prerendering) {
        document.addEventListener("prerenderingchange", function () { fillBanner(box); }, { once: true });
      } else {
        fillBanner(box);
      }
    });
  });

  function watch(el) {
    var url = el.getAttribute("data-refresh-url");
    var seconds = parseInt(el.getAttribute("data-refresh-seconds") || "30", 10);
    var timer = setInterval(function () {
      if (document.hidden) return;
      if (el.querySelector("[data-bulk-item]:checked")) return;
      fetch(url, { credentials: "same-origin", headers: { "X-Requested-With": "refresh" } })
        .then(function (res) {
          if (res.redirected && res.url.indexOf("/login") !== -1) {
            clearInterval(timer);
            window.location.href = res.url;
            return null;
          }
          return res.ok ? res.text() : null;
        })
        .then(function (html) {
          if (!html) return;
          var holder = document.createElement("div");
          holder.innerHTML = html.trim();
          var fresh = holder.firstElementChild;
          if (fresh && fresh.id === el.id) {
            clearInterval(timer);
            el.replaceWith(fresh);
            watch(fresh);
          }
        })
        .catch(function () { /* offline for a moment; try next time */ });
    }, seconds * 1000);
  }
  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-refresh-url]").forEach(watch);
  });
})();
