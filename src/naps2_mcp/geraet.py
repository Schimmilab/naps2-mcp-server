"""Scannerstatus direkt am Gerät lesen (eSCL/AirScan). Löst nie einen Scan aus."""
from __future__ import annotations

import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET


MAX_BYTES = 256 * 1024
ZUSTAENDE = {"Idle", "Processing", "Testing", "Stopped", "Down"}


class GeraetFehler(RuntimeError):
    pass


class _KeineUmleitung(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None    # führt zu HTTPError: ein Scanner leitet seinen Status nicht um


_oeffner = urllib.request.build_opener(_KeineUmleitung)


def _wert(wurzel: ET.Element, name: str) -> str | None:
    # Die gesuchten Felder stehen direkt unter der Wurzel; tiefer (Auftragsliste) gibt es gleichnamige.
    for el in wurzel:
        if el.tag.rsplit("}", 1)[-1] == name:
            return (el.text or "").strip()
    return None


def status_aus_xml(xml: bytes) -> dict:
    try:
        wurzel = ET.fromstring(xml)
    except ET.ParseError as e:
        raise GeraetFehler("Der Scanner hat keinen lesbaren Status geliefert.") from e
    # Die Werte landen beim Modell. Deshalb nur bekannte Zustände und einfache Bezeichner, nie freier Text.
    zustand, adf = _wert(wurzel, "State"), _wert(wurzel, "AdfState")
    if zustand is not None and zustand not in ZUSTAENDE:
        zustand = "unbekannt"
    if adf is not None and not re.fullmatch(r"[A-Za-z]{1,40}", adf):
        adf = "unbekannt"
    papier = {"ScannerAdfLoaded": True, "ScannerAdfEmpty": False}.get(adf or "")
    return {"zustand": zustand, "einzug": adf, "papier_im_einzug": papier}


def _lesen(antwort, ende: float) -> bytes:
    daten = b""
    while stueck := antwort.read1(65536):
        daten += stueck
        if len(daten) > MAX_BYTES or time.monotonic() > ende:
            raise GeraetFehler("Die Statusantwort des Scanners ist zu groß oder zu langsam.")
    return daten


def status(adresse: str, zeit: float = 8) -> dict:
    basis = adresse if "://" in adresse else f"http://{adresse}"
    try:
        with _oeffner.open(f"{basis.rstrip('/')}/eSCL/ScannerStatus", timeout=zeit) as r:
            return status_aus_xml(_lesen(r, time.monotonic() + zeit))
    except (urllib.error.URLError, OSError) as e:
        raise GeraetFehler(f"Scanner unter {adresse} nicht erreichbar. Ist er eingeschaltet und im Netz? ({e})") from e
