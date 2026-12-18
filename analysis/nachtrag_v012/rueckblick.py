"""Reproduce the retrospective secondary comparisons and the daily-archive event scenario."""
import argparse
import hashlib
import json
import sys
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import numpy as np
from scipy.special import expit
from scipy.stats import chi2

from auswertung import (
    BRIDGE_DAYS, COUNT, HISTORY, NOTIFICATIONS, PUBLIC, READING_DAY, ROOT, SECONDARY, SIZE_HISTORY, ArchiveView,
    Resampler, connect, end_of_day, logit_probability, meldezahl, modell, notification_probability, percentile_interval,
    read_austrian_manifest, within_substance,
)
from pruefen import file_hash, registered_json, verify_original
from stockout_at.archive import Archive
from stockout_at.build import _unique_files
from stockout_at.rueckblick import _episode_rows
from stockout_at.vorlauf import Intervals

H = 56
END = date(2026, 10, 20)
AS_OF = date(2026, 12, 4)
# Database copy of the BASG state of 4 December 2026 behind the reported retrospective numbers.
DB_SHA256 = "a80bce6987e4b859371af1405194a0ec9ca66b72d1c1b5479e01b5e6622e89d5"
# ASP, EKO and MIA manifest lines recorded by the end of AS_OF (capture dates, order and other metadata the calculation
# uses): SHA-256 of the original lines in their order, including line endings.
SOURCES = {"asp", "eko", "mia_verl"}
MANIFEST_SHA256 = "b88157d54f96ed7c3e2f20f3453cf0f70f37da222811d6ebb2dba8c596239e4e"
# Stored ASP, EKO and MIA archive files the reported numbers read: SHA-256 over the lines "<sha256>  <path>\n" in path
# order (sha256sum format).
ARCHIVE_SHA256 = "625f0ece8068d5dc6c1a17d15a7a6be5f678339203ecb8c1a19074c2c7fd9097"
DRAWS = 2000
SEED = 20261205
K = (25, 50)
NAMES = PUBLIC + (COUNT, SIZE_HISTORY, NOTIFICATIONS)
REGISTERED_DRAWS = {"top50": 10_000, "brier": 500}
WINDOW = 14
METRICS = ("auc", "brier", "top25", "top50")


class RecordingView(ArchiveView):
    """The archive view of the retrospective, noting every file read through it."""

    def __init__(self, root: Path, entries: list[dict]):
        super().__init__(root, entries)
        self.used = set()

    def read(self, rel: str) -> bytes:
        self.used.add(rel)
        return super().read(rel)


def used_files(archive: RecordingView) -> tuple[dict, str]:
    """SHA-256 of each stored file read: EKO and MIA through the view, and the ASP files AspHistory opens directly
    (the first path of each version day)."""
    versions = {}
    for entry in _unique_files(archive, "asp"):
        versions.setdefault(Path(entry["path"]).name[:10], entry["path"])
    files = {path: file_hash(archive.root / path) for path in sorted(archive.used | set(versions.values()))}
    return files, hashlib.sha256("".join(f"{h}  {p}\n" for p, h in files.items()).encode()).hexdigest()


def build_cases(knowledge: modell.Knowledge, excluded: frozenset) -> list[dict]:
    cases = []
    t = modell.START
    while t + timedelta(days=min(modell.HORIZONS)) <= END:
        for atc, asp in sorted(knowledge.marketed(t).items()):
            active = knowledge.features(atc, t, asp, excluded)
            if active is not None:
                cases.append({
                    "t": t, "atc5": atc, "n": asp["n"], "flags": tuple(name in active for name in HISTORY),
                    "m": meldezahl(knowledge._basg(atc, t)[1], t),
                    "x": {excluded: tuple(sorted(modell.INDEX[name] for name in active))},
                    "stufe": {excluded: knowledge.tier(atc, t, excluded)},
                    "y": {h: int(knowledge.onset_within(atc, t, h)) for h in modell.HORIZONS
                          if t + timedelta(days=h) <= END},
                })
        t += timedelta(days=modell.STEP)
    return cases


def fit(design: np.ndarray, outcome: np.ndarray, l2: float) -> np.ndarray:
    """Same Newton ridge fit as the frozen model, allowing a continuous predictor."""
    w = np.zeros(design.shape[1])
    penalty = l2 * np.eye(len(w))
    penalty[0, 0] = 0
    for _ in range(50):
        p = expit(design @ w)
        gradient = design.T @ (outcome - p) - penalty @ w
        hessian = design.T @ (design * (p * (1 - p))[:, None]) + penalty
        update = np.linalg.solve(hessian, gradient)
        w += update
        if np.max(np.abs(update)) < 1e-9:
            return w
    raise ValueError("fit did not converge")


def fit_size_history(cases: list[dict]) -> dict:
    return fit_logit(cases, ("achsenabschnitt", "log_produktzahl", *HISTORY), lambda c: (1, np.log(c["n"]), *c["flags"]))


def fit_notifications(cases: list[dict]) -> dict:
    return fit_logit(cases, ("achsenabschnitt", "log_produktzahl", "meldezahl"), lambda c: (1, np.log(c["n"]), c["m"]))


def fit_logit(cases: list[dict], features: tuple, row) -> dict:
    """Ridge choice and weights for S2 and S3 by the rules of the frozen main model."""
    design = np.array([row(c) for c in cases], dtype=float)
    t = np.array([c["t"].toordinal() for c in cases])
    inner_end = date(2024, 12, 31).toordinal()
    result = {}

    def rounded(w: np.ndarray) -> dict:
        return {key: round(float(value), 4) for key, value in zip(features, w, strict=True)}

    for h in modell.HORIZONS:
        y = np.array([c["y"].get(h, -1) for c in cases])
        known = y >= 0
        learn = known & (t + h <= modell.LEARN_END.toordinal())
        train = learn & (t + h <= inner_end)
        valid = learn & (t > inner_end)
        losses = {}
        for l2 in modell.LAMBDAS:
            w = fit(design[train], y[train], l2)
            losses[l2] = round(modell._logloss(expit(design[valid] @ w), y[valid]), 5)
        best = min(losses, key=losses.get)
        result[str(h)] = {
            "wahl_l2": {"l2": best, "logloss_validierung": losses},
            "lernfaelle": int(learn.sum()), "faelle_gesamt": int(known.sum()),
            "gewichte_geprueft": rounded(fit(design[learn], y[learn], best)),
            "gewichte": rounded(fit(design[known], y[known], best)),
        }
    return result


def groups(scores: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    order = np.argsort(scores)
    splits = np.r_[0, np.flatnonzero(np.diff(scores[order])) + 1]
    return order, splits


class Performance:
    """Weighted empirical metrics. A bootstrap multiplicity is an exact row repeat."""

    def __init__(self, scores: np.ndarray, labels: np.ndarray, by_day: list[np.ndarray], probabilities: bool):
        self.y = labels
        self.order, self.splits = groups(scores)
        self.squared = (scores - labels) ** 2 if probabilities else None
        self.days = []
        for idx in by_day:
            order, splits = groups(-scores[idx])
            self.days.append((idx[order], splits))

    def top(self, w: np.ndarray) -> np.ndarray:
        daily = []
        for order, splits in self.days:
            n = np.add.reduceat(w[order], splits)
            p = np.add.reduceat(w[order] * self.y[order], splits)
            count, hits = np.cumsum(n), np.cumsum(p)
            take = np.minimum(count[-1], K)
            j = np.searchsorted(count, take)
            full = count[j] - n[j]
            fraction = np.divide(take - full, n[j], out=np.zeros(len(K)), where=n[j] > 0)
            daily.append(np.array([hits[j] - p[j] + fraction * p[j], take]))
        return np.array(daily)

    def metrics(self, w: np.ndarray, date_weights: np.ndarray, top: np.ndarray | None = None) -> np.ndarray:
        wr = w[self.order]
        p = np.add.reduceat(wr * self.y[self.order], self.splits)
        q = np.add.reduceat(wr, self.splits) - p
        n_pairs = p.sum() * q.sum()
        auc = (p @ (np.cumsum(q) - 0.5 * q)) / n_pairs if n_pairs else np.nan
        brier = (self.squared @ w) / w.sum() if self.squared is not None else np.nan
        top = self.top(w) if top is None else top
        hits, slots = np.tensordot(date_weights, top, axes=1)
        return np.array([auc, brier, *(hits / slots)])


def summary(cases: list[dict], values: dict[str, list[float]]) -> tuple[dict, list[dict]]:
    y = np.array([c["y"] for c in cases])
    dates, t = np.unique([c["t"] for c in cases], return_inverse=True)
    substances, s = np.unique([c["atc5"] for c in cases], return_inverse=True)
    by_day = [np.flatnonzero(t == j) for j in range(len(dates))]
    measure = [Performance(np.array(values[name]), y, by_day, name != COUNT) for name in NAMES]
    ones = np.ones(len(y), dtype=np.int64)
    each_date = np.ones(len(dates), dtype=np.int64)
    top = [m.top(ones) for m in measure]
    observed = np.array([m.metrics(ones, each_date, daily) for m, daily in zip(measure, top, strict=True)])
    seed_substance, seed_date = np.random.SeedSequence(SEED).spawn(2)
    rng_substance = np.random.default_rng(seed_substance)
    rng_date = np.random.default_rng(seed_date)
    length = 4
    substance_boot = np.empty((DRAWS, *observed.shape))
    date_boot = np.empty_like(substance_boot)
    for draw in range(DRAWS):
        chosen = rng_substance.integers(len(substances), size=len(substances))
        w = np.bincount(chosen, minlength=len(substances))[s]
        substance_boot[draw] = [m.metrics(w, each_date) for m in measure]
        first = rng_date.integers(len(dates), size=(len(dates) + length - 1) // length)
        chosen = ((first[:, None] + np.arange(length)) % len(dates)).ravel()[:len(dates)]
        counts = np.bincount(chosen, minlength=len(dates))
        date_boot[draw] = [m.metrics(counts[t], counts, daily) for m, daily in zip(measure, top, strict=True)]

    def describe(point, sub, block) -> dict:
        return {m: {"wert": float(v), "ki95_wirkstoffe": np.quantile(a[np.isfinite(a)], [0.025, 0.975]).tolist(),
                    "ki95_bloecke": np.quantile(b[np.isfinite(b)], [0.025, 0.975]).tolist()}
                for m, v, a, b in zip(METRICS, point, sub.T, block.T, strict=True) if np.isfinite(v)}

    scores = {name: describe(observed[i], substance_boot[:, i], date_boot[:, i]) for i, name in enumerate(NAMES)}
    differences = []
    for a, first in enumerate(NAMES[:2]):
        for b in range(a + 1 if a == 0 else 2, len(NAMES)):
            sign = np.array([1, -1, 1, 1])
            differences.append({"von": first, "gegen": NAMES[b],
                                "masse": describe((observed[a] - observed[b]) * sign,
                                                  (substance_boot[:, a] - substance_boot[:, b]) * sign,
                                                  (date_boot[:, a] - date_boot[:, b]) * sign)})
    return scores, differences


def paired_intervals(rows: list[dict], dates: list) -> dict:
    """z3_v0 minus each secondary comparator: point values, the registered substance intervals and paired
    two-way intervals (substances and reference dates), plus two-way half-widths over all runs of WINDOW dates."""
    out = {}
    z3, k = modell.MAIN["modell"], modell.MAIN["k"]
    for name in SECONDARY:
        entry = {"top50_differenz": modell._top_quote(rows, z3, k) - modell._top_quote(rows, name, k)}
        if name != COUNT:
            entry["brier_differenz"] = modell._brier(rows, z3) - modell._brier(rows, name)
        resampler = Resampler(rows, name, k)
        single = resampler.draws(REGISTERED_DRAWS["top50"], two_way=False)
        entry["wirkstoffe_registriert"] = {"top50_ki95": percentile_interval([v[0] for v in single])}
        both = resampler.draws(DRAWS, two_way=True)
        entry["zweiweg"] = {"ziehungen": DRAWS, "top50_ki95": percentile_interval([v[0] for v in both])}
        if name != COUNT:
            entry["wirkstoffe_registriert"]["brier_ki95"] = percentile_interval(
                [v[1] for v in single[:REGISTERED_DRAWS["brier"]]])
            entry["zweiweg"]["brier_ki95"] = percentile_interval([v[1] for v in both])
        windows = []
        for first in range(len(dates) - WINDOW + 1):
            chosen = set(dates[first:first + WINDOW])
            draws = Resampler([r for r in rows if r["t"] in chosen], name, k).draws(DRAWS, two_way=True)
            window = {"von": str(dates[first]), "bis": str(dates[first + WINDOW - 1])}
            for i, measure in enumerate(("top50", "brier")[:1 + (name != COUNT)]):
                lo, hi = percentile_interval([v[i] for v in draws])
                window[f"{measure}_halbe_breite"] = (hi - lo) / 2
            windows.append(window)
        entry[f"zweiweg_{WINDOW}_stichtage"] = {
            "fenster": windows,
            **{f"{m}_halbe_breite_mittel": sum(w[f"{m}_halbe_breite"] for w in windows) / len(windows)
               for m in ("top50", "brier") if f"{m}_halbe_breite" in windows[0]},
        }
        out[f"{z3} - {name}"] = entry
    return out


def retrospective(conn, archive, models, point_in_time: bool, frozen_s3: dict) -> dict:
    knowledge = modell.Knowledge(conn, archive, zeitpunktgenau=point_in_time)
    cases = build_cases(knowledge, frozenset(models[modell.VERSION]["ohne_quellen"]))
    fit_blocks = fit_size_history(cases)
    weights = fit_blocks[str(H)]["gewichte_geprueft"]
    s3_blocks = fit_notifications(cases)
    s3_weights = s3_blocks[str(H)]["gewichte_geprueft"]
    test = [dict(c, y=c["y"][H]) for c in cases if c["t"] >= modell.TEST_START and H in c["y"]]
    predictions = [modell.predict_case(models, case, H, tested=True) for case in test]
    values = {name: [p[name] for p in predictions] for name in PUBLIC}
    values[COUNT] = [c["n"] for c in test]
    values[SIZE_HISTORY] = [logit_probability(weights, c["n"], c["flags"]) for c in test]
    values[NOTIFICATIONS] = [notification_probability(s3_weights, c["n"], c["m"]) for c in test]
    scores, differences = summary(test, values)
    rows = [{"t": c["t"], "atc5": c["atc5"], "y": c["y"], "p": {name: values[name][i] for name in NAMES}}
            for i, c in enumerate(test)]
    for name in PUBLIC + (SIZE_HISTORY, NOTIFICATIONS):
        p, y = values[name], [c["y"] for c in test]
        scores[name]["kalibrierung"] = {"oe": sum(y) / sum(p), "achsenabschnitt": modell._recalibration(p, y, False),
                                        "steigung": modell._recalibration(p, y, True)}
    return {
        "faelle": len(test), "positive": sum(c["y"] for c in test),
        "stichtage": sorted({c["t"].isoformat() for c in test}),
        "masse": scores, "differenzen": differences, "gewichte_s2": fit_blocks, "gewichte_s3": s3_blocks,
        "s3_gleich_eingefroren": None if point_in_time else json.loads(json.dumps(s3_blocks)) == frozen_s3["horizonte"],
        "nebenvergleiche_intervalle": paired_intervals(rows, sorted({c["t"] for c in test})),
        "zeitpunktdiagnose": {name: within_substance(test, values[name])
                              for name in PUBLIC + (SIZE_HISTORY, NOTIFICATIONS)},
    }


def rueckblick_episodes(conn, latest: date) -> dict:
    """Merged BASG periods per substance as in the S3 training cases (archived mode)."""
    rows = _episode_rows(conn, latest)
    return Intervals([(e["atc5"], e["start"], e["end"]) for e in rows]).intervals


def run_in(conn) -> dict:
    begin = date(2026, 10, 22)
    _, _, onsets, end = modell.report_days(conn)
    n = sum(begin <= day <= end for days in onsets.values() for day in days)
    days = (end - begin).days + 1
    complete, = conn.execute("SELECT COUNT(DISTINCT snapshot_date) FROM snapshots "
                             "WHERE complete=1 AND snapshot_date BETWEEN ? AND ?", (str(begin), str(end))).fetchone()
    lag_total, lag_max, lag_over_7, lag_over_14 = conn.execute(
        "SELECT count(*), max(julianday(first_seen)-julianday(start_date)), "
        "sum(julianday(first_seen)-julianday(start_date)>7), "
        "sum(julianday(first_seen)-julianday(start_date)>14) FROM episodes "
        "WHERE atc5 IS NOT NULL AND first_seen BETWEEN '2026-10-18' AND ?", (str(end),)
    ).fetchone()
    start = modell.PROSPECTIVE_START
    extraction = date(2027, 4, 30)
    last_ref = start + timedelta(days=((extraction - start).days - H) // modell.STEP * modell.STEP)
    covered = (last_ref - start).days + H
    poisson = [round(0.5 * float(chi2.ppf(q, 2 * df)) * covered / days, 1) for q, df in ((0.025, n), (0.975, n + 1))]
    reading_ref = start + timedelta(days=((READING_DAY - start).days - H) // modell.STEP * modell.STEP)
    reading_days = (reading_ref - start).days + H
    reading = {"auszugstag": str(READING_DAY), "stichtage": (reading_ref - start).days // modell.STEP + 1,
               "letzter_stichtag": str(reading_ref), "fenstertage": reading_days,
               "ereignisse_schaetzung": round(reading_days * n / days, 1),
               "zaehlunsicherheit_ki95_poisson": [round(0.5 * float(chi2.ppf(q, 2 * df)) * reading_days / days, 1)
                                                  for q, df in ((0.025, n), (0.975, n + 1))]}
    knowledge_rows = rueckblick_episodes(conn, end)
    periods = {}
    for label, first, last in (("2024_2025", date(2024, 1, 1), date(2025, 12, 31)),
                               ("taegliches_archiv", date(2026, 10, 17), end)):
        span = (last - first).days + 1
        merged = sum(first <= s <= last for ivs in knowledge_rows.values() for s, _ in ivs)
        counted = sum(meldezahl(ivs, last + timedelta(days=1)) - meldezahl(ivs, first)
                      for ivs in knowledge_rows.values())
        periods[label] = {"von": str(first), "bis": str(last), "tage": span,
                          "meldezeitraeume_je_100_tage": round(100 * merged / span, 1),
                          "s3_zeitraeume_je_100_tage": round(100 * counted / span, 1)}
    return {"von": str(begin), "bis": str(end), "tage": days, "vollstaendige_archivtage": complete,
            "ereignisse": n, "je_tag": round(n / days, 3), "entscheidung_fenstertage": covered,
            "ereignisse_schaetzung": round(covered * n / days, 1), "zaehlunsicherheit_ki95_poisson": poisson,
            "hauptablesung": reading, "meldezahl_drift": {"ueberbrueckung_tage": BRIDGE_DAYS, **periods},
            "rueckdatierung": {"von": "2026-10-18", "bis": str(end), "mehr_als_7_tage": lag_over_7,
                              "packungsepisoden_mit_atc5": lag_total,
                              "mehr_als_14_tage": lag_over_14, "max_tage": int(lag_max)}}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True)
    args = parser.parse_args()
    verify_original(ROOT)
    if file_hash(args.db) != DB_SHA256:
        parser.error(f"the database must be the copy with SHA-256 {DB_SHA256}")
    models = {n: registered_json(ROOT / "models" / f"{n}.json") for n in PUBLIC}
    frozen_s3 = registered_json(Path(__file__).resolve().parent / f"{NOTIFICATIONS}.json")
    archive_path = args.archive.resolve(strict=True)
    selected = [(entry, line) for stamp, entry, line in read_austrian_manifest(Archive(archive_path), SOURCES)
                if stamp < end_of_day(AS_OF)]
    manifest_sha256 = hashlib.sha256(b"".join(line for _, line in selected)).hexdigest()
    if manifest_sha256 != MANIFEST_SHA256:
        parser.error(f"the manifest lines differ from those behind the reported numbers (SHA-256 {manifest_sha256})")
    archive = RecordingView(archive_path, [entry for entry, _ in selected])
    with closing(connect(args.db)) as conn:
        snapshot, = conn.execute("SELECT max(snapshot_id) FROM snapshots").fetchone()
        if not snapshot or date.fromisoformat(snapshot[:10]) != AS_OF:
            parser.error(f"the database must contain the fixed BASG state dated {AS_OF}")
        out = {"datenbank_sha256": DB_SHA256, "manifest_sha256": manifest_sha256, "basg_stand": snapshot,
               "reifegrenze": str(END), "ziehungen": DRAWS, "seed": SEED, "probelauf": run_in(conn)}
        for name, pit in (("archiviert", False), ("zeitpunktgenau", True)):
            print(f"Retrospective calculation: {name}", file=sys.stderr, flush=True)
            out[name] = retrospective(conn, archive, models, pit, frozen_s3)
    out["archivdateien"], out["archivdateien_sha256"] = used_files(archive)
    print(json.dumps(out, indent=1, ensure_ascii=False, allow_nan=False))
    if out["archivdateien_sha256"] != ARCHIVE_SHA256:
        sys.exit(f"the archive files differ from those behind the reported numbers (SHA-256 {ARCHIVE_SHA256})")


if __name__ == "__main__":
    main()
