"""Ein Scan-Vorgang liegt als Ordner auf der Platte, damit nach einem Fehler nichts neu gescannt werden muss.

<arbeit>/<id>/vorgang.json, vorn/, hinten/. Ein Durchlauf gilt erst, wenn er vollständig ist: bis
dahin liegt er in einem Ordner mit anderem Namen und zählt nicht mit.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from PIL import Image

UMLAUTE = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


class VorgangFehler(RuntimeError):
    pass


def arbeit() -> Path:
    p = Path(os.environ.get("SCANNER_ARBEIT") or Path.home() / ".cache" / "naps2-mcp")
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    return p


def kurzname(titel: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", titel.lower().translate(UMLAUTE)).strip("-")[:80].strip("-")
    return s or "scan"


def sortieren(vorn: list, hinten: list) -> list:
    """Vorderseiten 1,3,5 und Rückseiten 6,4,2 (gewendeter Stapel) zu 1 bis 6."""
    if len(vorn) != len(hinten):
        raise VorgangFehler(f"{len(vorn)} Vorderseiten, aber {len(hinten)} Rückseiten.")
    return [s for paar in zip(vorn, reversed(hinten)) for s in paar]


def wirkt_leer(bild: Path) -> bool:
    """Leer = praktisch keine dunklen Bildpunkte innerhalb des Rands. Durchscheinendes zählt nicht."""
    with Image.open(bild) as im:
        im = im.convert("L")
        b, h = im.size
        hist = im.crop((b // 25, h // 25, b - b // 25, h - h // 25)).histogram()
    return sum(hist[:140]) / sum(hist) < 0.0001


class Vorgang:
    def __init__(self, ordner: Path):
        self.ordner = ordner
        self.daten = json.loads((ordner / "vorgang.json").read_text())

    @property
    def id(self) -> str:
        return self.ordner.name

    @classmethod
    def neu(cls, **daten) -> "Vorgang":
        stamm = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        for i in range(1, 100):
            ordner = arbeit() / (stamm if i == 1 else f"{stamm}-{i}")
            try:
                ordner.mkdir(mode=0o700)
                break
            except FileExistsError:
                continue
        daten["datum"] = dt.date.today().isoformat()
        (ordner / "vorgang.json").write_text(json.dumps(daten, ensure_ascii=False, indent=1))
        return cls(ordner)

    @classmethod
    def alle(cls) -> list["Vorgang"]:
        return [cls(p.parent) for p in sorted(arbeit().glob("*/vorgang.json"))]

    @classmethod
    def finden(cls, vid: str | None, art: str | None = None) -> "Vorgang":
        offen = [v for v in cls.alle() if art is None or v.daten["art"] == art]
        if vid:
            offen = [v for v in offen if v.id == vid]
            if not offen:
                raise VorgangFehler(f"Keinen passenden offenen Vorgang {vid} gefunden, siehe scanner_status.")
        if not offen:
            raise VorgangFehler("Es gibt keinen offenen Vorgang.")
        if len(offen) > 1:
            raise VorgangFehler("Mehrere offene Vorgänge, bitte einen nennen: " + ", ".join(v.id for v in offen))
        return offen[0]

    def seiten(self, seite: str) -> list[Path]:
        return sorted((self.ordner / seite).glob("seite-*.jpg"))

    def _frei(self, name: str) -> Path:
        i = 1
        while (self.ordner / f"{name}-{i}").exists():
            i += 1
        return self.ordner / f"{name}-{i}"

    def neuer_durchlauf(self, seite: str) -> Path:
        p = self._frei(f"{seite}.unvollstaendig")
        p.mkdir(mode=0o700)
        return p

    def uebernehmen(self, durchlauf: Path, seite: str) -> None:
        ziel = self.ordner / seite
        if ziel.exists():
            ziel.rename(self._frei(f"{seite}.ersetzt"))
        durchlauf.rename(ziel)

    def reihenfolge(self) -> list[Path]:
        vorn = self.seiten("vorn")
        if not vorn:
            raise VorgangFehler("Es fehlen noch die Vorderseiten." if self.daten["art"] == "doppelt"
                                else "Es gibt noch keine vollständig gescannten Seiten.")
        if self.daten["art"] == "einfach":
            return vorn
        hinten = self.seiten("hinten")
        if not hinten:
            raise VorgangFehler("Es fehlen noch die Rückseiten.")
        return sortieren(vorn, hinten)

    def uebersicht(self) -> dict:
        d = {"vorgang": self.id, "titel": self.daten["titel"], "art": self.daten["art"],
             "vorderseiten" if self.daten["art"] == "doppelt" else "seiten": len(self.seiten("vorn"))}
        if self.daten["art"] == "doppelt":
            d["rueckseiten"] = len(self.seiten("hinten"))
        return d

    def in_papierkorb(self) -> str:
        trash = "/usr/bin/trash"
        if not os.environ.get("SCANNER_ARBEIT") and os.access(trash, os.X_OK):
            if subprocess.run([trash, str(self.ordner)], capture_output=True).returncode == 0:
                return "Papierkorb"
        ablage = arbeit() / "verworfen"
        ablage.mkdir(exist_ok=True, mode=0o700)
        ziel = ablage / self.id
        self.ordner.rename(ziel)
        return str(ziel)

    def aufraeumen(self) -> None:
        shutil.rmtree(self.ordner)
