"""Catalogue of all approved human medicinal products of the BASG register with the Lieferbarkeits-Befund (Stufe 1).

Display only. Imported only inside `site.generate()`. Source of the catalogue: the BASG Arzneispezialitätenregister
("Medikamente Info Austria", archive source `mia_asp`), newest archived file: human Arzneispezialitäten without the
products of pharmacies. Register values are shown as the BASG publishes them. Nothing of the ASP list is shown on the
website (owner's decision of 01.12.2026); the analysis keeps using it internally, unchanged.

Per product, facts only: today's status of its packages on the BASG shortage list (matched by Zulassungsnummer, with
their PZNs and the BASG wording), known reports counted in two parts (daily archive / sparse archive before), a
24-month report strip, the BASG flag "Einstellung des In-Verkehr-Bringens gemeldet" and the size of the group with the
same composition. No rating, no tier, no score, no forecast, and nothing summarised across rows.

Composition: same active substances (salts folded to the base substance, as everywhere on the site), same strength and
same dose form, all from the register. An empty strength field is read from the name only when the name holds exactly
one strength; otherwise the product goes into a group marked "Stärke nicht angegeben".

Placement: every composition group goes as a whole onto one substance page. The page is the BASG substance whose
reported packages are most common in the group, else in the whole substance combination, else an existing page with the
same label or slug; only combinations without any of these get a new page. Existing pages and URLs stay as they are.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import date

from markupsafe import Markup, escape

from .. import fruehwarnung, rueckblick
from ..build import _unique_files
from ..foreign import holder_key
from ..site import STATUS_ORDER, _letter, substance_slug
from ..substances import normalise, substance_label
from ..timeline import d as _day, de as _de, status_class

SOURCE = "mia_asp"
# Products of pharmacies are left out (the site never names pharmacies): the category of the pharmacies' own products,
# and products of other categories whose holder is a pharmacy (on 28.11.2026: 584 and 10 homeopathic products).
EXCLUDED_KIND = "Apothekeneigene"
PHARMACY = re.compile(r"apotheke", re.I)
NO_SUBSTANCE = "OHNE WIRKSTOFFANGABE"
NO_STRENGTH = "Stärke nicht angegeben"
NO_FORM = "Darreichungsform nicht angegeben"
MONTHS = 24
# Long pages fold their composition groups (headers stay visible): more than 30 products (about seven phone screens
# of rows) in at least two groups. Pages with many groups of one product each stay open: folding them saves no space.
FOLD_ROWS = 30
FOLD = lambda groups: sum(len(g["rows"]) for g in groups) > FOLD_ROWS and len(groups) >= 2  # Befund and equivalents alike
REPORTED = lambda status: status is not None and status != "verfügbar"  # as in metrics.substances
LETTER_PATH = lambda letter: "wirkstoffe/0-9/" if letter == "#" else f"wirkstoffe/{letter.lower()}/"

_NUM = r"\d+(?:[.,]\d+)?"
_UNIT = r"(?:mg|g|µg|μg|Mikrogramm|mcg|ng|Mio\.\s?I\.\s?E\.|I\.\s?E\.|IE|E|U|%|mmol|MBq|GBq)"
_PER = rf"(?:\s*/\s*(?:{_NUM}\s*)?(?:ml|g|l|h|Dosis|Hub|Sprühstoß))?"
_AMOUNT = rf"{_NUM}\s*{_UNIT}{_PER}"
_IN_NAME = re.compile(rf"(?<![\w,.]){_AMOUNT}(?:\s*[/+]\s*{_AMOUNT})*(?![\wäöüÄÖÜß])")


def _top(votes: Counter) -> str | None:
    return min(votes.items(), key=lambda kv: (-kv[1], kv[0]))[0] if votes else None


def _natural(text: str) -> list:
    return [(0, int(t), "") if t.isdigit() else (1, 0, t.lower()) for t in re.split(r"(\d+)", text) if t]


def _mm(day: tuple[int, int]) -> str:
    return f"{day[1]:02d}/{day[0]}"


def _rank(status: str | None) -> int:
    return STATUS_ORDER.index(status) if status in STATUS_ORDER else len(STATUS_ORDER) + (status is None)


# --- register ------------------------------------------------------------------------------------

def zl_norm(zl: str | None) -> str:
    return re.sub(r"\s+", "", (zl or "").upper())


def zl_keys(zl: str | None) -> set[str]:
    """Single approval numbers behind one entry: EU ranges such as `EU/1/08/472/001-010,022` are expanded."""
    z = zl_norm(zl)
    m = re.fullmatch(r"(EU/\d+/\d+/\d+)/([\d,\-]+)", z)
    if not m:
        return {z} if z else set()
    base, out = m.group(1), set()
    for part in filter(None, m.group(2).split(",")):
        lo, _, hi = part.partition("-")
        if hi and lo.isdigit() and hi.isdigit() and 0 <= int(hi) - int(lo) < 1000:
            out.update(f"{base}/{i:0{len(lo)}d}" for i in range(int(lo), int(hi) + 1))
        else:
            out.add(f"{base}/{part}")
    return out


def anchor(zl: str) -> str:
    """Row anchor of a product on its substance page; `search.js` builds the same."""
    return "z-" + re.sub(r"[^0-9a-z]+", "-", zl.lower()).strip("-")


def field_strength(value: str, unit: str) -> str | None:
    """`Stärke` with `Einheit Stärke` as one text: `10/160` + `mg/mg` -> `10 mg/160 mg`, `15 + 20` + `mg` -> `15 mg + 20 mg`."""
    st, unit = " ".join(value.split()), " ".join(unit.split())
    if not st or st == "-":
        return None
    if not unit or re.search(r"[^\d\s.,/+]", st):
        return st
    tokens = re.split(r"\s*([/+])\s*", st)
    values, seps = tokens[0::2], tokens[1::2]
    if len(values) == 1:
        return f"{st} {unit}"
    if all(s == "+" for s in seps) and "/" not in unit:
        units = [unit] * len(values)
    elif all(s == "/" for s in seps) and len(unit.split("/")) == len(values):
        units = unit.split("/")
    elif all(s == "/" for s in seps) and "/" not in unit:
        units = [unit] * len(values)
    else:
        return f"{st} {unit}"
    out = f"{values[0]} {units[0]}"
    for sep, v, u in zip(seps, values[1:], units[1:]):
        out += f"{' + ' if sep == '+' else '/'}{v} {u}"
    return out


def name_strength(name: str) -> str | None:
    """The strength written in the product name, only if the name holds exactly one (`Mondeal 10 mg - Filmtabletten`)."""
    found = {" ".join(m.group(0).split()) for m in _IN_NAME.finditer(name)}
    return found.pop() if len({strength_key(f) for f in found}) == 1 else None


def strength_key(text: str) -> str:
    k = text.lower()
    k = re.sub(r"mikrogramm|micrograms?\(s\)|micrograms?|mcg|μg", "µg", k)
    k = re.sub(r"i\.\s*e\.", "ie", k)
    k = re.sub(r"(?<=\d),(?=\d)", ".", k)
    return re.sub(r"\s+", "", k)


def load_register(archive) -> tuple[list[dict], date | None]:
    """Products of the newest register file: human Arzneispezialitäten without the products of pharmacies."""
    files = _unique_files(archive, SOURCE) if archive is not None and archive.manifest.exists() else []
    if not files:
        return [], None
    entry = max(files, key=lambda e: (e.get("fetched_at") or "", e["path"]))
    day = date.fromisoformat((entry.get("fetched_at") or entry["path"].rsplit("/", 1)[-1])[:10])
    out = []
    for r in rueckblick._csv(archive.read(entry["path"])):
        if r.get("Verwendung") != "Human" or r.get("Typ") != "Arzneispezialität" or r.get("Arzneimittelkategorie") == EXCLUDED_KIND:
            continue
        if PHARMACY.search(rueckblick._company(r.get("Inhaber:in") or "")):
            continue
        zl = (r.get("Zulassungsnummer") or "").strip()
        if not zl:
            continue
        name = (r.get("Bezeichnung") or r.get("Name") or "").strip()
        holder, form = (r.get("Inhaber:in") or "").strip(), (r.get("Darreichungsform") or "").strip()
        strength = field_strength(r.get("Stärke") or "", r.get("Einheit Stärke") or "")
        from_name = strength is None and (strength := name_strength(name)) is not None
        out.append({
            "zl": zl, "name": name or zl, "holder": holder, "company": rueckblick._company(holder),
            "substances": (r.get("Wirkstoff(e)") or "").strip(),
            "combo": substance_label(normalise(r.get("Wirkstoff(e)"))) or NO_SUBSTANCE,
            "atc": (r.get("ATC Code") or "").strip(),
            "atcs": [c.strip().upper() for c in (r.get("ATC Code") or "").split(",") if c.strip()],
            "form": form, "strength": strength, "strength_from_name": from_name,
            "stop": (r.get("Einstellung des In-Verkehr-Bringens gemeldet") or "").strip() == "Ja",
        })
    out.sort(key=lambda p: (_natural(p["name"]), p["zl"]))
    return out, day


def match_packages(products: list[dict], packages: dict[str, dict]) -> tuple[dict[str, str], dict]:
    """BASG package key -> Zulassungsnummer of its register product: same number, else overlapping EU ranges (one
    product only). Returns the mapping and match counts (all archived packages, and today's listed products)."""
    exact = {zl_norm(p["zl"]): p["zl"] for p in products}
    single: dict[str, set[str]] = defaultdict(set)
    for p in products:
        for k in zl_keys(p["zl"]):
            single[k].add(p["zl"])
    out, how = {}, Counter()
    for key, pkg in packages.items():
        z = zl_norm(pkg["zulassungsnummer"])
        if z in exact:
            out[key] = exact[z]
            how["gleich"] += 1
            continue
        found = set().union(*(single.get(k, set()) for k in zl_keys(z)))
        if len(found) == 1:
            out[key] = found.pop()
            how["ueberlappend"] += 1
        else:
            how["mehrdeutig" if found else "ohne"] += 1
    listed = {zl_norm(p["zulassungsnummer"]) for p in packages.values() if p["current_status"] and p["zulassungsnummer"]}
    listed_hit = {zl_norm(packages[k]["zulassungsnummer"]) for k in out if packages[k]["current_status"]}
    return out, {"packages": len(packages), "matched": len(out), "how": dict(how),
                 "listed_products": len(listed), "listed_matched": len(listed & listed_hit)}


class Streifen:
    """24 monthly fields ending with the reference month: g = listed at an archive state of that month, n = not listed
    at any complete archive state of that month, x = no complete archive state (incomplete captures only prove presence)."""

    def __init__(self, snapshots: list[dict], ref: date):
        y, m = ref.year, ref.month
        self.months = []
        for _ in range(MONTHS):
            self.months.append((y, m))
            y, m = (y, m - 1) if m > 1 else (y - 1, 12)
        self.months.reverse()
        complete = {(int(s["snapshot_date"][:4]), int(s["snapshot_date"][5:7])) for s in snapshots if s["complete"]}
        self.mask = ["n" if mo in complete else "x" for mo in self.months]
        self.ref = ref
        self._cache: dict[tuple, Markup] = {}

    @property
    def first(self) -> str:
        return _mm(self.months[0])

    @property
    def last(self) -> str:
        return _mm(self.months[-1])

    def html(self, listed: list[date]) -> Markup:
        seen = {(d.year, d.month) for d in listed if d <= self.ref}
        states = tuple("g" if mo in seen else self.mask[i] for i, mo in enumerate(self.months))
        if states not in self._cache:
            cells = "".join(f'<i class="{c}{" y" if mo[1] == 1 else ""}"></i>' for c, mo in zip(states, self.months))
            g = [_mm(mo) for c, mo in zip(states, self.months) if c == "g"]
            text = (f"gemeldet: {', '.join(g) if g else 'in keinem Monat'}; keine Meldung: {states.count('n')} Monate; "
                    f"kein vollständiger Archivstand: {states.count('x')} Monate")
            self._cache[states] = Markup(f'<span class="ms" aria-hidden="true">{cells}</span><span class="vh">{escape(text)}</span>')
        return self._cache[states]


# --- catalogue -----------------------------------------------------------------------------------

def build(conn: sqlite3.Connection, data, subs: dict[str, dict], archive) -> tuple[dict, list[dict]]:
    """Attach the catalogue to the substance pages in `subs` (adds new pages in place). Returns the shared context and
    the register products (for the early-warning page)."""
    products, reg_day = load_register(archive)
    pkg_zl, match = match_packages(products, data.packages)
    pkgs_of: dict[str, list[dict]] = defaultdict(list)
    for key, zl in pkg_zl.items():
        pkgs_of[zl].append(data.packages[key])
    live = sorted(date.fromisoformat(s["snapshot_date"]) for s in data.snapshots if s["origin"] == "live")
    daily = live[0] if live else None
    archive_days = sorted(date.fromisoformat(s["snapshot_date"]) for s in data.snapshots)
    strip = Streifen(data.snapshots, data.ref)

    # composition groups: same base substances, strength and dose form
    shown: dict[tuple, Counter] = defaultdict(Counter)
    for p in products:
        p["group"] = (p["combo"], strength_key(p["strength"]) if p["strength"] else None, p["form"].lower())
        if p["strength"]:
            shown[p["group"]][p["strength"]] += 1
    labels = {}
    for p in products:
        g = p["group"]
        if g not in labels:
            label_strength = _top(shown[g]) if g[1] else NO_STRENGTH
            labels[g] = f"{p['combo']} · {label_strength} · {p['form'] or NO_FORM}"

    # placement: group vote, combination vote, same label, same slug, else a new page per combination
    group_votes: dict[tuple, Counter] = defaultdict(Counter)
    combo_votes: dict[str, Counter] = defaultdict(Counter)
    for p in products:
        for pkg in pkgs_of[p["zl"]]:
            if pkg["substance"]:
                group_votes[p["group"]][pkg["substance"]] += 1
                combo_votes[p["combo"]][pkg["substance"]] += 1
    by_slug: dict[str, str] = {}
    for label in sorted(subs):
        by_slug.setdefault(substance_slug(label), label)
    used = {s["path"] for s in subs.values()}
    for s in subs.values():
        s.update(new=False, aliases=set(), catalogue=defaultdict(list))
    for c in sorted({p["combo"] for p in products}):
        if combo_votes[c] or c in subs or substance_slug(c) in by_slug:
            continue
        path = f"wirkstoff/{substance_slug(c)}/"
        if path in used:
            path = f"wirkstoff/{substance_slug(c)}-{hashlib.sha1(c.encode()).hexdigest()[:6]}/"
        used.add(path)
        subs[c] = {"label": c, "path": path, "packages": [], "current": 0, "active": 0, "new": True,
                   "aliases": set(), "catalogue": defaultdict(list)}
    page_of: dict[str, str] = {}
    for p in products:
        page = _top(group_votes[p["group"]]) or _top(combo_votes[p["combo"]]) or (
            p["combo"] if p["combo"] in subs else by_slug[substance_slug(p["combo"])])
        subs[page]["catalogue"][p["group"]].append(p)
        page_of[p["zl"]] = page
        if p["combo"] != page:
            subs[page]["aliases"].add(p["combo"])

    # one finding row per product
    anchors: set[str] = set()
    rows_of: dict[str, dict] = {}
    for p in products:
        pkgs = sorted(pkgs_of[p["zl"]], key=lambda k: (_rank(k["current_status"]), k["pzn"] or "", k["package_key"]))
        eps = [e for k in pkgs for e in data.eps.get(k["package_key"], [])]
        before = [e.start for e in eps if daily is None or e.start < daily]
        today = [{"pzn": k["pzn"], "path": k["path"], "status": k["current_status"],
                  "announced": (_de(_day(k["announced"])) if _day(k["announced"]) else k["announced"]) if k["announced"] else None}
                 for k in pkgs if k["current_status"]]
        a = anchor(p["zl"])
        if a in anchors:  # never seen; kept unique all the same
            a = f"{a}-{hashlib.sha1(p['zl'].encode()).hexdigest()[:6]}"
        anchors.add(a)
        rows_of[p["zl"]] = row = {
            "p": p, "anchor": a, "today": today,
            "earlier": [{"pzn": k["pzn"], "path": k["path"]} for k in pkgs if not k["current_status"]],
            "status": today[0]["status"] if today else None,
            "reported": any(REPORTED(t["status"]) for t in today),
            "n_daily": len(eps) - len(before), "n_before": len(before),
            "last_before": _mm((max(before).year, max(before).month)) if before else None,
            "strip": strip.html(sorted({d for k in pkgs for d in data.listed.get(k["package_key"], [])})),
            "page": page_of[p["zl"]], "href": f'{subs[page_of[p["zl"]]]["path"]}#{a}',
        }
    members: dict[tuple, list[dict]] = defaultdict(list)
    for p in products:
        members[p["group"]].append(rows_of[p["zl"]])

    def group(key: tuple) -> dict:
        rows = sorted(members[key], key=lambda r: (r["status"] is None, _rank(r["status"]), _natural(r["p"]["name"]), r["p"]["zl"]))
        return {"key": labels[key], "id": "g-" + hashlib.sha1(repr(key).encode()).hexdigest()[:8], "rows": rows,
                "known": key[1] is not None, "reported": sum(r["reported"] for r in rows),
                "unreported": sum(not r["reported"] for r in rows)}

    for s in subs.values():
        groups = [group(k) for k in sorted(s["catalogue"], key=lambda k: _natural(labels[k]))]
        s["catalogue"] = groups
        s["n_products"] = sum(len(g["rows"]) for g in groups)
        s["fold"] = FOLD(groups)
        s["n_archived"] = sum(1 for g in groups for r in g["rows"] if r["today"] or r["earlier"])
        s["aliases"] = sorted(s["aliases"])
        s["reg_atc"] = sorted({c for g in groups for r in g["rows"] for c in r["p"]["atcs"]}) if s["new"] else []
        s["letter"] = _letter(s["label"])
        s["letter_path"] = LETTER_PATH(s["letter"])
        # products of the same composition as today's reported packages of this page (substance page, `unreported-equivalents`)
        keys = {rows_of[pkg_zl[k["package_key"]]]["p"]["group"] for k in s["packages"]
                if REPORTED(k["current_status"]) and k["package_key"] in pkg_zl}
        eq = []
        for k in sorted((k for k in keys if k[1] is not None), key=lambda k: _natural(labels[k])):
            g = group(k)
            g["rows"] = sorted(g["rows"], key=lambda r: (r["reported"], _natural(r["p"]["name"]), r["p"]["zl"]))
            eq.append(g)
        s["equivalents"] = eq
        s["equivalents_fold"] = FOLD(eq)
        s["equivalents_unknown"] = sum(1 for k in keys if k[1] is None)
    for label, s in subs.items():  # reported packages whose product stands on another page
        other = {rows_of[pkg_zl[k["package_key"]]]["page"] for k in s["packages"] if k["package_key"] in pkg_zl}
        s["elsewhere"] = [(o, subs[o]["path"]) for o in sorted(other - {label})]
    n_none = sum(1 for p in products if not p["strength"])
    return {
        "daily_start": daily,
        "archive_from": _mm((archive_days[0].year, archive_days[0].month)) if archive_days else None,
        "n_before_states": sum(1 for d in archive_days if daily is None or d < daily),
        "strip_from": strip.first, "strip_to": strip.last,
        "strip_complete": strip.mask.count("n"),
        "n_products": len(products),
        "reg_day": reg_day,
        "n_groups": len(members),
        "n_no_strength": n_none,
        "n_strength_from_name": sum(1 for p in products if p["strength_from_name"]),
        "match": match,
    }, [rows_of[p["zl"]] for p in products]


def search_index(data, subs: dict[str, dict], rows: list[dict]) -> dict:
    """Compact index for `search.js`.
    s: substance pages [label, path, products(, aliases)]
    h: holder company names
    p: register products [Zulassungsnummer, name, substance page, today's status, holder, ATC, packages(, anchor)],
       packages = [[PZN as number, status today], ...] of the product's packages in the archive of the BASG list;
       the row anchor is given only where it differs from `anchor()`
    k: packages in the archive of the BASG list without a register product [PZN as number (0 = none), name, substance
       page (-1 = none), status today, target], target 1 = /packung/<PZN>/, else the package path."""
    order = sorted(subs, key=lambda label: (substance_slug(label), label))
    sidx = {label: i for i, label in enumerate(order)}
    statuses = [""] + sorted({p["current_status"] for p in data.packages.values() if p["current_status"]},
                             key=lambda st: (_rank(st), st))
    stx = {st: i for i, st in enumerate(statuses)}
    holders = sorted({r["p"]["company"] for r in rows})
    hidx = {h: i for i, h in enumerate(holders)}
    entries, mapped = [], set()
    for r in rows:
        p = r["p"]
        pk = [[int(t["pzn"]) if (t["pzn"] or "").isdigit() else 0, stx[t["status"]]] for t in r["today"]]
        pk += [[int(t["pzn"]) if (t["pzn"] or "").isdigit() else 0, 0] for t in r["earlier"]]
        mapped.update(t["path"] for t in r["today"] + r["earlier"])
        entry = [p["zl"], p["name"], sidx[r["page"]], stx.get(r["status"] or "", 0), hidx[p["company"]], p["atc"]]
        if pk or r["anchor"] != anchor(p["zl"]):
            entry.append(pk)
        if r["anchor"] != anchor(p["zl"]):
            entry.append(r["anchor"])
        entries.append(entry)
    packages = []
    for p in data.packages.values():
        if p["path"] in mapped:
            continue
        pzn = (p["pzn"] or "").zfill(7) if p["pzn"] else ""
        packages.append([int(pzn) if pzn.isdigit() else 0, p["label"], sidx.get(p["substance"], -1),
                         stx.get(p["current_status"] or "", 0), 1 if pzn and p["path"] == f"packung/{pzn}/" else p["path"]])
    packages.sort(key=lambda e: (e[1].casefold(), e[1], e[0], str(e[4])))
    return {
        "st": [[st, status_class(st) if st else "s-none"] for st in statuses],
        "s": [[label, subs[label]["path"], subs[label]["n_products"], *([subs[label]["aliases"]] if subs[label]["aliases"] else [])]
              for label in order],
        "h": holders,
        "p": entries,
        "k": packages,
    }


# --- early-warning page: register values instead of ASP values ---------------------------------------

def early_warning(conn: sqlite3.Connection, fw: dict, rows: list[dict]) -> None:
    """Add register values to the rows of the early-warning list and the register hints, in place. The selection and
    the tiers stay exactly as `fruehwarnung.build` made them (they use the ASP list internally); only what is shown
    changes: approved products per substance and holder names from the BASG register instead of ASP counts and names,
    and substances without a page of their own get the label and link of the register page with that ATC code."""
    products = [r["p"] for r in rows]
    by_atc: dict[str, list[dict]] = defaultdict(list)
    pages: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        for c in r["p"]["atcs"]:
            by_atc[c].append(r["p"])
            pages[c][(r["page"], r["href"].split("#", 1)[0])] += 1

    def name_page(item: dict) -> None:  # label and link of the register page for substances without a page
        if not item.get("path") and pages.get(item["atc5"]):
            item["label"], item["path"] = _top(pages[item["atc5"]])

    fw["register_atc"] = set(by_atc)
    by_key: dict[str, list[dict]] = defaultdict(list)  # approval number of the ASP list (EU: without pack suffix) -> products
    for p in products:
        for k in {zl_norm(p["zl"]), *zl_keys(p["zl"])}:
            by_key[k].append(p)
            if k.startswith("EU/"):
                by_key[k.rsplit("/", 1)[0]].append(p)
    asp = fruehwarnung.asp_products(conn)  # internal only: which ASP products stand behind a holder of the list

    def companies(atc5: str, hk: str | None, zls: list[str]) -> list[str]:
        names = {p["company"] for p in by_atc.get(atc5, []) if hk and holder_key(p["company"]) == hk}
        if not names:
            names = {p["company"] for z in zls for p in by_key.get(zl_norm(z), []) if atc5 in p["atcs"] or not p["atcs"]}
        return sorted(n for n in names if n)

    def count(atc5: str, name: str) -> int:
        return len({p["zl"] for p in by_atc.get(atc5, []) if p["company"] == name})

    for r in fw["rows"]:
        name_page(r)
        r["n_products"] = len({p["zl"] for p in by_atc.get(r["atc5"], [])})
        for h in r["holder_hits"]:
            hk = holder_key(h["holder"])
            h["names"] = companies(r["atc5"], hk, [zl for zl, a in asp.items() if a["atc5"] == r["atc5"] and a["holder_key"] == hk])
    reg = fw["register"]
    active_zl, active_by_atc = fruehwarnung.basg_active(conn)
    for o in reg["others"]:
        name_page(o)
        groups: dict[str, list[str]] = defaultdict(list)
        for zl, a in asp.items():
            if a["atc5"] == o["atc5"] and fruehwarnung.other_holder_reported(a, active_zl, active_by_atc):
                groups[a["holder_key"] or zl].append(zl)
        names = {n for hk, zls in groups.items() for n in companies(o["atc5"], hk if hk not in zls else None, zls)}
        o["holders"] = sorted(({"name": n, "products": count(o["atc5"], n)} for n in names), key=lambda h: (-h["products"], h["name"]))
    for c in reg["changes"]:
        name_page(c)
        c["n_products"] = len({p["zl"] for p in by_atc.get(c["atc5"], [])})
