"""Lokaler Dienst für die Scanner-App: eine JSON-Zeile rein (stdin), eine JSON-Zeile raus (stdout).

Anfrage: {"id": 1, "op": "stand"}   Antwort: {"id": 1, "ok": true, "daten": {...}}
Kein Netzwerk-Port, endet mit dem Fenster (stdin zu). Es gibt höchstens ein offenes Dokument; es liegt samt
Rohseiten auf der Platte und überlebt Absturz und Neustart. Gescannt wird nur bei op="scannen".
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import os
import subprocess
import sys
import threading
from datetime import date
from pathlib import Path

from PIL import Image
from pypdf import PdfReader

from naps2_mcp import bild, naps2, server
from naps2_mcp.sperre import scanner_sperre
from naps2_mcp.vorgang import Vorgang, VorgangFehler, arbeit, kurzname, sortieren, wirkt_leer

FARBEN = server.FARBEN
_ausgabe = threading.Lock()
_dok = threading.RLock()                     # Dokument lesen, ändern, schreiben als ein Schritt
_ziele_datei = Path.home() / ".config" / "naps2-mcp" / "ziele.json"


class Dokument(Vorgang):
    """vorgang.json: seiten = fertige Reihenfolge, stapel = Vorder-/Rückseiten, die noch nicht zusammenpassen."""

    @staticmethod
    def wurzel() -> Path:                    # eigener Unterordner: der MCP-Server sieht App-Dokumente nicht und umgekehrt
        p = arbeit() / "app"
        p.mkdir(exist_ok=True, mode=0o700)
        return p

    @classmethod
    def offen(cls) -> "Dokument | None":
        alle = sorted(cls.wurzel().glob("*/vorgang.json"))
        return cls(alle[-1].parent) if alle else None

    @classmethod
    def anlegen(cls) -> "Dokument":
        from datetime import datetime
        ordner = cls.wurzel() / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        ordner.mkdir(mode=0o700)
        d = {"seiten": [], "stapel": {}, "nr": 0, "datum": date.today().isoformat()}
        (ordner / "vorgang.json").write_text(json.dumps(d))
        return cls(ordner)

    def sichern(self) -> None:
        neu = self.ordner / "vorgang.neu"
        neu.write_text(json.dumps(self.daten, ensure_ascii=False))
        neu.replace(self.ordner / "vorgang.json")       # nie halb geschrieben

    def uebernehmen(self, durchlauf: Path, seite: str) -> None:
        self.neu = []
        for s in sorted(durchlauf.glob("seite-*.jpg")):
            self.daten["nr"] += 1
            ziel = self.ordner / f"s{self.daten['nr']:04}.jpg"
            s.rename(ziel)
            self.neu.append({"id": ziel.stem, "dreh": 0, "leer": wirkt_leer(ziel)})
        durchlauf.rmdir()

    def pfad(self, sid: str) -> Path:
        p = self.ordner / f"{sid}.jpg"
        if not sid.startswith("s") or not sid[1:].isdigit() or not p.is_file():
            raise ValueError("Diese Seite gibt es nicht.")
        return p

    def bekannt(self) -> dict:
        """Alle je gescannten Seiten, auch gelöschte: so geht Rückgängig."""
        return {p.stem: p for p in self.ordner.glob("s*.jpg")}


def _stand(d: Dokument | None, **mehr) -> dict:
    s = d.daten if d else {"seiten": [], "stapel": {}}
    return {"seiten": s["seiten"], "vorn": s["stapel"].get("vorn", []), "hinten": s["stapel"].get("hinten", []), **mehr}


def op_stand(_: dict) -> dict:
    with _dok:
        return _stand(Dokument.offen())


def op_geraet(_: dict) -> dict:
    return server._status() or {"zustand": None, "einzug": None, "papier_im_einzug": None}


def op_scannen(a: dict) -> dict:
    """was: 'einseitig' | 'vorn' | 'hinten' | 'ersetzen' (mit seite). Ein Fehler verliert keine früheren Seiten."""
    was, quelle = a.get("was"), a.get("quelle")
    if was not in ("einseitig", "vorn", "hinten", "ersetzen") or quelle not in ("einzug", "glas") or a.get("farbe") not in FARBEN:
        raise ValueError("Unbekannte Scan-Einstellung.")
    if was in ("vorn", "hinten") and quelle != "einzug":
        raise ValueError("Doppelseitig geht nur mit dem Einzug.")
    dpi = int(a.get("dpi") or 300)
    if dpi not in (150, 200, 300, 600) or (quelle == "einzug" and dpi > 300):
        raise ValueError("Diese Auflösung geht hier nicht.")
    with scanner_sperre():
        with _dok:
            d, frisch = Dokument.offen(), False
            if was == "hinten" and not (d and d.daten["stapel"].get("vorn")):
                raise VorgangFehler("Es fehlen noch die Vorderseiten.")
            if was == "ersetzen":
                if not d or not any(s["id"] == a.get("seite") for s in d.daten["seiten"]):
                    raise ValueError("Diese Seite gibt es nicht mehr.")
            if not d:
                d, frisch = Dokument.anlegen(), True
        lauf = Dokument(d.ordner)
        lauf.daten |= {"quelle": {"einzug": "feeder", "glas": "glass"}[quelle], "farbe": FARBEN[a["farbe"]], "dpi": dpi}
        try:
            server._durchlauf(lauf, was)
        except Exception:
            if frisch:
                d.in_papierkorb()
            raise
        with _dok:
            d = Dokument(d.ordner)                      # inzwischen Gedrehtes oder Gelöschtes behalten
            d.daten["nr"], neu, st = lauf.daten["nr"], lauf.neu, d.daten["stapel"]
            if was == "einseitig":
                d.daten["seiten"] += neu
            elif was == "ersetzen":
                i = next((i for i, s in enumerate(d.daten["seiten"]) if s["id"] == a["seite"]), None)
                stelle = slice(i, i + 1) if i is not None else slice(len(d.daten["seiten"]), None)
                d.daten["seiten"][stelle] = neu
            else:
                st[was] = neu
            if st.get("vorn") and st.get("hinten") and len(st["vorn"]) == len(st["hinten"]):
                d.daten["seiten"] += sortieren(st["vorn"], st["hinten"])
                d.daten["stapel"] = {}
            d.sichern()
            return _stand(d, gescannt=len(neu))


def op_ordnen(a: dict) -> dict:
    """Reihenfolge, Drehung und Auswahl der Seiten setzen. Fehlende Seiten gelten als gelöscht, die Dateien bleiben."""
    with _dok:
        d = Dokument.offen()
        if not d:
            raise ValueError("Es ist kein Dokument offen.")
        da, liste = d.bekannt(), a["seiten"]
        ids = [s["id"] for s in liste]
        gesperrt = {s["id"] for t in d.daten["stapel"].values() for s in t}
        if len(set(ids)) != len(ids) or not set(ids) <= da.keys() - gesperrt:
            raise ValueError("Die Seitenliste passt nicht zum Dokument.")
        d.daten["seiten"] = [{"id": s["id"], "dreh": int(s.get("dreh", 0)) % 360 // 90 * 90, "leer": bool(s.get("leer"))} for s in liste]
        d.sichern()
        return _stand(d)


def op_stapel_verwerfen(_: dict) -> dict:
    """Angefangene Vorder-/Rückseiten verwerfen, fertige Seiten bleiben."""
    with scanner_sperre(), _dok:
        d = Dokument.offen()
        if d:
            d.daten["stapel"] = {}
            d.sichern()
        return _stand(d)


def op_verwerfen(_: dict) -> dict:
    with scanner_sperre(), _dok:
        d = Dokument.offen()
        if d:
            d.in_papierkorb()
        return _stand(Dokument.offen())


def op_bild(a: dict) -> dict:
    with _dok:
        d = Dokument.offen()
        if not d:
            raise ValueError("Es ist kein Dokument offen.")
        p = d.pfad(str(a["seite"]))
    kante = min(2400, max(100, int(a.get("kante") or 400)))
    with Image.open(p) as im:
        im.draft("RGB", (kante, kante))
        im = im.convert("RGB")
        im.thumbnail((kante, kante))
        aus = io.BytesIO()
        im.save(aus, "JPEG", quality=82)
    return {"jpg": base64.b64encode(aus.getvalue()).decode()}


def dateiname(titel: str) -> str:
    return f"{date.today().isoformat()}-{kurzname(titel)}"


def op_name(a: dict) -> dict:
    return {"name": dateiname(str(a.get("titel") or "")) + bild.FORMATE.get(a.get("format"), ".pdf")}


def op_ziele(_: dict) -> dict:
    ziele = [{"name": "Scans", "pfad": os.environ.get("SCANNER_ABLAGE") or str(Path.home() / "Documents" / "Scans")}]
    if _ziele_datei.is_file():
        ziele = json.loads(_ziele_datei.read_text(encoding="utf-8"))
    return {"ziele": [{"name": z["name"], "pfad": z["pfad"], "da": Path(z["pfad"]).expanduser().is_dir()} for z in ziele]}


def op_ordner_waehlen(_: dict) -> dict:
    r = subprocess.run(["/usr/bin/osascript", "-e", "activate", "-e",
                        'POSIX path of (choose folder with prompt "Wohin soll das Dokument?")'], capture_output=True, text=True)
    return {"pfad": r.stdout.strip().rstrip("/") or None}


def _wohin(a: dict) -> tuple[str, Path]:
    titel, ziel = str(a.get("titel") or "").strip(), Path(str(a.get("ordner") or "")).expanduser()
    if not titel:
        raise ValueError("Bitte einen Namen eingeben.")
    if not ziel.is_absolute() or not ziel.is_dir():
        raise VorgangFehler(f"Den Ordner {ziel} gibt es gerade nicht. Ist das Laufwerk verbunden?")
    return titel, ziel


def op_bild_speichern(a: dict) -> dict:
    titel, ziel = _wohin(a)
    return bild.speichern(a, ziel, dateiname(titel))


def op_speichern(a: dict) -> dict:
    titel, ziel = _wohin(a)
    with scanner_sperre(), _dok:
        d = Dokument.offen()
        if not d or not d.daten["seiten"]:
            raise VorgangFehler("Es gibt noch keine Seiten.")
        if d.daten["stapel"]:
            raise VorgangFehler("Vorder- und Rückseiten passen noch nicht zusammen. Erst fertig scannen oder diesen Stapel verwerfen.")
        seiten = []
        for i, s in enumerate(d.daten["seiten"], 1):
            p = d.pfad(s["id"])
            if s["dreh"]:
                with Image.open(p) as im:
                    aufl = im.info.get("dpi", (300, 300))
                    dreh = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}[s["dreh"]]
                    p = d.ordner / f"gedreht-{i:04}.jpg"
                    im.transpose(dreh).save(p, "JPEG", quality=94, dpi=aufl)
            seiten.append(p)
        pdf = d.ordner / "ergebnis.pdf"
        pdf.unlink(missing_ok=True)
        naps2.pdf_bauen(seiten, pdf, (os.environ.get("SCANNER_OCR") or "deu") if a.get("ocr", True) else None)
        n = len(PdfReader(pdf).pages)
        if n != len(seiten):
            raise naps2.Naps2Fehler(f"Das PDF hat {n} statt {len(seiten)} Seiten und wurde nicht abgelegt. Die Seiten sind noch da.")
        datei = server._ablegen(pdf, ziel, dateiname(titel), ".pdf")
        antwort = {"datei": str(datei), "name": datei.name, "anzahl": n, "mb": round(datei.stat().st_size / 1e6, 1)}
        try:
            d.in_papierkorb()
        except OSError as e:                              # gespeichert ist gespeichert
            antwort["hinweis"] = f"Die Rohseiten ließen sich nicht wegräumen: {e}"
        return {**antwort, **_stand(Dokument.offen())}


OPS = {"stand": op_stand, "geraet": op_geraet, "scannen": op_scannen, "ordnen": op_ordnen, "bild": op_bild, "name": op_name,
       "stapel_verwerfen": op_stapel_verwerfen, "verwerfen": op_verwerfen, "ziele": op_ziele,
       "ordner_waehlen": op_ordner_waehlen, "speichern": op_speichern,
       "bild_stand": bild.op_stand, "bild_scannen": bild.op_scannen, "bild_setzen": bild.op_setzen, "bild_glas": bild.op_glas,
       "bild_teil": bild.op_teil, "bild_verwerfen": bild.op_verwerfen, "bild_speichern": op_bild_speichern}


def env_aus_claude(datei: Path) -> None:
    """SCANNER_*-Einstellungen aus der Claude-Code-Konfiguration, damit es nur eine Quelle gibt."""
    if any(k.startswith("SCANNER_") for k in os.environ) or not datei.is_file():
        return
    env = json.loads(datei.read_text(encoding="utf-8")).get("mcpServers", {}).get("scanner", {}).get("env", {})
    os.environ.update({k: str(v) for k, v in env.items() if k.startswith("SCANNER_")})


def bearbeite(zeile: str) -> dict:
    nr = None
    try:
        a = json.loads(zeile)
        nr = a.get("id")
        if a.get("op") not in OPS:
            raise ValueError(f"Unbekannte Aktion: {a.get('op')!r}")
        return {"id": nr, "ok": True, "daten": OPS[a["op"]](a)}
    except Exception as e:
        return {"id": nr, "ok": False, "fehler": str(e) or type(e).__name__}


def main() -> None:
    p = argparse.ArgumentParser(description="JSON-Zeilen-Dienst für die Scanner-App")
    p.add_argument("--claude-config", type=Path, default=Path.home() / ".claude.json")
    env_aus_claude(p.parse_args().claude_config)

    def antworte(zeile: str) -> None:
        aus = json.dumps(bearbeite(zeile), ensure_ascii=False)
        with _ausgabe:
            print(aus, flush=True)

    laufend = []
    for zeile in sys.stdin:
        if zeile.strip():
            t = threading.Thread(target=antworte, args=(zeile,))
            t.start()
            laufend = [x for x in laufend if x.is_alive()] + [t]
    for t in laufend:            # Fenster zu: laufenden Scan zu Ende bringen, die Seiten bleiben im offenen Dokument
        t.join()


if __name__ == "__main__":
    main()
