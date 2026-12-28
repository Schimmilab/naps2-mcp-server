"""Umrisse auf dem Flachbett finden, gerade drehen, zuschneiden.

Voraussetzung ist ein Hintergrund, der sich in Helligkeit oder Farbe abhebt: dunkles Blatt bei hellen Teilen, weißer Deckel
bei farbigen. Gelb ist fast so hell wie Weiß, deshalb zählt neben der Helligkeit auch der dunkelste und hellste Farbkanal.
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


def _kanaele(bild: np.ndarray) -> list[np.ndarray]:
    if bild.ndim == 2:
        return [bild]
    grau, tief, hoch = cv2.cvtColor(bild, cv2.COLOR_BGR2GRAY), bild.min(2), bild.max(2)
    return [grau] + ([tief, hoch] if np.percentile(hoch - tief, 99.8) >= SPRUNG else [])      # unbunt: Helligkeit genügt


def _verfeinern(grau: np.ndarray, hell: np.ndarray, ecken: np.ndarray, dpi: int) -> np.ndarray:
    """Kanten in voller Auflösung nachmessen: je Seite der Übergang auf halber Höhe, daraus Geraden, daraus Ecken.

    grau ist der Kanal mit dem Kontrast, hell die Helligkeit: Nur dort fällt der Schattenstrich auf, den die schräge Lampe an
    einer Kante vor hellem Grund wirft. Er gehört nicht zum Teil."""
    px, mitte = dpi / 25.4, ecken.mean(0)
    weg = np.arange(-1.2 * px, 1.2 * px + 0.25, 0.5)                    # quer zur Kante, innen nach außen
    geraden = []
    for i in range(4):
        a, b = ecken[i], ecken[(i + 1) % 4]
        r = (b - a) / np.linalg.norm(b - a)
        n = np.array([r[1], -r[0]])
        n = n if np.dot(a - mitte, n) > 0 else -n
        fuss = a + np.linspace(0.12, 0.88, 120)[:, None] * (b - a)     # Ecken auslassen, sie können rund sein
        p = (fuss[:, None] + weg[None, :, None] * n).astype(np.float32)
        q = cv2.remap(grau, p[..., 0], p[..., 1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE).astype(float)
        rand = max(2, round(0.3 * px / 0.5))
        innen, aussen = np.median(q[:, :rand], 1), np.median(q[:, -rand:], 1)
        ueber = (q - aussen[:, None]) / np.where(innen == aussen, 1, innen - aussen)[:, None] < 0.5
        treffer = np.abs(innen - aussen) >= SPRUNG
        lage = weg[ueber.argmax(1)]
        w = cv2.remap(hell, p[..., 0], p[..., 1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE).astype(float)
        drin = np.median(w[:, :rand], 1)
        am_rand = np.where(np.abs(weg[None] - lage[:, None]) <= 0.4 * px, w, 255)
        tal, wo = am_rand.min(1), am_rand.argmin(1)
        if np.median(np.minimum(drin, np.median(w[:, -rand:], 1)) - tal) >= SPRUNG:
            vor = (w >= ((tal + drin) / 2)[:, None]) & (np.arange(len(weg))[None] < wo[:, None])
            lage = np.where(vor.any(1), weg[len(weg) - 1 - vor[:, ::-1].argmax(1)], lage)      # Innenseite des Strichs
        if treffer.sum() < 40:
            return ecken                                              # zu wenig Kontrast, grober Umriss bleibt
        x, y = np.linspace(0.12, 0.88, 120)[treffer], lage[treffer]
        gut = np.abs(y - np.median(y)) < 0.5 * px
        m, c = np.polyfit(x[gut], y[gut], 1)
        geraden.append((a + c * n, b + (m + c) * n))
    neu = []
    for i in range(4):                                                # Ecke i = Schnitt der Seiten i-1 und i
        (p1, p2), (q1, q2) = geraden[i - 1], geraden[i]
        u, v = p2 - p1, q2 - q1
        det = u[0] * v[1] - u[1] * v[0]
        neu.append(p1 + u * (((q1 - p1)[0] * v[1] - (q1 - p1)[1] * v[0]) / det))
    neu = np.array(neu)
    return neu if np.abs(neu - ecken).max() < 1.5 * px else ecken


def finde_teile(bild: np.ndarray, dpi: int) -> list[Teil]:
    """Alle rechteckigen Teile, von oben nach unten. Leere Liste = nichts sicher erkannt."""
    s = min(1.0, 150 / dpi)                       # zum Suchen reichen 150 dpi
    klein = cv2.resize(bild, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else bild
    mm = 25.4 / (dpi * s)
    kern = np.ones((max(3, round(1.0 / mm)),) * 2, np.uint8)
    kandidaten = []
    for kanal, grau in enumerate(_kanaele(klein)):
        grau = cv2.GaussianBlur(grau, (3, 3), 0)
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
                        kandidaten.append((b * h, scharf * fuell, e, kanal))
    gewaehlt: list = []
    for a in sorted(kandidaten, key=lambda x: -x[0]):              # groß zuerst: Logos liegen im Teil und fallen weg
        mitte = tuple(map(float, a[2].mean(0)))
        i = next((i for i, g in enumerate(gewaehlt) if cv2.pointPolygonTest(g[2].astype(np.float32), mitte, False) >= 0), None)
        if i is None:
            gewaehlt.append(a)
        elif a[0] > 0.93 * gewaehlt[i][0] and a[1] > gewaehlt[i][1]:   # dasselbe Teil, bessere Schwelle
            gewaehlt[i] = a
    teile, voll = [], _kanaele(bild) if gewaehlt else []
    for _, g, e, kanal in gewaehlt:
        e = _verfeinern(voll[min(kanal, len(voll) - 1)], voll[0], (e + 0.5) / s - 0.5, dpi)                # Pixelmitten beider Auflösungen zur Deckung bringen
        b, h = (np.linalg.norm(e[1] - e[0]) + np.linalg.norm(e[3] - e[2])) / 2, (np.linalg.norm(e[2] - e[1]) + np.linalg.norm(e[0] - e[3])) / 2
        teile.append(Teil(e, float(b * 25.4 / dpi), float(h * 25.4 / dpi), round(g, 3)))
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
