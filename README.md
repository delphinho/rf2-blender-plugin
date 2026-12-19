# rFactor 2 GMT / SCN / Material-JSON für Blender

Blender-Addon zum direkten **Import und Export** von rFactor-2-Streckendaten, ohne Umweg über 3DSimed:

- **GMT** (gMotor2-Meshes): Import und Export mit Normalen, 4 UV-Sets, Vertex-Farben, Tangenten und Kollisionstabelle.
- **SCN** (Szene): Import über SearchPath/Locations-Ordner. Der Export ist verlustfrei, nur Änderungen werden in den Originaltext eingetragen.
- **Material-JSON** (MaterialPath, rF2 Material Editor): Alle Felder lassen sich in Blender bearbeiten. Geschrieben wird im Format des Material Editors.

Getestet mit Blender 5.2 (ab 4.2 lauffähig). Das GMT-Format ist nicht offiziell dokumentiert und wurde per Reverse Engineering an echten Dateien ermittelt, Details in [`docs/FORMAT.md`](docs/FORMAT.md).

> ⚠️ Die Ausgabe wurde gegen Original-Dateien geprüft (byte-identische Round-Trips), aber **nicht in rFactor 2 selbst getestet**. Erste Exporte zuerst mit „Chosen Folder“ in einen eigenen Ordner schreiben und in ModDev bzw. im Material Editor prüfen.

## Installation

1. Zip bauen: `python tools/build.py` → `dist/rf2_gmt_importer-<version>.zip`. Alternativ eine fertige Zip aus den Releases nehmen.
2. In Blender: *Bearbeiten → Einstellungen → Add-ons → ⌄ → Install from Disk…* und die Zip auswählen.

## Benutzung

### Import
- *Datei → Importieren → rFactor 2 GMT (.gmt)*: einzelne oder mehrere GMTs, auch per Drag & Drop.
- *Datei → Importieren → rFactor 2 Scene (.scn)*: alle Instanzen einer SCN. Der Locations-Ordner (`ModDev\Locations`) wird automatisch erkannt oder im Dialog angegeben.
- Material-JSONs aus dem `MaterialPath` werden immer mitgelesen. „JSON Material Preview“ zeigt sie zusätzlich als Blender-Material an (Näherung).

### Bearbeiten
- **Material-Eigenschaften → rFactor 2 Material (JSON)**: Shader, Texturen pro Slot, UV-Kanal pro Map (`UV_A`–`UV_D`, `WorldPlanar`), UV-Scale, alle Parameter, Blend-Modi und Flags. Außerdem: Shader wechseln, Slots hinzufügen oder entfernen, JSON anlegen, laden oder zurücksetzen.
- **Objekt-Eigenschaften → rFactor 2 Instance (SCN)**: Instanz-Eigenschaften wie `CollTarget`, `HATTarget`, `LODOut`, `Render` usw.
- **Objekt → rFactor 2: Select Modified / Mark as Unchanged**.

### Export
*Datei → Exportieren → rFactor 2 (.gmt / .scn / .json)*. GMT, SCN und JSON sind einzeln wählbar.

| Option | Bedeutung |
|---|---|
| Write To | *Original Files* (mit `.bak`) oder *Chosen Folder* |
| Only Modified | aus = alles. An = nur Objekte, deren Geometrie, UVs oder Materialzuweisung sich geändert hat, umbenannte und neue Objekte sowie bearbeitete JSONs |
| Renamed Objects → Instance / GMT | Umbenennungen werden in SCN, `IncludeIns`-Verweise und GMT-Dateinamen übernommen |
| Remove Deleted Objects from SCN | Instanzen gelöschter Objekte entfernen (standardmäßig aus) |

Die Vergleichsbasis für „Only Modified“ ist in der .blend gespeichert. Sie entspricht dem Stand beim letzten Import bzw. beim letzten Export an den Originalort und gilt über Sitzungen hinweg. Änderungen an den Dateien außerhalb von Blender kennt sie nicht.

## Grenzen
- Höchstens **65.535 Vertices pro GMT** (16-Bit-Indizes im Format).
- **MAS-Archive** werden nicht gelesen, die GMTs müssen entpackt vorliegen.
- Die JSON-Vorschau in Blender ist eine Näherung der rF2-Shader.
- Shader-Vorlagen gibt es nur für Shader, die im Track oder in `shader_templates.json` vorkommen (L2DIFFUSET0, L2IBLROAD, L2IBLTERRAIN, L2IBLSTANDARD, L2IBLSTANDARDBLEND, L2DIGITALFLAGEMISSIVE). Die mitgelieferten Vorlagen enthalten die Struktur der Shader mit neutralen Standardwerten; Vorlagen aus dem MaterialPath des geladenen Tracks haben Vorrang.

## Prüfwerkzeuge
Ohne Blender lauffähig, `numpy` wird benötigt:

```
python tools/check_gmt_roundtrip.py  <Ordner mit .gmt>
python tools/check_json_roundtrip.py <Materials-Ordner>
python tools/check_scn_roundtrip.py  <Datei.scn>
```

Sie lesen die Dateien ein, schreiben sie im Speicher neu und vergleichen das Ergebnis mit dem Original.

## Aufbau
| Datei | Inhalt |
|---|---|
| `gmt_format.py` | GMT-Parser und -Writer, SCN-Reader |
| `rf2_export.py` | Blender → GMT, Fingerabdrücke, Export-Operator, SCN-Plan (Umbenennungen, Duplikate) |
| `rf2_scn.py` | verlustfreier SCN-Patcher |
| `rf2_matjson.py` | JSON-Speicherung, Editor-Panel, Shaderwechsel |
| `rf2_jsonfmt.py` | JSON-Writer im Format des rF2 Material Editors |
| `rf2_materials.py` | Vorschau-Nodes aus JSON |

## Lizenz
GPL-3.0-or-later (wie für Blender-Addons üblich), siehe [LICENSE](LICENSE).
