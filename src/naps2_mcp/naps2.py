"""Dünne Schicht über der NAPS2-Kommandozeile.

NAPS2 beendet sich auch nach einem abgebrochenen Scan mit Exit-Code 0. Verlässlich sind nur zwei
Dinge: ohne --verbose schreibt es bei Erfolg nichts, und die erzeugten Dateien lassen sich zählen.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

MAC = "/Applications/NAPS2.app/Contents/MacOS/NAPS2"


class Naps2Fehler(RuntimeError):
    pass


def programm() -> list[str]:
    eigen = os.environ.get("SCANNER_NAPS2")
    if eigen:
        if not Path(eigen).is_file():
            raise Naps2Fehler(f"SCANNER_NAPS2 zeigt auf keine Datei: {eigen}")
        return [eigen] if "console" in Path(eigen).name.lower() else [eigen, "console"]
    if Path(MAC).is_file():
        return [MAC, "console"]
    for name, zusatz in (("naps2.console", []), ("NAPS2.Console.exe", []), ("naps2", ["console"])):
        if pfad := shutil.which(name):
            return [pfad, *zusatz]
    raise Naps2Fehler("NAPS2 ist nicht installiert (macOS: brew install --cask naps2).")


def _lauf(args: list[str], zeit: float) -> str:
    try:
        r = subprocess.run([*programm(), *args], capture_output=True, text=True, errors="replace",
                           stdin=subprocess.DEVNULL, timeout=zeit)
    except subprocess.TimeoutExpired as e:
        raise Naps2Fehler(f"NAPS2 hat nach {zeit:.0f} s nicht geantwortet und wurde beendet.") from e
    if r.returncode != 0:
        raise Naps2Fehler(f"NAPS2 endete mit Code {r.returncode}: {(r.stdout + r.stderr).strip() or 'ohne Meldung'}")
    return r.stdout.strip()     # Scan- und OCR-Fehler schreibt NAPS2 nach stdout


def treiber() -> str:
    return os.environ.get("SCANNER_TREIBER") or "escl"


def geraete_suchen() -> list[str]:
    return [z.strip() for z in _lauf(["--listdevices", "--driver", treiber()], 120).splitlines() if z.strip()]


def scannen(ordner: Path, quelle: str, farbe: str, dpi: int) -> tuple[list[Path], str]:
    """Scannt nach ordner/seite-001.jpg … und liefert (Seiten, Meldung). Meldung leer = sauber gelaufen."""
    geraet = os.environ.get("SCANNER_GERAET")
    if not geraet:
        raise Naps2Fehler("SCANNER_GERAET ist nicht gesetzt. scanner_status mit suchen=true zeigt die Namen.")
    meldung = _lauf(["--noprofile", "--driver", treiber(), "--device", geraet, "--source", quelle,
                     "--dpi", str(dpi), "--bitdepth", farbe, "--pagesize", "a4",
                     "-o", str(ordner / "seite-$(nnn).jpg")], 1200)
    return sorted(ordner.glob("seite-*.jpg")), meldung


def pdf_bauen(seiten: list[Path], ziel: Path, sprache: str | None) -> None:
    """Baut aus den Bildern in genau dieser Reihenfolge ein PDF."""
    if any(";" in str(s) for s in seiten):
        raise Naps2Fehler("Der Arbeitsordner darf kein Semikolon im Pfad haben (NAPS2 trennt damit Dateien).")
    args = ["--noprofile", "-n", "0", "-i", ";".join(map(str, seiten)), "-o", str(ziel)]
    if sprache:
        args += ["--ocrlang", sprache]
    meldung = _lauf(args, 60 + 30 * len(seiten))
    if not ziel.is_file() or ziel.stat().st_size == 0:
        hilfe = ""
        if sprache and "not installed" in meldung:
            hilfe = f" Sprachpaket installieren: {' '.join(programm())} --install ocr-{sprache}"
        raise Naps2Fehler(f"NAPS2 hat kein PDF erzeugt: {meldung or 'ohne Meldung'}{hilfe}")
