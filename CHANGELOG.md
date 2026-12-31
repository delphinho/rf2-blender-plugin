# Changelog

## 1.5.1 – 2026-12-31
- Fix: the bounding box and radius in the GMT header left out the size of billboards after an export, so rF2 could stop drawing spectators and forest too early at the edge of the screen. Export the GMTs again that were written with 1.5.0
- No more warning about missing `FXRenderTarget` textures: the game draws the picture of video walls itself
- `tools/check_gmt_roundtrip.py` compares the bounding box as well, names what differs and reads GMTs with 64-bit offsets

## 1.5.0 – 2026-12-31
- New: billboards (material flag `BILLBOARD`, e.g. spectators, distant forest). They were empty after the import, because all corners of a picture lie on one point. The mesh keeps these points; a Geometry Nodes modifier unfolds the pictures and turns them towards the active camera with the formula of the vertex shader. Exports write the original points, UVs, normals and tangents
- New: "Load Spectators" in the SCN import (on by default). Spectators that are left out stay in the SCN, and the panel "rF2 Scene" can load them later. Switches "Spectators" and "Billboards" show and hide them
- New in the panel "rF2 Scene": Session (Race, Practice, Both) and Detail (Full to Low) evaluate the VisGroups; Distance shows the best models, the models for the active camera (LODIn, LODOut) or all. After an import, far models that have a nearer one and stand-ins for Low are hidden. Hidden objects are exported as before
- Shadows as in the SCN: objects with `ShadowObject` cast a shadow but are not seen in renders, objects without `ShadowCaster` cast none
- JSON preview: foliage is lit with its stored normal from both sides like in the game; before, many leaves were black in Cycles
- JSON preview: L2IBLSTANDARDBLEND shows its second maps. `ALBEDOFUNCTION` (Overlay, Multiply, MultiplySquare, Add, Subtract, Switch), `NORMALFUNCTION`, `ROUGHNESSFUNCTION` and `BLENDMASK` with the formulas of the compiled shader, checked with random values
- JSON preview: metal/rough and AO/specular maps of the standard shaders, with the sliders of `Material_Adjust`. L2IBLWATER mixes both wave maps with the noise map and the water depth
- New: import Assetto Corsa models (`.kn5`) with embedded textures and materials. Nodes animated in the track's `extension/ext_config.ini` (KSANIM animations, wind-driven rotors, scrolled rotor discs) become skinned rF2 meshes with an armature and an ANM file; everything else becomes ordinary meshes
- GMT export: animated meshes can carry a box of their whole motion (`rf2_anim_bounds`), so objects that travel far from the bind pose are not culled
- JSON preview: `AlbedoTint` is applied to the albedo with the shader's formula (colour x tint squared; colour or single number) and follows edits in the material panel. New button "All" next to "Update Preview" rebuilds the previews of all materials
- JSON preview: road details map on L2IBLROAD and L2IBLCURB materials - static groove (rubber) and dust with the shader's formula, groove map, dust mask and colours from the JSON. RealRoad rubber, marbles and water are not shown
- New: AIW files. Import shows waypoints, the three driving paths, road width, cut corridors and collision lines as editable lines; points are moved with the normal Blender tools, or widths are set by numbers or measured from the visible road meshes. Export changes only the edited values, everything else in the file stays as it is. Headings, cross lines and lap distances around moved waypoints are recalculated
- "Show Cut Track" in the AIW panel as in the ModDev AIW editor: one line per waypoint from cut edge to cut edge, or coloured areas (white and blue legal, red cut). The cut corridor lines are only needed for editing and are hidden after loading
- New: CAM files. TrackingCams and StaticCams become Blender cameras with their activation zones; move, add, copy, delete, edit all entries, look through and render them (one, selected or all). Unknown entries, comments and ambient sounds are kept
- New: import cars from VEH or GEN files. The GEN is read like in the game (detail level, LOD distance, GenString, nested instances); the livery brings its textures (body, region map, helmet, windows, extras) and its material JSON, completed by the `MaterialOverride` of the VEH. The car hangs on one empty and stands on the 3D cursor. Optionally with sky and sun. Cars on a track are left out of GMT and SCN exports; selected car parts can be exported as GMTs. Models inside MAS archives are not read
- New: export of cars (*File → Export → rFactor 2 Vehicle*, panel "rF2 Vehicle" in the sidebar): GMTs of changed parts, material JSONs and the GEN with new, renamed and removed parts; all other lines stay byte for byte. New parts are added to the car with one button, into an instance of their own or an existing one (LFTIRE, FWING ...). "As New Livery" writes a new VEH with its own textures and JSON. Livery textures painted in Blender are saved as DDS
- JSON preview: L2IBLCARBODY, rebuilt from the compiled shader: region map with its six paints, base coat, lacquer colour and thickness, clear coat, metallic paint and flake colour, emissive green region. Checked against the formula with random values. Flakes are shown as their average; damage and rain are left out
- New sidebar tab "rF2 Materials" with one panel for the track and one for cars: a searchable list of all materials and the page of the chosen one, laid out like rFactor 2's Material Editor (Download, Upload File, Apply, Save; Shader, Mapper, Source; Shader Configuration; Parameters; Textures). Flags, drop-down lists, names, order, value ranges and defaults come from the game's shaders; flags and values missing in a file are shown with their default and only written when changed. The material properties show the same page
- Texture slots: small pictures, filter, Chroma Transparency, No Detail Reduction and Set Default like in the Material Editor
- Colour fields show the same colour as the Material Editor (the numbers in the file are screen colours)
- Materials with the older shaders (L2DIFFUSET0, L2SPECULARMAPT0, L2BUMP..., car paint) get the brighter, more saturated colours the game gives them ("albedo correction", unless `NOALBEDOCORRECT` is set). Before, their textures looked too dark and pale
- GMT materials with alpha blending (glass) are shown transparent
- Fix: moveable objects with a pivot (all car parts) counted as modified right after the import, so "Only Modified" always wrote them
- New panel "rF2 Scene" (3D View sidebar): one click shows or hides all objects with `Render=False` (invisible walls, timing lines), the AIW lines and the cameras. After an import the non-render objects are hidden; they are exported either way
- New: checkbox "Sky and Sun" in the panel "rF2 Scene" and in the SCN import. The sun stands where it belongs for time, date and place; latitude, longitude, time zone, daylight saving time, date and race start come from the GDB file. Switched off, the previous world comes back
- SCN import loads the AIW and CAM file next to the SCN as well (on by default, can be switched off in the import dialog)
- New: RDT generator. Creates the road details map as DDS from selectable sources: visible road meshes, road width of the AIW, neighbouring surface (kerb, asphalt, grass), Fast Path and side paths for the rubber, stronger in braking zones and corners. Channels of the current map can be kept
- Fix: the material panel closed after every changed number or colour ("Load fields for editing") and interrupted dragging. The preview now only changes values instead of building the material again
- Fix: terrain parameters and shader switches update the preview automatically
- JSON preview: L2IBLCURB and L2IBLROAD show their complete dry surface, rebuilt from the compiled shader: second albedo of kerbs with blend mask and `Albedo_Blend`, overlay map with mask and `No_Overlay_Base`, decal map, AO/specular map, both normal maps, specular of rubber and dust. RealRoad, marbles and water are still left out
- SCN import sets the view transform to Standard (can be switched off, also in the panel "rF2 Scene"), because Blender's AgX makes strong colours paler
- JSON preview: L2IBLTERRAIN shows its complete texture blending, rebuilt from the compiled shader: albedo A-D by splatter map, mix map and `MixMapBias`, splatter overlay, vertex colours (`SPLATTERVC`), pattern map with vertex alpha, both normal maps with their blends and intensities, roughness and specular. Checked against the formula with random values
- "JSON Material Preview" is now on by default in the SCN import, so that materials look like in rF2 right away
- A texture that is used both as colour and as data (e.g. albedo and splatter) no longer gets the wrong colour space in one of the two
- JSON preview: glowing materials (`EMISSIVEMODE`, `emissiveMap`, `Emissive` colour and scalar). Night materials glow with the new switch "Night Lights"
- JSON preview: "Preview Frame" picks the picture of an animated texture (start lights, pit lights)
- New panel "rF2 Road Details (RDT)" (3D View sidebar, tab *rFactor 2*, and Scene properties): lists all materials that use a road details map, grouped by texture, with their dust, rubber and mapping fields; copies values to all of them, switches the map on or off per material, selects the objects
- New preview settings for the scene in the material panel: Road Details, Night Lights, Emission
- GMT variant with the header offsets of a 64-bit memory layout (section offset 0x3C8, seen on animated marshals) is read; before, it was wrongly reported as encrypted. Exports use the usual layout
- Materials are recognised when an exporter left leftover memory behind the shader and texture names
- Animated textures without a file under the plain name (`rdlt` with only `rdlt00`, `rdlt01`) show their first picture instead of being reported as missing; a texture missing in the GMT is replaced by the albedo of the material JSON
- Fix: WorldPlanar textures were mirrored in the preview, scaled UVs were shifted (V counts from the top in rF2)
- Fix: material JSONs with an empty section (`"preprocessorFlags" : null`, common for older shaders) no longer raise an error

## 1.4.1 – 2026-12-21
- Import a second SCN into the same scene ("Add to Current SCN"): its objects are exported into the scene's SCN as new instances, its SearchPath/MaterialPath lines are added. Before, the second import replaced the first SCN and its objects were silently left out of the export
- Export warns about objects whose instance is not in the scene's SCN
- Animated meshes get a skeleton (armature) and their ANM files are loaded as Actions, so the motion plays in Blender. New panel "rFactor 2 Animation" (play per animation, load ANM, add skeleton). Export always uses the bind pose
- ANM export: "New Animation" and "Export ANM" in the animation panel; skeletons get their bone hierarchy from the ANM; an exported ANM is added to the instance (AnimFile=) and written into existing SCN instances

## 1.4.0 – 2026-12-19
- Import: "Merge Vertices" (on by default) welds vertices by position; double sided cards keep separate sides, normals stay per corner
- Alpha cutout: chroma key flag read from GMT and JSON, preview mask, toggle in the material panel that updates JSON and GMT
- Moveable objects: LOD In, pivot and origin from the GMT header are imported and written on export
- Preview: BC5 normal maps get their Z channel reconstructed; roughness from albedo alpha where the shader packs it there
- Shader knowledge: slot table for L2IBLSTANDARD, L2IBLSTANDARDBLEND, L2IBLROAD, L2IBLCURB, L2IBLTERRAIN; map flags follow texture assignment; removed slots become stubs; `_DEFTEX` defaults are not reported as missing
- New neutral L2IBLCURB template
- Animated (skinned) GMTs: bone table, per-section bone palettes and vertex weights are read and written (before, exporting such an object lost its animation data). Weights become vertex groups; moving, rotating or copying the object moves the bind pose, so the ANM files keep working
- SCN: all `AnimFile=` lines of an instance are kept for copies; a moved linked copy (Alt+D) gets its own GMT instead of sharing one that is in the wrong place
- Shader table checked against more real material files: L2IBLSTANDARD emissive slot number fixed, L2IBLSTANDARDBLEND slots confirmed, engine slots planarMapper/sBlurredRefTexture, older shaders L2DASHBOARD, L2HIGHLUMSUN, L2MULTIGRASS, L2TRACKSIDELIVETVMONITOR (with neutral templates); templates gained missing flags, parameters and UV scales
- Map flags are only switched for the texture slot that is edited (real files often keep a flag on for an engine default texture)
- SearchPath folders are matched case-insensitively (Linux/macOS)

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
