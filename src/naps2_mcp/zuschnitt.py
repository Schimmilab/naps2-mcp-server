"""Umrisse auf dem Flachbett finden, gerade drehen, zuschneiden.

Voraussetzung ist ein dunkler Hintergrund bei hellen Teilen (Deckel offen) oder umgekehrt.
Raumlicht erzeugt bei offenem Deckel helle Flecken: Sie haben keine scharfe Kante und fallen darüber heraus.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

import cv2
import numpy as np

SCHWELLEN = (50, 80, 110, 140, 170, 200, 230)
MIN_KANTE_MM = 15.0
MIN_FUELLUNG = 0.90      # Fläche des Umrisses / umschließendes Rechteck; runde Ecken liegen bei ~0,98
MIN_SCHARF = 0.80        # Anteil der Umrisspunkte mit hartem Helligkeitssprung
SPRUNG = 40              # Grauwerte innerhalb von ~0,5 mm


@dataclass(frozen=True)
class Teil:
    ecken: np.ndarray    # 4 × 2, im Uhrzeigersinn, erste Kante ist eine lange
    breite_mm: float
    hoehe_mm: float
    guete: float


def massstab() -> tuple[float, float]:
    """Gemessener Maßstabsfehler des Flachbetts (quer, längs) aus SCANNER_MASSSTAB, z. B. "1.0106,1.0064"."""
    roh = os.environ.get("SCANNER_MASSSTAB", "").strip()
    if not roh:
        return 1.0, 1.0
    try:
        quer, laengs = (float(x) for x in roh.split(","))
    except ValueError:
        raise ValueError(f"SCANNER_MASSSTAB={roh!r}: erwartet werden zwei Zahlen wie 1.0106,1.0064") from None
    if not (0.95 <= quer <= 1.05 and 0.95 <= laengs <= 1.05):
        raise ValueError(f"SCANNER_MASSSTAB={roh!r}: Werte außerhalb 0,95 bis 1,05 sind kein Scannerfehler")
    return quer, laengs


def entzerren(bild: np.ndarray, faktoren: tuple[float, float]) -> np.ndarray:
    """Rechnet den Maßstabsfehler aus dem ganzen Scan heraus. Vor finde_teile anwenden, damit Drehung und Maße stimmen."""
    quer, laengs = faktoren
    if quer == laengs == 1.0:
        return bild
    h, b = bild.shape[:2]
    return cv2.resize(bild, (round(b / quer), round(h / laengs)), interpolation=cv2.INTER_CUBIC)


def _scharf(grau: np.ndarray, kontur: np.ndarray, weite: int) -> float:
    """Anteil der Umrisspunkte, an denen sich die Helligkeit quer zur Kante sprunghaft ändert. Bildrand zählt als weich."""
    p = kontur[:: max(1, len(kontur) // 400), 0, :].astype(float)
    if len(p) < 8:
        return 0.0
    t = np.roll(p, -2, 0) - np.roll(p, 2, 0)
    n = np.column_stack([t[:, 1], -t[:, 0]]) / np.maximum(np.linalg.norm(t, axis=1), 1e-9)[:, None]
    h, b = grau.shape
    a, c = np.rint(p + n * weite).astype(int), np.rint(p - n * weite).astype(int)
    drin = ((a >= 0) & (a < (b, h)) & (c >= 0) & (c < (b, h))).all(1)
    if not drin.any():
        return 0.0
    d = np.abs(grau[a[drin, 1], a[drin, 0]].astype(int) - grau[c[drin, 1], c[drin, 0]].astype(int))
    return float((d >= SPRUNG).sum() / len(p))


def _ecken(kontur: np.ndarray) -> tuple[np.ndarray, float, float]:
    r = cv2.minAreaRect(kontur)
    e = cv2.boxPoints(r).astype(np.float64)
    u, w = e[1] - e[0], e[2] - e[1]
    if u[0] * w[1] - u[1] * w[0] < 0:
        e = e[::-1]
    if np.linalg.norm(e[1] - e[0]) < np.linalg.norm(e[2] - e[1]):
        e = np.roll(e, -1, 0)
    return e, float(np.linalg.norm(e[1] - e[0])), float(np.linalg.norm(e[2] - e[1]))


def finde_teile(bild: np.ndarray, dpi: int) -> list[Teil]:
    """Alle rechteckigen Teile, von oben nach unten. Leere Liste = nichts sicher erkannt."""
    s = min(1.0, 150 / dpi)                       # zum Suchen reichen 150 dpi
    klein = cv2.resize(bild, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else bild
    grau = klein if klein.ndim == 2 else cv2.cvtColor(klein, cv2.COLOR_BGR2GRAY)
    grau = cv2.GaussianBlur(grau, (3, 3), 0)
    mm = 25.4 / (dpi * s)
    kern = np.ones((max(3, round(1.0 / mm)),) * 2, np.uint8)
    kandidaten = []
    for schwelle in SCHWELLEN:
        for art in (cv2.THRESH_BINARY, cv2.THRESH_BINARY_INV):
            m = cv2.threshold(grau, schwelle, 255, art)[1]
            m = cv2.morphologyEx(m, cv2.MORPH_OPEN, kern)
            for k in cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0]:
                e, b, h = _ecken(k)
                if min(b, h) * mm < MIN_KANTE_MM:
                    continue
                fuell = cv2.contourArea(k) / ((b + 1e-9) * (h + 1e-9))
                if fuell < MIN_FUELLUNG:
                    continue
                scharf = _scharf(grau, k, max(2, round(0.25 / mm)))
                if scharf >= MIN_SCHARF:
                    kandidaten.append((b * h, scharf * fuell, e, b, h))
    gewaehlt: list = []
    for a in sorted(kandidaten, key=lambda x: -x[0]):              # groß zuerst: Logos liegen im Teil und fallen weg
        mitte = tuple(map(float, a[2].mean(0)))
        i = next((i for i, g in enumerate(gewaehlt) if cv2.pointPolygonTest(g[2].astype(np.float32), mitte, False) >= 0), None)
        if i is None:
            gewaehlt.append(a)
        elif a[0] > 0.93 * gewaehlt[i][0] and a[1] > gewaehlt[i][1]:   # dasselbe Teil, bessere Schwelle
            gewaehlt[i] = a
    teile = [Teil(e / s, b * mm, h * mm, round(g, 3)) for _, g, e, b, h in gewaehlt]
    return sorted(teile, key=lambda t: (t.ecken[:, 1].min(), t.ecken[:, 0].min()))


def ausschneiden(bild: np.ndarray, ecken: np.ndarray, rand_px: float = 0) -> np.ndarray:
    """Schneidet das Viereck gerade gedreht aus. rand_px > 0 schneidet nach innen, gegen einen dunklen Saum."""
    e = np.asarray(ecken, np.float64)
    b = max(np.linalg.norm(e[1] - e[0]), np.linalg.norm(e[2] - e[3]))
    h = max(np.linalg.norm(e[2] - e[1]), np.linalg.norm(e[3] - e[0]))
    B, H = max(1, round(b - 2 * rand_px)), max(1, round(h - 2 * rand_px))
    ziel = np.float32([[-rand_px, -rand_px], [b - rand_px, -rand_px], [b - rand_px, h - rand_px], [-rand_px, h - rand_px]])
    return cv2.warpPerspective(bild, cv2.getPerspectiveTransform(np.float32(e), ziel), (B, H), flags=cv2.INTER_CUBIC,
                               borderMode=cv2.BORDER_REPLICATE)
