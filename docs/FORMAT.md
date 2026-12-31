# rFactor 2 file formats: GMT, SCN, Material JSON

This document describes the results of reverse engineering unencrypted rFactor 2 files. There is **no official specification**. Everything was checked against real track files: more than 100 GMTs from 3DSimEd and ModDev exports, their material JSONs and SCN files. For GMT this means a read/write round trip.

---

## 1. GMT (gMotor2 mesh)

General:
- Little endian.
- All header offsets are **relative to byte 4** (absolute = stored + 4).
- Coordinates: **left-handed, Y up** (Direct3D). Conversion to Blender: `(x, y, z)_GMT → (x, z, y)_Blender`. The mirroring leaves the triangle winding unchanged.
- UVs: `v_Blender = 1 − v_GMT`.
- Unit: metres.

### 1.1 Header (0x000–0x377)

| Offset | Type | Contents |
|---|---|---|
| 0x000 | u32 | material block offset (rel. +4) = index offset + 2·index count |
| 0x004 | u32 | format flags: `0x04000020`, skinned (animated) meshes `0x04004020` |
| 0x008 | 8× vec3 f32 | bounding box corners (unrounded). For y=min and y=max: (xmax,zmin), (xmax,zmax), (xmin,zmax), (xmin,zmin) |
| 0x068–0x0DF | – | zeros |
| 0x0E0 | f32 | radius = half the bbox diagonal |
| 0x0E4 | vec3 | bbox centre |
| 0x0F0 | vec3 | bbox centre (repeated) |
| 0x100 | f32 | LOD In (0 = always visible from close range) |
| 0x104 | f32 | default LODOut (matches the instance's `LODOut` in the SCN) |
| 0x114 | vec3 | pivot (GMT space). For moveable objects the vertices are relative to origin + pivot; 0 for static meshes |
| 0x120 | vec3 | origin (GMT space); 0 for static meshes |
| 0x13C | u32 | vertex count `nv` |
| 0x140 | u32 | vertex offset |
| 0x144 | u32 | index count `ni` (u16) |
| 0x148 | u32 | index offset |
| 0x14C | u32 | section count `ns` |
| 0x150 | u32 | section offset, always `0x374` |
| 0x154 | u32 | triangle count `nt` (= ni/3) |
| 0x158 | u32 | triangle table offset |
| 0x15C | u32 | plane count (= nt) |
| 0x160 | u32 | plane table offset |
| 0x164 | u32 | bone count (skinned meshes, otherwise 0) |
| 0x168 | u32 | bone table offset; equals the vertex offset when there are no bones |
| 0x17C | char[64] | object name |
| 0x1BC | 16 bytes | constant signature `c8cfd2d8ced8e6c3d6ded8bebbabc190` |

Block order, contiguous:
`sections (156·ns) → triangle table (32·nt) → planes (16·nt) → bone table (240·nb) → vertices (96·nv) → indices (2·ni) → bone palettes (skinned only) → u32 material count + material blocks`

**64-bit variant**: some exporters store the offsets of a 64-bit memory layout: section offset `0x3C8`, record sizes 224 (section), 40 (triangle) and 248 (bone), format flags without `0x20`. The blocks in the file still have the usual sizes and order, so all offsets (also those of the bone palettes) have to be rebuilt from the counts. The material block offset at 0x000 is correct. Name fields in the material blocks can contain leftover memory behind the terminating zero.

### 1.2 Section (156 bytes)
`u32 flags (0x20004080), nverts, 0, nindices, 0, 0, vstart, 0, istart, materialIndex`, then zeros.
Indices are **relative to `vstart`**. Typically one section per material.
Skinned meshes: u32 #23 = palette size, u32 #24 = palette offset (rel. +4). The palette is a list of u8 global bone numbers; the bone indices in the section's vertices index this palette.

### 1.3 Vertex (96 bytes)
| Offset | Contents |
|---|---|
| 0 | position f32×3 |
| 12 | normal f32×3 |
| 24 | colour u32 (D3DCOLOR, bytes BGRA) |
| 28 | u32 0, then 4× u8 bone index (into the section palette), 3× u8 weight, u8 influence count. Static meshes: `0 0 0 0 / 255 0 0 1`. The 4th weight is implied (255 − the other three) |
| 40 | tangent f32×3 |
| 52 | binormal f32×3 |
| 64 | 4 UV sets f32×2 |

**Tangent convention**, in GMT space with raw UVs, per triangle with `e1 = p1−p0`, `e2 = p2−p0`, `d1 = uv1−uv0`, `d2 = uv2−uv0`:
- `tan = normalize(e1·d2.v − e2·d1.v)`
- `bin = normalize(e1·d2.u − e2·d1.u)`
- i.e. without dividing by the UV determinant, so the sign does not flip for mirrored UVs. Holds for 96 % (tangent) and 92 % (binormal) of all corners examined.
- Vertices with the same position, normal and UV but opposite tangents occur (billboards) and must stay separate.
- Double sided cards are usually two triangles on the same three positions with opposite winding and normals. An importer that merges vertices by position must keep the two sides on separate vertices.

**Billboards** (material flag `BILLBOARD` = `Default`, `Pointy` or `Cylindrical`; `@Undef` = none): all corners of a picture lie on the same point. The fourth UV set (`UV_D`) is not a texture coordinate but the distance of the corner to that point in metres, raw as stored (undo `1 − v` after an import). From the compiled vertex shader, in GMT space:
- `t = normalize(camera − point)`, `right = normalize(t.z, 0, −t.x)`, `up = (0, 1, 0)`
- `corner = point + right · u + up · v`
- The bounding box, center and radius in the header hold the unfolded pictures: x and z ± `|u|`, y from the lowest to the highest `v` of each point.
- The lighting uses `t` as normal. `Pointy` bends it towards the edges of the picture (not shown by the add-on).


### 1.4 Triangle / collision table (32 bytes per triangle)
`u16 i0,i1,i2` (**absolute** vertex indices = vstart + rel) · `u16 axis` · `u32 sectionIndex` · `u32 triangleIndex (global)` · `vec3 centroid` · `f32 radius` (largest distance centroid → corner).
- `axis` = dominant axis of the plane normal: `2·argmax|n| + (n[axis] < 0)` → 0–5 = ±X, ±Y, ±Z.
- Consequence: **max. 65,535 vertices per GMT file**, not per section.

### 1.5 Plane table (16 bytes per triangle)
`vec3 n = normalize(cross(p2−p0, p1−p0))` (GMT space) · `f32 0`.

### 1.6 Material block (variable length)
| Rel. offset | Contents |
|---|---|
| 0x00 | material name char[64] |
| 0x40 | parameters (u32 `0x68900003`, colours/factors as f32) |
| 0x94 | shader name char[64] (may be empty), followed by 2 bytes and then a float at an odd address |
| 0x100 | u32 texture count |
| 0x104 | texture name char[64], then a u32 texture flag word (at 0x144), `i32 −1` and a stage block of variable length |

- Texture flag word: normally `0x18`. Bit `0x80` (value `0x98`) = **chroma key / alpha cutout**: pixels whose alpha is below the threshold are discarded. In the material JSON the same thing is the `CUBETF_CHROMAKEY` flag of the albedo texture.

- The length of the stage block is not fully decoded (observed: 440–480 bytes per material). The parser finds the start of the next material heuristically: valid name, valid or empty shader, texture count ≤ 16.
- Many exporters write only a fallback material **L2DIFFUSET0 with one texture** into the GMT. The actual material is defined in the JSON of the same name (section 3).
- The exporter keeps the original block unchanged. New materials use a standard L2DIFFUSET0 block (440 bytes) as a template, with only name and texture replaced.

### 1.7 Bone table (skinned meshes, 240 bytes per bone)
| Offset | Contents |
|---|---|
| 0x00 | u32 0 |
| 0x04 | u32 bone number |
| 0x08 | i32 parent (−1 in all known files; the hierarchy is in the ANM) |
| 0x0C | char[52] bone name (matches the ANM) |
| 0x40 | u32 1, then 4×4 f32 bind matrix bone → GMT space (D3D row vectors, translation in the last row) |
| 0x84 | u32 1, then the inverse bind matrix |
| 0xC8 | u32 2, 6× f32 0, 3× f32 scale (1) |

The bind pose is in the same space as the vertices (world space, or relative to origin + pivot for moveable objects). Moving a skinned object therefore means moving its vertices **and** its bind matrices; the animation files do not change.

### 1.8 Writer verification
Reading and writing gives byte-identical headers, sections, triangle tables (indices, axis, section and triangle number), vertices, indices and material blocks. The only differences come from floating-point rounding: plane normals ≤ 0.0002, sphere radii ≤ 0.004 mm. Check: `tools/check_gmt_roundtrip.py`.

---

## 1a. ANM (skeletal animation)
Little endian. Starts with a 16-byte version tag `c8 cf d2 d8 ce d8 e6 bd d7 d7 d8 be bb ab bf 90` (not the GMT signature; rF2 rejects other values with "Wrong ANM version").
| Offset | Contents |
|---|---|
| 0x00 | version tag (16 bytes) |
| 0x10 | char[64] animation name |
| 0x50 | u32 type (1 or 5 seen) · f32 frame rate (30) · f32 duration (s) · u32 (bone count; not always equal to the stored number) |
| 0x60 | bones until the end of the file |

Bone: `char[32] name · char[32] parent name ("SCENE ROOT" for the root) · u32 bone number · u32 key count`, then the keys, 44 bytes each: `f32 time · f32×3 translation · f32×3 (0) · f32×4 rotation quaternion (x, y, z, w)`.

Keys are **relative to the bind pose** stored in the GMT, expressed in the bone's own frame, and each key already contains the motion of the bone's parents (the hierarchy is only informative). With the bind matrix `M` and the key as a row-vector transform `D` (rotation from the quaternion, then translation), a vertex skinned to the bone moves by `v' = v · M⁻¹ · D · M`; with several influences the results are blended by weight. Joints stay connected under this rule on all stock files tested. Bones of the ANM that are not in the GMT (biped helpers, the mesh node) carry other values and are ignored.

One ANM can therefore drive many instances in different places; moving or copying an animated object never requires a change to its ANM.

In the SCN an instance references its animations with one line per animation: `AnimFile=NAME.ANM AutoStart=(seconds) PlaybackRate=(factor)`.

## 2. SCN

- Line-based keys whose value runs to the end of the line (paths with spaces): `SearchPath=`, `MaterialPath=`, `MASFile=`.
- **SearchPath and MaterialPath are relative to `ModDev\Locations`**, not to the SCN's folder.
- `Instance=NAME { MeshFile=x.gmt CollTarget=… HATTarget=… LODOut=(…) Render=False ShadowCaster=(Static, Solid) VisGroups=(…) AnimFile=… AutoStart=(…) … }`. Several keys are often on one line, values in brackets may contain spaces.
- `ReflectionMapper=…` and group blocks reference instance names via `IncludeIns=` / `TrackingIns=`.
- Nested blocks (e.g. `View=mainview { View=rearview { … } }`), `//` comments, CRLF line endings.
- The export only patches positions in the original text; an unchanged export is byte-identical (`tools/check_scn_roundtrip.py`).

## 3. Material JSON (MaterialPath)

- One file `<MATERIALNAME>.json` per material. According to Studio 397 it overrides all material settings in the GMT. Matching is by material name.
- Fields: `shader`, `srcBlend`/`dstBlend` (`CUBEAB_*`), `flags` (`CUBEMAT_*`), `sortOffset`, `refName`, `textures[]` (`Name` = slot, `Texture` = file name without extension, `StageType` `CUBETST_*`, `Flags` `CUBETF_*`, `inactive`, `runtime`, `hasDefault`, mip/aniso fields), `preprocessorFlags`, `parameters` (`StandardInfo`, `cbParameters` with `UV_Scale`, `Material_Adjust`, `Base_Material` and shader-specific groups).
- `preprocessorFlags`: `@Null` = on, `@Undef` = off. `…UV` = `UV_A`–`UV_D` or `WorldPlanar`. Also numbers (`ALBEDOMAPS: "4"`) and enums (`DECALBLEND: AddSub|Overlay`).
- Slot → UV flag and UV_Scale key follow a naming rule: `albedoRoughAMap → ALBEDOAUV / AlbedoA`, `aoSpecularMap → AOSPECUV / aoSpec`, `marbleDustMaskMap → MARBLEDUSTMASKUV / MarbleDust` …
- Terrain shaders store roughness in the alpha channel of the `*_Albr` textures. Normal maps are DirectX style.
- **rF2 Material Editor file format** (Jackson default): `"key" : value`, 2-space indent, CRLF, scalar arrays on one line `[ 1, 1, 1, 1 ]`, object arrays `[ {` … `}, {` … `} ]`, arrays add no indentation, no trailing newline, numbers like Java `Double.toString` (integers stay integers, `5.0E-4`). Check: `tools/check_json_roundtrip.py`.
- Known shaders: L2DIFFUSET0, L2IBLROAD, L2IBLTERRAIN, L2IBLSTANDARD, L2IBLSTANDARDBLEND, L2DIGITALFLAGEMISSIVE.

---

## 4. How the add-on stores data

| Where | Key | Contents |
|---|---|---|
| Object | `gmt_file`, `gmt_source`, `gmt_name`, `gmt_lod` | origin and header values of the GMT |
| Object | `gmt_hash` | fingerprint (world positions, topology, corner normals, UVs, material assignment) = baseline for "Only Modified" |
| Mesh | `rf2_billboard` (points), `rf2_bb_normal`, `rf2_bb_tangent`, `rf2_bb_binormal` (corners) | offsets for the display and the original frames of billboards for the export |
| Object | `rf2_vis_hidden`, `rf2_spectator` | hidden by the panel "rF2 Scene" / spectator |
| Scene | `rf2_skipped_spectators` | spectators left out by the import (JSON) |
| Object | `rf2_import_name`, `scn_instance`, `scn_*` | name at import (for renames), SCN instance and its properties |
| Material | `gmt_block` | original GMT material block (Base64) |
| Material | `rf2_json`, `rf2_json_orig`, `rf2_json_hash`, `rf2_json_file` | current JSON, original text, baseline, path |
| Material | `rf2` (PropertyGroup) | editor fields |
| Scene | `rf2_scn_text`, `rf2_scn_path`, `rf2_scn_crlf`, `rf2_locations_root`, `rf2_material_dirs`, `rf2_tex_dirs`, `rf2_imported_instances` | original SCN (text datablock) and paths |

Everything lives in the .blend file and persists across sessions. The baseline is updated on import and on every export to the original location, not on exports to another folder.

### Export rules (SCN)
- **Rename:** object name ≠ `rf2_import_name` → `Instance=` is renamed, as are all `IncludeIns` / `ExcludeIns` / `TrackingIns` references, and optionally `MeshFile` / the GMT file name.
- **Duplicates:** objects with the same `scn_instance`. The object with the unchanged name keeps the instance. Copies with their own mesh become new instances with their own GMT; copies sharing the mesh become new instances pointing to the same GMT.
- **New objects:** an `Instance` block is inserted after the last instance. Properties come from `scn_*`, otherwise `CollTarget=True HATTarget=False`.
- **Remove** (optional): only imported instances whose object is gone. References in groups are left alone.
