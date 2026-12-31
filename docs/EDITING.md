# Editing and exporting: AIW, CAM, RDT, SCN, materials, cars

![Wireframe of the imported meshes on the left, material preview on the right](images/import_split.jpg)

Everything below is in the sidebar of the 3D View (press **N**), in the tabs **rFactor 2** and **rF2 Materials**, or in *File → Import / Export*.

| File | Load | Edit | Write |
|---|---|---|---|
| **SCN / GMT** | *File → Import → rFactor 2 Scene* | normal Blender tools | *File → Export → rFactor 2 (.gmt / .scn / .json)* |
| **Material JSON** | with the SCN | tab *rF2 Materials* | *Save To* in the panel, or *File → Export → rFactor 2* |
| **AIW** | with the SCN, or *Load AIW of Track* | panel *rF2 AIW* | *Export AIW* in the panel |
| **CAM** | with the SCN, or *Load Cameras of Track* | panel *rF2 Cameras (CAM)* | *Export CAM* in the panel |
| **RDT map (DDS)** | with the materials | panels *rF2 RDT Generator* and *rF2 Road Details (RDT)* | *Generate RDT* |
| **ANM** | with the SCN | armature and keyframes | *Export ANM* in the object properties |
| **VEH / GEN** | *File → Import → rFactor 2 Vehicle* | normal Blender tools, panel *rF2 Vehicle* | *File → Export → rFactor 2 Vehicle* |
| **GDB** | read for sky and sun | – | never written |

**The track export does not write AIW and CAM.** They have their own export buttons in their panels.

**Backups:** a file that is overwritten is first kept as `.bak` next to it. Still, work on a copy of your track folder.

## Before you start

1. Import the track with *File → Import → rFactor 2 Scene (.scn)*. AIW and CAM lie next to the SCN and are loaded with it. Both can be switched off in the import dialog and loaded later from their panels.
2. The panel **rF2 Scene** shows and hides the non-render objects, the AIW and the cameras with one click each. The same panel switches sky and sun on.
3. **Session**, **Detail** and **Distance** in the same panel choose which objects are shown, like the game does with VisGroups and LODIn / LODOut. *From Active Camera* needs a click on the button next to it after you moved the camera.
4. **Billboards** and **Spectators** can be hidden there as well. Billboards turn towards the active camera, not towards your view. If you switched off *Load Spectators* in the import dialog, the panel has a button to load them.

Hidden objects are always exported too.

<img src="images/dialog_import_scn.png" width="300" alt="Options of the SCN import dialog">

*Options in the import dialog of the SCN.*

<img src="images/panel_scene.png" width="300" alt="Panel rF2 Scene in the Blender sidebar">

![The same scene at 8:18, 13:00 and 17:30](images/time_of_day.jpg)

*Sky and Sun with three different times. Place, date and start time come from the GDB file.*

## AIW: driving paths, track width, cut corridors

![Fast path in green, left and right path in blue, cut corridor in red](images/aiw_lines.jpg)

*Fast path, left and right path and cut corridor. The lines are drawn thicker for this picture.*

![AIW lines and cut track in the 3D View](images/ui_aiw.jpg)

*The same corner in the 3D View, with Show Cut Track switched on.*

<img src="images/panel_aiw.png" width="300" alt="Panel rF2 AIW in the Blender sidebar">

The AIW is shown as lines: waypoints, Fast Path, Left Path, Right Path, road width, cut corridor and collision, each with a left and right side where it applies. The screen symbol shows or hides a line, the pencil opens it for editing.

### Move a line by hand
1. Click the **pencil** next to a line, e.g. *Path Fast*. Blender switches to Edit Mode.
2. Select points and press **G** to move them. Press **O** first to use proportional editing, which gives smooth curves.
3. Click **Apply Moved Points**. The points snap back onto the cross lines of their waypoints, because rF2 only stores a sideways distance for paths and corridors. If you moved waypoints themselves, headings, cross lines and lap distances around them are calculated again.

### Set numbers
**Set Values** sets or adds metres for the cut corridor, road width, collision or a path. It works on the selected points or on all of them, for the left side, the right side or both.
- Cut corridor: distance beyond the road edge. Negative values lie inside the road.
- Road width and collision: distance from the waypoint.
- Paths: offset from the waypoint, right is positive.

### Take the width from the track mesh
**Corridor from Road Meshes** measures the visible road at every waypoint, with or without kerbs and with a margin, and uses it as cut corridor or road width. Which objects count as road and kerb is set in the panel *rF2 RDT Generator*.

### Check cutting
**Show Cut Track** draws the legal width at every waypoint. *Lines* looks like the ModDev AIW editor. *Areas* fills the surface: white and blue are legal, red is a cut.

### Export
**Export AIW** writes the file. Only the values you edited change, everything else stays as it was.

### Limits
- Points can be moved, but not added or deleted. A new track layout still needs an AIW recorded in rF2.
- Grid, pit and garage positions are kept, but cannot be edited.
- After larger changes, let the AI learn its paths again in the game.

## CAM: TV cameras

![TV camera and its activation zones in the 3D View](images/ui_cameras.jpg)

*A TrackingCam with its activation zones.*

<img src="images/panel_cam.png" width="300" alt="Panel rF2 Cameras (CAM) in the Blender sidebar">

Every TrackingCam and StaticCam is a Blender camera. A camera is active while the car is inside one of its **activation zones**, which are points with a radius.

### Edit a camera
1. Select it in the 3D View, or step through them with **Previous / Next**.
2. Move it with **G**. **Look Through** shows its picture. A tracking camera follows the car in the game; in Blender it looks at the middle of its zones.
3. Change name, type, field of view and the other entries in the panel. *All Entries* shows every line of the file.

### Add a camera
Move the view to the place you want and click **Add Camera Here**. The settings are copied from the active camera. **Copy** duplicates a camera. Delete one with **X**, like any other object.

### Edit the zones
- **Zones: This / All / None** chooses which ones are shown.
- **Edit Zones** opens the zones of the camera: **G** moves, **E** adds one, **X** deletes. *Set Radius* changes their size.
- **Zones along the Track** creates them for you from a start distance, length, spacing and radius. It needs the AIW.

### Render and export
**Render** makes pictures from this camera, the selected ones or all of them. **Export CAM** writes the file. Unknown entries, comments and ambient sounds are kept.

## RDT: rubber, dust and dirt on the road

![The same road without and with road details](images/road_details.jpg)

<img src="images/panel_rdtgen.png" width="300" alt="Panel rF2 RDT Generator in the Blender sidebar">

**Create the map** with *rF2 RDT Generator*. The AIW must be loaded.
1. Choose where the road width comes from: the visible road meshes or the AIW. Check the names of road and kerb objects.
2. Set dust, rubber line, pit lane and puddles, and the resolution (2048, 4096 or 8192).
3. **Generate RDT** writes a DDS and can enter it in the road materials.
4. Copy the DDS into a MAPs folder of the track and export the JSONs.

<img src="images/panel_rdt.png" width="300" alt="Panel rF2 Road Details (RDT) in the Blender sidebar">

![Road details panel next to the road](images/ui_road_details.jpg)

*The panel next to the road it changes, with one material opened.*

**Tune the look** with *rF2 Road Details (RDT)*. It lists every material that uses the map, with dust strength, dust colour, rubber colour and pattern scale. Changes are visible at once and can be copied to all materials. Export the JSONs to use them in rF2.

## Material JSON

![Car on the main straight with finished materials](images/car_pit_straight.jpg)

![Material of the road in the tab rF2 Materials](images/ui_track_materials.jpg)

*The road material in the tab rF2 Materials.*

<details>
<summary>Show the whole panel</summary>
<br>
<img src="images/panel_track_materials_full.png" width="340" alt="Whole panel Track Materials">
</details>

The tab **rF2 Materials** has one panel for the track and one for cars. The page is laid out like rFactor 2's own Material Editor.
1. Choose a material in the list, or select an object and click *Material of Active Object*.
2. Change parameters, flags and textures. The 3D View follows at once.
3. **Save To** writes the JSON to its source. *Download* writes it anywhere, *Upload File* loads a JSON into the material, and the arrow takes back all changes since the last save.

*File → Export → rFactor 2* writes all JSONs together.

## SCN and GMT

1. Move, rotate, rename, copy or edit objects as usual. New meshes become new instances.
2. *Object Properties → rFactor 2 Instance (SCN)* holds `CollTarget`, `HATTarget`, `LODOut`, `Render` and so on.
3. *File → Export → rFactor 2 (.gmt / .scn / .json)*. Choose the original files or a folder. *Only Modified* limits the export to what you changed.
4. Deleted objects stay in the SCN unless *Remove Deleted Objects from SCN* is on.

Sky, sun and the AIW and camera helpers are never written into the SCN.

<img src="images/dialog_export.png" width="300" alt="Options of the track export dialog">

*Options in the export dialog of the track.*

## ANM: animations

![Animated cameraman with the panels rFactor 2 Instance and rFactor 2 Animation](images/ui_object_properties.jpg)

*An animated cameraman, with his SCN entries and animation in the Object Properties.*

<img src="images/panel_object.png" width="380" alt="Panels rFactor 2 Instance (SCN) and rFactor 2 Animation in the Object Properties">

1. Select an animated mesh and open *Object Properties → rFactor 2 Animation*.
2. **New Animation** copies the one shown, or starts from the bind pose.
3. Pose the bones of the armature and insert keyframes.
4. **Export ANM** writes the file and adds `AnimFile=` to the instance. Export the SCN afterwards.

## Cars: GMT, GEN, VEH

![Car on the track](images/car_on_track.jpg)

<img src="images/panel_vehicle.png" width="300" alt="Panel rF2 Vehicle in the Blender sidebar">

1. *File → Import → rFactor 2 Vehicle (.veh / .gen)*. GMTs and textures must lie in folders; MAS archives are not opened. A VEH brings its livery along.
2. Edit the parts as usual. For a new part, select it and click **Add Selected to Car**. Then choose its instance: `LFTIRE`, for example, turns with the wheel. LOD distance, shadow and reflections are set below.
3. Edit paint in *rF2 Materials → Car Materials*.
4. **Export rFactor 2 Vehicle** writes:
   - the GMTs of new and changed parts,
   - the GEN, with new, renamed and removed parts,
   - changed material JSONs,
   - with *As New Livery*, also a new VEH with its textures and JSON.

By default this goes into a folder of your choice, with the subfolders of the car. Copy it over the car when you are happy with it.

<img src="images/dialog_export_vehicle.png" width="300" alt="Options of the vehicle export dialog">

*Options in the export dialog of the car.*

<img src="images/panel_car_materials.png" width="340" alt="Panel Car Materials in the Blender sidebar">

<details>
<summary>Show the whole panel</summary>
<br>
<img src="images/panel_car_materials_full.png" width="340" alt="Whole panel Car Materials">
</details>

![Two cars from behind](images/car_rear.jpg)
