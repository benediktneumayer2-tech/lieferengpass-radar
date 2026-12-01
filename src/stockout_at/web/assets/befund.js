/* Folded composition groups on long substance pages. A link to a row (#p<PZN>) or to a group (#g-...) opens its group
   and scrolls there, on page load, on hashchange and when the same link is followed again. Chromium does this by
   itself for <details>; this covers browsers that do not. Without JavaScript the groups stay operable <details>. */
(function () {
  "use strict";
  var list = document.querySelector("[data-befund]");
  if (!list) return;

  function reveal() {
    var id;
    try { id = decodeURIComponent(location.hash.slice(1)); } catch (e) { return; }
    var el = id && document.getElementById(id);
    if (!el || !list.contains(el)) return;
    for (var d = el.closest("details"); d; d = d.parentElement && d.parentElement.closest("details")) d.open = true;
    el.scrollIntoView();
  }
  window.addEventListener("hashchange", reveal);
  document.addEventListener("click", function (e) {
    var a = e.target.closest && e.target.closest('a[href^="#"]');
    if (a && a.getAttribute("href") === location.hash) setTimeout(reveal, 0); /* same target again: no hashchange */
  });

  /* "Alle Gruppen aufklappen": also lets the browser's search in page find every row where folded groups are skipped */
  var tools = document.querySelector("[data-fold-tools]");
  if (tools) {
    var button = tools.querySelector("button"), groups = list.querySelectorAll("details.grp"), open = false;
    button.addEventListener("click", function () {
      open = !open;
      for (var i = 0; i < groups.length; i++) groups[i].open = open;
      button.textContent = open ? "Alle Gruppen zuklappen" : "Alle Gruppen aufklappen";
    });
    tools.hidden = false;
  }
  if (location.hash) reveal();
})();
