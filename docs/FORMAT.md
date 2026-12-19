# rFactor 2 Dateiformate: GMT, SCN, Material-JSON

Diese Dokumentation beschreibt, was beim Reverse Engineering von unverschlüsselten rFactor-2-Dateien herausgekommen ist. Es gibt **keine offizielle Spezifikation**. Alle Angaben wurden an realen Strecken-Dateien geprüft: über 100 GMTs aus 3DSimed- und ModDev-Exporten, deren Material-JSONs und SCN-Dateien. Für das GMT-Format gilt das als Lese- und Schreib-Round-Trip.

---

## 1. GMT (gMotor2-Mesh)

Allgemein:
- Little Endian.
- Alle Offsets im Header zählen **ab Byte 4** (absolut = gespeichert + 4).
- Koordinaten: **linkshändig, Y oben** (Direct3D). Umrechnung nach Blender: `(x, y, z)_GMT → (x, z, y)_Blender`. Die Spiegelung lässt die Dreiecks-Winding unverändert.
- UVs: `v_Blender = 1 − v_GMT`.
- Einheit: Meter.

### 1.1 Header (0x000–0x377)

| Offset | Typ | Inhalt |
|---|---|---|
| 0x000 | u32 | Offset Materialblock (rel. +4) = Index-Offset + 2·Indexanzahl |
| 0x004 | u32 | Format-Flags, immer `0x04000020` |
| 0x008 | 8× vec3 f32 | Bounding-Box-Ecken (unverändert). Für y=min und y=max jeweils (xmax,zmin), (xmax,zmax), (xmin,zmax), (xmin,zmin) |
| 0x068–0x0DF | – | Nullen |
| 0x0E0 | f32 | Radius = halbe BBox-Diagonale |
| 0x0E4 | vec3 | BBox-Mittelpunkt |
| 0x0F0 | vec3 | BBox-Mittelpunkt (Wiederholung) |
| 0x104 | f32 | Standard-LODOut (entspricht `LODOut` der Instanz in der SCN) |
| 0x13C | u32 | Vertex-Anzahl `nv` |
| 0x140 | u32 | Vertex-Offset |
| 0x144 | u32 | Index-Anzahl `ni` (u16) |
| 0x148 | u32 | Index-Offset |
| 0x14C | u32 | Sektions-Anzahl `ns` |
| 0x150 | u32 | Sektions-Offset, immer `0x374` |
| 0x154 | u32 | Dreiecksanzahl `nt` (= ni/3) |
| 0x158 | u32 | Offset Dreieckstabelle |
| 0x15C | u32 | Ebenenanzahl (= nt) |
| 0x160 | u32 | Offset Ebenentabelle |
| 0x164 | u32 | 0 |
| 0x168 | u32 | Vertex-Offset (Wiederholung) |
| 0x17C | char[64] | Objektname |
| 0x1BC | 16 Byte | konstante Signatur `c8cfd2d8ced8e6c3d6ded8bebbabc190` |

Reihenfolge der Blöcke, lückenlos hintereinander:
`Sektionen (156·ns) → Dreieckstabelle (32·nt) → Ebenen (16·nt) → Vertices (96·nv) → Indizes (2·ni) → u32 Materialanzahl + Materialblöcke`

### 1.2 Sektion (156 Byte)
`u32 flags (0x20004080), nverts, 0, nindices, 0, 0, vstart, 0, istart, materialIndex`, danach Nullen.
Die Indizes zählen **relativ zu `vstart`**. Typischerweise gibt es eine Sektion pro Material.

### 1.3 Vertex (96 Byte)
| Offset | Inhalt |
|---|---|
| 0 | Position f32×3 |
| 12 | Normale f32×3 |
| 24 | Farbe u32 (D3DCOLOR, Bytes BGRA) |
| 28 | 12 Byte, unbenutzt (0) |
| 40 | Tangente f32×3 |
| 52 | Binormale f32×3 |
| 64 | 4 UV-Sets f32×2 |

**Tangenten-Konvention**, im GMT-Raum mit rohen UVs, pro Dreieck mit `e1 = p1−p0`, `e2 = p2−p0`, `d1 = uv1−uv0`, `d2 = uv2−uv0`:
- `tan = normalize(e1·d2.v − e2·d1.v)`
- `bin = normalize(e1·d2.u − e2·d1.u)`
- also ohne Division durch die UV-Determinante, das Vorzeichen dreht sich bei gespiegelten UVs nicht. Gilt für 96 % (Tangente) bzw. 92 % (Binormale) aller untersuchten Ecken.
- Vertices mit gleicher Position, Normale und UV, aber entgegengesetzter Tangente kommen vor (Billboards) und müssen getrennt bleiben.

### 1.4 Dreieckstabelle / Kollision (32 Byte pro Dreieck)
`u16 i0,i1,i2` (**absolute** Vertex-Indizes = vstart + rel) · `u16 axis` · `u32 sectionIndex` · `u32 triangleIndex (global)` · `vec3 Schwerpunkt` · `f32 Radius` (größter Abstand Schwerpunkt → Ecke).
- `axis` = dominante Achse der Ebenennormale: `2·argmax|n| + (n[axis] < 0)` → 0–5 = ±X, ±Y, ±Z.
- Folge: **maximal 65.535 Vertices pro GMT-Datei**, nicht pro Sektion.

### 1.5 Ebenentabelle (16 Byte pro Dreieck)
`vec3 n = normalize(cross(p2−p0, p1−p0))` (GMT-Raum) · `f32 0`.

### 1.6 Materialblock (variable Länge)
| rel. Offset | Inhalt |
|---|---|
| 0x00 | Materialname char[64] |
| 0x40 | Parameter (u32 `0x68900003`, Farben/Faktoren als f32) |
| 0x94 | Shadername char[64] (kann leer sein). Danach 2 Byte, anschließend ein Float auf ungerader Adresse |
| 0x100 | u32 Texturanzahl |
| 0x104 | Texturname char[64], danach `u32 0x18`, `i32 −1` und ein Stage-Block variabler Länge |

- Die Länge des Stage-Blocks ist nicht vollständig entschlüsselt (beobachtet: 440–480 Byte pro Material). Der Parser findet den Anfang des nächsten Materials heuristisch: Name gültig, Shader gültig oder leer, Texturanzahl ≤ 16.
- Viele Exporter schreiben ins GMT nur ein Fallback-Material **L2DIFFUSET0 mit einer Textur**. Das eigentliche Material steht in der JSON mit gleichem Namen (Abschnitt 3).
- Der Exporter übernimmt den Original-Block unverändert. Für neue Materialien dient ein Standard-L2DIFFUSET0-Block (440 Byte) als Vorlage, darin werden nur Name und Textur ersetzt.

### 1.7 Verifikation des Writers
Lesen und Schreiben ergibt byte-identische Header, Sektionen, Dreieckstabellen (Indizes, Achse, Sektions- und Dreiecksnummer), Vertices, Indizes und Materialblöcke. Abweichungen entstehen nur durch Gleitkomma-Rundung: Ebenennormalen ≤ 0,0002, Kugelradien ≤ 0,004 mm. Prüfung: `tools/check_gmt_roundtrip.py`.

---

## 2. SCN

- Zeilenbasierte Schlüssel, deren Wert bis zum Zeilenende reicht (Pfade mit Leerzeichen): `SearchPath=`, `MaterialPath=`, `MASFile=`.
- **SearchPath und MaterialPath beziehen sich auf `ModDev\Locations`**, nicht auf den Ordner der SCN.
- `Instance=NAME { MeshFile=x.gmt CollTarget=… HATTarget=… LODOut=(…) Render=False ShadowCaster=(Static, Solid) VisGroups=(…) AnimFile=… AutoStart=(…) … }`. Mehrere Schlüssel stehen oft auf einer Zeile, Werte in Klammern können Leerzeichen enthalten.
- `ReflectionMapper=…` und Gruppenblöcke verweisen mit `IncludeIns=`/`TrackingIns=` auf Instanznamen.
- Verschachtelte Blöcke (z. B. `View=mainview { View=rearview { … } }`), `//`-Kommentare, CRLF-Zeilenenden.
- Der Export patcht nur Positionen im Originaltext. Ein unveränderter Export ist byte-identisch (`tools/check_scn_roundtrip.py`).

## 3. Material-JSON (MaterialPath)

- Eine Datei `<MATERIALNAME>.json` pro Material. Laut Studio 397 überschreibt sie alle Material-Einstellungen im GMT. Die Zuordnung läuft über den Materialnamen.
- Felder: `shader`, `srcBlend`/`dstBlend` (`CUBEAB_*`), `flags` (`CUBEMAT_*`), `sortOffset`, `refName`, `textures[]` (`Name` = Slot, `Texture` = Dateiname ohne Endung, `StageType` `CUBETST_*`, `Flags` `CUBETF_*`, `inactive`, `runtime`, `hasDefault`, Mip-/Aniso-Felder), `preprocessorFlags`, `parameters` (`StandardInfo`, `cbParameters` mit `UV_Scale`, `Material_Adjust`, `Base_Material` und shaderspezifischen Gruppen).
- `preprocessorFlags`: `@Null` = aktiv, `@Undef` = aus. `…UV` = `UV_A`–`UV_D` oder `WorldPlanar`. Daneben Zahlen (`ALBEDOMAPS: "4"`) und Enums (`DECALBLEND: AddSub|Overlay`).
- Zuordnung Slot → UV-Flag und UV_Scale-Schlüssel über die Namensregel: `albedoRoughAMap → ALBEDOAUV / AlbedoA`, `aoSpecularMap → AOSPECUV / aoSpec`, `marbleDustMaskMap → MARBLEDUSTMASKUV / MarbleDust` …
- Bei Terrain-Shadern liegt die Rauheit im Alpha-Kanal der `*_Albr`-Texturen. Normal-Maps sind im DirectX-Format.
- **Dateiformat des rF2 Material Editors** (Jackson-Standard): `"key" : value`, 2 Leerzeichen Einrückung, CRLF, Skalar-Arrays in einer Zeile `[ 1, 1, 1, 1 ]`, Objekt-Arrays `[ {` … `}, {` … `} ]`, keine Einrückung durch Arrays, kein abschließender Zeilenumbruch, Zahlen wie Java `Double.toString` (Ganzzahlen bleiben Ganzzahlen, `5.0E-4`). Prüfung: `tools/check_json_roundtrip.py`.
- Bekannte Shader: L2DIFFUSET0, L2IBLROAD, L2IBLTERRAIN, L2IBLSTANDARD, L2IBLSTANDARDBLEND, L2DIGITALFLAGEMISSIVE.

---

## 4. Wie das Addon Daten speichert

| Wo | Schlüssel | Inhalt |
|---|---|---|
| Objekt | `gmt_file`, `gmt_source`, `gmt_name`, `gmt_lod` | Herkunft und Header-Werte der GMT |
| Objekt | `gmt_hash` | Fingerabdruck (Weltpositionen, Topologie, Corner-Normals, UVs, Materialzuweisung) = Vergleichsbasis für „Only Modified“ |
| Objekt | `rf2_import_name`, `scn_instance`, `scn_*` | Name beim Import (für Umbenennungen), SCN-Instanz und deren Eigenschaften |
| Material | `gmt_block` | Original-GMT-Materialblock (Base64) |
| Material | `rf2_json`, `rf2_json_orig`, `rf2_json_hash`, `rf2_json_file` | aktuelle JSON, Originaltext, Vergleichsbasis, Pfad |
| Material | `rf2` (PropertyGroup) | Editor-Felder |
| Szene | `rf2_scn_text`, `rf2_scn_path`, `rf2_scn_crlf`, `rf2_locations_root`, `rf2_material_dirs`, `rf2_tex_dirs`, `rf2_imported_instances` | SCN-Original (Text-Datenblock) und Pfade |

Alles liegt in der .blend und gilt über Sitzungen hinweg. Die Vergleichsbasis wird beim Import und bei jedem Export an den Originalort aktualisiert, nicht bei Exporten in einen anderen Ordner.

### Export-Regeln (SCN)
- **Umbenennen:** Objektname ≠ `rf2_import_name` → `Instance=` wird umbenannt, ebenso alle `IncludeIns`/`ExcludeIns`/`TrackingIns`-Verweise und optional `MeshFile` bzw. der GMT-Dateiname.
- **Duplikate:** Objekte mit derselben `scn_instance`. Das Objekt mit unverändertem Namen behält die Instanz. Kopien mit eigenem Mesh werden zu neuen Instanzen mit eigener GMT, Kopien mit geteiltem Mesh zu neuen Instanzen, die auf dieselbe GMT zeigen.
- **Neue Objekte:** Ein `Instance`-Block wird hinter der letzten Instanz eingefügt. Eigenschaften kommen aus `scn_*`, sonst gilt `CollTarget=True HATTarget=False`.
- **Entfernen** (optional): nur importierte Instanzen, deren Objekt fehlt. Verweise in Gruppen bleiben stehen.
