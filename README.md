# rFactor 2 GMT / SCN / Material JSON for Blender

![Two formula cars in front of a grandstand, imported with the add-on and rendered in Blender](docs/images/hero_corner.jpg)

Blender add-on to **import and export** rFactor 2 tracks and cars directly, without going through 3DSimEd:

- **GMT** (gMotor2 meshes): import and export with normals, 4 UV sets, vertex colours, tangents and collision table.
- **SCN** (scene): import via SearchPath / Locations folder. Lossless export: only changes are patched into the original text.
- **Material JSON** (MaterialPath, rF2 Material Editor): every field can be edited in Blender. Files are written in Material Editor format.
- **AIW and CAM**: driving paths, track width, cut corridors and TV cameras are shown, edited and written back.
- **Billboards and spectators** turn towards the camera like in the game. Session, circuit detail and viewing distance decide what is shown.
- **Road details map (RDT)**: rubber and dust generated from the track, or tuned per material.
- **Cars** (VEH, GEN): import with livery, export with new parts and new liveries.

| | |
|---|---|
| ![Wireframe on the left, finished materials on the right](docs/images/import_split.jpg)<br>**From mesh to material**: imported GMTs and the preview of their material JSONs | ![Coloured driving lines on a track](docs/images/aiw_lines.jpg)<br>**AIW**: driving paths and cut corridor, editable in the 3D View |
| ![The same road without and with rubber](docs/images/road_details.jpg)<br>**Road details**: the same road without and with rubber | ![The same scene in the morning, at noon and in the evening](docs/images/time_of_day.jpg)<br>**Sky and sun** at 8:18, 13:00 and 17:30 |

![Blender with an imported track, two cars and the add-on's sidebar](docs/images/ui_window.jpg)

*Track and cars in the 3D View, with the panel rF2 Scene in the sidebar.*

<sub>Renders: track and cars imported with version 1.5.1, rendered in Blender with Cycles. Screenshots of the interface were taken in an older Blender, so Blender's own menu entries can differ from yours. Track: Springfield Hills Motorpark. Car: Skip Barber from the rFactor 2 developer files by Studio 397.</sub>

📖 **How to edit and export AIW, CAM, RDT, materials, SCN, animations and cars: [docs/EDITING.md](docs/EDITING.md)**, with pictures of all panels

Tested with Blender 5.2 (works from 4.2). The GMT format is not officially documented; it was reverse engineered from real files, see [`docs/FORMAT.md`](docs/FORMAT.md).

> ✅ Exported files have been tested successfully in rFactor 2 and verified against original files (byte-identical round trips). Exports to the original files keep a `.bak` copy of every overwritten file.

## Installation

1. Download the zip from the [Releases](../../releases), or build it yourself: `python tools/build.py` → `dist/rf2_gmt_importer-<version>.zip`.
2. In Blender: *Edit → Preferences → Add-ons → ⌄ → Install from Disk…* and select the zip.

## Usage

### Import

![File, Import with the rFactor 2 entries](docs/images/ui_import_menu.jpg)

- *File → Import → rFactor 2 GMT (.gmt)*: one or more GMTs, drag & drop works too.
- *File → Import → rFactor 2 Scene (.scn)*: all instances of an SCN. The Locations folder (`ModDev\Locations`) is detected automatically or can be set in the dialog.
- Material JSONs from the `MaterialPath` are always read. "JSON Material Preview" (on by default) also shows them as Blender materials (approximation, including BC5 normal maps whose blue channel is reconstructed, and `AlbedoTint`).
- **Road and kerbs (L2IBLROAD, L2IBLCURB)**: the preview shows the whole dry surface with all maps of the shader. Not shown: RealRoad rubber and marbles, water, ambient occlusion.
- **Terrain (L2IBLTERRAIN)**: the preview blends all albedo and normal maps like the shader does, with splatter map, splatter overlay, mix map, pattern map and vertex colours. Changing `MixMapBias`, `PatternStrength`, UV scales and so on in the material panel shows the result at once. Not shown: light shining through (translucency), the darkening of sky light by the splatter alpha, and blending modes that are switched on by `SPLATTERPATTERNUNIQUE` or `PATTERNALBEDOBLENDS`.
- **Merge Vertices** (on by default): vertices with the same position become one Blender vertex, so the mesh is connected and easy to edit. Normals, UVs and colours stay per corner, and the two sides of double sided cards stay separate. Turn it off to get exactly the vertices stored in the GMT.
- The JSON preview is made of ordinary nodes, so it is also used by Eevee and Cycles renders. The box *Preview (all materials)* in the material panel switches the **Road Details** (rubber and dust of the `roadDetailsMap`) and **Night Lights** (materials with `EMISSIVEMODE` Night) and sets the brightness of glowing materials. **Preview Frame** chooses the picture of an animated texture, e.g. red or green for a pit light. These settings never change the JSON.
- **Cars**: *File → Import → rFactor 2 Vehicle (.veh / .gen)*, or drop the file into the 3D View. A VEH brings the livery and its material JSON. Options: detail level, viewing distance (LOD), GenString, cockpit view meshes, collision and shadow meshes, place at the 3D cursor, create sky and sun. The car's GMTs and textures must lie in folders (as in ModDev); MAS archives are not opened. Move the car with its empty. It is not part of the track: GMT and SCN exports of the track skip it.
- **Material editor**: 3D View sidebar (N) → tab *rF2 Materials*, with a panel for the track and one for cars. Choose a material in the list (or with *Material of Active Object*); the page below is laid out like rFactor 2's own Material Editor and every change is visible at once. *Save To /ModDev* writes the JSON to its source, for cars next to the VEH under the livery's name; the previous file is kept as `.bak`.
- **Road details (RDT) in one place**: 3D View sidebar (N) → tab *rFactor 2*. All materials with a `roadDetailsMap` are listed with dust strength and colour, rubber colour, pattern scale and the RealRoad switches; changes show up in the preview at once. The buttons next to a material select its objects, copy its values to all others or remove the map. Road and kerb materials without the map are listed below and can be switched on. Export the JSONs to use the changes in rF2.
- **rF2 Scene** (sidebar tab *rFactor 2*): shows or hides all non-render objects, the AIW lines, the cameras, billboards and spectators with one click each. *Session* (Race, Practice), *Detail* (Full to Low) and *Distance* choose which objects are shown, by their VisGroups and LODIn / LODOut. Hidden objects are exported as well.
- **Load Spectators** (SCN import, on by default): when it is off, spectators are left out but stay in the SCN. The panel *rF2 Scene* can load them later.
- **Sky and Sun** (panel *rF2 Scene*, also a checkbox in the SCN import): creates sky and sun light for the chosen time. Place, date and start time are read from the GDB file. *North* turns the path of the sun, because the north direction of a track is often not stated in its files. The sky is a clear one without clouds and not the sky of rF2.
- **AIW** (sidebar tab *rFactor 2* → *rF2 AIW*): *Load AIW of Track* reads the file next to the SCN. The pencil next to a line opens it for editing, G moves points, O adds proportional editing. *Show Cut Track* shows the legal width at every waypoint like the ModDev AIW editor, or as coloured areas (white and blue legal, red cut). *Apply Moved Points* puts corridors and paths back onto the cross lines of their waypoints. *Set Values* and *Corridor from Road Meshes* change widths for selected points or the whole track. Points can be moved, but not added or deleted. After larger changes the AI should learn its paths again in the game.
- **Cameras** (*rF2 Cameras (CAM)*): activation zones are points with a radius (G move, E add, X delete). *Zones along the Track* places them along the AIW. TrackingCams are shown looking at the middle of their zones. The first `Fov` value is used as the vertical angle of the Blender camera.
- **RDT Generator**: needs the AIW. Choose what defines the road width, dust and rubber, then *Generate RDT* writes a DDS (DXT5, mipmaps) and enters it in the materials. Copy the file to a MAPs folder of the track and export the JSONs.
- **Alpha Cutout**: materials with the chroma key flag get their albedo alpha as a cutout mask in the preview.
- Moveable objects (pivot/origin in the GMT header) are placed at their position; the object's location is written back as the pivot on export. LOD In is kept.
- **Several SCNs in one scene**: import a track, then import a second SCN (e.g. marshals or other props) with "Add to Current SCN". On export its objects are written into the track's SCN as new instances, with their `AnimFile=` lines, and its SearchPath/MaterialPath entries are added after the track's own. Unchanged objects keep their GMT; a moved one gets a new GMT name that exists in no search folder.
- **Animated (skinned) meshes** such as flags, marshals and crowds: bone weights become vertex groups, the bone table is kept. Move, rotate or copy the object and export: the bind pose moves with it, so the existing ANM files keep working. All `AnimFile=` lines of an instance are kept, also for copies.
- **Skeleton + Animations** (on by default): animated meshes get an armature (bone hierarchy taken from their ANM), and the ANM files of their SCN instance are loaded as Actions. Press Space to play. Object Properties → *rFactor 2 Animation* lists the animations with a play button each and loads further ANM files. The export always writes the bind pose, whatever frame is shown.
- **Own animations**: *New Animation* copies the animation shown (or starts from the bind pose); pose the bones, insert keyframes, then *Export ANM* writes an rF2 ANM (30 keys per second of scene time) and adds `AnimFile=` to the object's instance, written on the next SCN export. Header and helper bones of the original ANM are kept.
- *File → Import → Assetto Corsa Model for rFactor 2 (.kn5)*: meshes, embedded textures and materials (as L2IBLSTANDARD JSONs, with blending or alpha cutout). Textures (`MAPs`) and animations (`ANIMs`) are written to a folder `rf2_<name>` next to the KN5, or to the folder chosen in the dialog; copy them to your track. Coordinates are kept, so an object ends up in the same place as in the original track.
  - Animations are found through the track's `extension/ext_config.ini` (Custom Shaders Patch): an animated node with everything below it becomes one skinned mesh, each moving part a bone, resampled to 30 keys per second.
  - Rotors that AC turns with the wind get a fixed speed (*Rotor Speed*).

### Editing
- **Material Properties → rFactor 2 Material (JSON)**: shader, textures per slot, UV channel per map (`UV_A`–`UV_D`, `WorldPlanar`), UV scale, all parameters, blend modes and flags. Also: switch shader, add/remove slots, create/load/revert JSON.
  - Slots are labelled from a built-in table per shader (L2IBLSTANDARD, L2IBLSTANDARDBLEND, L2IBLROAD, L2IBLCURB, L2IBLTERRAIN and the older single-texture shaders). Adding a slot offers the slots the shader knows; assigning or removing a texture sets the matching map flag (`NORMALMAP`, `AOSPECMAP`, … and the terrain `ALBEDOMAPS`/`NORMALMAPS` counts). A removed slot is kept as an inactive stub, like the Material Editor does.
  - **Alpha Cutout** toggle: sets `CUBETF_CHROMAKEY` in the JSON and the chroma key bit in the GMT material, and marks the objects using the material as modified.
- **Object Properties → rFactor 2 Instance (SCN)**: instance properties such as `CollTarget`, `HATTarget`, `LODOut`, `Render` etc.
- **Object → rFactor 2: Select Modified / Mark as Unchanged**.

### Export
![File, Export with the rFactor 2 entries](docs/images/ui_export_menu.jpg)

*File → Export → rFactor 2 (.gmt / .scn / .json)*. GMT, SCN and JSON can be selected individually.

| Option | Meaning |
|---|---|
| Write To | *Original Files* (with `.bak`) or *Chosen Folder* |
| Only Modified | off = everything. On = only objects whose geometry, UVs or material assignment changed, renamed and new objects, and edited JSONs |
| Renamed Objects → Instance / GMT | renames are applied to the SCN, `IncludeIns` references and GMT file names |
| Remove Deleted Objects from SCN | remove instances of deleted objects (off by default) |

The baseline for "Only Modified" is stored in the .blend file. It is the state at the last import or the last export to the original location, and it persists across sessions. It does not know about changes made to the files outside Blender.

**Cars** have their own export: *File → Export → rFactor 2 Vehicle*, also in the sidebar panel *rF2 Vehicle*. It writes the changed GMTs, edited material JSONs and the GEN. By default into a chosen folder with the car's subfolders, so that it can be copied over the car.
- New meshes: select them and press *Add Selected to Car*. They get an instance of their own that is fixed to the car, or choose an existing one (parts of `LFTIRE` turn with the wheel). LOD distance, shadow and reflection are set in the same panel.
- Renamed parts get a GMT of the new name and the GEN is adjusted, except for names that contain a GenString token. *Remove Deleted Parts* comments their lines out.
- *As New Livery* writes a new VEH with file name, number, driver, team and description, and copies textures and JSON of the livery under the new name. Livery textures painted in Blender are saved as DDS (DXT5).

Material JSONs are only written for materials that have one (imported from the MaterialPath or created in the panel). An unchanged JSON is never rewritten in place.

## Limitations
- KN5 import: encrypted files, skinned KN5 meshes, path animations (`MOVE_ALONG`), wind vanes, shader-animated cloth, sounds and lights are not converted. Only import content you have the rights to use.
- ANM export writes translation and rotation per bone; bone scale is not part of the format. Only the bones of the GMT can be animated.
- Do not enable another add-on that also registers rFactor 2 material properties at the same time.
- Max. **65,535 vertices per GMT** (16-bit indices in the format).
- **MAS archives** are not read; GMTs must be unpacked.
- The JSON preview in Blender is an approximation of the rF2 shaders.
- Shader templates exist only for shaders found in the loaded track or in `shader_templates.json` (L2DIFFUSET0, L2IBLCARBODY, L2IBLROAD, L2IBLCURB, L2IBLTERRAIN, L2IBLSTANDARD, L2IBLSTANDARDBLEND, L2DIGITALFLAGEMISSIVE, L2DASHBOARD, L2HIGHLUMSUN, L2MULTIGRASS, L2TRACKSIDELIVETVMONITOR). The bundled templates contain the shader structure with neutral default values; templates from the loaded track's MaterialPath take precedence.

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
| `ac_kn5.py`, `ac_convert.py`, `ac_import.py` | KN5/KSANIM readers, conversion to bones and ANM keys, import operator |
| `rf2_vehicle.py` | VEH and GEN parser, livery textures and JSONs |
| `rf2_vehexport.py` | export of cars: GEN, VEH, livery |
| `rf2_editor.py` | sidebar panels of the material editor |
| `rf2_editor_schema.json` | flags, parameters, ranges and defaults per shader |
| `rf2_materials.py`, `rf2_surface.py` | preview nodes from JSON; formulas for blended maps, water and foliage |
| `rf2_billboard.py` | pictures that turn towards the camera |
| `rf2_visibility.py` | session, detail, viewing distance and shadows as in the game |
| `rf2_aiw.py`, `rf2_cam.py`, `rf2_lines.py` | AIW, cameras, display of their lines and zones |
| `rf2_sky.py` | sky and sun |
| `rf2_rdtgen.py`, `rf2_dds.py` | RDT generator, DXT5 writer |
| `rf2_rdt.py` | panel for all materials with a road details map |

## License
GPL-3.0-or-later (as usual for Blender add-ons), see [LICENSE](LICENSE).
