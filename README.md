# rFactor 2 GMT / SCN / Material JSON for Blender

Blender add-on to **import and export** rFactor 2 track data directly, without going through 3DSimEd:

- **GMT** (gMotor2 meshes): import and export with normals, 4 UV sets, vertex colours, tangents and collision table.
- **SCN** (scene): import via SearchPath / Locations folder. Lossless export: only changes are patched into the original text.
- **Material JSON** (MaterialPath, rF2 Material Editor): every field can be edited in Blender. Files are written in Material Editor format.

Tested with Blender 5.2 (works from 4.2). The GMT format is not officially documented; it was reverse engineered from real files, see [`docs/FORMAT.md`](docs/FORMAT.md).

> ⚠️ Output has been verified against original files (byte-identical round trips), but **not tested in rFactor 2 itself**. Do your first exports with "Chosen Folder" into a separate folder and check them in ModDev / the Material Editor.

## Installation

1. Download the zip from the [Releases](../../releases), or build it yourself: `python tools/build.py` → `dist/rf2_gmt_importer-<version>.zip`.
2. In Blender: *Edit → Preferences → Add-ons → ⌄ → Install from Disk…* and select the zip.

## Usage

### Import
- *File → Import → rFactor 2 GMT (.gmt)*: one or more GMTs, drag & drop works too.
- *File → Import → rFactor 2 Scene (.scn)*: all instances of an SCN. The Locations folder (`ModDev\Locations`) is detected automatically or can be set in the dialog.
- Material JSONs from the `MaterialPath` are always read. "JSON Material Preview" additionally shows them as Blender materials (approximation).

### Editing
- **Material Properties → rFactor 2 Material (JSON)**: shader, textures per slot, UV channel per map (`UV_A`–`UV_D`, `WorldPlanar`), UV scale, all parameters, blend modes and flags. Also: switch shader, add/remove slots, create/load/revert JSON.
- **Object Properties → rFactor 2 Instance (SCN)**: instance properties such as `CollTarget`, `HATTarget`, `LODOut`, `Render` etc.
- **Object → rFactor 2: Select Modified / Mark as Unchanged**.

### Export
*File → Export → rFactor 2 (.gmt / .scn / .json)*. GMT, SCN and JSON can be selected individually.

| Option | Meaning |
|---|---|
| Write To | *Original Files* (with `.bak`) or *Chosen Folder* |
| Only Modified | off = everything. On = only objects whose geometry, UVs or material assignment changed, renamed and new objects, and edited JSONs |
| Renamed Objects → Instance / GMT | renames are applied to the SCN, `IncludeIns` references and GMT file names |
| Remove Deleted Objects from SCN | remove instances of deleted objects (off by default) |

The baseline for "Only Modified" is stored in the .blend file. It is the state at the last import or the last export to the original location, and it persists across sessions. It does not know about changes made to the files outside Blender.

Material JSONs are only written for materials that have one (imported from the MaterialPath or created in the panel). An unchanged JSON is never rewritten in place.

## Limitations
- Max. **65,535 vertices per GMT** (16-bit indices in the format).
- **MAS archives** are not read; GMTs must be unpacked.
- The JSON preview in Blender is an approximation of the rF2 shaders.
- Shader templates exist only for shaders found in the loaded track or in `shader_templates.json` (L2DIFFUSET0, L2IBLROAD, L2IBLTERRAIN, L2IBLSTANDARD, L2IBLSTANDARDBLEND, L2DIGITALFLAGEMISSIVE). The bundled templates contain the shader structure with neutral default values; templates from the loaded track's MaterialPath take precedence.

## Verification tools
Run without Blender, `numpy` required:

```
python tools/check_gmt_roundtrip.py  <folder with .gmt>
python tools/check_json_roundtrip.py <Materials folder>
python tools/check_scn_roundtrip.py  <file.scn>
```

They read the files, rewrite them in memory and compare the result with the original.

## Layout
| File | Contents |
|---|---|
| `gmt_format.py` | GMT parser and writer, SCN reader |
| `rf2_export.py` | Blender → GMT, fingerprints, export operator, SCN plan (renames, duplicates) |
| `rf2_scn.py` | lossless SCN patcher |
| `rf2_matjson.py` | JSON storage, editor panel, shader switching |
| `rf2_jsonfmt.py` | JSON writer in rF2 Material Editor format |
| `rf2_materials.py` | preview nodes from JSON |

## License
GPL-3.0-or-later (as usual for Blender add-ons), see [LICENSE](LICENSE).
