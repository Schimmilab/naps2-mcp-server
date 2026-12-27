import json
import threading

import pytest
from PIL import Image

from naps2_mcp import app_dienst as app
from naps2_mcp import geraet
from naps2_mcp.sperre import Belegt, scanner_sperre
from naps2_mcp.vorgang import Vorgang
from test_server import graustufen, welt  # noqa: F401


def ruf(op, **a):
    r = app.bearbeite(json.dumps({"id": 1, "op": op, **a}))
    if not r["ok"]:
        raise RuntimeError(r["fehler"])
    return r["daten"]


def scan(was, **a):
    return ruf("scannen", **{"was": was, "quelle": "einzug", "farbe": "farbe", "dpi": 300, **a})


@pytest.fixture
def ziel(tmp_path):
    p = tmp_path / "Ziel"
    p.mkdir()
    return p


def speichern(ziel, **a):
    return ruf("speichern", titel="Test Müller", ordner=str(ziel), **a)


def test_doppelseitig_zweiter_stapel_und_glas(welt, ziel):
    welt.setze([[10, 30, 50], [60, 40, 20], [70], [80], [90]])
    assert len(scan("vorn")["vorn"]) == 3
    r = scan("hinten")
    assert len(r["seiten"]) == 6 and not r["vorn"] and not r["hinten"]
    scan("vorn")
    scan("hinten")
    scan("einseitig", quelle="glas")
    s = speichern(ziel)
    assert graustufen(s["datei"]) == [10, 20, 30, 40, 50, 60, 70, 80, 90] and s["name"].endswith("-test-mueller.pdf")
    assert s["seiten"] == [] and app.Dokument.offen() is None


def test_ungleich_kein_pdf_und_nur_ein_durchlauf_neu(welt, ziel):
    welt.setze([[10, 30], [40], [40, 20]])
    scan("vorn")
    r = scan("hinten")
    assert (len(r["vorn"]), len(r["hinten"]), r["seiten"]) == (2, 1, [])
    with pytest.raises(RuntimeError):
        speichern(ziel)
    assert len(scan("hinten")["seiten"]) == 4
    assert graustufen(speichern(ziel)["datei"]) == [10, 20, 30, 40]


def test_ungleich_vorderseiten_wiederholen(welt, ziel):
    welt.setze([[10], [40, 20], [10, 30]])
    scan("vorn")
    scan("hinten")
    assert len(scan("vorn")["seiten"]) == 4
    assert graustufen(speichern(ziel)["datei"]) == [10, 20, 30, 40]


def test_ordnen_loeschen_rueckgaengig_ersetzen(welt, ziel):
    welt.setze([[10, 20, 30], [90]])
    s = scan("einseitig")["seiten"]
    assert len(ruf("ordnen", seiten=[s[2], s[0]])["seiten"]) == 2
    assert len(ruf("ordnen", seiten=[s[2], s[0], s[1]])["seiten"]) == 3        # gelöschte Seite kommt zurück
    scan("ersetzen", seite=s[0]["id"], quelle="glas")
    assert graustufen(speichern(ziel)["datei"]) == [30, 90, 20]


def test_ordnen_lehnt_fremdes_ab(welt):
    welt.setze([[10, 20], [30]])
    s = scan("einseitig")["seiten"]
    v = scan("vorn")["vorn"]
    for liste in ([s[0], s[0]], [{"id": "../x"}], [s[0], v[0]]):
        with pytest.raises(RuntimeError):
            ruf("ordnen", seiten=liste)
    assert ruf("stand")["seiten"] == s


def test_drehen_wirkt_im_pdf(welt, ziel):
    from pypdf import PdfReader
    welt.setze([[10]])
    s, = scan("einseitig")["seiten"]
    p = app.Dokument.offen().pfad(s["id"])
    im = Image.new("L", (100, 140), 200)
    im.paste(0, (0, 0, 30, 30))                                                # Marke oben links
    im.save(p)
    ruf("ordnen", seiten=[{**s, "dreh": 90}])
    b = PdfReader(speichern(ziel)["datei"]).pages[0].images[0].image.convert("L")
    assert b.size == (140, 100) and b.getpixel((130, 10)) < 60 and b.getpixel((10, 10)) > 150   # im Uhrzeigersinn: oben rechts


def test_fehler_verliert_nichts_und_leerer_start_bleibt_leer(welt, ziel):
    welt.setze([[10, 20], {"grau": [30], "meldung": "Paper jam"}, []])
    s = scan("einseitig")["seiten"]
    for _ in range(2):
        with pytest.raises(RuntimeError):
            scan("einseitig")
    assert ruf("stand")["seiten"] == s
    assert graustufen(speichern(ziel)["datei"]) == [10, 20]
    welt.setze([{"grau": [], "meldung": "x"}])
    with pytest.raises(RuntimeError):
        scan("einseitig")
    assert app.Dokument.offen() is None


def test_speicherfehler_behaelt_seiten_und_ueberschreibt_nie(welt, ziel):
    welt.setze([[10]], verliere_seite=False)
    scan("einseitig")
    with pytest.raises(RuntimeError, match="nicht"):
        ruf("speichern", titel="x", ordner=str(ziel / "weg"))
    assert len(ruf("stand")["seiten"]) == 1
    erste = speichern(ziel)["datei"]
    welt.setze([[50]])
    scan("einseitig")
    zweite = speichern(ziel)["datei"]
    assert erste != zweite and graustufen(erste) == [10] and graustufen(zweite) == [50]


def test_verlorene_pdf_seite_faellt_auf(welt, ziel):
    welt.setze([[10, 20]], verliere_seite=True)
    scan("einseitig")
    with pytest.raises(RuntimeError, match="statt"):
        speichern(ziel)
    assert not list(ziel.iterdir()) and len(ruf("stand")["seiten"]) == 2


def test_app_und_mcp_sehen_sich_nicht_aber_teilen_die_sperre(welt):
    welt.setze([[10]])
    scan("vorn")
    assert Vorgang.alle() == []
    with scanner_sperre():
        with pytest.raises(RuntimeError, match="anderer Scan"):
            scan("einseitig")
        fehler = []
        def zweiter():
            try:
                with scanner_sperre():
                    pass
            except Belegt:
                fehler.append(1)
        t = threading.Thread(target=zweiter)
        t.start()
        t.join()
        assert fehler


def test_sperre_gilt_zwischen_prozessen(welt):
    import subprocess, sys
    with scanner_sperre():
        r = subprocess.run([sys.executable, "-c", "from naps2_mcp.sperre import *\nwith scanner_sperre(): pass"], capture_output=True, text=True)
    assert "Belegt" in r.stderr
    assert subprocess.run([sys.executable, "-c", "from naps2_mcp.sperre import *\nwith scanner_sperre(): pass"]).returncode == 0


def test_kein_papier(welt, monkeypatch):
    monkeypatch.setattr(geraet, "status", lambda *a: {"zustand": "Idle", "einzug": "ScannerAdfEmpty", "papier_im_einzug": False})
    with pytest.raises(RuntimeError, match="Kein Papier"):
        scan("vorn")
    assert ruf("stand")["vorn"] == [] and app.Dokument.offen() is None


@pytest.mark.parametrize("a", [{"was": "x"}, {"quelle": "x"}, {"farbe": "x"}, {"dpi": 600}, {"was": "vorn", "quelle": "glas"}, {"was": "hinten"}])
def test_unsinn_wird_abgelehnt(welt, a):
    with pytest.raises(RuntimeError):
        scan(**{"was": "einseitig", **a})


def test_bild_ist_klein(welt):
    welt.setze([[10]])
    s, = scan("einseitig")["seiten"]
    assert ruf("bild", seite=s["id"], kante=200)["jpg"]
    with pytest.raises(RuntimeError):
        ruf("bild", seite="../../etc")
