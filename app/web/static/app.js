// Keeps marked regions fresh without reloading the page.
//
// An element with data-refresh-url is re-fetched every data-refresh-seconds
// and replaced by what the server returns — the server renders it, this only
// swaps it in. Paused while the tab is hidden. If the session has ended, the
// server redirects to the sign-in page, and so does this.
(function () {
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
