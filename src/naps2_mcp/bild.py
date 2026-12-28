"""Bild / Karte: Teile vom Flachbett einzeln, gerade und in echter Größe speichern.

Ein offener Scan liegt unter <arbeit>/app-bild/<id>/ und überlebt Absturz und Neustart. Ecken sind Anteile (0 bis 1)
der Scanfläche, im Uhrzeigersinn ab oben links des Teils.
"""
from __future__ import annotations

import base64
import json
import os
import threading
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from naps2_mcp import server
from naps2_mcp.sperre import scanner_sperre
from naps2_mcp.vorgang import Vorgang, VorgangFehler, arbeit
from naps2_mcp.zuschnitt import ausschneiden, entzerren, finde_teile, massstab

GERAET_DATEI = Path.home() / ".config" / "naps2-mcp" / "geraet.json"
FORMATE = {"jpg": ".jpg", "png": ".png", "pdf": ".pdf"}
RAND_MM = 0.1            # Saum der Umrisskante, wird nach innen abgeschnitten
ECKE_MM = 6.0            # so groß darf eine abgerundete Ecke höchstens sein
_bild = threading.RLock()


class Bildscan(Vorgang):
    @staticmethod
    def wurzel() -> Path:
        p = arbeit() / "app-bild"
        p.mkdir(exist_ok=True, mode=0o700)
        return p

    @classmethod
    def offen(cls) -> "Bildscan | None":
        alle = sorted(cls.wurzel().glob("*/vorgang.json"))
        return cls(alle[-1].parent) if alle else None

    @classmethod
    def anlegen(cls, **daten) -> "Bildscan":
        from datetime import datetime
        ordner = cls.wurzel() / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        ordner.mkdir(mode=0o700)
        (ordner / "vorgang.json").write_text(json.dumps({"teile": [], "nr": 0, **daten}))
        return cls(ordner)

    def sichern(self) -> None:
        neu = self.ordner / "vorgang.neu"
        neu.write_text(json.dumps(self.daten))
        neu.replace(self.ordner / "vorgang.json")

    def uebernehmen(self, durchlauf: Path, seite: str) -> None:
        next(iter(sorted(durchlauf.glob("seite-*.jpg")))).rename(self.ordner / "roh.jpg")

    @property
    def glas(self) -> Path:
        return self.ordner / "glas.png"


def faktoren() -> tuple[float, float]:
    """Maßstab des Geräts: SCANNER_MASSSTAB oder geraet.json {"massstab": [quer, längs]}."""
    if not os.environ.get("SCANNER_MASSSTAB") and GERAET_DATEI.is_file():
        quer, laengs = json.loads(GERAET_DATEI.read_text(encoding="utf-8"))["massstab"]
        os.environ["SCANNER_MASSSTAB"] = f"{quer},{laengs}"
    return massstab()


@lru_cache(maxsize=1)
def _laden(pfad: str, _stand: int) -> np.ndarray:
    b = cv2.imread(pfad, cv2.IMREAD_COLOR)
    if b is None:
        raise VorgangFehler("Der Scan lässt sich nicht mehr lesen. Bitte neu scannen.")
    return b


def _glas(d: Bildscan) -> np.ndarray:
    return _laden(str(d.glas), d.glas.stat().st_mtime_ns)


def _aufrecht(e: np.ndarray) -> np.ndarray:
    """Beginnt bei der Kante, die am ehesten waagerecht nach rechts läuft: So liegt das Teil wie auf dem Glas."""
    k = np.roll(e, -1, 0) - e
    return np.roll(e, -int(np.argmax(k[:, 0] / np.linalg.norm(k, axis=1))), 0)


def _ecken_px(ecken, form) -> np.ndarray:
    h, b = form[:2]
    e = np.asarray(ecken, float)
    if e.shape != (4, 2) or not np.isfinite(e).all():
        raise ValueError("Ein Rahmen braucht vier Ecken.")
    e = np.clip(e, 0, 1) * (b, h)
    f = e.astype(np.float32)
    if not cv2.isContourConvex(f) or cv2.contourArea(f, oriented=True) <= 0 or min(np.linalg.norm(np.roll(e, -1, 0) - e, axis=1)) < 20:
        raise ValueError("Der Rahmen ist verdreht oder zu klein.")
    return e


def runde_ecken_fuellen(teil: np.ndarray, mit_rand: np.ndarray, rand: int, dpi: int) -> np.ndarray:
    """Dunkler Hintergrund in abgerundeten Ecken wird weiß. Reicht das Dunkle weiter ins Teil, gehört es zum Motiv."""
    g = max(8, round(ECKE_MM * dpi / 25.4))
    h, b = teil.shape[:2]
    if min(h, b) < 3 * g:
        return teil
    aus, r = teil.copy(), max(1, round(0.15 * dpi / 25.4))
    kern = np.ones((2 * r + 1,) * 2, np.uint8)
    for unten in (False, True):
        for rechts in (False, True):
            sicht = (slice(None, None, -1 if unten else 1), slice(None, None, -1 if rechts else 1))
            grund = np.median(mit_rand[sicht][:rand, :g].reshape(-1, 3), 0)
            if grund.mean() > 100:
                continue
            ecke = aus[sicht][:g, :g]                       # Sicht: Änderungen landen im Bild
            m = (np.abs(ecke.astype(int) - grund).max(2) < 60).astype(np.uint8)
            m = cv2.morphologyEx(np.pad(m, r, mode="edge"), cv2.MORPH_OPEN, kern)[r:-r, r:-r]
            marken = cv2.connectedComponents(m)[1]
            if not marken[0, 0]:
                continue
            fleck = (marken == marken[0, 0]).astype(np.uint8)
            if fleck[-1].any() or fleck[:, -1].any() or fleck.mean() > 0.26:
                continue
            # Schmale Ausläufer und Mischfarben der Rundung: im Umkreis von ~1 mm alles, was näher am Dunkel als am Papier liegt
            papier = np.median(ecke[fleck == 0], 0)
            nah = cv2.dilate(fleck, np.ones((12 * r + 1,) * 2, np.uint8)) > 0
            dunkel = np.abs(ecke - grund).max(2) < 0.75 * np.abs(papier - grund).max()
            ecke[(cv2.dilate((nah & dunkel).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0) | (fleck > 0)] = 255
    return aus


def _teil(d: Bildscan, t: dict) -> np.ndarray:
    glas, dpi = _glas(d), d.daten["dpi"]
    e = _ecken_px(t["ecken"], glas.shape)
    aussen = max(2, round(1.0 * dpi / 25.4))
    teil = runde_ecken_fuellen(ausschneiden(glas, e, RAND_MM * dpi / 25.4), ausschneiden(glas, e, -aussen), aussen, dpi)
    dreh = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}.get(int(t.get("dreh", 0)) % 360)
    return teil if dreh is None else cv2.rotate(teil, dreh)


def _jpg(bild: np.ndarray, kante: int) -> str:
    s = min(1.0, min(2400, max(100, kante)) / max(bild.shape[:2]))
    klein = cv2.resize(bild, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else bild
    return base64.b64encode(cv2.imencode(".jpg", klein, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes()).decode()


def _stand(d: Bildscan | None, **mehr) -> dict:
    if not d:
        return {"scan": None, "teile": [], **mehr}
    return {"scan": d.id, "breite": d.daten["breite"], "hoehe": d.daten["hoehe"], "teile": d.daten["teile"], **mehr}


def _offen() -> Bildscan:
    d = Bildscan.offen()
    if not d:
        raise VorgangFehler("Es ist kein Bild offen.")
    return d


def op_stand(_: dict) -> dict:
    with _bild:
        return _stand(Bildscan.offen())


def op_scannen(a: dict) -> dict:
    """Scannt das Glas und ersetzt den offenen Scan erst, wenn der neue da ist."""
    dpi = int(a.get("dpi") or 300)
    if dpi not in (300, 600) or a.get("farbe") not in server.FARBEN:
        raise ValueError("Unbekannte Scan-Einstellung.")
    f = faktoren()
    with scanner_sperre():
        alt = Bildscan.offen()
        d = Bildscan.anlegen(quelle="glass", farbe=server.FARBEN[a["farbe"]], grau=a["farbe"] == "grau", dpi=dpi, breite=0, hoehe=0)
        try:
            server._durchlauf(d, "glas")
            roh = cv2.imread(str(d.ordner / "roh.jpg"), cv2.IMREAD_COLOR)
            if roh is None:
                raise VorgangFehler("Der Scan kam unlesbar an. Bitte noch einmal scannen.")
            glas = entzerren(roh, f)
            cv2.imwrite(str(d.glas), glas, [cv2.IMWRITE_PNG_COMPRESSION, 1])
            h, b = glas.shape[:2]
            d.daten |= {"breite": round(b * 25.4 / dpi, 1), "hoehe": round(h * 25.4 / dpi, 1)}
            for t in finde_teile(glas, dpi):
                d.daten["nr"] += 1
                ecken = np.clip(_aufrecht(t.ecken) / (b, h), 0, 1)
                d.daten["teile"].append({"id": d.daten["nr"], "ecken": ecken.round(6).tolist(), "dreh": 0})
            with _bild:
                d.sichern()
        except Exception:
            d.in_papierkorb()
            raise
        if alt:
            alt.in_papierkorb()
        return _stand(d, gefunden=len(d.daten["teile"]))


def op_setzen(a: dict) -> dict:
    """Rahmen, Drehung und Auswahl der Teile übernehmen."""
    with _bild:
        d = _offen()
        form, teile = _glas(d).shape, []
        for t in a["teile"]:
            e = _ecken_px(t["ecken"], form) / (form[1], form[0])
            teile.append({"id": int(t["id"]), "ecken": e.round(6).tolist(), "dreh": int(t.get("dreh", 0)) % 360 // 90 * 90})
        if len({t["id"] for t in teile}) != len(teile):
            raise ValueError("Ein Teil ist doppelt.")
        d.daten["teile"] = teile
        d.sichern()
        return _stand(d)


def op_glas(a: dict) -> dict:
    with _bild:
        return {"jpg": _jpg(_glas(_offen()), int(a.get("kante") or 1600))}


def op_teil(a: dict) -> dict:
    with _bild:
        d = _offen()
        b = _teil(d, a)
        mm = 25.4 / d.daten["dpi"]
        return {"jpg": _jpg(b, int(a.get("kante") or 600)), "breite": round(b.shape[1] * mm, 1), "hoehe": round(b.shape[0] * mm, 1)}


def op_verwerfen(_: dict) -> dict:
    with scanner_sperre(), _bild:
        d = Bildscan.offen()
        if d:
            d.in_papierkorb()
        return _stand(Bildscan.offen())


def speichern(a: dict, ziel: Path, name: str) -> dict:
    """JPG und PNG: eine Datei je Teil. PDF: eine Datei, je Teil eine Seite in echter Größe."""
    endung = FORMATE.get(a.get("format"))
    if not endung:
        raise ValueError("Unbekanntes Format.")
    with scanner_sperre(), _bild:
        d = _offen()
        if not d.daten["teile"]:
            raise VorgangFehler("Es gibt noch keinen Rahmen.")
        dpi, bilder = d.daten["dpi"], []
        for t in d.daten["teile"]:
            im = Image.fromarray(cv2.cvtColor(_teil(d, t), cv2.COLOR_BGR2RGB))
            bilder.append(im.convert("L") if d.daten["grau"] else im)
        fertig = []                                       # erst alles bauen, dann ablegen
        if endung == ".pdf":
            p = d.ordner / "ergebnis.pdf"
            bilder[0].save(p, "PDF", save_all=True, append_images=bilder[1:], resolution=dpi, quality=95)
            fertig.append(p)
        else:
            for i, im in enumerate(bilder, 1):
                p = d.ordner / f"ergebnis-{i}{endung}"
                im.save(p, dpi=(dpi, dpi), **({"quality": 95, "subsampling": 0} if endung == ".jpg" else {}))
                fertig.append(p)
        dateien = [server._ablegen(p, ziel, name, endung) for p in fertig]
        antwort = {"datei": str(dateien[0]), "name": dateien[0].name, "dateien": [p.name for p in dateien], "anzahl": len(bilder),
                   "mb": round(sum(p.stat().st_size for p in dateien) / 1e6, 1)}
        try:
            d.in_papierkorb()
        except OSError as e:
            antwort["hinweis"] = f"Der Rohscan ließ sich nicht wegräumen: {e}"
        return {**antwort, **_stand(Bildscan.offen())}
