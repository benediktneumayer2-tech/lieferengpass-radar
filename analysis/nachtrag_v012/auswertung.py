"""Read a prospective evaluation at a fixed BASG extraction, with secondary comparators.

The first reading scores the valid daily logs at the extraction day and writes a sealed manifest (--seal). If the
extraction is unavailable, it writes an unavailability record there instead; only with that record can a replacement
extraction run (--replacement-for). The reread 60 days later (--reread) reuses exactly the sealed cases and
forecasts, relabels them from the later extraction and never reads the daily logs again."""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import io
import json
import math
import random
import re
import sqlite3
import subprocess
import sys
import zlib
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime, time, timedelta
from operator import mul
from pathlib import Path
from statistics import quantiles
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zoneinfo import ZoneInfo

from pruefen import (ADDENDUM_DIR, ROOT, SOURCE, file_hash, registered_json, verify_addendum, verify_original,
                     verify_source)

sys.path.insert(0, str(ROOT / "src"))
from stockout_at import asp, basg, build, modell, schaerfe
from stockout_at.archive import Archive
from stockout_at.episodes import derive
from stockout_at.rueckblick import AspHistory
from stockout_at.vorlauf import Intervals

HISTORY = ("frueher_engpass", "engpass_365", "ende_90")
PUBLIC = ("z3_v0", "stufen_v0", "z3_v0_ohne_ausland")
COUNT = "produktzahl_v0"
SIZE_HISTORY = "groesse_vorgeschichte_v0"
NOTIFICATIONS = "meldezahl_groesse_v0"
ABLATION = "z3_v0_ohne_ausland"
SECONDARY = (COUNT, SIZE_HISTORY, NOTIFICATIONS, ABLATION)
REGISTERED = "registriert"
BRIDGE_DAYS = 28
READING_DAY = date(2027, 8, 31)
TWO_WAY_DRAWS = 10_000
AUSTRIAN_SOURCES = {"asp", "basg"}
VIENNA = ZoneInfo("Europe/Vienna")
FOLLOWUP_DAYS = 60
FIRST_REPORT = date(2027, 2, 28)
STALE_DAYS = 7  # calendar days up to and including the extraction day
NA = "nicht verfügbar"
SEAL = "Siegel der Erstablesung"
UNAVAILABLE = "Nachweis der Nichtverfügbarkeit des Auszugs"
DESCRIPTIVE = "nur_beschreibend"
# Original extraction day of a reading: fixed replacement day, minimum valid roster dates at 56 days and the interval
# that sets the website statement.
READINGS = {
    date(2027, 4, 30): {"ersatz": date(2027, 5, 31), "mindestens": 4, "lesart": "wirkstoffe"},
    READING_DAY: {"ersatz": date(2027, 9, 30), "mindestens": 12, "lesart": "zweiweg"},
}
LOG_ERRORS = (OSError, EOFError, zlib.error, csv.Error, ValueError, KeyError, TypeError, IndexError)
SCORE_ERRORS = (ArithmeticError, ValueError, TypeError)


def connect(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve(strict=True).as_uri()}?mode=ro", uri=True)


def end_of_day(day: date) -> datetime:
    return datetime.combine(day + timedelta(days=1), time.min, tzinfo=VIENNA)


class ArchiveView(Archive):
    """Use a time-limited manifest in memory and the original stored file bytes."""

    def __init__(self, root: Path, entries: list[dict]):
        super().__init__(root.resolve(strict=True))
        self._entries = entries
        self._digests = {e["path"]: e.get("sha256") for e in entries if e.get("ok") and e.get("path")}

    def entries(self) -> list[dict]:
        return self._entries

    def read(self, rel: str) -> bytes:
        body = super().read(rel)
        if hashlib.sha256(body).hexdigest() != self._digests.get(rel):
            raise ValueError(f"SHA-256 differs from the archive manifest for {rel}")
        return body


class StoredFiles:
    """Whether a stored BASG or ASP file decompresses, matches its manifest SHA-256 and, for ASP, is read by the
    registered parser, checked once per run. Keeps producedOn and completeness of each BASG file."""

    def __init__(self, root: Path):
        self.root, self.reasons, self.snapshots = root, {}, {}

    def problem(self, entry: dict) -> str | None:
        key = entry["path"], entry.get("sha256")
        if key not in self.reasons:
            self.reasons[key] = self._check(entry, key)
        return self.reasons[key]

    def _check(self, entry: dict, key: tuple) -> str | None:
        try:
            with gzip.open(self.root / entry["path"]) as stream:
                body = stream.read()
        except FileNotFoundError:
            return "Datei fehlt"
        except (OSError, EOFError, zlib.error) as error:
            return f"nicht lesbar ({type(error).__name__})"
        if hashlib.sha256(body).hexdigest() != entry.get("sha256"):
            return "SHA-256 weicht vom Manifest ab"
        if entry.get("source") == "basg":
            snapshot = basg.parse(body)  # never raises; a malformed file counts as partial
            self.snapshots[key] = snapshot.produced_on or entry.get("produced_on"), snapshot.complete
            return None
        try:
            asp.parse(io.BytesIO(body))
        except Exception as error:  # noqa: BLE001 - an unreadable ASP file is left out, never fatal
            return f"nicht lesbar ({type(error).__name__})"
        return None


def read_austrian_manifest(archive: Archive, sources=AUSTRIAN_SOURCES) -> list[tuple[datetime, dict, bytes]]:
    rows = []
    with archive.manifest.open("rb") as stream:
        for line in stream:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue  # As in Archive.entries, a torn last line is ignored.
            if entry.get("source") in sources and entry.get("recorded_at"):
                rows.append((datetime.fromisoformat(entry["recorded_at"]), entry, line))
    return rows


def austrian_view(root: Path, manifest: list, day: date, files: StoredFiles) -> tuple[ArchiveView, str, dict]:
    """Manifest lines recorded by the end of day; stored files that are missing, unreadable or differ from their
    manifest SHA-256 are left out and returned with the reason, as are BASG states dated after day. The build keeps
    the first BASG file of each producedOn, so a partial capture is left out when a complete one has the same
    producedOn."""
    cutoff = end_of_day(day)
    selected = [(entry, line) for stamp, entry, line in manifest if stamp < cutoff]
    digest = hashlib.sha256(b"".join(line for _, line in selected)).hexdigest()
    kept, excluded = [], {}
    for entry, _ in selected:
        if entry.get("ok") and entry.get("path") and (reason := files.problem(entry)):
            excluded[entry["path"]] = reason
        else:
            kept.append(entry)
    view = ArchiveView(root, kept)
    states = {e["path"]: files.snapshots[e["path"], e.get("sha256")] for e in build._unique_files(view, "basg")}
    late = {path for path, (produced, _) in states.items() if produced and produced[:10] > day.isoformat()}
    complete = {produced for path, (produced, whole) in states.items() if whole and produced and path not in late}
    hidden = {path for path, (produced, whole) in states.items() if not whole and produced in complete}
    reasons = {**dict.fromkeys(sorted(late), "BASG-Stand nach dem Auszugstag"),
               **dict.fromkeys(sorted(hidden), "Teilstand; vollständiger Stand mit demselben producedOn vorhanden")}
    if reasons:
        excluded.update(reasons)
        view = ArchiveView(root, [e for e in kept if e.get("path") not in reasons])
    return view, digest, excluded


def missing_columns(path: Path, methods) -> list[str]:
    """Columns the registered reader needs for every registered method and horizon, absent from the log header."""
    with gzip.open(path, "rt", encoding="utf-8", newline="") as stream:
        header = next(csv.reader(stream), [])
    required = ["atc5", "stufe", "pruefplan", *(f"{n}_p{h // 7}" for n in methods for h in modell.HORIZONS)]
    return [column for column in required if column not in header]


def read_log_days(root: Path, start: date, end: date, plan_sha: str, methods) -> tuple[dict, dict, dict]:
    """Each daily log file read on its own with the registered reader modell.read_logs:
    (logs by day, reason by day for unusable files, SHA-256 of each usable file)."""
    paths = {}
    for path in sorted((root / modell.LOG_DIR).glob("*/*.csv.gz")):
        try:
            day = date.fromisoformat(path.name[:10])
        except ValueError:
            continue
        if start <= day <= end:
            paths[day] = path
    logs, problems, digests = {}, {}, {}
    with TemporaryDirectory(prefix="stockout-protokoll-") as temp:
        for day, path in sorted(paths.items()):
            link = Path(temp) / modell.LOG_DIR / path.parent.name / path.name
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(path.resolve())
            try:
                missing = missing_columns(path, methods)
                rows = None if missing else modell.read_logs(Path(temp), day, day, plan_sha).get(day)
            except LOG_ERRORS as error:
                problems[day] = f"Protokolldatei nicht lesbar ({type(error).__name__})"
            else:
                if missing:
                    problems[day] = f"Spalten fehlen: {', '.join(missing)}"
                elif rows:
                    logs[day], digests[day] = rows, file_hash(path)
                else:
                    problems[day] = "keine Zeile mit registriertem Prüfplan-Hash"
            finally:
                link.unlink()
    return logs, problems, digests


def logit_probability(weights: dict, count: int, flags: tuple[bool, ...]) -> float:
    eta = weights["achsenabschnitt"] + weights["log_produktzahl"] * math.log(count)
    eta += sum(weights[name] * flag for name, flag in zip(HISTORY, flags, strict=True))
    return 1 / (1 + math.exp(-eta))


def meldezahl(intervals: list[tuple[date, date]], day: date) -> int:
    """Merged BASG periods of a substance that began strictly before day. The periods are sorted by start; a period
    whose start is at most BRIDGE_DAYS after the running maximum end of the current group joins that group."""
    count, end = 0, None
    for start, stop in sorted(intervals):
        if start >= day:
            break
        if end is None or (start - end).days > BRIDGE_DAYS:
            count += 1
            end = stop
        else:
            end = max(end, stop)
    return count


def notification_probability(weights: dict, count: int, notifications: int) -> float:
    eta = weights["achsenabschnitt"] + weights["log_produktzahl"] * math.log(count)
    eta += weights["meldezahl"] * notifications
    return 1 / (1 + math.exp(-eta))


def austrian_features(archive: ArchiveView, day: date) -> tuple[dict, str]:
    """Recover size and Austrian history from the archived BASG and ASP files only."""
    meta, snapshots, rows = build.load_snapshots(archive)
    if not snapshots or snapshots[-1].day != day:
        raise ValueError(f"{day}: no same-day BASG state in the archive")
    asp_path, _, latest_asp = build.load_asp(archive)
    if asp_path:
        archive.read(asp_path)
    by_pzn = {r["pzn"]: r for r in latest_asp}
    latest = snapshots[-1].day
    spans = []
    for episode in derive(snapshots):
        row = rows[episode.last_snapshot][episode.package_key]
        atc = build._episode_row(episode, row, by_pzn, latest)["atc5"]
        if atc and episode.start_date <= latest:
            end = max(episode.end_upper or latest, episode.start_date)
            spans.append((atc, episode.start_date, end))
    histories = Intervals(spans)
    # AspHistory keeps the first path for each version day and uses the latest version dated before day.
    versions = {}
    for entry in build._unique_files(archive, "asp"):
        stamp = Path(entry["path"]).name[:10]
        if stamp < day.isoformat():
            versions.setdefault(stamp, entry)
    if not versions:
        raise ValueError(f"{day}: no preceding ASP version in the archive")
    market_entry = versions[max(versions)]
    if market_entry["path"] != asp_path:
        archive.read(market_entry["path"])
    products = AspHistory.load(ArchiveView(archive.root, [market_entry])).before(day)
    counts = Counter(atc for marketed, atc, _ in products.values() if marketed and atc)
    output = {}
    for atc, count in counts.items():
        if histories.active(atc, day):
            continue
        intervals = histories.intervals.get(atc, [])
        output[atc] = count, (
            any(start < day for start, _ in intervals),
            any(day - timedelta(days=365) <= start < day for start, _ in intervals),
            any(day - timedelta(days=90) <= end < day for _, end in intervals),
        ), meldezahl(intervals, day)
    return output, meta[-1]["snapshot_id"]


def within_substance(cases: list[dict], values: list[float]) -> dict:
    """Pair positive and negative eligible dates within each substance, counting ties half."""
    groups = {}
    for row, value in zip(cases, values, strict=True):
        groups.setdefault(row["atc5"], ([], []))[row["y"]].append(value)
    counts = []
    for negative, positive in groups.values():
        n = len(positive) * len(negative)
        if n:
            w = sum(a > b for a in positive for b in negative)
            t = sum(a == b for a in positive for b in negative)
            counts.append((w + 0.5 * t, t, n))
    pairs = sum(n for _, _, n in counts)
    interval = None
    if counts:
        rng = random.Random(20261205)
        draws = []
        for _ in range(2000):
            sample = rng.choices(counts, k=len(counts))
            draws.append(sum(w for w, _, _ in sample) / sum(n for _, _, n in sample))
        cuts = quantiles(draws, n=40, method="inclusive")
        interval = [cuts[0], cuts[-1]]
    return {
        "wirkstoffe": len(counts), "paare": pairs,
        "konkordanz": sum(w for w, _, _ in counts) / pairs if pairs else None,
        "konkordanz_ki95_wirkstoffe": interval,
        "gleichstand_anteil": sum(t for _, t, _ in counts) / pairs if pairs else None,
        "konkordanz_gleichgewichtete_wirkstoffe": sum(w / n for w, _, n in counts) / len(counts) if counts else None,
    }


def check_copy(path: Path, states: dict, meta: dict, report: tuple, internal: bool) -> dict:
    try:
        with closing(connect(path)) as copy:
            result = {
                "basg_stand_gleich": dict(copy.execute("SELECT snapshot_id, sha256 FROM snapshots")) == states,
                "asp_fassung_gleich": dict(copy.execute(
                    "SELECT key, value FROM meta WHERE key IN ('asp_path', 'asp_version')"
                )) == {key: meta[key] for key in ("asp_path", "asp_version")},
                "ergebnisdaten_gleich": modell.report_days(copy) == report,
            }
        if internal:
            result.update(sqlite_datei=path.name, sqlite_sha256=file_hash(path))
        return result
    except (OSError, sqlite3.Error, ValueError):
        return {"status": "Kopie konnte nicht geprüft werden"}


def fixed_extraction(archive_path: Path, manifest: list, files: StoredFiles, day: date, commit: str,
                     db_copy: Path | None, internal: bool) -> tuple[dict, tuple | None, dict]:
    """Rebuild the domestic outcome state from the readable original files recorded by the end of day.
    Partial BASG captures count as presence evidence only; maturity uses the last complete state, never one dated after
    day (austrian_view leaves those out). Without a complete readable state from the seven calendar days up to and
    including day, the extraction counts as unavailable (outcome None)."""
    view, digest, excluded = austrian_view(archive_path, manifest, day, files)
    provenance = {"stichtag_auszug": str(day), "quell_commit": commit, "manifest_sha256": digest,
                  "ausgeschlossene_dateien": excluded}
    captured = {}
    for row in view.entries():
        if row.get("source") == "basg" and row.get("ok") and row.get("path"):
            observed = datetime.fromisoformat(row["recorded_at"]).astimezone(VIENNA).date()
            captured[row["path"]] = min(captured.get(row["path"], observed), observed)
    basg_files = {e["path"] for e in build._unique_files(view, "basg")}

    with TemporaryDirectory(prefix="stockout-auszug-") as temp:
        rebuilt = Path(temp) / "auszug.sqlite"
        # The domestic outcome build has no foreign items to link.
        with patch.object(build.foreign, "link", return_value=[]):
            build.build(view, rebuilt)
        with closing(connect(rebuilt)) as conn:
            states = dict(conn.execute("SELECT snapshot_id, sha256 FROM snapshots"))
            meta = dict(conn.execute("SELECT key, value FROM meta"))
            complete, = conn.execute("SELECT max(snapshot_date) FROM snapshots WHERE complete=1").fetchone()
            provenance.update(basg_anzahl=len(states), basg_letzter_vollstaendiger_stand=complete,
                              basg_dateien_ohne_verwendeten_stand=sorted(
                                  basg_files - {p for p, in conn.execute("SELECT path FROM snapshots")}))
            first = day - timedelta(days=STALE_DAYS - 1)
            if complete is None or date.fromisoformat(complete) < first:
                reason = f"kein vollständiger lesbarer BASG-Stand vom {first} bis {day}"
                provenance.update(verfuegbar=False, grund=reason)
                return provenance, None, {}
            snapshot, snapshot_day, original_file, is_complete = conn.execute(
                "SELECT snapshot_id, snapshot_date, path, complete FROM snapshots ORDER BY snapshot_id DESC LIMIT 1"
            ).fetchone()
            report = modell.report_days(conn)
            sightings = sighting_onsets(conn, captured)
    provenance.update(
        verfuegbar=True, basg_snapshot_id=snapshot, basg_sha256=states[snapshot], basg_stand=snapshot_day,
        basg_stand_vom_auszugstag=snapshot_day == str(day), basg_originaldatei=original_file,
        basg_vollstaendig=bool(is_complete), asp_fassung=meta["asp_version"],
    )
    if db_copy is not None:
        provenance["sqlite_abgleich"] = check_copy(db_copy, states, meta, report, internal)
    starts, seen, onsets, _ = report
    return provenance, (starts, seen, onsets, date.fromisoformat(complete)), sightings


def sighting_onsets(conn, captured: dict) -> dict:
    """Use the original substance episode grouping, with each group's actual first archive capture day."""
    latest, = conn.execute("SELECT max(snapshot_date) FROM snapshots").fetchone()
    groups = defaultdict(list)
    for atc, start, seen, end, active, snapshot in conn.execute(
        "SELECT e.atc5, e.start_date, e.first_seen, e.end_upper, e.active, s.path "
        "FROM episodes e JOIN snapshots s ON s.snapshot_id=e.first_snapshot "
        "WHERE e.atc5 IS NOT NULL AND e.start_date IS NOT NULL"
    ):
        start = min(start, seen) if seen else start
        end = max(start, latest if active or not end else end)
        groups[atc].append((start, end, captured[snapshot]))
    onsets = {}
    for atc, spans in groups.items():
        merged = []
        for start, end, sighted in sorted(spans):
            if merged and start <= merged[-1][0]:
                merged[-1] = max(end, merged[-1][0]), min(sighted, merged[-1][1])
            else:
                merged.append((end, sighted))
        onsets[atc] = [first for _, first in merged]
    return onsets


def secondary_forecasts(archive_path, manifest, files, logs, dates, horizons, model, s3_model) -> tuple[dict, dict]:
    result, status = {}, {}
    for day in dates:
        view, digest, excluded = austrian_view(archive_path, manifest, day, files)
        try:
            features, snapshot = austrian_features(view, day)
        except (FileNotFoundError, ValueError) as error:
            reason = "Archivdatei fehlt" if isinstance(error, FileNotFoundError) else str(error)
            status[str(day)] = {"verfuegbar": False, "grund": reason}
            if excluded:
                status[str(day)]["ausgeschlossene_dateien"] = excluded
            continue
        missing = len(logs[day].keys() - features.keys())
        extra = len(features.keys() - logs[day].keys())
        status[str(day)] = {"verfuegbar": not (missing or extra), "basg_snapshot_id": snapshot,
                            "manifest_sha256": digest, "protokollzeilen": len(logs[day]),
                            "rekonstruierte_zeilen": len(features), "nur_im_protokoll": missing,
                            "nur_in_rekonstruktion": extra}
        if excluded:
            status[str(day)]["ausgeschlossene_dateien"] = excluded
        if features:
            status[str(day)]["meldezahl_mittel"] = round(sum(f[2] for f in features.values()) / len(features), 4)
            status[str(day)]["meldezahl_passt_zu_frueher_engpass"] = all(
                (f[2] > 0) == f[1][0] for f in features.values())
        if missing or extra:
            status[str(day)]["grund"] = "Wirkstoffmengen weichen ab"
            continue
        result[day] = {}
        for atc in logs[day]:
            count, flags, notifications = features[atc]
            result[day][atc] = {h: {
                COUNT: count,
                SIZE_HISTORY: round(logit_probability(model["horizonte"][str(h)]["gewichte"], count, flags), 5),
                NOTIFICATIONS: round(notification_probability(
                    s3_model["horizonte"][str(h)]["gewichte"], count, notifications), 5),
            } for h in horizons}
    return result, status


def unavailable(value):
    """Ancillary values that cannot be computed are reported as 'nicht verfügbar'."""
    if value is None:
        return NA
    if isinstance(value, dict):
        return {key: unavailable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [unavailable(item) for item in value]
    return value


def _optional(compute):
    try:
        return compute()
    except SCORE_ERRORS:
        return None


def registered_criteria(cases: list[dict], intervals: bool = False) -> dict:
    """modell.score with each ancillary metric guarded: the registered Brier scores, top-k rates, pass rule,
    intervals and set of best methods are computed by the same code paths with identical rounding."""
    m, s, k = modell.MAIN["modell"], modell.MAIN["gegen"], modell.MAIN["k"]
    ys = [c["y"] for c in cases]
    names = list(cases[0]["p"])
    ref = modell._brier(cases, s) if s in names else None
    out = {"faelle": len(cases), "stichtage": len({c["t"] for c in cases}), "meldungen": sum(ys),
           "quote": round(sum(ys) / len(cases), 4), "verfahren": {}}
    for name in names:
        ps = [c["p"][name] for c in cases]
        brier = modell._brier(cases, name)
        a = _optional(lambda: modell.auc(ps, ys))  # noqa: B023 - called at once
        ap = _optional(lambda: modell.average_precision(ps, ys))  # noqa: B023
        tops = {}
        for size in modell.TOP_K:
            hits, picked, total = modell._top(cases, ps, size)
            tops[str(size)] = {"quote": round(hits / picked, 4),
                               "anteil_aller_meldungen": round(hits / total, 4) if total else None}
        out["verfahren"][name] = {
            "brier": round(brier, 5), "brier_skill_gegen_stufen": round(1 - brier / ref, 4) if ref else None,
            "logloss": _optional(lambda: round(modell._logloss(ps, ys), 5)),  # noqa: B023
            "auc": round(a, 3) if a is not None else None,
            "average_precision": round(ap, 4) if ap is not None else None,
            "mittel_vorhergesagt": round(sum(ps) / len(ps), 4),
            "kalibrierung_achsenabschnitt": _optional(lambda: modell._recalibration(ps, ys, slope=False)),  # noqa: B023
            "kalibrierung_steigung": _optional(lambda: modell._recalibration(ps, ys, slope=True)),  # noqa: B023
            "kalibrierung": _optional(lambda: modell._calibration(ps, ys)), "spitze": tops,  # noqa: B023
        }
    if intervals and m in names and s in names:
        v, r = out["verfahren"][m], out["verfahren"][s]

        def d_auc(sample: list[dict]) -> float | None:
            yb = [c["y"] for c in sample]
            x = _optional(lambda: modell.auc([c["p"][m] for c in sample], yb))
            y = _optional(lambda: modell.auc([c["p"][s] for c in sample], yb))
            return None if x is None or y is None else x - y

        gain = r["brier"] - v["brier"]
        top_diff = v["spitze"][str(k)]["quote"] - r["spitze"][str(k)]["quote"]
        out["hauptvergleich"] = {
            "modell": m, "gegen": s, "brier_gewinn": round(gain, 5),
            "brier_gewinn_ki95": modell._bootstrap(cases, lambda x: modell._brier(x, s) - modell._brier(x, m), digits=5),
            f"top{k}_differenz": round(top_diff, 4),
            f"top{k}_differenz_ki95": modell._bootstrap(
                cases, lambda x: modell._top_quote(x, m, k) - modell._top_quote(x, s, k)),
            "auc_differenz": round(v["auc"] - r["auc"], 3) if v["auc"] is not None and r["auc"] is not None else None,
            "auc_ki95": _optional(lambda: modell._bootstrap(cases, d_auc)),
            "bestanden": gain > 0 and top_diff > 0,
        }
        best = min(names, key=lambda n: out["verfahren"][n]["brier"])
        out["beste_menge"] = {"bestes": best, "abstand_ki95": {}}
        for n in names:
            if n != best:
                out["beste_menge"]["abstand_ki95"][n] = modell._bootstrap(
                    cases, lambda x, n=n: modell._brier(x, n) - modell._brier(x, best), digits=5)
        out["beste_menge"]["menge"] = [best] + [n for n, ci in out["beste_menge"]["abstand_ki95"].items()
                                                if ci and ci[0] <= 0]
    return out


def safe_score(cases: list[dict], intervals: bool = False) -> dict:
    """The frozen scorer; if it aborts on an ancillary metric, the registered criteria by the identical rules."""
    try:
        out = modell.score(cases, intervals=intervals)
    except SCORE_ERRORS as error:
        out = registered_criteria(cases, intervals)
        out["bewerter"] = ("Nachtragsauswerter mit identischen Regeln, weil der eingefrorene Bewerter bei einer "
                           f"Nebenkennzahl abbrach ({type(error).__name__})")
    return unavailable(out)


def calibration_in_large(cases: list[dict]) -> dict:
    observed = sum(row["y"] for row in cases)
    ratios = {}
    for name in cases[0]["p"]:
        expected = sum(row["p"][name] for row in cases)
        ratios[name] = observed / expected if expected > 0 else None
    return unavailable(ratios)


class Resampler:
    """Paired resamples of z3_v0 minus a comparator over whole substances and, with two_way, reference dates.

    Each resample draws with Python random.Random as many substances as the comparison has, with choice from the
    sorted substance list (as the registered intervals). With two_way it then draws as many reference dates from
    the sorted date list. Every case counts with the product of both multiplicities. The top 50 are chosen per
    reference date among the drawn substances, as in the registered rule with ties at the cut-off counted with
    their average, and a reference date drawn several times counts that often."""

    def __init__(self, rows: list[dict], comparator: str, k: int):
        self.k, self.brier = k, comparator != COUNT
        z3 = modell.MAIN["modell"]
        self.substances = sorted({c["atc5"] for c in rows})
        self.dates = sorted({c["t"] for c in rows})
        s_index = {a: i for i, a in enumerate(self.substances)}
        d_index = {d: j for j, d in enumerate(self.dates)}
        by_date = [[] for _ in self.dates]
        for c in rows:
            by_date[d_index[c["t"]]].append(c)
        self.members, self.errors, self.ranked = [], [], []
        for day in by_date:
            self.members.append([s_index[c["atc5"]] for c in day])
            if self.brier:
                self.errors.append([(c["p"][z3] - c["y"]) ** 2 - (c["p"][comparator] - c["y"]) ** 2 for c in day])
            self.ranked.append(tuple(self._groups(day, s_index, name) for name in (z3, comparator)))

    @staticmethod
    def _groups(day: list[dict], s_index: dict, name: str) -> list[tuple[list[int], list[int]]]:
        """Cases of one date grouped by equal score, highest first: (substances, positive substances)."""
        by_score = defaultdict(lambda: ([], []))
        for c in day:
            members, positives = by_score[c["p"][name]]
            members.append(s_index[c["atc5"]])
            if c["y"]:
                positives.append(s_index[c["atc5"]])
        return [by_score[score] for score in sorted(by_score, reverse=True)]

    def _hits(self, groups, weight: list[int], size: int) -> float:
        hits = taken = 0.0
        for members, positives in groups:
            w = sum(map(weight.__getitem__, members))
            if not w:
                continue
            h = sum(map(weight.__getitem__, positives))
            if taken + w >= size:
                return hits + h * (size - taken) / w
            taken += w
            hits += h
        return hits

    def statistics(self, weight: list[int], dates: list[int]) -> tuple[float, float | None] | None:
        hits = {0: 0.0, 1: 0.0}
        slots = cases = 0
        error = 0.0
        for j, repeat in enumerate(dates):
            if not repeat:
                continue
            members = self.members[j]
            weights = list(map(weight.__getitem__, members))
            total = sum(weights)
            if not total:
                continue
            size = min(self.k, total)
            for m, groups in enumerate(self.ranked[j]):
                hits[m] += repeat * self._hits(groups, weight, size)
            slots += repeat * size
            cases += repeat * total
            if self.brier:
                error += repeat * sum(map(mul, weights, self.errors[j]))
        if not slots:
            return None
        return (hits[0] - hits[1]) / slots, error / cases if self.brier else None

    def draws(self, n: int, two_way: bool, seed: int = 7) -> list[tuple[float, float | None]]:
        """With two_way, empty resamples are drawn again from the same stream until exactly n valid ones are kept;
        with at least one case every attempt can be valid. Without two_way, empty resamples are skipped as in the
        registered substance intervals."""
        rng = random.Random(seed)
        substances, dates = range(len(self.substances)), range(len(self.dates))
        out, attempts = [], 0
        if two_way and not self.dates:
            return out
        while len(out) < n if two_way else attempts < n:
            attempts += 1
            weight = [0] * len(substances)
            for _ in substances:
                weight[rng.choice(substances)] += 1
            repeat = [1] * len(dates)
            if two_way:
                repeat = [0] * len(dates)
                for _ in dates:
                    repeat[rng.choice(dates)] += 1
            value = self.statistics(weight, repeat)
            if value is not None:
                out.append(value)
        return out


def percentile_interval(values: list[float], digits: int = 12) -> list[float] | None:
    """Same order statistics as the registered intervals."""
    values = sorted(values)
    if not values:
        return None
    return [round(values[int(0.025 * len(values))], digits), round(values[int(0.975 * len(values)) - 1], digits)]


def three_way(interval: list[float] | None, lower_is_better: bool = False) -> str:
    if interval is None:
        return "kein_auswertbarer_stichtag"
    lo, hi = interval
    if lower_is_better:
        lo, hi = -hi, -lo
    if lo > 0:
        return "z3_v0_vorn"
    if hi < 0:
        return "vergleich_vorn"
    return "kein_unterschied_belegt"


def two_way_reading(rows: list[dict], comparator: str, classify: bool = True) -> dict:
    """Paired two-way interval and three-way reading for the top-50 rate and, with probabilities, the Brier score.
    Without enough valid reference dates (classify false) the intervals are only described."""
    values = Resampler(rows, comparator, modell.MAIN["k"]).draws(TWO_WAY_DRAWS, two_way=True)
    top = percentile_interval([v[0] for v in values])
    result = {"ziehungen": len(values), "top50_differenz_ki95": top,
              "top50_lesart": three_way(top) if classify else DESCRIPTIVE}
    if comparator != COUNT:
        brier = percentile_interval([v[1] for v in values])
        result.update(brier_differenz_ki95=brier,
                      brier_lesart=three_way(brier, lower_is_better=True) if classify else DESCRIPTIVE)
    return result


def paired_comparison(rows: list[dict], comparator: str, intervals: bool, classify: bool = True) -> dict:
    dates = sorted({str(c["t"]) for c in rows})
    result = {"stichtage": len(dates), "ausgewertete_stichtage": dates, "faelle": len(rows)}
    if not rows:
        if intervals:
            result["top50_lesart"] = "kein_auswertbarer_stichtag"
        return result

    z3, k = modell.MAIN["modell"], modell.MAIN["k"]

    def top(sample, size=k) -> float:
        return modell._top_quote(sample, z3, size) - modell._top_quote(sample, comparator, size)

    def brier(sample) -> float:
        return modell._brier(sample, z3) - modell._brier(sample, comparator)

    result["top"] = {str(size): top(rows, size) for size in modell.TOP_K}
    result["top50_quoten"] = {name: modell._top_quote(rows, name, k) for name in (z3, comparator)}
    if comparator != COUNT:
        result["brier"] = {name: modell._brier(rows, name) for name in (z3, comparator)}
        result["brier_differenz"] = brier(rows)
    if intervals:
        with patch.object(schaerfe, "BOOTSTRAP", 10_000):
            lo, hi = modell._bootstrap(rows, top, digits=12)
        result["top50_differenz_ki95"] = [lo, hi]
        result["top50_lesart"] = three_way([lo, hi]) if classify else DESCRIPTIVE
        if comparator != COUNT:
            result["brier_differenz_ki95"] = modell._bootstrap(rows, brier, digits=12)
        result["zweiweg"] = two_way_reading(rows, comparator, classify)
    return result


def secondary_rows(cases, predictions, h) -> tuple[list[dict], list[dict]]:
    paired = [{**c, "p": {**{name: c["p"][name] for name in PUBLIC}, **predictions[c["t"]][c["atc5"]][h]}}
              for c in cases if c["t"] in predictions]
    return paired, [(name, cases if name == ABLATION else paired) for name in SECONDARY]


def sighting_sensitivity(cases, predictions, h, classify: dict) -> dict:
    """Exploratory: same cases, positive only if a BASG notification was first seen within the window. Classified
    only where the main reading may classify (minimum valid reference dates)."""
    _, comparisons = secondary_rows(cases, predictions, h)
    out = {"faelle": len(cases), "positive": sum(c["y"] for c in cases)}
    z3, k = modell.MAIN["modell"], modell.MAIN["k"]
    for name, rows in comparisons:
        entry = {"stichtage": len({c["t"] for c in rows}), "faelle": len(rows)}
        if rows:
            entry["top50_differenz"] = modell._top_quote(rows, z3, k) - modell._top_quote(rows, name, k)
            if name != COUNT:
                entry["brier_differenz"] = modell._brier(rows, z3) - modell._brier(rows, name)
            entry["zweiweg"] = two_way_reading(rows, name, classify.get(name, True))
        out[f"{z3} - {name}"] = entry
    return out


def evaluate(cases, predictions, h, classify: dict | None = None) -> dict:
    intervals = h == modell.MAIN["horizont"]
    classify = classify or {}
    registered = safe_score(cases, intervals=intervals) if cases else {"faelle": 0}
    paired, comparisons = secondary_rows(cases, predictions, h)
    outcome = {"registriert": registered, "nebenvergleiche": {"faelle": len(paired)}}
    if cases:
        outcome["kalibrierung_oe"] = calibration_in_large(cases)
    if paired:
        probabilities = [dict(c, p={n: p for n, p in c["p"].items() if n != COUNT}) for c in paired]
        secondary = safe_score(probabilities)
        secondary["kalibrierung_oe"] = calibration_in_large(probabilities)
        count = [c["p"][COUNT] for c in paired]
        top = {}
        for k in modell.TOP_K:
            hits, picked, total = modell._top(paired, count, k)
            top[str(k)] = {"quote": hits / picked, "anteil_aller_meldungen": hits / total if total else NA}
        secondary["verfahren"][COUNT] = {"auc": unavailable(modell.auc(count, [c["y"] for c in paired])), "spitze": top}
        outcome["nebenvergleiche"] = secondary
    outcome["differenzen_nebenvergleiche"] = {
        f"{modell.MAIN['modell']} - {name}": paired_comparison(rows, name, intervals, classify.get(name, True))
        for name, rows in comparisons
    }
    if cases and intervals:
        # Timing diagnostic for the methods with probabilities only (S1 is a count), seed 20261205.
        within = {name: within_substance(cases, [c["p"][name] for c in cases]) for name in cases[0]["p"]}
        if paired:
            for name in (SIZE_HISTORY, NOTIFICATIONS):
                within[name] = within_substance(paired, [c["p"][name] for c in paired])
        outcome["zeitpunktdiagnose_explorativ"] = unavailable(within)
    return outcome


def date_plan(roster: list[date], h: int, logs: dict, problems: dict, last: date, availability: dict,
              minimum: int) -> dict:
    """Validity of every roster date per comparison, with the reason for each missing date."""
    missing = {REGISTERED: {}, "s1_bis_s3": {}}
    for d in roster:
        if d not in logs:
            reason = problems.get(d, "Protokolldatei fehlt")
        elif d + timedelta(days=h) > last:
            reason = f"Horizont im letzten vollständigen BASG-Stand ({last}) nicht abgelaufen"
        else:
            reason = None
        if reason:
            missing[REGISTERED][str(d)] = missing["s1_bis_s3"][str(d)] = reason
        elif not (status := availability.get(str(d), {})).get("verfuegbar"):
            missing["s1_bis_s3"][str(d)] = status.get("grund", "nicht rekonstruiert")
    group = {REGISTERED: REGISTERED, **{name: REGISTERED if name == ABLATION else "s1_bis_s3" for name in SECONDARY}}
    valid = {name: len(roster) - len(missing[group[name]]) for name in (REGISTERED, *SECONDARY)}
    return {
        "stichtage": [str(d) for d in roster], "mindestens_gueltig": minimum,
        "fehlend": {**missing}, "gueltig": valid,
        "lesart_moeglich": {name: valid[name] > 0 and valid[name] >= minimum for name in SECONDARY},
    }


TOP_STATEMENTS = {
    "wirkstoffe": {
        "z3_v0_vorn": "Im Prüfzeitraum hatte `z3_v0` unter den 50 höchsten Wirkstoffen mehr Treffer als der Vergleich.",
        "vergleich_vorn": "Im Prüfzeitraum hatte der Vergleich mehr Treffer als `z3_v0`.",
        "kein_unterschied_belegt": "An der Spitze ist kein Unterschied zwischen `z3_v0` und dem Vergleich belegt. "
                                   "Das ist kein Nachweis der Gleichwertigkeit.",
    },
    "zweiweg": {
        "z3_v0_vorn": "Im Prüfzeitraum bis August 2027 hatte `z3_v0` unter den 50 höchsten Wirkstoffen mehr Treffer "
                      "als der Vergleich.",
        "vergleich_vorn": "Im Prüfzeitraum bis August 2027 hatte der Vergleich mehr Treffer als `z3_v0`.",
        "kein_unterschied_belegt": "An der Spitze ist bis August 2027 kein Unterschied zwischen `z3_v0` und dem "
                                   "Vergleich belegt. Das ist kein Nachweis der Gleichwertigkeit.",
    },
}
BRIER_STATEMENTS = {
    "z3_v0_vorn": "Im Prüfzeitraum bis August 2027 lagen die Wahrscheinlichkeiten von `z3_v0` näher an den "
                  "eingetretenen Meldungen als die des Vergleichs.",
    "vergleich_vorn": "Im Prüfzeitraum bis August 2027 lagen die Wahrscheinlichkeiten des Vergleichs näher an den "
                      "eingetretenen Meldungen als die von `z3_v0`.",
    "kein_unterschied_belegt": "Bei der Genauigkeit der Wahrscheinlichkeiten ist bis August 2027 kein Unterschied "
                               "zwischen `z3_v0` und dem Vergleich belegt. Das ist kein Nachweis der Gleichwertigkeit.",
}
OTHER_STATEMENTS = {
    DESCRIPTIVE: "Zu wenige gültige Stichtage für eine Einordnung. Die Werte werden nur beschreibend berichtet.",
    "kein_auswertbarer_stichtag": "Kein gemeinsamer Stichtag auswertbar.",
}


def website(differences: dict, reading: str, day: date) -> dict:
    """April: first substance-only classification of the top-50 difference. August: first two-way classification
    of the top-50 difference and, for comparators with probabilities, of the Brier difference."""
    out = {}
    for key, entry in differences.items():
        name = key.split(" - ", 1)[1]
        source = entry.get("zweiweg", {}) if reading == "zweiweg" else entry
        lesart = source.get("top50_lesart", entry.get("top50_lesart", "kein_auswertbarer_stichtag"))
        item = {"datum": str(day), "stichtage": entry["stichtage"], "top50_quoten": entry.get("top50_quoten"),
                "top50_differenz_ki95": source.get("top50_differenz_ki95"),
                "aussage": {**TOP_STATEMENTS[reading], **OTHER_STATEMENTS}[lesart]}
        if reading == "zweiweg" and name != COUNT and "brier_lesart" in source:
            item.update(brier=entry["brier"], brier_differenz_ki95=source["brier_differenz_ki95"],
                        brier_aussage={**BRIER_STATEMENTS, **OTHER_STATEMENTS}[source["brier_lesart"]])
        out[name] = item
    return out


def git(*args: str) -> str | None:
    try:
        return subprocess.check_output(["git", "--no-optional-locks", *args], cwd=ROOT, text=True,
                                       stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.SubprocessError):
        return None


def code_state(args, addendum: dict, rehearsal: bool) -> dict:
    """Run only at the commit given with --source-commit, which must be git HEAD of the checkout holding this script,
    with stockout_at loaded from that checkout and its import closure as fixed in the addendum. A reading that counts
    also needs a clean, detached worktree."""
    if not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", args.source_commit or ""):
        raise ValueError("--source-commit must be the full Git commit of the release")
    head = git("rev-parse", "HEAD")
    if head != args.source_commit:
        raise ValueError(f"git HEAD of {ROOT} ({head}) differs from --source-commit")
    if Path(build.__file__).resolve().parent != (ROOT / SOURCE).resolve():
        raise ValueError(f"stockout_at was not loaded from {ROOT / SOURCE}")
    if changed := verify_source(ROOT, addendum):
        raise ValueError(f"src files differ from the addendum: {', '.join(changed)}")
    clean = git("status", "--porcelain", "--untracked-files=all") == ""
    detached = git("symbolic-ref", "-q", "HEAD") is None
    if not rehearsal and not (clean and detached):
        raise ValueError("a reading runs only from a clean, detached git worktree at the release commit")
    return {"commit": head, "src_dateien_geprueft": len(addendum["quellcode"]["dateien"]),
            "arbeitsbaum_sauber": clean, "losgeloest": detached}


def result_digest(horizons: dict) -> str:
    return hashlib.sha256(json.dumps(horizons, sort_keys=True, ensure_ascii=False, allow_nan=False,
                                     default=str).encode()).hexdigest()


def write_seal(path: Path, seal: dict) -> str:
    body = json.dumps(seal, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as raw, gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as stream:
        stream.write(body)
    return file_hash(path)


def read_record(path: Path, published: str) -> tuple[dict, str]:
    """A seal or unavailability record, checked against its published SHA-256."""
    raw = path.read_bytes()
    actual = hashlib.sha256(raw).hexdigest()
    if actual != published:
        raise ValueError(f"{path.name} differs from the published SHA-256 (calculated {actual})")
    return json.loads(gzip.decompress(raw)), actual


def label(a, d, h, starts, seen) -> int:
    return int(modell._within(starts.get(a, []), d, h) or modell._within(seen.get(a, []), d, h))


def first_reading(args) -> dict:
    addendum = verify_addendum(ROOT)
    plan = verify_original(ROOT)
    rehearsal = args.rehearsal_from is not None
    code = code_state(args, addendum, rehearsal)
    model = registered_json(ADDENDUM_DIR / f"{SIZE_HISTORY}.json")
    count_model = registered_json(ADDENDUM_DIR / f"{COUNT}.json")
    s3_model = registered_json(ADDENDUM_DIR / f"{NOTIFICATIONS}.json")
    if args.seal.exists():
        raise ValueError(f"{args.seal} exists already; a seal is never overwritten")
    start = args.rehearsal_from or date.fromisoformat(plan["beginn"])
    day = args.report_date
    record = None
    if args.replacement_for:
        # Only with the published record of the unavailable original extraction (not a replacement itself).
        record, _ = read_record(args.replacement_for, args.sealed_sha256)
        if (record.get("art") != UNAVAILABLE or record["nachtrag_sha256"] != addendum["sha256"]
                or record["auszugstag"] != record["berichtstag"] or record["probe"] != rehearsal):
            raise ValueError("a replacement extraction needs the unavailability record of the original extraction day")
    original = date.fromisoformat(record["berichtstag"]) if record else day
    if record and (original not in READINGS or day != READINGS[original]["ersatz"]):
        raise ValueError("a replacement extraction exists only for 2027-04-30 (2027-05-31) and 2027-08-31 (2027-09-30)")
    if original < start:
        raise ValueError("the report date must be on or after the start date")
    if not rehearsal and (original < FIRST_REPORT or (original + timedelta(days=1)).month == original.month):
        raise ValueError(f"the report date must be a month-end from {FIRST_REPORT}")
    if not rehearsal and datetime.now(VIENNA) < end_of_day(day):
        raise ValueError("the end of the extraction day in Europe/Vienna has not elapsed")
    followup_day = args.rehearsal_reread_date or day + timedelta(days=FOLLOWUP_DAYS)
    if followup_day <= day:
        raise ValueError("the second extraction date must be after the first")
    root = args.archive.resolve(strict=True)
    manifest = read_austrian_manifest(Archive(root))
    files = StoredFiles(root)
    log_root = args.simulated_logs or root
    plan_sha = "rueckblick" if args.simulated_logs else plan["sha256"]
    raw_logs, problems, digests = read_log_days(log_root, start, original, plan_sha, plan["verfahren"])
    log_digests = {str(d): h for d, h in digests.items()}
    if record and (record["beginn"] != str(start) or record["protokoll_sha256"] != log_digests):
        raise ValueError("the daily logs differ from those in the unavailability record")
    names = plan["verfahren"] if args.internal else PUBLIC
    logs = {
        d: {a: {"p": {h: {n: p for n, p in row["p"][h].items() if n in names} for h in modell.HORIZONS}}
            for a, row in rows.items()}
        for d, rows in raw_logs.items()
    }
    result = {"nachtrag_sha256": addendum["sha256"], "quellcode": code,
              "modus": "Probe (zählt nicht)" if rehearsal else "Prospektiv",
              "wissenschaftliche_hauptablesung": not rehearsal and original == READING_DAY,
              "beginn": str(start), "berichtstag": str(original), "folgetermin": str(followup_day),
              "protokolltage": len(logs), "protokolle_nicht_verwendbar": {str(d): r for d, r in problems.items()}}
    if record:
        result["ersatzauszug_fuer"] = str(original)
    if args.simulated_logs:
        result["simulierte_protokolle"] = True
    if args.internal:
        result["protokoll_sha256"] = log_digests
    source, outcome, sightings = fixed_extraction(root, manifest, files, day, code["commit"], args.db, args.internal)
    result["auszug"] = source
    if outcome is None:
        reading = READINGS.get(original)
        result["status"] = "Auszug nicht verfügbar"
        result["ersatzregel"] = (f"Ersatzauszug am {reading['ersatz']} nur mit diesem Nachweis (--replacement-for)"
                                 if reading and not record else "kein weiterer Ersatz")
        evidence = {"art": UNAVAILABLE, "nachtrag_sha256": addendum["sha256"], "plan_sha256": plan["sha256"],
                    "probe": rehearsal, "beginn": str(start), "auszugstag": str(day), "berichtstag": str(original),
                    "quellcode": code, "auszug": source, "protokoll_sha256": log_digests,
                    "protokolle_nicht_verwendbar": result["protokolle_nicht_verwendbar"]}
        result["nachweis"] = {"datei": args.seal.name, "sha256": write_seal(args.seal, evidence)}
        return result
    starts, seen, bridge, last = outcome
    scheduled = [start + timedelta(days=offset) for offset in range(0, (original - start).days + 1, plan["schritt_tage"])]
    eligible = [d for d in scheduled if d in logs and d + timedelta(days=min(modell.HORIZONS)) <= min(last, original)]
    secondary, availability = secondary_forecasts(
        root, manifest, files, logs, list(logs) if args.reconstruct_all_log_days else eligible,
        count_model["horizonte"], model, s3_model)
    result["sekundaere_stichtagsrekonstruktion"] = availability
    lead = modell.MAIN["horizont"]
    result["vorlauf_und_stabilitaet"] = {
        tag: modell.lead_and_churn(logs, {a: [d for d in ds if start + timedelta(days=lead) <= d <= end]
                                        for a, ds in events.items()}, observed_series=True)
        for tag, events, end in (("registriert", bridge, min(last, original)),
                                 ("erste_archivsichtung", sightings, original))
    }
    reading = READINGS.get(original) if not rehearsal else None
    sealed = {}
    result["horizonte"] = {}
    for h in modell.HORIZONS:
        roster = [d for d in scheduled if d + timedelta(days=h) <= original]
        minimum = reading["mindestens"] if reading and h == lead else len(roster)
        dates = date_plan(roster, h, logs, problems, last, availability, minimum)
        valid = [d for d in roster if str(d) not in dates["fehlend"][REGISTERED]]
        cases = [{"t": d, "atc5": a, "p": row["p"][h], "y": label(a, d, h, starts, seen)}
                 for d in valid for a, row in logs[d].items()]
        by_horizon = {"stichtagsplan": dates, "erstablesung": evaluate(cases, secondary, h, dates["lesart_moeglich"])}
        if h == lead:
            sighted = [dict(row, y=int(modell._within(seen.get(row["atc5"], []), row["t"], h))) for row in cases]
            by_horizon["erstsichtung_explorativ"] = sighting_sensitivity(
                sighted, secondary, h, dates["lesart_moeglich"])
        result["horizonte"][str(h)] = by_horizon
        # Forecasts as [method, value] pairs: the method order of the log stays as in the frozen scorer.
        sealed[str(h)] = {"faelle": [[str(c["t"]), c["atc5"], c["y"], list(c["p"].items())] for c in cases],
                          "lesart_moeglich": dates["lesart_moeglich"]}
    if reading:
        differences = result["horizonte"][str(lead)]["erstablesung"]["differenzen_nebenvergleiche"]
        result["website"] = website(differences, reading["lesart"], original)
    result["ergebnis_sha256"] = result_digest(result["horizonte"])
    seal = {
        "art": SEAL, "nachtrag_sha256": addendum["sha256"], "plan_sha256": plan["sha256"],
        "probe": rehearsal, "intern": bool(args.internal), "auszugstag": str(day), "berichtstag": str(original),
        "folgetermin": str(followup_day), "quellcode": code, "auszug": source,
        "protokoll_sha256": log_digests,
        "horizonte": sealed,
        "nebenvorhersagen": {str(d): {a: {str(h): v for h, v in hs.items()} for a, hs in rows.items()}
                             for d, rows in secondary.items()},
        "erstergebnis": result,
    }
    result["siegel"] = {"datei": args.seal.name, "sha256": write_seal(args.seal, seal)}
    return result


def lesarten(differences: dict) -> dict:
    return {key: {"top50": entry.get("top50_lesart"), "zweiweg_top50": entry.get("zweiweg", {}).get("top50_lesart"),
                  "zweiweg_brier": entry.get("zweiweg", {}).get("brier_lesart")}
            for key, entry in differences.items()}


def reread(args) -> dict:
    seal, actual = read_record(args.reread, args.sealed_sha256)
    if seal.get("art") != SEAL:
        raise ValueError("--reread needs the seal of a first reading")
    addendum = verify_addendum(ROOT)
    if seal["nachtrag_sha256"] != addendum["sha256"]:
        raise ValueError("the seal was written under a different addendum")
    code = code_state(args, addendum, seal["probe"])
    followup = date.fromisoformat(seal["folgetermin"])
    if not seal["probe"] and datetime.now(VIENNA) < end_of_day(followup):
        raise ValueError("the end of the second extraction day in Europe/Vienna has not elapsed")
    root = args.archive.resolve(strict=True)
    manifest = read_austrian_manifest(Archive(root))
    source, outcome, _ = fixed_extraction(root, manifest, StoredFiles(root), followup, code["commit"],
                                          args.later_db, seal["intern"])
    first = seal["erstergebnis"]
    result = {"nachtrag_sha256": addendum["sha256"], "quellcode": code, "siegel_sha256": actual,
              "modus": first["modus"], "berichtstag": seal["berichtstag"], "erstauszug": seal["auszugstag"],
              "zweitauszug": source, "horizonte": {}}
    if outcome is None:
        result["status"] = "Zweitablesung nicht verfügbar"
        return result
    starts, seen, _, _ = outcome
    secondary = {date.fromisoformat(d): {a: {int(h): v for h, v in hs.items()} for a, hs in rows.items()}
                 for d, rows in seal["nebenvorhersagen"].items()}
    for key, block in seal["horizonte"].items():
        h = int(key)
        cases = [{"t": date.fromisoformat(t), "atc5": a, "p": dict(p), "y": y} for t, a, y, p in block["faelle"]]
        relabelled = [dict(c, y=label(c["atc5"], c["t"], h, starts, seen)) for c in cases]
        flips = Counter((a["y"], b["y"]) for a, b in zip(cases, relabelled, strict=True))
        later = evaluate(relabelled, secondary, h, block["lesart_moeglich"])
        before = first["horizonte"][key]["erstablesung"]
        entry = {"faelle": len(cases), "labels_gewechselt": flips[0, 1] + flips[1, 0],
                 "von_0_auf_1": flips[0, 1], "von_1_auf_0": flips[1, 0], "werte": later}
        if "hauptvergleich" in before["registriert"]:
            entry["bestehensregel_gewechselt"] = (
                before["registriert"]["hauptvergleich"]["bestanden"] != later["registriert"]["hauptvergleich"]["bestanden"])
        old, new = lesarten(before["differenzen_nebenvergleiche"]), lesarten(later["differenzen_nebenvergleiche"])
        entry["lesart_gewechselt"] = {name: {k: [old[name][k], new[name][k]] for k in new[name]
                                             if old[name][k] != new[name][k]} for name in new}
        result["horizonte"][key] = {"zweitablesung_sensitivitaet": entry}
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True, help="archive root with manifest and original logs")
    parser.add_argument("--report-date", type=date.fromisoformat, help="first reading: local month-end, YYYY-MM-DD")
    parser.add_argument("--seal", type=Path, help="first reading: path of the sealed manifest to write (.json.gz)")
    parser.add_argument("--reread", type=Path, help="reread: sealed manifest of the first reading")
    parser.add_argument("--sealed-sha256",
                        help="published SHA-256 of the seal (--reread) or of the record (--replacement-for)")
    parser.add_argument("--replacement-for", type=Path,
                        help="replacement extraction: unavailability record written on the original extraction day")
    parser.add_argument("--db", type=Path, help="optional database cross-check for the first extraction")
    parser.add_argument("--later-db", type=Path, help="optional database cross-check for the second extraction")
    parser.add_argument("--source-commit", required=True,
                        help="full release commit named in the Zenodo record; must be git HEAD of this checkout")
    parser.add_argument("--internal", action="store_true", help="include internal methods; keep output private")
    parser.add_argument("--rehearsal-from", type=date.fromisoformat, help="start date for a labelled rehearsal")
    parser.add_argument("--rehearsal-reread-date", type=date.fromisoformat, help="second extraction date for a rehearsal")
    parser.add_argument("--reconstruct-all-log-days", action="store_true", help="check the roster on each rehearsal log day")
    parser.add_argument("--simulated-logs", type=Path, help="use the output folder of stockout bewertung --rueckblick")
    args = parser.parse_args()
    paths = (args.archive, args.seal, args.reread, args.replacement_for, args.db, args.later_db, args.simulated_logs)
    if any(path is not None and not path.is_absolute() for path in paths):
        parser.error("give the archive, seal, record and other paths as absolute paths")
    if args.reread:
        if not args.sealed_sha256 or args.report_date or args.seal or args.replacement_for:
            parser.error("--reread needs --sealed-sha256 and no first-reading options")
        result = reread(args)
    else:
        if not args.report_date or not args.seal:
            parser.error("the first reading needs --report-date and --seal")
        if bool(args.replacement_for) != bool(args.sealed_sha256):
            parser.error("--replacement-for needs --sealed-sha256 of the unavailability record")
        if args.rehearsal_from is None and (args.rehearsal_reread_date or args.reconstruct_all_log_days or args.simulated_logs):
            parser.error("rehearsal options require --rehearsal-from")
        result = first_reading(args)
    print(json.dumps(result, indent=1, ensure_ascii=False, allow_nan=False, default=str))


if __name__ == "__main__":
    main()
