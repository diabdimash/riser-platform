// Keeps marked regions fresh without reloading the page.
//
// An element with data-refresh-url is re-fetched every data-refresh-seconds
// and replaced by what the server returns — the server renders it, this only
// swaps it in. Paused while the tab is hidden. If the session has ended, the
// server redirects to the sign-in page, and so does this.
(function () {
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

  function watch(el) {
    var url = el.getAttribute("data-refresh-url");
    var seconds = parseInt(el.getAttribute("data-refresh-seconds") || "30", 10);
    var timer = setInterval(function () {
      if (document.hidden) return;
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
