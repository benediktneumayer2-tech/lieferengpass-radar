"""Static site on the real derived database (skipped when it has not been built)."""
import json
import posixpath
import re
import sqlite3
import struct
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest
from markupsafe import escape

from stockout_at.archive import Archive
from stockout_at.site import generate, package_slug, substance_slug

DB = Path(__file__).resolve().parents[1] / "data" / "derived" / "stockout.sqlite"
ARCHIVE = DB.parents[1] / "archive"
CONTRACT = {
    "": ["header", "search", "situation-summary", "weekly-changes", "footer-sources"],
    "packung/2426051/": ["header", "official-entry", "timeline", "own-analysis", "substance-link", "foreign-reports"],
    "wirkstoff/zolpidem/": ["header", "reported-packages", "befund", "unreported-equivalents", "foreign-reports", "disclaimer"],
    "wirkstoffe/": ["header", "search", "l-A"],
    "wirkstoffe/z/": ["header", "l-h"],
    "fruehwarnung/": ["header", "warning-summary", "register-summary", "warning-list", "other-holders", "warning-method"],
    "ueberfaellig/": ["header", "overdue-table"],
    "woche/": ["header", "new-reports", "ended-reports"],
    "methodik/": ["header", "method-text", "archive-coverage", "sources"],
    "impressum/": ["header", "legal-text"],
    "datenschutz/": ["header", "legal-text"],
    "projekt/": ["header", "archivieren", "verknuepfen", "pruefen", "footer-sources"],
    "projekt/idee/": ["header", "fig-f16", "fig-f29", "fig-f21", "fig-f04", "data-integrity", "footer-sources"],
    "projekt/modell/": ["header", "frage", "vergleich", "kalibrierung", "reihung", "schwaeche", "gewichte", "grenzen", "vorab"],
    "projekt/befunde/": ["header", "ledger", "ereignisse", "stufen", "tempo", "modellsuche", "folgen"],
    "projekt/ueber/": ["header", "about-h", "footer-sources"],
}
LINK = re.compile(r'(?:href|src)="([^"]*)"')


def test_slugs():
    assert substance_slug("ZOLPIDEM") == "zolpidem"
    assert substance_slug("AMIDOTRIZOESÄURE + LYSIN L") == "amidotrizoesaeure-lysin-l"
    assert package_slug("2426051") == "2426051"
    assert re.fullmatch(r"z-[0-9a-f]{10}", package_slug("Z:1-18469|20|Stück|Durchstechflasche 20 x 100 ml"))


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    if not DB.exists():
        pytest.skip("data/derived/stockout.sqlite fehlt (stockout build)")
    with sqlite3.connect(f"file:{DB}?mode=ro", uri=True) as conn:
        if any(conn.execute(f"SELECT NOT EXISTS (SELECT 1 FROM {t})").fetchone()[0]
               for t in ("foreign_items", "asp_packages")):
            pytest.skip("Datenbank ohne Auslands- oder ASP-Daten (z. B. nach dem BASG-Schnellstart)")
    out = tmp_path_factory.mktemp("w") / "site"
    generate(DB, out, ref=date(2026, 10, 17), archive=Archive(ARCHIVE))
    return out


def test_contract_routes_and_regions(site):
    for route, regions in CONTRACT.items():
        html = (site / route / "index.html").read_text(encoding="utf-8")
        assert '<html lang="de">' in html
        for region in regions:
            assert f'id="{region}"' in html, (route, region)


def test_project_pages_only_in_tabs(site):
    rail = re.search(r'<aside class="rail">.*?</aside>', (site / "index.html").read_text(encoding="utf-8"), re.S).group(0)
    assert re.findall(r">([^<]+)</a>", rail) == ["Übersicht", "Frühwarnung", "Überfällig", "Woche", "Wirkstoffe A–Z", "Projekt"]
    for route in ("projekt/", "projekt/idee/", "projekt/modell/", "projekt/befunde/", "methodik/", "projekt/ueber/"):
        tabs = re.search(r'<nav class="subnav".*?</nav>', (site / route / "index.html").read_text(encoding="utf-8"), re.S).group(0)
        assert tabs.count("<a ") == 6 and tabs.count('aria-current="page"') == 1, route


def test_site_import_loads_no_display_code():
    code = ("import sys; from stockout_at.site import HIDDEN_SOURCES as h; assert h == frozenset({'bfarm'}); "
            "assert not [m for m in sys.modules if m.startswith(('stockout_at.charts', 'stockout_at.seiten', 'stockout_at.live'))]")
    subprocess.run([sys.executable, "-c", code], check=True)


def test_links_resolve_and_no_external_assets(site):
    files = {p.relative_to(site).as_posix() for p in site.rglob("*") if p.is_file()}
    for page in site.rglob("*.html"):
        rel_dir = page.parent.relative_to(site).as_posix()
        html = page.read_text(encoding="utf-8")
        assert not re.search(r'(?:src|<link[^>]*href)="(?:https?:)?//', html), page
        for link in LINK.findall(html):
            if link.startswith(("http://", "https://", "#", "data:", "mailto:")):
                continue
            path = link.split("#")[0].split("?")[0]
            target = posixpath.normpath(posixpath.join(rel_dir, path))
            if path.endswith("/") or path == "":
                target = posixpath.normpath(posixpath.join(target, "index.html"))
            assert target in files, (page, link)


def test_icons_linked_and_built(site):
    """Every page links the tab icon (SVG, PNG fallback) and the home-screen icon, relative to its depth."""
    names = ["apple-touch-icon.png", "favicon-32.png", "favicon.svg"]
    sizes = {n: struct.unpack(">II", (site / "assets" / n).read_bytes()[16:24]) for n in names[:2]}
    assert sizes == {"apple-touch-icon.png": (180, 180), "favicon-32.png": (32, 32)}
    assert "href" not in (site / "assets" / "favicon.svg").read_text(encoding="utf-8")  # self-contained
    for page in site.rglob("*.html"):
        rel_dir = page.parent.relative_to(site).as_posix()
        head = page.read_text(encoding="utf-8").split("</head>", 1)[0]
        links = re.findall(r'<link rel="(?:icon|apple-touch-icon)" href="([^"]+)"', head)
        assert sorted(posixpath.basename(link) for link in links) == names, page
        for link in links:
            assert (site / posixpath.normpath(posixpath.join(rel_dir, link))).is_file(), (page, link)


def test_no_phone_numbers(site):
    conn = sqlite3.connect(DB)
    tels = {r[0].strip() for r in conn.execute("SELECT DISTINCT Zulassungsinhaber_Tel FROM snapshot_packages")}
    conn.close()
    tels = [t for t in tels if t and len(re.sub(r"\D", "", t)) >= 8]  # shorter values collide with PZNs
    assert tels
    pattern = re.compile("|".join(re.escape(t) for t in sorted(tels, key=len, reverse=True)))
    for path in [*site.rglob("*.html"), site / "search-index.json"]:
        assert not pattern.search(path.read_text(encoding="utf-8")), path


def test_overdue_rows_and_search_index(site):
    html = (site / "ueberfaellig" / "index.html").read_text(encoding="utf-8")
    table = html.split('id="overdue-table"')[1].split("</table>")[0]
    from stockout_at import metrics
    conn = metrics.connect(DB)
    expected = len(metrics.collect(conn, date(2026, 10, 17))["overdue"])  # the real database grows every day
    conn.close()
    assert expected > 0 and table.split("<tbody>")[1].count("<tr>") == expected
    index = json.loads((site / "search-index.json").read_text(encoding="utf-8"))
    zolpidem = [p for p in index["p"] if p[0] == "1-24238"][0]  # Zolpidem ratiopharm 10 mg, PZN 2426051 on the BASG list
    assert 2426051 in [k[0] for k in zolpidem[6]] and (site / "packung" / "2426051" / "index.html").exists()
    assert ["ZOLPIDEM", "wirkstoff/zolpidem/"] == [s[:2] for s in index["s"] if s[0] == "ZOLPIDEM"][0]


def _register():
    from stockout_at.seiten.katalog import load_register
    products, _ = load_register(Archive(ARCHIVE))
    if not products:
        pytest.skip("kein BASG-Arzneispezialitätenregister (mia_asp) im Archiv")
    return products


def test_every_register_product_is_found_and_shown(site):
    """Each human product of the BASG register (without the pharmacies' own) is in the search index, and its hit leads
    to its row on a substance page with its approval number; every archived BASG package stays findable by its PZN."""
    from stockout_at.seiten.katalog import anchor
    products = _register()
    assert len(products) > 15000
    index = json.loads((site / "search-index.json").read_text(encoding="utf-8"))
    by_zl = {e[0]: e for e in index["p"]}
    assert {p["zl"] for p in products} == set(by_zl)
    assert not [h for h in index["h"] if "apotheke" in h.lower()]  # no products of pharmacies (never named on the site)
    pages: dict[str, str] = {}
    for p in products:
        e = by_zl[p["zl"]]
        path, row = index["s"][e[2]][1], e[7] if len(e) > 7 else anchor(p["zl"])
        if path not in pages:
            pages[path] = (site / path / "index.html").read_text(encoding="utf-8")
        html = pages[path]
        assert f'<tr id="{row}">' in html, (p["zl"], path)
        tr = html.split(f'<tr id="{row}">', 1)[1].split("</tr>", 1)[0]
        assert f'Zulassungsnummer <span class="num">{escape(p["zl"])}</span>' in tr, (p["zl"], path)
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    archived = {r[0].zfill(7) for r in conn.execute("SELECT pzn FROM packages WHERE pzn IS NOT NULL AND pzn != ''")}
    conn.close()
    found = {str(k[0]).zfill(7) for k in index["k"] if k[0]} | {str(x[0]).zfill(7) for e in index["p"] if len(e) > 6 for x in e[6] if x[0]}
    assert archived == found


def test_no_asp_values_on_the_site(site):
    """Owner's decision of 01.12.2026: the site shows BASG data only. No PZN outside the BASG shortage data, no ASP field
    "lieferbar" or ASP counts, no ASP short names (names of the ASP list that are neither a register nor a BASG-list name)."""
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    basg_pzn = {r[0].zfill(7) for r in conn.execute("SELECT pzn FROM packages WHERE pzn IS NOT NULL AND pzn != ''")}
    asp_names = {r[0].strip() for r in conn.execute("SELECT DISTINCT name FROM asp_packages WHERE name IS NOT NULL AND name != ''")}
    basg_names = {r[0].strip() for r in conn.execute("SELECT DISTINCT name FROM packages WHERE name IS NOT NULL")}
    conn.close()
    asp_only = asp_names - basg_names - {p["name"].strip() for p in _register()}
    assert len(asp_only) > 10000  # e.g. "ZOLPIDEM RTP FTBL 10MG"
    index = json.loads((site / "search-index.json").read_text(encoding="utf-8"))
    pzns = {str(k[0]).zfill(7) for k in index["k"] if k[0]} | {str(x[0]).zfill(7) for e in index["p"] if len(e) > 6 for x in e[6] if x[0]}
    assert pzns and pzns <= basg_pzn
    assert not ({e[1] for e in index["p"]} | {k[1] for k in index["k"]}) & asp_only
    forbidden = re.compile(r"lieferbar \(ASP\)|Lieferbar in AT|ASP-Feld|lieferbar: ja|\(ASP-Liste\)|zugelassen \(ASP\)|Packungen laut ASP"
                           r"|<span class=\"num\">[^<]*</span>[^<]{0,80}laut ASP")
    pzn_marks = re.compile(r'PZN <span class="num">(\d+)</span>|packung/(\d{7})/|id="p(\d{7})"')
    text = re.compile(r">([^<>]+)<")
    for page in site.rglob("*.html"):
        html = page.read_text(encoding="utf-8")
        bad = forbidden.search(html)
        assert not bad, (page, bad.group(0))
        found = {a or b or c for a, b, c in pzn_marks.findall(html)}
        assert found <= basg_pzn, (page, sorted(found - basg_pzn)[:3])
        if not page.parent.parent.name == "packung":  # package pages are unchanged and show the BASG entry only
            shown = {t.strip() for t in text.findall(html)} & asp_only
            assert not shown, (page, sorted(shown)[:3])


def test_existing_substance_pages_keep_their_urls(site):
    from stockout_at import metrics
    from stockout_at.site import Data, _substances
    conn = metrics.connect(DB)
    subs = _substances(Data(conn, date(2026, 10, 17)))
    conn.close()
    for s in subs.values():
        html = (site / s["path"] / "index.html").read_text(encoding="utf-8")
        assert 'id="reported-packages"' in html and "noindex" not in html, s["path"]


def test_finding_rows_are_facts_only(site):
    """New substance pages: not for search engines, reading aid shown, no tier words, probabilities or foreign hints."""
    new = [p for p in sorted((site / "wirkstoff").glob("*/index.html")) if 'name="robots" content="noindex"' in p.read_text(encoding="utf-8")]
    assert len(new) > 1000
    forbidden = re.compile(r"Stufe|Risiko|Ampel|Wahrscheinlichkeit|Ausland|hohes|mittleres|niedriges")
    for page in new[:400] + [site / "wirkstoff" / "zolpidem" / "index.html"]:
        html = page.read_text(encoding="utf-8")
        assert "Meldepflicht für Vertriebseinschränkungen gilt nur für verschreibungspflichtige" in html, page
        assert "keine Austauschempfehlung" in html, page
        befund = html.split('id="befund"')[1].split("</section>")[0]
        assert not forbidden.search(befund), (page, forbidden.search(befund).group(0))
    rows = re.findall(r'<tr id="z-[^"]+">', (site / "wirkstoff" / "zolpidem" / "index.html").read_text(encoding="utf-8"))
    assert rows


def test_long_pages_fold_their_groups(site):
    """More than 30 products in two or more groups: groups start folded, headers stay, befund.js opens link targets.
    The same rule folds the products of the same composition as today's reported packages."""
    from stockout_at.seiten.katalog import FOLD_ROWS
    for page in sorted((site / "wirkstoff").glob("*/index.html")):
        html = page.read_text(encoding="utf-8")
        n_rows, n_groups = len(re.findall(r'<tr id="z-[^"]+">', html)), len(re.findall(r'<details class="grp"(?: open)?>', html))
        eq = html.split('id="unreported-equivalents"', 1)[1].split("</section>", 1)[0] if 'id="unreported-equivalents"' in html else ""
        n_eq, eq_folded = len(re.findall(r'<details class="grp eq-grp"(?: open)?>', eq)), eq.count('<details class="grp eq-grp">')
        assert eq_folded in (0, n_eq) and bool(eq_folded) == (eq.count('<tr><th scope="row">') > FOLD_ROWS and n_eq >= 2), page
        if not n_groups:
            continue
        folded = html.count('<details class="grp">')
        assert folded in (0, n_groups), page
        assert bool(folded) == (n_rows > FOLD_ROWS and n_groups >= 2), page
        assert 'assets/befund.js' in html and n_groups == html.count('<summary><span class="grp-k">'), page
        if folded:
            assert "data-fold-tools hidden" in html, page


def test_early_warning_hides_bfarm_and_lists_only_unreported(site):
    html = (site / "fruehwarnung" / "index.html").read_text(encoding="utf-8")
    table = html.split('id="warning-table"')[1].split("</table>")[0]
    assert table.count("<tr>") > 10
    assert "<strong>Deutschland</strong>" not in table and "BfArM" not in table and ">Deutschland<" not in table
    for page in [site / "fruehwarnung" / "index.html", site / "packung" / "2426051" / "index.html"]:
        assert "pharmnet-bund.de" not in page.read_text(encoding="utf-8")
    conn = sqlite3.connect(DB)
    reported = {r[0] for r in conn.execute("SELECT DISTINCT atc5 FROM episodes WHERE active = 1 AND atc5 IS NOT NULL")}
    conn.close()
    listed = set(re.findall(r'ATC <span class="num">([A-Z0-9]{7})</span>', table))
    assert listed and not listed & reported


def test_register_hints_list_marketed_unreported_products(site):
    html = (site / "fruehwarnung" / "index.html").read_text(encoding="utf-8")
    conn = sqlite3.connect(DB)
    reported = {r[0] for r in conn.execute("SELECT DISTINCT atc5 FROM episodes WHERE active = 1 AND atc5 IS NOT NULL")}
    conn.close()
    assert 'id="holder-changes"' not in html  # public rules: no holder-change hint (MIA) on the site
    others = html.split('id="other-holder-table"')[1].split("</table>")[0]
    listed = set(re.findall(r'ATC <span class="num">([A-Z0-9]{7})</span>', others))
    assert listed and listed <= reported


def test_public_rules(site):
    """Website shows only cleared sources under the display name, with the audience notice and disclaimers."""
    for page in site.rglob("*.html"):
        html = page.read_text(encoding="utf-8")
        shown = re.sub(r' title="[^"]*"', "", html)  # the holder's full register entry (with its address) is a title
        assert "Stockout Forecaster" not in html and "Fimea" not in html and "Finnland" not in shown, page
        assert 'id="audience"' in html and "kein Angebot des BASG" in html, page
        footer = html.split('id="footer-sources"', 1)[1]
        assert 'href="https://medikamente.basg.gv.at/"' in footer and "online-service/nutzungsbedingungen" in footer, page
        assert "termgit" not in footer, page
    index = (site / "index.html").read_text(encoding="utf-8")
    assert "<title>" in index and "Lieferengpass-Radar</title>" in index
    early = (site / "fruehwarnung" / "index.html").read_text(encoding="utf-8")
    assert "Keine Prognose, keine Bestellempfehlung" in early and "Verlautbarungsregister" not in early
    method = (site / "methodik" / "index.html").read_text(encoding="utf-8")
    assert "Verlautbarungsregister" not in method
    listed = set(re.findall(r'<th scope="row">([^<]+)</th><td class="num">', method))
    assert {"BASG", "BASG-Arzneispezialitätenregister"} <= listed and not listed & {
        "BfArM (nur privat archiviert)", "bfarm", "fimea", "fimea_reg", "edqm", "mia_asp", "mia_abst", "mia_verl", "mia_ve"}
    assert "medikamente.basg.gv.at/api" not in method
