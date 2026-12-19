# Changelog

## 1.4.0 – 2026-12-19
- Import: "Merge Vertices" (on by default) welds vertices by position; double sided cards keep separate sides, normals stay per corner
- Alpha cutout: chroma key flag read from GMT and JSON, preview mask, toggle in the material panel that updates JSON and GMT
- Moveable objects: LOD In, pivot and origin from the GMT header are imported and written on export
- Preview: BC5 normal maps get their Z channel reconstructed; roughness from albedo alpha where the shader packs it there
- Shader knowledge: slot table for L2IBLSTANDARD, L2IBLSTANDARDBLEND, L2IBLROAD, L2IBLCURB, L2IBLTERRAIN; map flags follow texture assignment; removed slots become stubs; `_DEFTEX` defaults are not reported as missing
- New neutral L2IBLCURB template

## 1.3.0 – 2026-12-19
- Material JSON: lossless storage, editor panel for all fields, shader switching, texture slots, JSON export in rF2 Material Editor format
- SCN export: lossless patch of the original text (properties, renames incl. IncludeIns, duplicates, new instances, optional removal)
- Export dialog: GMT / SCN / JSON individually selectable; "Only Modified" off by default
- Object panel "rFactor 2 Instance (SCN)"

## 1.2.0 – 2026-12-16
- GMT export (byte-identical writer), fingerprints for "only modified objects", tangent convention

## 1.1.0 – 2026-12-16
- SCN SearchPath / Locations folder, optional JSON material preview

## 1.0.0 – 2026-12-16
- GMT and SCN import
