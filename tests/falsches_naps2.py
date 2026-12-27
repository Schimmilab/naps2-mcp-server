"""Nachgestelltes NAPS2: Verhalten wie am echten Programm beobachtet (Fehler auf stdout, Exit-Code 0).

plan.json: {"scans": [{"grau": [10, 20], "meldung": ""}, …], "ocr_fehlt": false, "verliere_seite": false}
Jede Seite ist ein einfarbiges Bild, der Grauwert ist ihre Kennung.
"""
import json
import os
import sys
from pathlib import Path

from PIL import Image

plan_datei = Path(os.environ["FALSCH_PLAN"])
plan = json.loads(plan_datei.read_text())
a = sys.argv[1:]
with open(plan_datei.with_name("aufrufe.jsonl"), "a") as f:
    f.write(json.dumps(a) + "\n")


def wert(name):
    return a[a.index(name) + 1]


assert a[0] == "console"
if "-i" in a:
    if plan.get("ocr_fehlt") and "--ocrlang" in a:
        print('The OCR language "deu" is not installed. Run "NAPS2.Console --install ocr-deu" to install it.')
        sys.exit(0)
    bilder = [Image.open(p).convert("L") for p in wert("-i").split(";")]
    if plan.get("verliere_seite"):
        bilder = bilder[:-1]
    bilder[0].save(wert("-o"), "PDF", save_all=True, append_images=bilder[1:])
elif "--listdevices" in a:
    print("Testscanner (192.0.2.1)")
else:
    scan = plan["scans"].pop(0)
    plan_datei.write_text(json.dumps(plan))
    for i, g in enumerate(scan["grau"], 1):
        Image.new("L", (100, 140), g).save(wert("-o").replace("$(nnn)", f"{i:03}"))
    if scan.get("meldung"):
        print(scan["meldung"])
    if not scan["grau"]:
        print("No scanned pages to export.")
