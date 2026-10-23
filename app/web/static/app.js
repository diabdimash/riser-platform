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

  // ---- dropdowns drawn like the rest of the page ----------------------------
  // The browser draws its own menu for a <select>, in its own shape, and it
  // cannot be styled. Each one gets a button and a menu in the page's style
  // instead. The real <select> stays underneath and holds the value, so the
  // form sends the same thing and a page without this script still works.
  var CHEVRON = '<svg class="select-chevron" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>';
  var CHECK = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>';
  var openMenu = null;
  var menuCount = 0;

  function nameOf(select) {
    if (select.getAttribute("aria-label")) return select.getAttribute("aria-label");
    var label = select.closest("label");
    if (!label) return "";
    // The label's own words, without the options' text.
    return Array.prototype.filter.call(label.childNodes, function (n) { return n.nodeType === 3; })
      .map(function (n) { return n.textContent.trim(); }).join(" ").trim();
  }

  function enhanceSelect(select) {
    if (select.multiple || select.size > 1 || select.hasAttribute("data-native") || select.closest(".select")) return;
    var wrap = document.createElement("span");
    wrap.className = "select";
    select.parentNode.insertBefore(wrap, select);
    wrap.appendChild(select);
    select.classList.add("select-native");
    select.tabIndex = -1;
    select.setAttribute("aria-hidden", "true");
    var button = document.createElement("button");
    button.type = "button";
    button.className = "select-button";
    button.setAttribute("aria-haspopup", "listbox");
    button.setAttribute("aria-expanded", "false");
    button.innerHTML = '<span class="select-value"></span>' + CHEVRON;
    wrap.appendChild(button);
    var value = button.querySelector(".select-value");
    var name = nameOf(select);
    var menu = null;
    var active = -1;
    var typed = "", typedAt = 0;

    function sync() {
      var option = select.options[select.selectedIndex];
      value.textContent = option ? option.text : "";
      button.setAttribute("aria-label", (name ? name + ": " : "") + value.textContent);
      button.disabled = select.disabled || !!select.closest("fieldset:disabled");
    }
    function mark(i) {
      if (!menu) return;
      active = Math.max(0, Math.min(select.options.length - 1, i));
      Array.prototype.forEach.call(menu.children, function (li, j) { li.classList.toggle("is-active", j === active); });
      var li = menu.children[active];
      if (li) { li.scrollIntoView({ block: "nearest" }); button.setAttribute("aria-activedescendant", li.id); }
    }
    function place() {
      // Fixed to the window, so a scrolling panel cannot clip it.
      var r = button.getBoundingClientRect();
      var below = window.innerHeight - r.bottom, above = r.top;
      menu.style.minWidth = r.width + "px";
      menu.style.left = r.left + "px";
      var height = Math.min(menu.scrollHeight, 296);
      if (below < height + 12 && above > below) {
        menu.style.top = "";
        menu.style.bottom = (window.innerHeight - r.top) + 4 + "px";
        menu.classList.add("is-above");
      } else {
        menu.style.bottom = "";
        menu.style.top = r.bottom + 4 + "px";
        menu.classList.remove("is-above");
      }
    }
    function open() {
      if (button.disabled || menu) return;
      if (openMenu) openMenu.close(false);
      menu = document.createElement("ul");
      menu.className = "select-menu";
      menu.setAttribute("role", "listbox");
      menu.id = "select-menu-" + (++menuCount);
      if (name) menu.setAttribute("aria-label", name);
      Array.prototype.forEach.call(select.options, function (option, i) {
        var li = document.createElement("li");
        li.id = menu.id + "-" + i;
        li.setAttribute("role", "option");
        li.setAttribute("aria-selected", i === select.selectedIndex ? "true" : "false");
        li.className = "select-option" + (option.disabled ? " is-disabled" : "");
        li.innerHTML = '<span class="select-option-text"></span>' + (i === select.selectedIndex ? CHECK : "");
        li.firstChild.textContent = option.text;
        li.addEventListener("mousemove", function () { if (active !== i) mark(i); });
        li.addEventListener("mousedown", function (e) { e.preventDefault(); });
        li.addEventListener("click", function () { if (!option.disabled) choose(i); });
        menu.appendChild(li);
      });
      document.body.appendChild(menu);
      place();
      button.setAttribute("aria-expanded", "true");
      button.setAttribute("aria-controls", menu.id);
      wrap.classList.add("is-open");
      mark(select.selectedIndex);
      requestAnimationFrame(function () { if (menu) menu.classList.add("is-shown"); });
      openMenu = { close: close, menu: menu, button: button };
    }
    function close(focus) {
      if (!menu) return;
      var gone = menu;
      menu = null;
      openMenu = null;
      gone.classList.remove("is-shown");
      setTimeout(function () { gone.remove(); }, 120);
      button.setAttribute("aria-expanded", "false");
      button.removeAttribute("aria-activedescendant");
      wrap.classList.remove("is-open");
      if (focus) button.focus();
    }
    function choose(i) {
      if (select.selectedIndex !== i) {
        select.selectedIndex = i;
        select.dispatchEvent(new Event("input", { bubbles: true }));
        select.dispatchEvent(new Event("change", { bubbles: true }));
      }
      sync();
      close(true);
    }
    function typeAhead(key) {
      var now = Date.now();
      typed = (now - typedAt < 700 ? typed : "") + key.toLowerCase();
      typedAt = now;
      var start = menu ? active : select.selectedIndex;
      for (var k = 1; k <= select.options.length; k++) {
        var i = (start + k - (typed.length > 1 ? 1 : 0) + select.options.length) % select.options.length;
        if (select.options[i].text.toLowerCase().indexOf(typed) === 0) {
          if (menu) mark(i); else choose(i);
          return;
        }
      }
    }

    button.addEventListener("click", function () { if (menu) close(true); else open(); });
    button.addEventListener("keydown", function (e) {
      var k = e.key;
      if (!menu) {
        if (k === "ArrowDown" || k === "ArrowUp" || k === "Enter" || k === " ") { e.preventDefault(); open(); }
        else if (k.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) typeAhead(k);
        return;
      }
      if (k === "ArrowDown") { e.preventDefault(); mark(active + 1); }
      else if (k === "ArrowUp") { e.preventDefault(); mark(active - 1); }
      else if (k === "Home") { e.preventDefault(); mark(0); }
      else if (k === "End") { e.preventDefault(); mark(select.options.length - 1); }
      else if (k === "Enter" || k === " ") { e.preventDefault(); if (!select.options[active].disabled) choose(active); }
      else if (k === "Escape") { e.preventDefault(); close(true); }
      else if (k === "Tab") close(false);
      else if (k.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) typeAhead(k);
    });
    // A click on the field's label lands on the hidden select: pass it on.
    select.addEventListener("focus", function () { button.focus(); });
    select.addEventListener("change", sync);
    var form = select.form;
    if (form) form.addEventListener("reset", function () { setTimeout(sync, 0); });
    sync();
  }
  // Clicking elsewhere or scrolling the page closes an open menu.
  document.addEventListener("mousedown", function (e) {
    if (openMenu && !openMenu.menu.contains(e.target) && !openMenu.button.contains(e.target)) openMenu.close(false);
  });
  window.addEventListener("scroll", function (e) {
    if (openMenu && !openMenu.menu.contains(e.target)) openMenu.close(false);
  }, true);
  window.addEventListener("resize", function () { if (openMenu) openMenu.close(false); });
  function enhanceAll(root) { (root || document).querySelectorAll("select").forEach(enhanceSelect); }
  window.riserSelects = enhanceAll;
  enhanceAll();
  document.addEventListener("DOMContentLoaded", function () { enhanceAll(); });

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
  // ---- attention panels: one place per page for what needs saying ---------
  // A panel shows when one of its lines does, and counts them. Lines come and
  // go as the page's own checks answer, so the count is kept here.
  function refreshAttention(panel) {
    var shown = Array.prototype.filter.call(
      panel.querySelectorAll(".attention-list > li"), function (li) { return !li.hidden; }
    ).length;
    var count = panel.querySelector("[data-attention-count]");
    if (count) count.textContent = String(shown);
    panel.hidden = shown === 0;
  }
  window.refreshAttention = refreshAttention;
  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-attention]").forEach(refreshAttention);
  });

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
        var kind = answer.getAttribute("data-kind") || "quiet";
        box.className = "drive-check is-" + kind;
        box.replaceChildren.apply(box, Array.prototype.slice.call(answer.childNodes));
        box.hidden = false;
        // A line of an attention panel: shown, coloured by what it says.
        var line = box.closest("[data-config-item]");
        if (line) {
          line.hidden = false;
          line.className = "att att-" + (kind === "warn" ? "warn" : "info");
          refreshAttention(line.closest("[data-attention]"));
        }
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

  // ---- the bell: what changed since you last looked ---------------------------
  // The list comes from the server as the page opens, each minute while the
  // tab is visible, and whenever the bell is opened. Reading it marks nothing:
  // opening a joint does that, or Mark all seen.
  function showNotices(bell, html) {
    var t = document.createElement("template");
    t.innerHTML = html.trim();
    var answer = t.content.firstElementChild;
    if (!answer) return;
    var count = parseInt(answer.getAttribute("data-count") || "0", 10);
    var badge = bell.querySelector("[data-notices-count]");
    badge.textContent = count > 99 ? "99+" : String(count);
    badge.hidden = count === 0;
    var panel = bell.querySelector("[data-notices-panel]");
    panel.replaceChildren(answer);
    var clear = panel.querySelector("[data-notices-clear]");
    // Up to the newest entry this list showed: what arrived since stays new.
    var upto = answer.getAttribute("data-upto") || "";
    if (clear) clear.addEventListener("click", function () {
      fetch("/notifications/seen?upto=" + encodeURIComponent(upto), {
        method: "POST", credentials: "same-origin", headers: { "X-Requested-With": "fetch" }
      })
        .then(function (r) { return r.ok ? r.text() : ""; })
        .then(function (text) { if (text) showNotices(bell, text); });
    });
  }
  function loadNotices(bell) {
    fetch(bell.getAttribute("data-notices-url"), {
      credentials: "same-origin", headers: { "X-Requested-With": "refresh" }
    })
      .then(function (r) { return r.ok && !r.redirected ? r.text() : ""; })
      .then(function (html) { if (html) showNotices(bell, html); })
      .catch(function () { /* the bell keeps what it last said */ });
  }
  document.addEventListener("DOMContentLoaded", function () {
    var bell = document.querySelector("[data-notices-url]");
    if (!bell) return;
    // A page built ahead of a click is not being looked at: ask when shown.
    if (document.prerendering) {
      document.addEventListener("prerenderingchange", function () { loadNotices(bell); }, { once: true });
    } else {
      loadNotices(bell);
    }
    bell.addEventListener("toggle", function () { if (bell.open) loadNotices(bell); });
    document.addEventListener("click", function (e) {
      if (bell.open && !bell.contains(e.target)) bell.open = false;
    });
    setInterval(function () { if (!document.hidden) loadNotices(bell); }, 60000);
  });

  function watch(el) {
    var url = el.getAttribute("data-refresh-url");
    var seconds = parseInt(el.getAttribute("data-refresh-seconds") || "30", 10);
    var timer = setInterval(refresh, seconds * 1000);
    // Also on demand: the dashboard's Drive check, when it finishes.
    el.refreshNow = refresh;
    function refresh() {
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
    }
  }
  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-refresh-url]").forEach(watch);
  });

  // ---- the dashboard's Drive check ------------------------------------------
  // Asked for once the page is shown, never while it is only being built
  // ahead of a click. Says it is checking; when the server answers, the header
  // note and the failed-check banner are put back as they stand now, and the
  // joints table refreshes at once rather than at its next half minute.
  function checkDrive(box) {
    var note = document.querySelector("[data-sync-note]");
    var said = note ? note.textContent : "";
    if (note && !note.hasAttribute("data-reading")) note.textContent = "Checking Drive…";
    fetch(box.getAttribute("data-drive-pass"), {
      method: "POST", credentials: "same-origin", headers: { "X-Requested-With": "fetch" }
    })
      .then(function (r) { return r.ok ? r.text() : Promise.reject(r.status); })
      .then(function (html) {
        var holder = document.createElement("div");
        holder.innerHTML = html.trim();
        ["note", "banner"].forEach(function (part) {
          var fresh = holder.querySelector('template[data-part="' + part + '"]');
          var here = document.querySelector("[data-sync-" + part + "]");
          var replacement = fresh && fresh.content.firstElementChild;
          if (here && replacement) here.replaceWith(replacement);
        });
        document.querySelectorAll("[data-attention]").forEach(refreshAttention);
        var table = document.querySelector("[data-refresh-url]");
        if (table && table.refreshNow) table.refreshNow();
        // A whole folder being read in the background: ask again shortly.
        if (document.querySelector("[data-sync-note][data-reading]")) {
          setTimeout(function () { checkDrive(box); }, 10000);
        }
      })
      .catch(function () { if (note) note.textContent = said; });
  }
  document.addEventListener("DOMContentLoaded", function () {
    var box = document.querySelector("[data-drive-pass]");
    if (!box) return;
    if (document.prerendering) {
      document.addEventListener("prerenderingchange", function () { checkDrive(box); }, { once: true });
    } else {
      checkDrive(box);
    }
  });
})();
