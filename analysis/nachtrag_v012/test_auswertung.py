"""Regression tests for the addendum evaluation on small synthetic archives (pytest)."""
import argparse
import csv
import gzip
import hashlib
import io
import json
from datetime import date, timedelta

import pytest

import auswertung as a
from pruefen import ROOT, registered_json
from stockout_at.archive import Archive

PLAN = registered_json(ROOT / "models" / "pruefplan.json")
HEAD = a.git("rev-parse", "HEAD")  # rehearsals run at the checked-out commit
LOG_ORDER = ("z3_v0", "z3_v0_ohne_ausland", "z3_v0_mit_de", "stufen_v0", "mittel_v0")  # column order of the real logs


def test_lead_sensitivity_ends_series_on_last_observed_day():
    report = date(2027, 3, 1)
    logs = {report - timedelta(days=gap): {"A01AA01": {"p": {56: {"z3_v0": 0.1}}}} for gap in (56, 8)}
    reports = {"A01AA01": [report]}
    registered = a.modell.lead_and_churn(logs, reports)["z3_v0"]
    with_sensitivity = a.modell.lead_and_churn(logs, reports, observed_series=True)["z3_v0"]
    assert registered["seit_tagen_median"] == 8 and registered["mind_7_tage"] == 1
    sensitivity = with_sensitivity.pop("sensitivitaet_beobachtete_serie")
    assert with_sensitivity == registered
    assert sensitivity == {"top50_meldungen": 1, "serientage_median": 1, "mind_7_serientage": 0,
                           "abstand_zur_meldung_tage_median": 8, "abstand_zur_meldung_ueber_ein_tag": 1}


def store(root, source, name, body, recorded, **extra):
    """Write a gzip file into the archive and append its manifest line."""
    rel = f"{source}/{name[:4]}/{name}"
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_bytes(gzip.compress(body, mtime=0))
    entry = {"source": source, "ok": True, "path": rel, "sha256": hashlib.sha256(body).hexdigest(),
             "recorded_at": recorded, **extra}
    with (root / "manifest.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(entry) + "\n")
    return rel


def basg(root, produced, packages=(), complete=True, suffix="a"):
    """A BASG file; a partial capture is cut off before its closing tags."""
    body = f'<?xml version="1.0" encoding="UTF-8"?>\n<VEASP><Meta producedOn="{produced}"/><Packungen>'
    for pzn, atc, begin in packages:
        body += (f'<Packung PZN="{pzn}" Zulassungsnummer="{pzn}" Datum_Meldung="{begin}" '
                 f'Beginn_Vertriebseinschraenkung="{begin}"><Bezeichnung_Arzneispezialitaet>P{pzn}'
                 f'</Bezeichnung_Arzneispezialitaet><Status>Nicht verfügbar</Status><ATCCodes>{atc}</ATCCodes>'
                 f'<Wirkstoffe>W{pzn}</Wirkstoffe></Packung>')
    raw = (body + "</Packungen></VEASP>").encode()
    name = f"{produced.replace(':', '-')}_{suffix}.xml.gz"
    return store(root, "basg", name, raw if complete else raw[:-12], f"{produced[:10]}T12:00:00Z",
                 produced_on=produced)


def write_log(root, day, probabilities, methods=LOG_ORDER):
    """A daily log in the registered format; probabilities: substance -> {method: p} (same p for all horizons)."""
    path = root / a.modell.LOG_DIR / str(day.year) / f"{day}.csv.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["datum", "atc5", "stufe", *(f"{m}_p{h // 7}" for m in methods for h in a.modell.HORIZONS),
                     "pruefplan"])
    for atc, p in probabilities.items():
        writer.writerow([day, atc, "-", *(f"{p[m]:.5f}" for m in methods for _ in a.modell.HORIZONS),
                         PLAN["sha256"][:12]])
    path.write_bytes(gzip.compress(out.getvalue().encode(), mtime=0))
    return path


@pytest.fixture
def archive(tmp_path):
    root = tmp_path / "archiv"
    root.mkdir()
    (root / "manifest.jsonl").touch()
    return root


def extraction(root, day):
    manifest = a.read_austrian_manifest(Archive(root))
    return a.fixed_extraction(root, manifest, a.StoredFiles(root), day, "0" * 40, None, False)


def run_args(root, seal, **options):
    values = dict(archive=root, seal=seal, report_date=None, reread=None, sealed_sha256=None, replacement_for=None,
                  db=None, later_db=None, source_commit=HEAD, internal=False, rehearsal_from=None,
                  rehearsal_reread_date=None, reconstruct_all_log_days=False, simulated_logs=None)
    return argparse.Namespace(**{**values, **options})


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


# 3: extraction availability


def test_seven_calendar_days_up_to_the_extraction_day(archive):
    basg(archive, "2027-04-23T02:00:00")
    source, outcome, _ = extraction(archive, date(2027, 4, 30))
    assert outcome is None and source["grund"].endswith("vom 2027-04-24 bis 2027-04-30")
    basg(archive, "2027-04-24T02:00:00")
    source, outcome, _ = extraction(archive, date(2027, 4, 30))
    assert outcome is not None and source["basg_letzter_vollstaendiger_stand"] == "2027-04-24"


def test_snapshot_dated_after_the_extraction_day_is_never_used(archive):
    basg(archive, "2027-08-24T02:00:00")
    late = basg(archive, "2027-09-01T02:00:00")
    with (archive / "manifest.jsonl").open("r+", encoding="utf-8") as stream:  # recorded before the end of 31.08.
        text = stream.read().replace('"2027-09-01T12:00:00Z"', '"2027-08-31T20:00:00Z"')
        stream.seek(0)
        stream.write(text)
    source, outcome, _ = extraction(archive, date(2027, 8, 31))
    assert outcome is None and source["ausgeschlossene_dateien"] == {late: "BASG-Stand nach dem Auszugstag"}
    basg(archive, "2027-08-26T02:00:00")
    source, outcome, _ = extraction(archive, date(2027, 8, 31))
    assert outcome is not None and source["basg_letzter_vollstaendiger_stand"] == "2027-08-26"
    assert source["basg_stand"] == "2027-08-26"


def test_complete_retry_wins_over_partial_capture_with_same_produced_on(archive):
    partial = basg(archive, "2027-04-30T02:00:00", [("1", "A01AA01", "2027-04-01")], complete=False, suffix="a")
    basg(archive, "2027-04-30T02:00:00", [("1", "A01AA01", "2027-04-01")], suffix="b")
    source, outcome, _ = extraction(archive, date(2027, 4, 30))
    assert outcome is not None and source["basg_vollstaendig"]
    assert source["ausgeschlossene_dateien"][partial].startswith("Teilstand")


def test_malformed_asp_xml_is_left_out_with_reason(archive):
    basg(archive, "2027-04-30T02:00:00")
    bad = store(archive, "asp", "2027-04-29_x.xml.gz", b'<?xml version="1.0"?><valueSet version="1"><concept',
                "2027-04-29T12:00:00Z")
    source, outcome, _ = extraction(archive, date(2027, 4, 30))
    assert outcome is not None and source["ausgeschlossene_dateien"] == {bad: "nicht lesbar (ParseError)"}


# 5: log validity


def test_log_without_forecast_columns_is_an_invalid_date(archive):
    probabilities = {"A01AA01": dict.fromkeys(LOG_ORDER, 0.1)}
    write_log(archive, date(2027, 1, 1), probabilities)
    write_log(archive, date(2027, 1, 15), probabilities, methods=LOG_ORDER[1:])
    logs, problems, digests = a.read_log_days(archive, date(2027, 1, 1), date(2027, 1, 31), PLAN["sha256"],
                                              PLAN["verfahren"])
    assert list(logs) == list(digests) == [date(2027, 1, 1)]
    assert problems == {date(2027, 1, 15): "Spalten fehlen: z3_v0_p4, z3_v0_p8, z3_v0_p12"}


# 1: replacement only with the record of the unavailable original extraction


def test_replacement_needs_the_unavailability_record(archive, tmp_path):
    rehearsal = dict(rehearsal_from=date(2027, 1, 1))
    record = tmp_path / "nachweis_2027-04-30.json.gz"
    first = a.first_reading(run_args(archive, record, report_date=date(2027, 4, 30), **rehearsal))
    assert first["status"] == "Auszug nicht verfügbar" and first["nachweis"]["sha256"] == sha(record)
    evidence = json.loads(gzip.decompress(record.read_bytes()))
    assert evidence["art"] == a.UNAVAILABLE and evidence["auszugstag"] == "2027-04-30"
    assert evidence["auszug"]["grund"] and evidence["auszug"]["manifest_sha256"]

    def replacement(name, path=record, digest=None, day=date(2027, 5, 31)):
        return a.first_reading(run_args(archive, tmp_path / name, report_date=day, replacement_for=path,
                                        sealed_sha256=digest or sha(path), **rehearsal))

    with pytest.raises(ValueError, match="published SHA-256"):
        replacement("x1.json.gz", digest="0" * 64)
    with pytest.raises(ValueError, match="exists only for"):
        replacement("x2.json.gz", day=date(2027, 6, 30))
    seal = tmp_path / "siegel.json.gz"
    a.write_seal(seal, {**evidence, "art": a.SEAL})
    with pytest.raises(ValueError, match="needs the unavailability record"):
        replacement("x3.json.gz", path=seal)

    second = replacement("ersatz.json.gz")
    assert second["ersatzauszug_fuer"] == "2027-04-30" and second["ersatzregel"] == "kein weiterer Ersatz"
    with pytest.raises(ValueError, match="needs the unavailability record"):
        replacement("x4.json.gz", path=tmp_path / "ersatz.json.gz", day=date(2027, 5, 31))

    write_log(archive, date(2027, 1, 1), {"A01AA01": dict.fromkeys(LOG_ORDER, 0.1)})
    with pytest.raises(ValueError, match="daily logs differ"):
        replacement("x5.json.gz")


# 6: seals are never overwritten; the reread keeps the method order of the log


def test_source_commit_must_be_git_head(archive, tmp_path):
    with pytest.raises(ValueError, match="differs from --source-commit"):
        a.first_reading(run_args(archive, tmp_path / "s.json.gz", report_date=date(2027, 4, 30),
                                 rehearsal_from=date(2027, 1, 1), source_commit="0" * 40))


def test_existing_seal_is_refused(archive, tmp_path):
    seal = tmp_path / "siegel.json.gz"
    seal.write_bytes(b"x")
    with pytest.raises(ValueError, match="exists already"):
        a.first_reading(run_args(archive, seal, report_date=date(2027, 4, 30), rehearsal_from=date(2027, 1, 1)))
    with pytest.raises(FileExistsError):
        a.write_seal(seal, {})
    assert seal.read_bytes() == b"x"


def test_reread_keeps_best_method_in_brier_tie(archive, tmp_path):
    day = date(2030, 1, 1)
    basg(archive, "2030-03-01T02:00:00", [("1", "A01AA01", "2030-02-01")])
    # z3_v0_ohne_ausland and stufen_v0 tie as best; sorted keys would put stufen_v0 first.
    sharp = {"A01AA01": 0.9, "B01AA01": 0.05, "C01AA01": 0.05, "D01AA01": 0.05}
    write_log(archive, day, {atc: {"z3_v0": 0.3 if atc == "A01AA01" else 0.2, "z3_v0_ohne_ausland": p,
                                   "z3_v0_mit_de": 0.5, "stufen_v0": p, "mittel_v0": 0.5}
                             for atc, p in sharp.items()})
    seal = tmp_path / "siegel.json.gz"
    first = a.first_reading(run_args(archive, seal, report_date=date(2030, 3, 1), rehearsal_from=day,
                                     rehearsal_reread_date=date(2030, 3, 2)))
    best = first["horizonte"]["56"]["erstablesung"]["registriert"]["beste_menge"]["bestes"]
    later = a.reread(run_args(archive, None, reread=seal, sealed_sha256=first["siegel"]["sha256"]))
    entry = later["horizonte"]["56"]["zweitablesung_sensitivitaet"]
    assert best == "z3_v0_ohne_ausland" and entry["labels_gewechselt"] == 0
    assert entry["werte"]["registriert"]["beste_menge"]["bestes"] == best


# 7: exactly 10,000 valid two-way draws; no classification below the minimum of valid dates


def cases(dates, substances):
    return [{"t": t, "atc5": s, "y": int(i == j), "p": {n: 0.1 + 0.01 * (i + j) for n in a.PUBLIC}}
            for i, t in enumerate(dates) for j, s in enumerate(substances)]


def test_two_way_draws_are_always_complete():
    rows = [{"t": date(2027, 1, 1), "atc5": "A", "y": 1, "p": {n: 0.2 for n in a.PUBLIC}},
            {"t": date(2027, 1, 15), "atc5": "B", "y": 0, "p": {n: 0.1 for n in a.PUBLIC}}]
    assert len(a.Resampler(rows, a.ABLATION, 50).draws(2000, two_way=True)) == 2000  # an eighth are empty
    assert a.two_way_reading(rows, a.ABLATION)["ziehungen"] == a.TWO_WAY_DRAWS


def test_first_sighting_is_not_classified_below_the_minimum():
    rows = cases([date(2027, 1, 1), date(2027, 1, 15)], ["A", "B", "C"])
    key = f"{a.modell.MAIN['modell']} - {a.ABLATION}"
    described = a.sighting_sensitivity(rows, {}, 56, {a.ABLATION: False})[key]["zweiweg"]
    assert described["top50_lesart"] == described["brier_lesart"] == a.DESCRIPTIVE
    classified = a.sighting_sensitivity(rows, {}, 56, {a.ABLATION: True})[key]["zweiweg"]
    assert classified["top50_lesart"] != a.DESCRIPTIVE and classified["brier_lesart"] != a.DESCRIPTIVE
