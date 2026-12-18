import gzip
import json
import os
import time
from datetime import datetime, timedelta, timezone
from email.message import Message

import pytest

from stockout_at.archive import Archive, basg_produced_on, fetch_all
from stockout_at.mirror import mirror, verify
from stockout_at.status import collect, missing_basg_days

BASG = b"""<?xml version="1.0" encoding="UTF-8"?>
<VEASP><Meta version="1" countryScope="AUT" producedOn="2026-10-17T02:00:08"><Author>AGES</Author></Meta>
<Packungen><Packung PZN="1"><Status>Nicht verf\xc3\xbcgbar</Status></Packung></Packungen></VEASP>"""
EMA = b"PK\x03\x04fake-xlsx"


class Resp:
    def __init__(self, body, status=200):
        self.body, self.status, self.headers = body, status, Message()

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def opener_for(bodies):
    def opener(req, timeout):
        body = bodies[req.full_url]
        if isinstance(body, Exception):
            raise body
        return Resp(body)
    return opener


def urls():
    from stockout_at.archive import SOURCES
    return {n: s.url for n, s in SOURCES.items()}


def test_fetch_stores_new_versions_and_records_failures_without_blocking(tmp_path):
    u = urls()
    archive = Archive(tmp_path / "a")
    opener = opener_for({u["basg"]: BASG, u["bfarm"]: OSError("kaputt"), u["ema"]: EMA})
    entries = fetch_all(archive, ["basg", "bfarm", "ema"], opener=opener, sleep=lambda s: None)

    by = {e["source"]: e for e in entries}
    assert by["basg"]["ok"] and not by["basg"]["duplicate"]
    assert by["basg"]["produced_on"] == "2026-10-17T02:00:08"
    assert by["basg"]["path"].startswith("basg/2026/2026-10-17T02-00-08_")
    assert gzip.decompress((archive.root / by["basg"]["path"]).read_bytes()) == BASG
    assert not by["bfarm"]["ok"] and by["bfarm"]["attempts"] == 3 and "kaputt" in by["bfarm"]["error"]
    assert by["ema"]["ok"] and by["ema"]["warnings"] == []

    # second run: identical content is only noted, no new file
    again = fetch_all(Archive(archive.root), ["basg"], opener=opener, sleep=lambda s: None)
    assert again[0]["duplicate"] and again[0]["path"] == by["basg"]["path"]
    assert len(list(archive.root.rglob("*.gz"))) == 2
    assert len(archive.entries()) == 4


def test_paged_source_is_stored_as_one_jsonl_bundle(tmp_path):
    from stockout_at.archive import SOURCES
    url = SOURCES["cima"].url
    pages = {url.format(page=1): b'{"pagina":1,"resultados":[{"cn":"1"}]}',
             url.format(page=2): b'{"pagina":2,"resultados":[{"cn":"2"}]}',
             url.format(page=3): b'{"pagina":3,"resultados":[]}'}
    archive = Archive(tmp_path / "a")
    e = fetch_all(archive, ["cima"], opener=opener_for(pages), sleep=lambda s: None)[0]
    assert e["ok"] and e["path"].endswith(".jsonl.gz") and e["warnings"] == []
    assert archive.read(e["path"]).split(b"\n") == [pages[url.format(page=1)], pages[url.format(page=2)]]


def test_produced_on_missing_is_kept_but_counts_as_failure(tmp_path):
    u = urls()
    archive = Archive(tmp_path / "a")
    [e] = fetch_all(archive, ["basg"], opener=opener_for({u["basg"]: b"<html>Wartung</html>"}), sleep=lambda s: None)
    assert not e["ok"] and e["attempts"] == 3 and e["warnings"] and (archive.root / e["path"]).exists()
    assert basg_produced_on(BASG) == "2026-10-17T02:00:08"


def test_maintenance_page_is_retried_and_fetched_again_next_run(tmp_path):
    from stockout_at.archive import SOURCES, _fetched_recently
    from stockout_at.build import _unique_files
    u = urls()
    xls = b"\xd0\xcf\x11\xe0fake-xls"
    answers = [b"<html>Site en maintenance</html>"] * 3 + [xls]
    waits = []

    def opener(req, timeout):
        assert req.full_url == u["ansm"]
        return Resp(answers.pop(0))

    archive = Archive(tmp_path / "a")
    [bad] = fetch_all(archive, ["ansm"], opener=opener, sleep=waits.append)
    assert not bad["ok"] and bad["attempts"] == 3 and len(waits) == 2
    assert "Formatprüfung: keine xls-Datei" in bad["error"]
    assert archive.read(bad["path"]).startswith(b"<html>")  # kept for diagnosis
    assert not _fetched_recently(archive, SOURCES["ansm"]) and _unique_files(archive, "ansm") == []

    [good] = fetch_all(archive, ["ansm"], opener=opener, sleep=waits.append)
    assert good["ok"] and good["warnings"] == [] and archive.read(good["path"]) == xls
    assert _fetched_recently(archive, SOURCES["ansm"]) and [e["path"] for e in _unique_files(archive, "ansm")] == [good["path"]]


def test_sukl_sk_rejects_portal_html_and_empty_event_lists(tmp_path):
    from stockout_at.archive import REJECTED_PATHS, last_success
    from stockout_at.build import _unique_files

    archive = Archive(tmp_path / "a")
    url = urls()["sukl_sk"]
    header = "Podanie;Držiteľ;Kód;Liek;Účinnosť;Predmet\n".encode()
    good = header + b"2026-12-11;;1234A;Test;2026-12-10;O\n"  # a resumption is a readable event
    html = b"<!DOCTYPE html><html>Zmena webovej adresy; Podanie</html>"

    def fetch(body):
        return fetch_all(archive, ["sukl_sk"], opener=opener_for({url: body}), sleep=lambda s: None)[0]

    accepted = fetch(good)
    assert accepted["ok"]
    known_bad = next(p for p in REJECTED_PATHS if p.startswith("sukl_sk/"))
    archive.append({**accepted, "path": known_bad, "fetched_at": "2099-12-14T05:28:14Z"})
    for rejected in (b"", html, b"Podanie;K\xc3\xb3d\n", header, header + b"garbage;;1234A;Test;;R\n"):
        e = fetch(rejected)
        assert not e["ok"] and e["attempts"] == 3 and archive.read(e["path"]) == rejected
    assert [e["path"] for e in _unique_files(archive, "sukl_sk")] == [accepted["path"]]
    assert last_success(archive, "sukl_sk").isoformat() == accepted["fetched_at"].replace("Z", "+00:00")


def test_stale_capture_is_left_out_and_a_new_one_fails(tmp_path):
    """A cache served an older version (ogyei 2026-10-22): the build ignores it; a new one is a failed fetch."""
    import sqlite3
    from stockout_at.archive import retry_due, stale_paths
    from stockout_at.build import _unique_files, build

    def hu(*tks):
        return ("Termék neve;TK szám;A hiány kezdete;ATC kód 1/ATC kód 2\n"
                + "".join(f"Produkt {tk};{tk};01.06.2026;N02BE01\n" for tk in tks)).encode("iso-8859-2")

    archive = Archive(tmp_path / "a")

    def put(source, body, fetched, lm, ext="csv"):
        return archive.store(source, body, ext=ext, stamp=fetched.replace(":", ""),
                             meta={"origin": "live", "fetched_at": fetched, "last_modified": lm, "warnings": []})

    good = put("ogyei", hu(1, 2), "2026-10-22T05:00:00Z", "Thu, 22 Oct 2026 00:30:45 GMT")
    old = put("ogyei", hu(1, 2, 9), "2026-10-22T16:24:53Z", "Thu, 11 Jun 2026 12:43:44 GMT")  # archived before the rule
    later = put("ogyei", hu(1), "2026-10-23T05:00:00Z", "Fri, 23 Oct 2026 00:30:40 GMT")
    put("basg", BASG, "2026-10-17T02:00:08Z", None, "xml")  # BASG sends no Last-Modified: never stale
    put("basg", BASG.replace(b"2026-10-17", b"2026-10-16"), "2026-10-18T02:00:08Z", None, "xml")
    assert stale_paths(archive.entries()) == {old["path"]}
    assert [e["path"] for e in _unique_files(archive, "ogyei")] == [good["path"], later["path"]]
    assert len(_unique_files(archive, "basg")) == 2
    build(archive, tmp_path / "db.sqlite")
    conn = sqlite3.connect(tmp_path / "db.sqlite")
    hu_items = dict(conn.execute("SELECT product, last_seen FROM foreign_items WHERE source = 'ogyei'"))
    assert hu_items == {"Produkt 1": "2026-10-23", "Produkt 2": "2026-10-22"}  # Produkt 9 only in the stale file
    conn.close()

    def opener(answers):
        def open_(req, timeout):
            body, lm = answers.pop(0)
            r = Resp(body)
            r.headers["Last-Modified"] = lm
            return r
        return open_

    june = (hu(1, 2, 7), "Wed, 10 Jun 2026 08:00:00 GMT")
    [bad] = fetch_all(archive, ["ogyei"], opener=opener([june] * 3), sleep=lambda s: None)
    assert not bad["ok"] and bad["attempts"] == 3 and "veraltete Fassung" in bad["error"]
    assert archive.read(bad["path"]) == hu(1, 2, 7) and "ogyei" in retry_due(archive)  # kept; catch-up run retries
    [again] = fetch_all(archive, ["ogyei"], opener=opener([june] * 3), sleep=lambda s: None)
    assert not again["ok"] and again["duplicate"]  # the same old bytes once more: still a failure
    [same] = fetch_all(archive, ["ogyei"], opener=opener([(hu(1), "Thu, 22 Oct 2026 00:00:00 GMT")]), sleep=lambda s: None)
    assert same["ok"] and same["duplicate"] and same["path"] == later["path"]  # known good bytes are harmless
    assert [e["path"] for e in _unique_files(archive, "ogyei")] == [good["path"], later["path"]]


def test_eudragmdp_search_runs_in_session_and_export_is_stored(tmp_path):
    u = urls()
    xls = b"\xd0\xcf\x11\xe0fake-xls LOC-100096104"
    seen = []

    def opener(req, timeout):
        seen.append((req.full_url, req.get_method(), req.get_header("Cookie")))
        if req.full_url == u["eudragmdp"] and req.get_method() == "GET":
            r = Resp(b"<form name='GMPNCSearchForm'>")
            r.headers["Set-Cookie"] = "JSESSIONID=abc; Path=/; HttpOnly"
            return r
        if req.get_method() == "POST":
            assert b"fromDate=2000-01-01" in req.data
            return Resp(b"<td class='d'>1 to 10 of 84</td>")
        return Resp(xls)

    [e] = fetch_all(Archive(tmp_path / "a"), ["eudragmdp"], opener=opener, sleep=lambda s: None)
    assert e["ok"] and e["path"].endswith(".xls.gz") and e["warnings"] == []
    assert seen[-1] == (u["eudragmdp"] + "?ctrl=searchGMPNCResultControlList&action=ExportList", "GET", "JSESSIONID=abc")


def test_marker_check_flags_wrong_file(tmp_path):
    u = urls()
    [ok] = fetch_all(Archive(tmp_path / "a"), ["erviss_ili"], sleep=lambda s: None,
                     opener=opener_for({u["erviss_ili"]: b"survtype,countryname,yearweek\n"}))
    assert ok["warnings"] == []
    [bad] = fetch_all(Archive(tmp_path / "b"), ["sari_region"], sleep=lambda s: None,
                      opener=opener_for({u["sari_region"]: b"<html>404</html>"}))
    assert bad["warnings"] == ["Kennung JAHR;KW fehlt"]


def test_scheduled_run_fetches_daily_sources_once_a_day(tmp_path, monkeypatch):
    from stockout_at import archive as arch
    u = urls()
    bodies = {url: OSError("nicht abgerufen") for url in u.values()}
    bodies[u["ansm"]] = b"\xd0\xcf\x11\xe0fake-xls"
    archive = Archive(tmp_path / "a")
    fetch_all(archive, ["ansm"], opener=opener_for(bodies), sleep=lambda s: None)
    monkeypatch.setattr(arch, "RETRY_DELAYS", ())
    names = [e["source"] for e in fetch_all(archive, opener=opener_for(bodies), sleep=lambda s: None)]
    assert "ansm" not in names and "basg" in names
    later = arch.utcnow() + timedelta(hours=21)
    monkeypatch.setattr(arch, "utcnow", lambda: later)
    names = [e["source"] for e in fetch_all(archive, opener=opener_for(bodies), sleep=lambda s: None)]
    assert "ansm" in names


def test_mirror_copies_verifies_and_reports_missing_drive(tmp_path):
    archive = Archive(tmp_path / "a")
    archive.store("basg", BASG, ext="xml", stamp="2026-10-17T02-00-08", meta={})
    target = tmp_path / "m"

    assert mirror(archive.root, target, mount=None) == {"ok": True, "copied": 1}
    assert verify(archive.root, target) == []
    assert (target / "manifest.jsonl").exists()
    assert mirror(archive.root, target, mount=None)["copied"] == 0

    log = archive.root / "protokoll" / "merkmale" / "2026" / "2026-10-17.csv.gz"  # replaced later that day, same size
    log.parent.mkdir(parents=True)
    log.write_bytes(b"morgens")
    assert mirror(archive.root, target, mount=None)["copied"] == 1
    log.write_bytes(b"abends!")
    os.utime(log, (time.time() + 5, time.time() + 5))
    assert mirror(archive.root, target, mount=None)["copied"] == 1
    assert (target / log.relative_to(archive.root)).read_bytes() == b"abends!"

    result = mirror(archive.root, target, mount=tmp_path / "not-mounted")
    assert not result["ok"]
    state = json.loads((archive.root / "mirror_state.json").read_text())
    assert "nicht eingehängt" in state["last_error"]


def test_missing_basg_days_and_status(tmp_path):
    entries = [
        {"source": "basg", "origin": "live", "ok": True, "produced_on": f"2026-10-{d}T02:00:08"} for d in (15, 17)
    ]
    now = datetime(2026, 10, 17, 10, 0, tzinfo=timezone.utc)  # 12:00 in Vienna
    first, gaps = missing_basg_days(entries, now)
    assert str(first) == "2026-10-15" and [str(d) for d in gaps] == ["2026-10-16"]

    archive = Archive(tmp_path / "a")
    report = collect(archive, None, now)
    assert any("noch kein erfolgreicher Abruf" in w for w in report["warnings"])


def _fetch_args(archive, source=None, nachholen=False, eko=False):
    import argparse
    return argparse.Namespace(archive=str(archive.root), no_mirror=True, mirror_dir="unused", mirror_mount=None,
                              source=source, nachholen=nachholen, eko=eko)


def test_eko_night_run_fetches_only_eko(tmp_path, monkeypatch):
    from stockout_at import cli
    archive = Archive(tmp_path / "a")
    calls = []
    monkeypatch.setattr(cli, "_eko", lambda a: calls.append("eko") or True)
    monkeypatch.setattr(cli, "fetch_all", lambda a, names: calls.append("quellen") or [])
    assert cli.cmd_fetch(_fetch_args(archive, eko=True)) == 0 and calls == ["eko"]


def test_catch_up_retries_only_failed_every_run_sources(tmp_path, monkeypatch, capsys):
    from stockout_at import cli
    from stockout_at.archive import iso, retry_due, utcnow
    archive = Archive(tmp_path / "a")
    t = iso(utcnow() - timedelta(hours=2))
    for e in ({"source": "bfarm", "ok": True}, {"source": "bfarm", "ok": False, "error": "weg"},
              {"source": "ema", "ok": False, "error": "weg"}, {"source": "ema", "ok": True},
              {"source": "eudragmdp", "ok": False, "error": "weg"},  # once a day: next scheduled run retries it
              {"source": "ansm", "ok": False, "error": "Formatprüfung"}, {"source": "basg", "ok": True}):
        archive.append({"origin": "live", "fetched_at": t, "warnings": [], **e})
    assert retry_due(archive) == ["bfarm"]

    asked = []
    monkeypatch.setattr(cli, "fetch_all", lambda a, names: asked.append(names) or [])
    assert cli.cmd_fetch(_fetch_args(archive, nachholen=True)) == 0
    assert asked == [["bfarm"]] and "Nachholen: bfarm" in capsys.readouterr().out
    archive.append({"source": "bfarm", "origin": "live", "ok": True, "fetched_at": t, "warnings": []})
    assert cli.cmd_fetch(_fetch_args(archive, nachholen=True)) == 0 and asked == [["bfarm"]]


def test_failed_source_is_an_error_only_for_basg_or_after_36_hours(tmp_path, monkeypatch, capsys):
    from stockout_at import cli
    from stockout_at.archive import iso, utcnow
    archive = Archive(tmp_path / "a")
    for name, hours in (("bfarm", 10), ("ema", 40), ("basg", 1), ("eudragmdp", 99)):
        archive.append({"source": name, "origin": "live", "ok": True, "warnings": [],
                        "fetched_at": iso(utcnow() - timedelta(hours=hours))})

    def run(name):
        monkeypatch.setattr(cli, "fetch_all", lambda a, names: [{"source": name, "ok": False, "error": "weg"}])
        return cli.cmd_fetch(_fetch_args(archive, source=[name]))

    assert run("bfarm") == 0 and "WARNUNG bfarm: weg (letzter Erfolg vor 10 h" in capsys.readouterr().out
    assert run("ema") == 1 and "FEHLER ema: weg" in capsys.readouterr().out
    assert run("basg") == 1  # the core source always alarms
    assert run("aifa") == 1  # never fetched successfully
    assert run("eudragmdp") == 0 and "letzter Erfolg vor 99 h" in capsys.readouterr().out


def test_public_code_fetches_none_of_the_withheld_sources():
    from stockout_at import archive as arch
    withheld = {"edqm", "fimea", "fimea_reg", "mia_asp", "mia_abst", "mia_verl", "mia_ve",
                "halmed", "basg_msc", "basg_dhpc", "dmp_no", "eko_pdf", "infarmed", "anm_ro", "zva_lv", "bwl_ch"}
    assert not withheld & set(arch.SOURCES)


def test_user_agent_names_a_contact_only_when_set(tmp_path, monkeypatch):
    seen = []

    def opener(req, timeout):
        seen.append(req.get_header("User-agent"))
        return Resp(BASG)

    monkeypatch.delenv("STOCKOUT_CONTACT", raising=False)
    fetch_all(Archive(tmp_path / "a"), ["basg"], opener=opener, sleep=lambda s: None)
    monkeypatch.setenv("STOCKOUT_CONTACT", "  radar@example.org\n")
    fetch_all(Archive(tmp_path / "b"), ["basg"], opener=opener, sleep=lambda s: None)
    monkeypatch.setenv("STOCKOUT_CONTACT", "")
    fetch_all(Archive(tmp_path / "c"), ["basg"], opener=opener, sleep=lambda s: None)
    base = "LieferengpassRadar/0.1 (+https://github.com/benediktneumayer2-tech/lieferengpass-radar"
    assert seen == [base + ")", base + "; Kontakt: radar@example.org)", base + ")"]


def test_empty_mirror_setting_means_no_copy(tmp_path, monkeypatch, capsys):
    import argparse

    from stockout_at import cli
    from stockout_at.status import MIRROR_OFF
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("STOCKOUT_MIRROR", raising=False)
    monkeypatch.delenv("STOCKOUT_MIRROR_MOUNT", raising=False)
    monkeypatch.setattr(cli, "mirror", lambda *a: pytest.fail("keine Kopie erwartet"))
    monkeypatch.setattr(cli, "fetch_all", lambda a, names: [])
    for empty in ("", "  "):  # an empty value never means the working directory
        archive, mirror_root, mount = cli._paths(argparse.Namespace(
            archive="a", no_mirror=False, mirror_dir=empty, mirror_mount="/nicht/da"))
        assert mirror_root is None and mount is None

    assert cli.main(["--archive", "a", "fetch", "--source", "basg"]) == 0
    assert cli.main(["--archive", "a", "--mirror-dir", "", "mirror"]) == 0
    assert cli.main(["--archive", "a", "status"]) == 2  # warnings: nothing fetched yet, none about the copy
    out = capsys.readouterr().out
    assert out.count(MIRROR_OFF) == 2 and "FEHLER" not in out
    assert not any("Kopie" in w for w in cli.collect(Archive(tmp_path / "a"), None, cli.utcnow())["warnings"])
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a"] and not list((tmp_path / "a").iterdir())


def test_import_legacy_without_package_fails_with_clear_message(tmp_path, monkeypatch, capsys):
    from stockout_at import cli, legacy
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(legacy, "DEFAULT_PACKAGE", None)
    assert cli.main(["--archive", "a", "--no-mirror", "import-legacy", "--no-wayback"]) == 2
    err = capsys.readouterr().err
    assert "Kein Datenpaket für die Vorgeschichte angegeben" in err and "STOCKOUT_LEGACY_PACKAGE" in err
    assert not (tmp_path / "a" / "manifest.jsonl").exists()


def test_watched_source_fails_with_one_attempt_and_only_a_warning(tmp_path, monkeypatch, capsys):
    from stockout_at import cli
    u = urls()
    archive = Archive(tmp_path / "a")
    asked, waits = [], []

    def opener(req, timeout):
        asked.append(req.full_url)
        raise OSError("gesperrt")

    [e] = fetch_all(archive, ["ema_medicines"], opener=opener, sleep=waits.append)
    assert not e["ok"] and e["attempts"] == 1 and asked == [u["ema_medicines"]] and waits == [60]  # EMA pause, no retries
    monkeypatch.setattr(cli, "fetch_all", lambda a, names: [e])
    assert cli.cmd_fetch(_fetch_args(archive, source=["ema_medicines"])) == 0  # even without any earlier success
    out = capsys.readouterr().out
    assert "WARNUNG ema_medicines: OSError: gesperrt" in out and "noch kein Erfolg" in out and "FEHLER" not in out


def test_daily_run_fetches_watched_sources_last_and_never_fails_on_them(tmp_path, monkeypatch, capsys):
    from stockout_at import archive as arch, cli
    archive = Archive(tmp_path / "a")
    archive.append({"source": "basg", "origin": "live", "ok": True, "path": "basg/2026/x.xml.gz"})
    calls = []
    for step in ("cmd_fetch", "cmd_build", "_export_metrics", "_rueckblick_json", "cmd_site", "_write_daily_logs", "_publish_daily_logs"):
        monkeypatch.setattr(cli, step, lambda *args, step=step: calls.append(step) or 0)

    def watched(a, names=None, watch=False):
        calls.append(f"fetch_all(watch={watch})")
        return [{"source": "ema_medicines", "ok": False, "error": "gesperrt"}]

    monkeypatch.setattr(cli, "fetch_all", watched)
    args = _fetch_args(archive)
    args.db, args.export_json = str(tmp_path / "d" / "stockout.sqlite"), None
    assert cli.cmd_daily(args) == 0
    assert calls == ["cmd_fetch", "cmd_build", "_write_daily_logs", "_export_metrics", "_rueckblick_json",
                     "cmd_site", "_publish_daily_logs", "fetch_all(watch=True)"]
    out = capsys.readouterr().out
    assert out.index("Schritt Protokoll: OK") < out.index("WARNUNG ema_medicines") and "Tageslauf: alles OK" in out

    monkeypatch.setattr(cli, "fetch_all", lambda a, names=None, watch=False: 1 / 0)  # a programming error
    assert cli.cmd_daily(args) == 0 and "WARNUNG Beobachtet: ZeroDivisionError" in capsys.readouterr().out

    # the regular fetch step never takes a watched source, the last step only the due watched ones (no own timer)
    def offline(req, timeout):
        raise OSError("aus")

    regular = {e["source"] for e in arch.fetch_all(Archive(tmp_path / "b"), opener=offline, sleep=lambda s: None)}
    last = {e["source"] for e in arch.fetch_all(Archive(tmp_path / "c"), watch=True, opener=offline, sleep=lambda s: None)}
    assert regular == {n for n, s in arch.SOURCES.items() if not s.watch}
    assert last == {n for n, s in arch.SOURCES.items() if s.watch and not s.timer} and "ema_union" in last


def test_daily_basg_timeout_cannot_write_from_yesterdays_database(tmp_path, monkeypatch, capsys):
    from stockout_at import cli, modell

    archive = Archive(tmp_path / "a")
    fetch_all(archive, ["basg"], opener=opener_for({urls()["basg"]: BASG}))
    args = _fetch_args(archive, source=["basg"])
    args.db, args.export_json = str(tmp_path / "db.sqlite"), None
    day = "2026-10-18"
    monkeypatch.setattr(cli, "_vienna_day", lambda: day)
    monkeypatch.setattr(cli, "fetch_all", lambda a, names: fetch_all(
        a, names, opener=opener_for({urls()["basg"]: TimeoutError("BASG-Timeout")}), sleep=lambda s: None))
    for step in ("cmd_site", "_rueckblick_json", "_export_metrics", "_watched"):
        monkeypatch.setattr(cli, step, lambda args: 0)

    path = archive.root / modell.LOG_DIR / day[:4] / f"{day}.csv.gz"
    assert cli.cmd_daily(args) == 1 and not path.exists()
    out = capsys.readouterr().out
    assert "BASG-Timeout" in out and "kein vollständiger BASG-Stand für 2026-10-18" in out
    prior = modell.write_log(archive.root, day, {}, "vorhanden").read_bytes()
    assert cli.cmd_daily(args) == 1 and path.read_bytes() == prior


def test_daily_saves_first_prediction_early_and_only_replaces_on_success(tmp_path, monkeypatch):
    from stockout_at import cli, merkmale, modell

    archive = Archive(tmp_path / "a")
    fetch_all(archive, ["basg"], opener=opener_for({urls()["basg"]: BASG}))
    args = _fetch_args(archive, source=["basg"])
    args.db, args.export_json = str(tmp_path / "db.sqlite"), None
    day = "2026-10-17"
    monkeypatch.setattr(cli, "_vienna_day", lambda: day)
    for step in ("cmd_fetch", "_rueckblick_json", "_export_metrics", "_watched"):
        monkeypatch.setattr(cli, step, lambda args: 0)
    calls = iter((0.2, 0.3, 0.4))

    def predict(*args):
        p = next(calls)
        return {"zeilen": {"A01AA01": {"stufe": "A", "p": {h: {"z3_v0": p} for h in modell.HORIZONS}}},
                "pruefplan": "synthetic"}

    monkeypatch.setattr(modell, "predict_all", predict)
    monkeypatch.setattr(merkmale, "rows", lambda *args: 1 / 0)
    path = archive.root / modell.LOG_DIR / day[:4] / f"{day}.csv.gz"
    monkeypatch.setattr(cli, "cmd_site", lambda args: int(not path.exists()))
    assert cli.cmd_daily(args) == 1
    assert "0.20000" in gzip.decompress(path.read_bytes()).decode()

    earlier = path.read_bytes()
    monkeypatch.setattr(merkmale, "rows", lambda *args: [{"hinweis": "", "vertrieb_eingestellt_gemeldet": 0}])
    monkeypatch.setattr(cli, "cmd_site", lambda args: 1)
    assert cli.cmd_daily(args) == 1 and path.read_bytes() == earlier

    monkeypatch.setattr(cli, "cmd_site", lambda args: 0)
    assert cli.cmd_daily(args) == 0
    assert "0.40000" in gzip.decompress(path.read_bytes()).decode()


def test_status_lists_watched_sources_apart_and_warns_after_min_hours_plus_36(tmp_path):
    from stockout_at.archive import iso
    from stockout_at.status import render
    archive = Archive(tmp_path / "a")
    now = datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc)
    t = iso(now - timedelta(days=3))
    archive.append({"source": "abwasser_wien", "origin": "live", "ok": True, "duplicate": False, "warnings": [],
                    "path": "abwasser_wien/2026/x.csv.gz", "recorded_at": t, "fetched_at": t})
    report = collect(archive, None, now)
    assert "abwasser_wien" in report["watched"] and "abwasser_wien" not in report["sources"] and "basg" in report["sources"]
    assert not any(w.startswith("abwasser_wien") for w in report["warnings"])  # weekly source, 3 days ago
    assert "ema_union: noch kein erfolgreicher Abruf" in report["warnings"]
    assert "Beobachtete Quellen" in render(report)
    later = collect(archive, None, now + timedelta(days=6))  # 9 days without success
    assert "abwasser_wien: letzter erfolgreicher Abruf älter als 196 h" in later["warnings"]


def test_link_search_paging_and_html_marker(tmp_path):
    from stockout_at.archive import Source, fetch_source
    archive = Archive(tmp_path / "a")

    # link search: the newest file by the date in its link (Portuguese month names, numeric dates, spaces in the path)
    page = ('<a href="/documents/9/Lista+de+proibi%C3%A7%C3%B5es+-+2+outubro+2026/b">Lista de proibições 2 outubro 2026</a>'
            '<a class="x" href="/documents/9/a">Lista de proibi&ccedil;&otilde;es a partir de <b>13&nbsp;de novembro</b>\n'
            ' de 2026</a><a href="/andere-1.12.2026.xlsx">Andere Liste</a>').encode()
    pt = Source("t_pt", "https://pt.test/web/seite", "xlsx", watch=True, link=r"Lista de proibições")
    newest = "https://pt.test/documents/9/a"
    e = fetch_source(archive, pt, opener=opener_for({pt.url: page, newest: EMA}), sleep=lambda s: None)
    assert e["ok"] and e["file_url"] == newest and archive.read(e["path"]) == EMA
    ro = Source("t_ro", "https://ro.test/liste/", "pdf", watch=True, link=r"Notificari Sunset.*\.pdf")
    page = b'<a href="/_/D M/31.07.2026 Notificari Sunset.pdf">alt</a> <a href="/_/D M/13.11.2026 Notificari Sunset.pdf">neu</a>'
    newest = "https://ro.test/_/D%20M/13.11.2026%20Notificari%20Sunset.pdf"
    e = fetch_source(archive, ro, opener=opener_for({ro.url: page, newest: b"%PDF-1.7"}), sleep=lambda s: None)
    assert e["ok"] and e["file_url"] == newest
    # ANMDMR wrote "27.11. 2026" (space before the year) in the issue of 27.11.2026
    page = b'<a href="/_/D M/20.11.2026 Notificari Sunset.pdf">alt</a> <a href="/_/D M/27.11. 2026 Notificari Sunset.pdf">neu</a>'
    newest = "https://ro.test/_/D%20M/27.11.%202026%20Notificari%20Sunset.pdf"
    e = fetch_source(archive, ro, opener=opener_for({ro.url: page, newest: b"%PDF-1.7 b"}), sleep=lambda s: None)
    assert e["ok"] and e["file_url"] == newest
    bad = fetch_source(archive, ro, opener=opener_for({ro.url: b"<p>keine Liste</p>"}), sleep=lambda s: None)
    assert not bad["ok"] and "keine Datei verlinkt" in bad["error"]

    # paged JSON with an HTML table (ZVA): pages until the first one without a result table, a pause before each page
    zva = Source("t_lv", "https://lv.test/api/?p={page}", "jsonl", paged=True, watch=True, pause=3, page_rows=b"<thead")
    full = b'{"data":"<table><thead><tr><th>Name<\\/th><\\/tr><\\/thead><tr><td>A<\\/td><\\/tr><\\/table>","success":true}'
    empty = b'{"data":"<table class=\\"pages\\"><tr><td>1 2<\\/td><\\/tr><\\/table>","success":true}'
    asked, waits = [], []

    def opener(req, timeout):
        asked.append(req.full_url)
        return Resp(full if len(asked) < 3 else empty)

    e = fetch_source(archive, zva, opener=opener, sleep=waits.append)
    assert e["ok"] and asked == [zva.url.format(page=p) for p in (1, 2, 3)] and waits == [3, 3, 3]
    assert archive.read(e["path"]) == full + b"\n" + full

    # an HTML page counts only with its marker, which may stand far behind the first 3,000 bytes
    no = Source("t_no", "https://no.test/oversikt", "html", watch=True, expect=b'id="excelData"')
    good = b"<html>" + b"x" * 5000 + b'<input id="excelData" value="{}"></html>'
    assert fetch_source(archive, no, opener=opener_for({no.url: good}), sleep=lambda s: None)["ok"]
    bad = fetch_source(archive, no, opener=opener_for({no.url: b"<html>Wartung</html>"}), sleep=lambda s: None)
    assert not bad["ok"] and bad["attempts"] == 1 and "Kennung" in bad["error"]
    assert archive.read(bad["path"]) == b"<html>Wartung</html>"  # kept for diagnosis

