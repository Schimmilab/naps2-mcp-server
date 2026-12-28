import base64
import json
import os
import stat
import sys

import cv2
import numpy as np
import pytest
from PIL import Image
from pypdf import PdfReader

from naps2_mcp import bild
from naps2_mcp.sperre import scanner_sperre
from test_app_dienst import ruf, ziel  # noqa: F401

DPI, PX = 300, 300 / 25.4


def flaeche(grund=17):
    return np.full((3508, 2480, 3), grund, np.uint8)


def karte(b, x, y, winkel, breite=85.0, hoehe=54.0, radius=0.0, farbe=(235, 240, 245)):
    """Karte mit rotem Punkt oben links, damit die Lage prüfbar ist. Maße und Mitte in mm."""
    w, h, r = breite * PX, hoehe * PX, radius * PX
    m = np.zeros((round(h), round(w)), np.uint8)
    R = int(r)
    cv2.rectangle(m, (R, 0), (m.shape[1] - R, m.shape[0]), 255, -1)
    cv2.rectangle(m, (0, R), (m.shape[1], m.shape[0] - R), 255, -1)
    for cx in (R, m.shape[1] - R - 1):
        for cy in (R, m.shape[0] - R - 1):
            cv2.circle(m, (cx, cy), R, 255, -1)
    k = np.full((*m.shape, 3), farbe, np.uint8)
    cv2.circle(k, (round(15 * PX), round(12 * PX)), round(4 * PX), (0, 0, 220), -1)
    M = cv2.getRotationMatrix2D((w / 2, h / 2), -winkel, 1)
    M[:, 2] += (x * PX - w / 2, y * PX - h / 2)
    g = (b.shape[1], b.shape[0])
    a = cv2.warpAffine(m, M, g)[..., None] / 255
    b[:] = (b * (1 - a) + cv2.warpAffine(k, M, g, borderMode=cv2.BORDER_REPLICATE) * a).astype(np.uint8)
    return b


@pytest.fixture
def glas(tmp_path, monkeypatch):
    """NAPS2-Ersatz, der das vorbereitete Bild als Scan abliefert."""
    quelle = tmp_path / "vorlage.png"
    prog = tmp_path / "naps2.py"
    prog.write_text(f"#!{sys.executable}\nimport sys\nfrom PIL import Image\na = sys.argv\nq = {str(quelle)!r}\n"
                    "import os\nif not os.path.exists(q): print('Paper jam'); sys.exit()\n"
                    "assert a[a.index('--source') + 1] == 'glass'\n"
                    "Image.open(q).save(a[a.index('-o') + 1].replace('$(nnn)', '001'), quality=92)\n")
    prog.chmod(prog.stat().st_mode | stat.S_IXUSR)
    for k in [k for k in os.environ if k.startswith("SCANNER_")]:
        monkeypatch.delenv(k)
    monkeypatch.setenv("SCANNER_NAPS2", str(prog))
    monkeypatch.setenv("SCANNER_ARBEIT", str(tmp_path / "arbeit"))
    monkeypatch.setenv("SCANNER_GERAET", "Test")
    monkeypatch.setenv("SCANNER_MASSSTAB", "1,1")
    return lambda b: quelle.unlink() if b is None else cv2.imwrite(str(quelle), b, [cv2.IMWRITE_PNG_COMPRESSION, 1])


def scan(**a):
    return ruf("bild_scannen", **{"farbe": "farbe", "dpi": 300, **a})


def teil(t):
    r = ruf("bild_teil", **t, kante=2400)
    return cv2.imdecode(np.frombuffer(base64.b64decode(r["jpg"]), np.uint8), 1), r


def rot_oben_links(b):
    m = (b[..., 2] > 150) & (b[..., 1] < 90)
    y, x = np.nonzero(m)
    return x.mean() < b.shape[1] / 2 and y.mean() < b.shape[0] / 2


@pytest.mark.parametrize("winkel", [0, 12, -20])
def test_karte_gerade_in_echter_groesse(glas, ziel, winkel):
    glas(karte(flaeche(), 90, 100, winkel))
    r = scan()
    assert r["gefunden"] == 1
    b, m = teil(r["teile"][0])
    assert (m["breite"], m["hoehe"]) == pytest.approx((85, 54), abs=0.5) and rot_oben_links(b)
    s = ruf("bild_speichern", titel="Karte", ordner=str(ziel), format="jpg")
    with Image.open(s["datei"]) as im:
        assert tuple(map(round, im.info["dpi"])) == (300, 300) and im.width / PX == pytest.approx(85, abs=0.5)
        assert np.asarray(im.convert("L"))[[0, 0, -1, -1], [0, -1, 0, -1]].min() > 150      # kein dunkler Saum
    assert s["scan"] is None and bild.Bildscan.offen() is None


def test_drehen_macht_hochformat(glas):
    glas(karte(flaeche(), 90, 100, 5))
    t = scan()["teile"][0]
    b, m = teil({**t, "dreh": 90})
    assert m["hoehe"] > m["breite"]
    y, x = np.nonzero((b[..., 2] > 150) & (b[..., 1] < 90))
    assert x.mean() > b.shape[1] / 2 and y.mean() < b.shape[0] / 2      # im Uhrzeigersinn: oben links wird oben rechts


def test_drei_karten_drei_dateien_oder_drei_pdf_seiten(glas, ziel):
    b = flaeche()
    for x, y, w in ((60, 50, 4), (140, 140, -15), (70, 230, 8)):
        karte(b, x, y, w)
    glas(b)
    assert scan()["gefunden"] == 3
    s = ruf("bild_speichern", titel="Karten", ordner=str(ziel), format="png")
    assert len(s["dateien"]) == 3 and s["dateien"][1].endswith("-karten-2.png") and len(list(ziel.iterdir())) == 3
    scan()
    s = ruf("bild_speichern", titel="Karten", ordner=str(ziel), format="pdf")
    seiten = PdfReader(s["datei"]).pages
    assert len(seiten) == 3
    assert float(seiten[0].mediabox.width) * 25.4 / 72 == pytest.approx(85, abs=0.5)


def test_runde_ecken_werden_weiss(glas):
    glas(karte(flaeche(), 90, 100, 7, radius=3.2))
    b, _ = teil(scan()["teile"][0])
    assert b[[0, 0, -1, -1], [0, -1, 0, -1]].min() > 200 and b[:40, :40].min() > 200


def test_dunkles_motiv_in_der_ecke_bleibt(glas):
    b = karte(flaeche(), 90, 100, 0)
    x, y = round((90 - 42.5) * PX), round((100 - 27) * PX)
    b[y:y + round(20 * PX), x + 8:x + round(25 * PX)] = 17          # dunkle Fläche bis fast an den Rand
    glas(b)
    r = scan()
    e = [[x / 2480, y / 3508], [(x + 85 * PX) / 2480, y / 3508], [(x + 85 * PX) / 2480, (y + 54 * PX) / 3508], [x / 2480, (y + 54 * PX) / 3508]]
    assert r["scan"]
    t, _ = teil({"ecken": e, "dreh": 0})
    assert t[60:150, 60:150].max() < 60


def test_massstab_wirkt(glas, monkeypatch):
    glas(cv2.resize(karte(flaeche(), 90, 100, 10), None, fx=1.03, fy=1.02))
    monkeypatch.setenv("SCANNER_MASSSTAB", "1.03,1.02")
    _, m = teil(scan()["teile"][0])
    assert (m["breite"], m["hoehe"]) == pytest.approx((85, 54), abs=0.5)


def test_massstab_aus_geraetedatei(tmp_path, monkeypatch):
    monkeypatch.setenv("SCANNER_MASSSTAB", "")
    monkeypatch.setattr(bild, "GERAET_DATEI", tmp_path / "geraet.json")
    assert bild.faktoren() == (1.0, 1.0)
    bild.GERAET_DATEI.write_text(json.dumps({"massstab": [1.0106, 1.0064]}))
    assert bild.faktoren() == (1.0106, 1.0064)


def test_nichts_erkannt_dann_rahmen_von_hand(glas, ziel):
    glas(flaeche(255))
    assert scan()["gefunden"] == 0
    with pytest.raises(RuntimeError, match="keinen Rahmen"):
        ruf("bild_speichern", titel="x", ordner=str(ziel), format="jpg")
    e = [[0.2, 0.2], [0.6, 0.2], [0.6, 0.5], [0.2, 0.5]]
    assert ruf("bild_setzen", teile=[{"id": 1, "ecken": e}])["teile"][0]["ecken"] == e
    assert ruf("bild_stand")["teile"][0]["ecken"] == e              # überlebt einen Neustart
    assert ruf("bild_speichern", titel="x", ordner=str(ziel), format="jpg")["anzahl"] == 1


@pytest.mark.parametrize("e", [[[0.2, 0.2], [0.6, 0.5], [0.6, 0.2], [0.2, 0.5]], [[0.2, 0.2], [0.2, 0.5], [0.6, 0.5], [0.6, 0.2]],
                               [[0.2, 0.2], [0.201, 0.2], [0.201, 0.5], [0.2, 0.5]], [[0.2, 0.2], [0.6, 0.2], [0.6, 0.5]]])
def test_unmoeglicher_rahmen_wird_abgelehnt(glas, e):
    glas(flaeche())
    scan()
    with pytest.raises(RuntimeError, match="Rahmen"):
        ruf("bild_setzen", teile=[{"id": 1, "ecken": e}])


def test_fehlgeschlagener_scan_laesst_den_alten_stehen(glas):
    glas(karte(flaeche(), 90, 100, 0))
    alt = scan()["scan"]
    glas(None)
    with pytest.raises(RuntimeError):
        scan()
    assert ruf("bild_stand")["scan"] == alt
    glas(karte(flaeche(), 90, 100, 0))
    assert scan()["scan"] != alt and len(list(bild.Bildscan.wurzel().iterdir())) == 1


def test_dokument_bleibt_unberuehrt_und_sperre_gilt(glas):
    glas(karte(flaeche(), 90, 100, 0))
    scan()
    assert ruf("stand")["seiten"] == []
    with scanner_sperre(), pytest.raises(RuntimeError, match="anderer Scan"):
        scan()
    assert ruf("bild_verwerfen")["scan"] is None


@pytest.mark.parametrize("grund, farbe", [(255, (0, 230, 250)), (255, (250, 240, 150)), (255, (200, 190, 255)), (17, (120, 20, 20))],
                         ids=["gelb-auf-weiss", "hellblau-auf-weiss", "rosa-auf-weiss", "dunkelblau-auf-schwarz"])
def test_farbige_karte_ohne_helligkeitskontrast(glas, grund, farbe):
    glas(karte(flaeche(grund), 90, 100, -4, farbe=farbe))
    r = scan()
    assert r["gefunden"] == 1
    _, m = teil(r["teile"][0])
    assert (m["breite"], m["hoehe"]) == pytest.approx((85, 54), abs=0.5)


def test_schattenstrich_gehoert_nicht_zur_karte(glas):
    b = karte(flaeche(255), 90, 100, 0, farbe=(38, 240, 248))
    x, y = round((90 - 42.5) * PX), round((100 - 27) * PX)
    b[y - 3:y, x:x + round(85 * PX)] = (0, 40, 40)
    glas(b)
    t, m = teil(scan()["teile"][0])
    assert m["hoehe"] == pytest.approx(54 - 2 * bild.RAND_MM, abs=0.1)       # mit Strich wären es 0,25 mm mehr
    assert t[0, 100:-100].mean(0) == pytest.approx((38, 240, 248), abs=25)          # kein dunkler Rand im Ergebnis
