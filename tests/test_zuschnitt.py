import cv2
import numpy as np
import pytest

from naps2_mcp.zuschnitt import ausschneiden, entzerren, finde_teile, massstab

DPI = 150
PX = DPI / 25.4


def glas(grund=17):
    return np.full((1754, 1240, 3), grund, np.uint8)


def karte(bild, x, y, winkel, b=85.0, h=55.0, farbe=250):
    e = cv2.boxPoints(((x, y), (b * PX, h * PX), winkel))
    cv2.fillPoly(bild, [np.rint(e * 16).astype(np.int32)], (farbe,) * 3, cv2.LINE_AA, 4)
    cv2.circle(bild, (int(x), int(y)), 40, (40, 90, 20), -1)       # Logo darf nicht als eigenes Teil zählen
    return bild


def raumlicht(bild):
    hell = np.clip((np.arange(1754) - 900) / 600, 0, 1)[:, None, None] * 230
    return np.maximum(bild, hell.astype(np.uint8))


@pytest.mark.parametrize("winkel", [0, 12, -20, 45, 88])
def test_masse_stimmen_bei_jeder_lage(winkel):
    t, = finde_teile(karte(glas(), 600, 500, winkel), DPI)
    assert t.breite_mm == pytest.approx(85, abs=0.6) and t.hoehe_mm == pytest.approx(55, abs=0.6)


def test_drei_karten_ergeben_drei_teile():
    b = glas()
    for x, y, w in ((350, 300, 5), (850, 700, -30), (400, 1300, 80)):
        karte(b, x, y, w)
    assert len(finde_teile(b, DPI)) == 3


def test_raumlicht_ist_kein_teil():
    assert finde_teile(raumlicht(glas()), DPI) == []
    assert len(finde_teile(raumlicht(karte(glas(), 600, 400, 20)), DPI)) == 1


@pytest.mark.parametrize("grund", [0, 17, 255])
def test_leeres_glas_meldet_nichts(grund):
    assert finde_teile(glas(grund), DPI) == []


def test_weisse_karte_auf_weiss_meldet_nichts_statt_logo():
    assert finde_teile(karte(glas(255), 600, 500, 10, farbe=255), DPI) == []


def test_dunkle_karte_bei_geschlossenem_deckel():
    t, = finde_teile(karte(glas(255), 600, 500, 10, farbe=60), DPI)
    assert t.breite_mm == pytest.approx(85, abs=0.6)


def test_blatt_wird_nicht_auf_den_textblock_beschnitten():
    b = karte(glas(), 620, 877, 1.5, b=148, h=200)
    cv2.rectangle(b, (300, 500), (900, 1200), (60, 60, 60), -1)
    t, = finde_teile(b, DPI)
    assert t.breite_mm == pytest.approx(200, abs=0.8) and t.hoehe_mm == pytest.approx(148, abs=0.8)


def test_ausschnitt_ist_gerade_nicht_gespiegelt_und_ohne_rand():
    b = karte(glas(), 600, 500, 0)
    cv2.rectangle(b, (380, 360), (440, 400), (0, 0, 255), -1)      # rote Marke links oben
    m = cv2.getRotationMatrix2D((600, 500), 17, 1)
    b = cv2.warpAffine(b, m, (1240, 1754), borderValue=(17,) * 3)
    t, = finde_teile(b, DPI)
    a = ausschneiden(b, t.ecken, rand_px=2)
    assert a[[0, -1]].min() > 150 and a[:, [0, -1]].min() > 150
    rot = np.argwhere((a[:, :, 2] > 200) & (a[:, :, 1] < 80))
    y, x = rot.mean(0) / a.shape[:2]
    assert (x < 0.5 and y < 0.5) or (x > 0.5 and y > 0.5)          # gedreht erlaubt, gespiegelt nicht


@pytest.mark.parametrize("winkel", [0, 30, 88])
def test_massstabsfehler_wird_herausgerechnet(winkel):
    echt = karte(glas(), 600, 500, winkel)
    verzerrt = cv2.resize(echt, None, fx=1.03, fy=1.01, interpolation=cv2.INTER_CUBIC)
    roh, = finde_teile(verzerrt, DPI)
    assert max(abs(roh.breite_mm - 85), abs(roh.hoehe_mm - 55)) > 0.6      # ohne Korrektur falsch
    t, = finde_teile(entzerren(verzerrt, (1.03, 1.01)), DPI)
    assert t.breite_mm == pytest.approx(85, abs=0.6) and t.hoehe_mm == pytest.approx(55, abs=0.6)


def test_massstab_aus_umgebung(monkeypatch):
    monkeypatch.delenv("SCANNER_MASSSTAB", raising=False)
    assert massstab() == (1.0, 1.0)
    monkeypatch.setenv("SCANNER_MASSSTAB", "1.0106,1.0064")
    assert massstab() == (1.0106, 1.0064)


@pytest.mark.parametrize("wert", ["1.01", "a,b", "1,2,3", "1.2,1.0"])
def test_unsinniger_massstab_bricht_ab(monkeypatch, wert):
    monkeypatch.setenv("SCANNER_MASSSTAB", wert)
    with pytest.raises(ValueError, match="SCANNER_MASSSTAB"):
        massstab()
