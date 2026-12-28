# naps2-mcp-server

MCP-Server, der über [NAPS2](https://www.naps2.com/) scannt und das Ergebnis als durchsuchbares PDF ablegt.

Der eigentliche Zweck: **doppelseitige Dokumente mit einem Einzug, der nur eine Seite kann.** Erst alle Vorderseiten, Stapel wenden, dann alle Rückseiten. Der Server prüft die Seitenzahl, sortiert und baut das PDF.

Nicht mit dem NAPS2-Projekt verbunden. NAPS2 wird nur als installiertes Programm aufgerufen und ist nicht enthalten.

## Voraussetzungen

- NAPS2 (macOS: `brew install --cask naps2`)
- Sprachpaket für die Texterkennung, einmalig: `/Applications/NAPS2.app/Contents/MacOS/NAPS2 console --install ocr-deu`
- [uv](https://docs.astral.sh/uv/)

Getestet auf macOS mit NAPS2 8.6.1 und einem HP Color LaserJet Pro MFP 3302 über eSCL. Windows und Linux sind vorgesehen, aber ungetestet.

## Einrichten

```bash
claude mcp add scanner --scope user \
  -e SCANNER_GERAET="HP Color LaserJet" \
  -e SCANNER_ADRESSE="mein-scanner.local" \
  -- uv run --directory /pfad/zu/naps2-mcp-server naps2-mcp
```

| Variable | Bedeutung |
|---|---|
| `SCANNER_GERAET` | Name des Scanners, wie NAPS2 ihn zeigt, ein Teil genügt. Pflicht zum Scannen |
| `SCANNER_ADRESSE` | Hostname oder IP für die Statusabfrage per eSCL. Ohne sie wird das Papier nicht geprüft |
| `SCANNER_ABLAGE` | Zielordner, Standard `~/Documents/Scans` |
| `SCANNER_WEITERE_ORDNER` | Weitere erlaubte Zielordner, getrennt wie in `PATH`. Ohne sie wird nur in die Ablage und ihre Unterordner gespeichert |
| `SCANNER_OCR` | Sprache der Texterkennung, Standard `deu` |
| `SCANNER_MASSSTAB` | Maßstabsfehler des Flachbetts für Bild / Karte als `quer,längs`, z. B. `1.01,1.005`; ohne Angabe `~/.config/naps2-mcp/geraet.json` mit `{"massstab": [1.01, 1.005]}`, sonst 1 |
| `SCANNER_TREIBER` | NAPS2-Treiber: `escl` (Standard), `apple`, `sane`, `wia`, `twain` |
| `SCANNER_NAPS2` | Pfad zu NAPS2, falls es nicht gefunden wird |
| `SCANNER_ARBEIT` | Arbeitsordner für offene Vorgänge, Standard `~/.cache/naps2-mcp` |

## Werkzeuge

| Werkzeug | Was |
|---|---|
| `scanner_status` | bereit, Papier im Einzug, offene Vorgänge |
| `scan_einfach` | einseitig vom Einzug oder Glas, als PDF oder JPG |
| `scan_vorderseiten` | Schritt 1 eines doppelseitigen Dokuments |
| `scan_rueckseiten` | Schritt 2: prüfen, sortieren, PDF ablegen |
| `scan_abschliessen` | nur PDF und Ablage nachholen, ohne neu zu scannen |
| `scan_verwerfen` | Vorgang abbrechen, Rohseiten in den Papierkorb |

## Was der Server absichert

- **Ungleiche Seitenzahl:** kein PDF. Der falsche Durchlauf lässt sich einzeln wiederholen.
- **Abgebrochener Scan:** NAPS2 endet dabei mit Exit-Code 0. Der Server wertet deshalb Ausgabe, Dateien und den Einzug danach aus.
- **PDF oder Ablage scheitert:** Die gescannten Seiten bleiben erhalten.
- **Vorhandene Dateien** werden nie überschrieben, der Name bekommt eine Nummer.
- **Zielordner:** nur die Ablage, ihre Unterordner und ausdrücklich freigegebene Ordner.
- **Vertraulichkeit:** Zurück kommen Pfad und Seitenzahl, keine Seitenbilder und kein Text.

Verworfene Rohseiten landen im Papierkorb oder unter `verworfen` im Arbeitsordner und werden nicht automatisch gelöscht.

Nicht erkennbar ist, ob der Stapel wirklich gewendet wurde und ob in beiden Durchläufen gleich viele Blätter doppelt eingezogen wurden. Deshalb nennt der Server die Seitenzahl zum Nachzählen.

## Entwickeln

```bash
uv sync && uv run pytest
```

Die Tests laufen ohne Scanner und ohne NAPS2.
