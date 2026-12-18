"""Page context: about. Only what the owner has released (D1): name, Vienna, repository."""
from __future__ import annotations

from . import Quellen

NAME = "Benedikt Neumayer"
ORT = "Wien"
# The owner's short personal text, paragraph by paragraph (released by the owner on 05.12.2026).
PERSOENLICHER_TEXT: tuple[str, ...] = (
    "Ich habe Pharmazie (BSc) studiert und arbeite im Qualitätsmanagement im Arzneimittelbereich. Dort ist mir "
    "aufgefallen, dass der Umgang mit Lieferengpässen einen statistischen Ansatz erfordert – sowohl bei einzelnen "
    "Arzneimitteln als auch bei ganzen Wirkstoffen.",
    "Deshalb habe ich lieferengpass-radar.at mit Unterstützung von KI-Coding-Agenten gebaut, um in diesem Bereich "
    "einen Beitrag zur Verbesserung zu leisten.",
    "Das Projekt ist unabhängig, vollständig privat finanziert und verfolgt kein kommerzielles Interesse. "
    "Der Quellcode ist offen (Open Source).",
)
KONTAKT_SATZ = "Kontakt und Rückmeldungen sind jederzeit willkommen:"
KONTAKT = ""  # public version: no e-mail address; each instance enters its own contact


def context(q: Quellen) -> dict:
    url = q.results["vorab_registrierung"]["repository"]
    return {"name": NAME, "ort": ORT, "repository": url, "repository_label": url.removeprefix("https://"),
            "persoenlich": PERSOENLICHER_TEXT, "kontakt_satz": KONTAKT_SATZ, "kontakt": KONTAKT}
