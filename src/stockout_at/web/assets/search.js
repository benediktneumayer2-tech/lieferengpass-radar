/* Client-side search over search-index.json: every approved medicinal product of the BASG register (name, substance,
   ATC, holder, approval number, PZNs of its packages on the BASG list) and every other package in the archive of the
   BASG list (name, substance, PZN). The index loads on first use (focus, typing or a ?q= link). Without JavaScript the
   form opens the A-Z list. No requests to third parties, nothing is stored. */
(function () {
  "use strict";
  var form = document.querySelector("form[data-search]");
  if (!form) return;
  var root = form.getAttribute("data-root") || "";
  var input = form.querySelector("input[type=search]");
  var out = document.getElementById("search-results");
  var count = document.getElementById("search-count");
  var index = null, loading = null, timer = null, LIMIT = 25, SUBS = 8, PKGS = 10, TODAY = 3;

  function norm(s) {
    return (s || "").toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, "").replace(/ß/g, "ss");
  }
  function pad(n) { return n ? ("000000" + n).slice(-7) : ""; }
  /* row anchor of a product on its substance page, as katalog.anchor() */
  function anchor(zl) { return "z-" + zl.toLowerCase().replace(/[^0-9a-z]+/g, "-").replace(/^-+|-+$/g, ""); }
  function prepare(d) {
    var st = d.st.map(function (x) { return { name: x[0], cls: x[1] }; });
    var subs = d.s.map(function (x) {
      var al = x[3] || [];
      return { name: x[0], path: x[1], n: x[2], key: norm([x[0]].concat(al).join(" ")) };
    });
    var prods = d.p.map(function (x, i) {
      var s = subs[x[2]], pk = (x[6] || []).map(function (y) {
        var pzn = pad(y[0]);
        return { pzn: pzn, bare: pzn.replace(/^0+/, ""), st: st[y[1]] || st[0], listed: y[1] > 0 };
      });
      var runs = (x[0].match(/\d{4,}/g) || []);
      return { i: i, zl: x[0], name: x[1], sub: s, st: st[x[3]] || st[0], listed: x[3] > 0, holder: d.h[x[4]] || "",
               pk: pk, runs: runs, href: s.path + "#" + (x[7] || anchor(x[0])), zlKey: norm(x[0]),
               key: norm([x[1], d.h[x[4]], x[5]].join(" ")) + " " + s.key };
    });
    var pkgs = d.k.map(function (x, i) {
      var s = x[2] >= 0 ? subs[x[2]] : null, pzn = pad(x[0]);
      var href = typeof x[4] === "string" ? x[4] : x[4] ? "packung/" + pzn + "/" : "wirkstoffe/";
      return { i: i, pzn: pzn, bare: pzn.replace(/^0+/, ""), name: x[1], sub: s, st: st[x[3]] || st[0], listed: x[3] > 0,
               href: href, key: norm(x[1]) + " " + (s ? s.key : "") };
    });
    return { subs: subs, prods: prods, pkgs: pkgs };
  }
  function load() {
    if (!loading) {
      loading = fetch(root + "search-index.json").then(function (r) {
        if (!r.ok) throw new Error(r.status);
        return r.json();
      }).then(function (d) { index = prepare(d); });
      loading.catch(function () { loading = null; });
    }
    return loading;
  }

  /* Every word must occur in the name, substance, holder or ATC code; a number alone is a PZN prefix (leading zeros
     optional) or the start of a number in the approval number (four digits or more); a query with digits and "-" or "/"
     is also looked up in the approval number (1-24238, EU/1/08/472). */
  function find(q) {
    var nq = norm(q).trim();
    if (nq.length < 2) return null;
    var digits = /^\d+$/.test(nq), bare = nq.replace(/^0+/, ""), terms = nq.split(/\s+/);
    var zlq = /\d/.test(nq) && /[-\/]/.test(nq) ? nq.replace(/\s+/g, "") : "";
    function hit(key) {
      for (var i = 0; i < terms.length; i++) if (key.indexOf(terms[i]) === -1) return false;
      return true;
    }
    function pznHit(p) { return p.pzn !== "" && (p.pzn.indexOf(nq) === 0 || (bare !== "" && p.bare.indexOf(bare) === 0)); }
    function pznExact(p) { return p.pzn === nq || p.bare === bare; }
    var subs = digits ? [] : index.subs.filter(function (s) { return hit(s.key); });
    var prods = index.prods.filter(digits ? function (p) {
      return p.pk.some(pznHit) || p.runs.some(function (r) { return r.indexOf(nq) === 0; });
    } : function (p) { return hit(p.key) || (zlq !== "" && p.zlKey.indexOf(zlq) !== -1); });
    var pkgs = index.pkgs.filter(digits ? pznHit : function (p) { return hit(p.key); });
    subs.sort(function (a, b) {
      return (a.key.indexOf(terms[0]) === 0 ? 0 : 1) - (b.key.indexOf(terms[0]) === 0 ? 0 : 1) || (a.name < b.name ? -1 : a.name > b.name ? 1 : 0);
    });
    function exactProd(p) { return digits && (p.pk.some(pznExact) || p.runs.indexOf(nq) >= 0) ? 0 : 1; }
    function exactPkg(p) { return digits && pznExact(p) ? 0 : 1; }
    prods.sort(function (a, b) { return exactProd(a) - exactProd(b) || (a.listed ? 0 : 1) - (b.listed ? 0 : 1) || a.i - b.i; });
    pkgs.sort(function (a, b) { return exactPkg(a) - exactPkg(b) || (a.listed ? 0 : 1) - (b.listed ? 0 : 1) || a.i - b.i; });
    return { subs: subs, prods: prods, pkgs: pkgs, digits: digits, nq: nq, bare: bare };
  }

  function el(tag, text, cls) {
    var e = document.createElement(tag);
    if (text) e.textContent = text;
    if (cls) e.className = cls;
    return e;
  }
  function link(href, text, cls) { var a = el("a", text, cls); a.href = root + href; return a; }
  function status(st) {
    var s = el("span", null, "status " + st.cls);
    if (st.name) { var sw = el("span", null, "sw"); sw.setAttribute("aria-hidden", "true"); s.appendChild(sw); }
    s.appendChild(document.createTextNode(st.name || "keine Meldung"));
    return s;
  }
  function plural(n, one, many) { return n + " " + (n === 1 ? one : many); }

  /* Status line of a product: its packages on today's BASG list with PZN and BASG status, else "keine Meldung". A PZN searched for
     is shown even when that package is not listed today. */
  function todayLine(p, r) {
    var line = el("span", "Status laut BASG-Liste: ", "sr-today");
    var shown = p.pk.filter(function (k) {
      return k.listed || (r.digits && (k.pzn.indexOf(r.nq) === 0 || (r.bare !== "" && k.bare.indexOf(r.bare) === 0)));
    });
    if (!shown.length) { line.appendChild(status({ name: "", cls: "s-none" })); return line; }
    shown.slice(0, TODAY).forEach(function (k, j) {
      if (j) line.appendChild(document.createTextNode(" · "));
      line.appendChild(status(k.st));
      line.appendChild(document.createTextNode(" "));
      line.appendChild(link("packung/" + k.pzn + "/", "PZN " + k.pzn, "pzn"));
    });
    if (shown.length > TODAY) line.appendChild(document.createTextNode(" · und " + (shown.length - TODAY) + " weitere"));
    return line;
  }

  function render(q) {
    out.textContent = "";
    count.textContent = "";
    var r = find(q);
    if (!r) return;
    var frag = document.createDocumentFragment();
    if (!r.subs.length && !r.prods.length && !r.pkgs.length) {
      var p = el("p", "Keine Treffer für „" + q.trim() + "“. " + (/^\s*[0-9][0-9\s-]{3,}$/.test(q)
        ? "Zu dieser Nummer gibt es seit 2021 keine Meldung auf der BASG-Liste; das heißt nicht, dass das Arzneimittel lieferbar ist. "
        : ""));
      p.appendChild(link("wirkstoffe/", "Zur Wirkstoffliste A–Z"));
      frag.appendChild(p);
      count.textContent = "Keine Treffer";
      out.appendChild(frag);
      return;
    }
    var parts = [];
    if (r.subs.length) parts.push(plural(r.subs.length, "Wirkstoff", "Wirkstoffe"));
    if (r.prods.length || !r.pkgs.length) parts.push(plural(r.prods.length, "Arzneispezialität", "Arzneispezialitäten"));
    if (r.pkgs.length) parts.push(plural(r.pkgs.length, "weitere Packung", "weitere Packungen"));
    count.textContent = parts.join(", ");
    if (r.subs.length) {
      frag.appendChild(el("h3", "Wirkstoffe" + (r.subs.length > SUBS ? " (die ersten " + SUBS + " von " + r.subs.length + ")" : "")));
      var ul = el("ul", null, "sr-subs");
      r.subs.slice(0, SUBS).forEach(function (s) {
        var li = el("li");
        li.appendChild(link(s.path, s.name));
        if (s.n) li.appendChild(el("span", " · " + plural(s.n, "zugelassene Arzneispezialität", "zugelassene Arzneispezialitäten"), "small"));
        ul.appendChild(li);
      });
      frag.appendChild(ul);
    }
    if (r.prods.length) {
      frag.appendChild(el("h3", "Arzneispezialitäten" + (r.prods.length > LIMIT ? " (die ersten " + LIMIT + " von " + r.prods.length + ")" : "")));
      var ul2 = el("ul", null, "sr-pkgs");
      r.prods.slice(0, LIMIT).forEach(function (p) {
        var li = el("li");
        li.appendChild(link(p.href, p.name, "sr-name"));
        li.appendChild(el("span", "Zulassungsnummer " + p.zl + (p.holder ? " · " + p.holder : "") + " · " + p.sub.name, "sr-meta"));
        li.appendChild(todayLine(p, r));
        ul2.appendChild(li);
      });
      frag.appendChild(ul2);
      if (r.prods.length > LIMIT) frag.appendChild(el("p", "Genauer suchen: zum Beispiel mit Stärke, Darreichungsform, Inhaber oder PZN.", "hint"));
    }
    if (r.pkgs.length) {
      frag.appendChild(el("h3", "Weitere Packungen im Archiv der BASG-Liste" + (r.pkgs.length > PKGS ? " (die ersten " + PKGS + " von " + r.pkgs.length + ")" : "")));
      frag.appendChild(el("p", "Ohne zugelassene Arzneispezialität im BASG-Register, etwa weil die Zulassung erloschen ist.", "hint"));
      var ul3 = el("ul", null, "sr-pkgs");
      r.pkgs.slice(0, PKGS).forEach(function (p) {
        var li = el("li");
        li.appendChild(link(p.href, p.name, "sr-name"));
        li.appendChild(el("span", (p.pzn ? "PZN " + p.pzn : "ohne PZN") + (p.sub ? " · " + p.sub.name : ""), "sr-meta"));
        var today = el("span", "Status laut BASG-Liste: ", "sr-today");
        today.appendChild(status(p.st));
        li.appendChild(today);
        ul3.appendChild(li);
      });
      frag.appendChild(ul3);
    }
    out.appendChild(frag);
  }
  function run() {
    var q = input.value;
    load().then(function () { render(q); }, function () {
      out.textContent = "";
      var p = el("p", "Suchindex konnte nicht geladen werden. ");
      p.appendChild(link("wirkstoffe/", "Zur Wirkstoffliste A–Z"));
      out.appendChild(p);
    });
  }
  input.addEventListener("focus", function () { load(); }, { once: true });
  input.addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(run, 120); });
  form.addEventListener("submit", function (e) { e.preventDefault(); clearTimeout(timer); run(); });
  var initial = new URLSearchParams(location.search).get("q");
  if (initial) { input.value = initial; run(); }
  /* for the site's own checks (tests/browser): the same search the page runs */
  window.RadarSuche = { load: load, find: function (q) { return index ? find(q) : null; } };
})();
