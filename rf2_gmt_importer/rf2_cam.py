# SPDX-License-Identifier: GPL-3.0-or-later
"""CAM files (trackside cameras): every TrackingCam / StaticCam becomes a Blender camera, its activation zones a
mesh with one point per zone. The file is written back with all unknown entries, comments and sounds in place.

Conventions, checked against real files: all positions in a CAM are the negated world position; Orientation =
(pitch, yaw, roll) with the view direction (-sin(yaw) cos(pitch), sin(pitch), cos(yaw) cos(pitch)) in world
coordinates (x, y up, z). TrackingCams follow the car in the game, their stored orientation is only shown there
until a car is found; here they look at the middle of their zones."""

import json
import math
import os
import re

import bpy
import numpy as np
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty, FloatProperty, IntProperty, PointerProperty,
                       StringProperty)
from bpy.types import Operator, Panel, PropertyGroup
from bpy_extras.io_utils import ExportHelper, ImportHelper
from mathutils import Matrix, Vector

from . import rf2_aiw as AI
from . import rf2_lines as LN

BLOCK = re.compile(r"^([ \t]*)(TrackingCam|StaticCam)[ \t]*=[ \t]*([^\n]*?)[ \t]*\n[ \t]*\{[ \t]*\n(.*?)^\1\}[ \t]*$",
                   re.M | re.S | re.I)
HIDDEN = ("shadowparams", "position", "orientation", "soundparams", "clear", "color", "size", "center",
          "mipmaplodbias", "listenerpos", "listenerori", "controlpoint")
ZONES = "<zones>"

DEFAULT = """  Fov=(38.000000, 20.000000)
  Clear=FALSE
  Color=(0, 0, 0)
  ClipPlanes=(1.500000, 6000.000000)
  LODMultiplier=(4.250000)
  Size=(1.000000, 1.000000)
  Center=(0.500000, 0.500000)
  MipmapLODBias=(0.000000)
  Flags1=(1)
  Flags2=(0)
  SoundName=""
  SoundParams=(1.000,1,15)
  MinShadowRange=(0.100)
  MaxShadowRange=(500.000)
  ShadowSplitRatio=(0.920)
  mPostProcessPresetIndex=(3)
  ShadowParams=(0.000050,1.000,100.000)
  ShadowParams=(0.000050,1.000,100.000)
  ShadowParams=(0.000050,1.000,100.000)
  ShadowParams=(0.000050,1.000,100.000)
  ShadowParams=(0.000050,1.000,100.000)
  ShadowParams=(0.000050,1.000,100.000)
  ShadowParams=(0.000050,1.000,0.000)
  ShadowParams=(0.000000,0.000,0.000)
  Position=(0.000000, 0.000000, 0.000000)
  Orientation=(0.000000, 0.000000, 0.000000)
  ListenerPos=(-3.402823e+038, -3.402823e+038, -3.402823e+038)
  ListenerVol=(1.200000)
  RainVol=(1.000000)
  Groups=15
  TrackingRate=(20.000000)
  PositionOffset=(0.000000, 0.000000, 0.000000)
  MovementRate=(0.000000)
  MinimumFOV=(5.000000)
"""


def numbers(value):
    m = re.search(r"\(([^)]*)\)", value)
    try:
        return [float(x) for x in (m.group(1) if m else value).split(",")]
    except ValueError:
        return []


def direction(pitch, yaw):
    """View direction in Blender axes."""
    return Vector((-math.sin(yaw) * math.cos(pitch), math.cos(yaw) * math.cos(pitch), math.sin(pitch)))


def rotation(pitch, yaw, roll):
    d = direction(pitch, yaw)
    right = Vector((math.cos(yaw), math.sin(yaw), 0.0))          # level horizon, also when looking straight down
    up = right.cross(d)
    return Matrix((right, up, -d)).transposed() @ Matrix.Rotation(roll, 3, "Z")


def angles(m):
    """(pitch, yaw, roll) of a 3x3 rotation"""
    d = -(m.col[2].normalized())
    pitch, yaw = math.asin(max(-1.0, min(1.0, d.z))), math.atan2(-d.x, d.y)
    r = rotation(pitch, yaw, 0.0).transposed() @ m.normalized()
    return pitch, yaw, math.atan2(r[1][0], r[0][0])


def _on_fov(self, context):
    ob = self.id_data
    if self.key.lower() == "fov" and ob.type == "CAMERA":
        v = numbers(self.value)
        if v:
            _set_angle(ob.data, v[0])


class RF2CamEntry(PropertyGroup):
    key: StringProperty()
    value: StringProperty(update=_on_fov)
    orig: StringProperty()
    raw: StringProperty()


class RF2Camera(PropertyGroup):
    kind: EnumProperty(name="Type", items=(
        ("TrackingCam", "Tracking", "Follows the car"), ("StaticCam", "Static", "Keeps its direction")))
    name: StringProperty(name="Name", description="Name in the CAM file")
    uid: IntProperty(default=-1)
    head: StringProperty()
    entries: CollectionProperty(type=RF2CamEntry)
    zones: PointerProperty(type=bpy.types.Object, name="Zones")
    show_all: BoolProperty(name="All Entries", default=False)


def is_cam(ob):
    return ob is not None and ob.type == "CAMERA" and bool(ob.get("rf2_cam_object"))


def collection():
    return next((c for c in bpy.data.collections if c.get("rf2_cam_layout")), None)


def entry(st, key):
    return next((e for e in st.entries if e.key.lower() == key.lower()), None)


def _set_angle(cam, deg):
    cam.sensor_fit = "VERTICAL"
    cam.angle = math.radians(max(1.0, min(170.0, deg)))


def zone_data(ob):
    if ob is None:
        return np.zeros((0, 3)), np.zeros(0)
    r = LN.read_attribute(ob.data, "radius", np.float32, 25.0).astype(np.float64)
    return LN.to_rf2(LN.coords(ob)), r


def _zone_object(name, pts, radius, coll, thickness):
    ob = LN.mesh_object(name, LN.to_blender(pts) if len(pts) else [], [], coll)
    LN.float_attribute(ob.data, "radius", radius)
    LN.add_modifier(ob, LN.material("rF2 Camera Zones", (0.0, 0.8, 1.0)), zones=True, thickness=thickness, lift=0.2)
    ob["rf2_cam_zones"] = True
    return ob


def _make_camera(context, coll, zcoll, kind, name, body, uid, head):
    """Blender camera and zones from the text between the braces."""
    cam = bpy.data.cameras.new(name)
    ob = bpy.data.objects.new(name, cam)
    coll.objects.link(ob)
    ob["rf2_cam_object"], ob[LN.HELPER] = True, True
    st = ob.rf2_cam
    st.kind, st.name, st.uid, st.head = kind, name, uid, head
    pts, rad, raw, pos, ori = [], [], [], (0, 0, 0), (0, 0, 0)

    def add(key, value, line):
        e = st.entries.add()
        e.key, e.value, e.orig, e.raw = key, value, value, line
    lines = body.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    for line in lines:
        m = re.match(r"^\s*(\w+)\s*=\s*(.*?)\s*$", line)
        key = m.group(1).lower() if m else ""
        if key in ("activationlocation", "activationradius"):
            if not raw:
                add(ZONES, "", "")
            raw.append(line)
            v = numbers(m.group(2))
            if key == "activationlocation" and len(v) == 3:
                pts.append([-x for x in v])
                rad.append(25.0)
            elif key == "activationradius" and v and rad:
                rad[-1] = v[0]
            continue
        add(m.group(1) if m else "", m.group(2) if m else "", line)
        v = numbers(m.group(2)) if key in ("position", "orientation") else []
        if len(v) == 3:
            if key == "position":
                pos = [-x for x in v]
            else:
                ori = v
    loc = Vector(LN.to_blender(pos))
    rot = rotation(*ori)
    if kind == "TrackingCam" and pts:
        d = Vector(LN.to_blender(np.mean(pts, axis=0))) - loc
        if d.length > 0.1:
            p, y = math.asin(d.normalized().z), math.atan2(-d.x, d.y)
            rot = rotation(p, y, 0.0)
    ob.matrix_basis = Matrix.Translation(loc) @ rot.to_4x4()
    f = entry(st, "Fov")
    v = numbers(f.value) if f else []
    _set_angle(cam, v[0] if v else 40.0)
    clip = entry(st, "ClipPlanes")
    v = numbers(clip.value) if clip else []
    if len(v) == 2:
        cam.clip_start, cam.clip_end = max(0.01, v[0]), max(1.0, v[1])
    cam.display_size = 4.0
    st.zones = _zone_object(name + " Zones", np.array(pts), np.array(rad), zcoll,
                            context.scene.rf2_track_tools.line_thickness)
    st.zones["rf2_zones_raw"] = "\n".join(raw)
    remember(ob)
    return ob


def remember(ob):
    """Baseline: only what differs from it is written anew."""
    m = ob.matrix_basis
    ob["rf2_cam_base"] = [x for row in m for x in row]
    ob["rf2_cam_angle"] = ob.data.angle
    z = ob.rf2_cam.zones
    if z is not None:
        p, r = zone_data(z)
        z["rf2_zones_base"] = json.dumps([p.round(5).tolist(), r.round(4).tolist()])


def build(context, path):
    text, crlf = LN.read_file(path)
    if not BLOCK.search(text):
        raise ValueError("no TrackingCam or StaticCam found")
    old = collection()
    if old is not None:
        LN.remove_collection(old)
    base = os.path.splitext(os.path.basename(path))[0]
    coll = bpy.data.collections.new("CAM " + base)
    zcoll = bpy.data.collections.new("CAM Zones " + base)
    context.scene.collection.children.link(coll)
    coll.children.link(zcoll)
    layout, at, n = [], 0, 0
    for m in BLOCK.finditer(text):
        layout.append(text[at:m.start()])
        layout.append(n)
        kind = "TrackingCam" if m.group(2).lower() == "trackingcam" else "StaticCam"
        _make_camera(context, coll, zcoll, kind, m.group(3), m.group(4), n, m.group(0)[:m.start(4) - m.start()])
        at = m.end()
        n += 1
    layout.append(text[at:])
    coll["rf2_cam_layout"] = json.dumps(layout)
    coll["rf2_cam_path"], coll["rf2_cam_crlf"] = os.path.abspath(path), crlf
    show_zones(context, coll, "NONE")
    return n


def show_zones(context, coll, mode, ob=None):
    keep = ob.rf2_cam.zones if is_cam(ob) else ob
    # a fixed list: switching the visibility rebuilds all_objects while it is being read
    for o in [o for o in coll.all_objects if o.get("rf2_cam_zones")]:
        o.hide_viewport = not (mode == "ALL" or (mode == "ACTIVE" and o == keep))


def _f(v):
    return ", ".join("%.6f" % (x if abs(x) > 5e-7 else 0.0) for x in v)


def camera_text(ob, name, fresh=False):
    st = ob.rf2_cam
    base = Matrix([list(ob["rf2_cam_base"])[i * 4:i * 4 + 4] for i in range(4)]) if ob.get("rf2_cam_base") else None
    m = ob.matrix_world if ob.parent else ob.matrix_basis
    loc = m.to_translation()
    moved = fresh or base is None or (loc - base.to_translation()).length > 1e-3
    r = m.to_3x3().normalized()
    turned = base is None or max(abs(a - b) for x, y in zip(r, base.to_3x3().normalized()) for a, b in zip(x, y)) > 1e-4
    zoomed = abs(ob.data.angle - ob.get("rf2_cam_angle", -1.0)) > 1e-4
    out = []
    pts, rad = zone_data(st.zones)
    z = st.zones
    same = (not fresh and z is not None and z.get("rf2_zones_base")
            == json.dumps([pts.round(5).tolist(), rad.round(4).tolist()]))

    def zones():
        if same and z.get("rf2_zones_raw"):
            out.extend(z["rf2_zones_raw"].split("\n"))
        else:
            for p, q in zip(pts, rad):
                out.append("  ActivationLocation=(%s)" % _f(-p))
                out.append("  ActivationRadius=(%.6f)" % q)
    has = any(e.key == ZONES for e in st.entries)
    for e in st.entries:
        k = e.key.lower()
        if e.key == ZONES:
            zones()
            continue
        if not has and k == "listenerpos" and len(pts):
            zones()
            has = True
        if k == "position" and moved:
            out.append("  %s=(%s)" % (e.key, _f(-x for x in LN.to_rf2(loc))))
        elif k == "controlpoint" and moved and base is not None and len(numbers(e.value)) == 3:
            d = LN.to_rf2(loc - base.to_translation())           # the rail moves with its camera
            out.append("    %s=(%s)" % (e.key, _f(x - y for x, y in zip(numbers(e.value), d))))
        elif k == "orientation" and turned:
            out.append("  %s=(%s)" % (e.key, _f(angles(r))))
        elif k == "fov" and zoomed and e.value == e.orig:
            v = numbers(e.value)
            v[0] = math.degrees(ob.data.angle)
            if st.kind == "StaticCam" and len(v) > 1:
                v[1] = v[0]
            out.append("  %s=(%s)" % (e.key, _f(v)))
        else:
            out.append(e.raw if e.value == e.orig else "  %s=%s" % (e.key, e.value))
    if not has and len(pts):
        zones()
    head = st.head
    if fresh or not head or BLOCK_HEAD(head) != (st.kind, name):
        head = "%s=%s\n{\n" % (st.kind, name)
    return head + "\n".join(out) + "\n}"


def BLOCK_HEAD(head):
    m = re.match(r"\s*(\w+)\s*=\s*(.*?)\s*\n", head)
    return (m.group(1), m.group(2)) if m else None


def build_text(coll):
    """Whole CAM text: file order for known cameras, new ones behind the last camera, deleted ones left out."""
    layout = json.loads(coll["rf2_cam_layout"])
    cams = [o for o in coll.all_objects if is_cam(o)]
    cams.sort(key=lambda o: (o.name.lower()))
    by_uid, new, names = {}, [], set()
    for o in sorted(cams, key=lambda o: (o.name != o.rf2_cam.name, o.name)):
        if o.rf2_cam.uid >= 0 and o.rf2_cam.uid not in by_uid:
            by_uid[o.rf2_cam.uid] = o
            names.add(o.rf2_cam.name.lower())
        else:
            new.append(o)
    out, last = [], None
    for x in layout:
        if isinstance(x, int):
            if x in by_uid:
                out.append(camera_text(by_uid[x], by_uid[x].rf2_cam.name))
                last = len(out)
            elif out:
                out[-1] = out[-1].rstrip("\n") + ("\n" if out[-1].strip() else "")      # line break of the lost block
        else:
            out.append(x)
    extra = []
    for o in sorted(new, key=lambda o: o.name):
        base = name = o.rf2_cam.name or "CAMERA"
        k = 2
        while name.lower() in names:
            name = "%s_%d" % (base, k)
            k += 1
        names.add(name.lower())
        extra.append("\n" + camera_text(o, name, fresh=o.rf2_cam.uid < 0))
    out[last if last is not None else 1:last if last is not None else 1] = extra
    return "".join(out), len(by_uid), len(new)


class IMPORT_OT_rf2_cam(Operator, ImportHelper):
    """Show the trackside cameras and activation zones of a CAM file"""
    bl_idname = "import_scene.rf2_cam"
    bl_label = "Import rF2 Cameras"
    bl_options = {"REGISTER", "UNDO"}
    filename_ext = ".cam"
    filter_glob: StringProperty(default="*.cam;*.CAM", options={"HIDDEN"})

    def execute(self, context):
        try:
            n = build(context, self.filepath)
        except (OSError, ValueError) as e:
            self.report({"ERROR"}, "CAM not loaded: %s" % e)
            return {"CANCELLED"}
        self.report({"INFO"}, "%d cameras loaded" % n)
        return {"FINISHED"}


class EXPORT_OT_rf2_cam(Operator, ExportHelper):
    """Write the CAM file with all changes. An existing file is kept once as .bak"""
    bl_idname = "export_scene.rf2_cam"
    bl_label = "Export rF2 Cameras"
    filename_ext = ".cam"
    filter_glob: StringProperty(default="*.cam;*.CAM", options={"HIDDEN"})

    @classmethod
    def poll(cls, context):
        return collection() is not None

    def invoke(self, context, event):
        self.filepath = collection().get("rf2_cam_path", "track.cam")
        self.filename_ext = os.path.splitext(self.filepath)[1] or ".cam"
        return ExportHelper.invoke(self, context, event)

    def execute(self, context):
        coll = collection()
        try:
            with LN.object_mode(context):
                text, old, new = build_text(coll)
            LN.write_file(self.filepath, text, coll.get("rf2_cam_crlf", True))
        except OSError as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        self.report({"INFO"}, "%d cameras written%s" % (old + new, " (%d new)" % new if new else ""))
        return {"FINISHED"}


def _active(context):
    ob = context.object
    if is_cam(ob):
        return ob
    if ob is not None and ob.get("rf2_cam_zones"):
        return next((o for o in bpy.data.objects if is_cam(o) and o.rf2_cam.zones == ob), None)
    return None


def _activate(context, ob):
    if context.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    for o in context.selected_objects:
        o.select_set(False)
    ob.hide_viewport = False
    ob.hide_set(False)
    ob.select_set(True)
    context.view_layer.objects.active = ob


class RF2_OT_cam_view(Operator):
    """Look through this camera"""
    bl_idname = "rf2.cam_view"
    bl_label = "Look Through"

    @classmethod
    def poll(cls, context):
        return _active(context) is not None

    def execute(self, context):
        context.scene.camera = _active(context)
        for area in context.screen.areas if context.screen else ():
            if area.type == "VIEW_3D":
                area.spaces.active.region_3d.view_perspective = "CAMERA"
        return {"FINISHED"}


class RF2_OT_cam_render(Operator):
    """Render pictures through the CAM cameras into a folder, one file per camera. Uses the render settings of
    the scene (engine, resolution, file format); Blender does not react until the last picture is done"""
    bl_idname = "rf2.cam_render"
    bl_label = "Render Cameras"

    directory: StringProperty(subtype="DIR_PATH")
    scope: EnumProperty(name="Cameras", items=(
        ("ACTIVE", "This Camera", ""), ("SELECTED", "Selected Cameras", ""), ("ALL", "All Cameras", "")))

    @classmethod
    def poll(cls, context):
        return collection() is not None

    def invoke(self, context, event):
        if not self.directory:
            self.directory = os.path.dirname(bpy.data.filepath) or os.path.expanduser("~")
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        cams = sorted((o for o in collection().all_objects if is_cam(o)), key=lambda o: (o.rf2_cam.uid < 0, o.rf2_cam.uid, o.name))
        if self.scope == "ACTIVE":
            cams = [_active(context)] if _active(context) else []
        elif self.scope == "SELECTED":
            cams = [o for o in cams if o.select_get()]
        if not cams:
            self.report({"WARNING"}, "No camera selected")
            return {"CANCELLED"}
        if not os.path.isdir(self.directory):
            self.report({"ERROR"}, "Folder not found")
            return {"CANCELLED"}
        sc, wm = context.scene, context.window_manager
        old = sc.camera, sc.render.filepath
        wm.progress_begin(0, len(cams))
        try:
            for i, ob in enumerate(cams):
                sc.camera = ob
                sc.render.filepath = os.path.join(self.directory, re.sub(r'[<>:"/\\|?*]', "_", ob.name))
                bpy.ops.render.render(write_still=True)
                wm.progress_update(i + 1)
        except RuntimeError as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        finally:
            sc.camera, sc.render.filepath = old
            wm.progress_end()
        self.report({"INFO"}, "%d picture(s) rendered" % len(cams))
        return {"FINISHED"}


class RF2_OT_cam_step(Operator):
    """Select the next or previous camera"""
    bl_idname = "rf2.cam_step"
    bl_label = "Next Camera"
    bl_options = {"REGISTER", "UNDO"}
    step: IntProperty(default=1, options={"HIDDEN"})

    @classmethod
    def poll(cls, context):
        return collection() is not None

    def execute(self, context):
        coll = collection()
        cams = sorted((o for o in coll.all_objects if is_cam(o)), key=lambda o: (o.rf2_cam.uid < 0, o.rf2_cam.uid, o.name))
        if not cams:
            return {"CANCELLED"}
        cur = _active(context)
        ob = cams[(cams.index(cur) + self.step) % len(cams)] if cur in cams else cams[0]
        through = context.scene.camera == cur and cur is not None
        _activate(context, ob)
        show_zones(context, coll, "ACTIVE", ob)
        if through:
            context.scene.camera = ob
        return {"FINISHED"}


class RF2_OT_cam_zones(Operator):
    """Which activation zones are shown"""
    bl_idname = "rf2.cam_zones"
    bl_label = "Show Zones"
    bl_options = {"REGISTER", "UNDO"}
    mode: EnumProperty(items=(("ACTIVE", "This Camera", ""), ("ALL", "All", ""), ("NONE", "None", "")))

    @classmethod
    def poll(cls, context):
        return collection() is not None

    def execute(self, context):
        show_zones(context, collection(), self.mode, _active(context))
        return {"FINISHED"}


class RF2_OT_cam_zones_edit(Operator):
    """Edit the zones of this camera: one point per zone. G moves, E adds a zone, X deletes"""
    bl_idname = "rf2.cam_zones_edit"
    bl_label = "Edit Zones"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        ob = _active(context)
        return ob is not None and ob.rf2_cam.zones is not None

    def execute(self, context):
        z = _active(context).rf2_cam.zones
        _activate(context, z)
        bpy.ops.object.mode_set(mode="EDIT")
        context.tool_settings.mesh_select_mode = (True, False, False)
        return {"FINISHED"}


class RF2_OT_cam_radius(Operator):
    """Set the radius of the zones (in edit mode: of the selected zones)"""
    bl_idname = "rf2.cam_radius"
    bl_label = "Set Radius"
    bl_options = {"REGISTER", "UNDO"}
    radius: FloatProperty(name="Radius", default=25.0, min=0.1, soft_max=200.0, unit="LENGTH")

    @classmethod
    def poll(cls, context):
        return _active(context) is not None and _active(context).rf2_cam.zones is not None

    def invoke(self, context, event):
        r = zone_data(_active(context).rf2_cam.zones)[1]
        if len(r):
            self.radius = float(np.median(r))
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        z = _active(context).rf2_cam.zones
        editing = z.mode == "EDIT"
        with LN.object_mode(context):
            r = LN.read_attribute(z.data, "radius", np.float32, 25.0)
            r[LN.selected(z) if editing else slice(None)] = self.radius
            LN.float_attribute(z.data, "radius", r)
            z.data.update()
        return {"FINISHED"}


class RF2_OT_cam_zones_track(Operator):
    """Replace the zones of this camera by a row of zones along the AIW waypoints"""
    bl_idname = "rf2.cam_zones_track"
    bl_label = "Zones along the Track"
    bl_options = {"REGISTER", "UNDO"}
    start: FloatProperty(name="From (lap distance)", default=0.0, min=0.0, unit="LENGTH")
    length: FloatProperty(name="Length", default=200.0, min=1.0, unit="LENGTH")
    spacing: FloatProperty(name="Spacing", default=30.0, min=2.0, unit="LENGTH")
    radius: FloatProperty(name="Radius", default=25.0, min=1.0, unit="LENGTH")

    @classmethod
    def poll(cls, context):
        return _active(context) is not None and AI.collection() is not None

    def invoke(self, context, event):
        ob = _active(context)
        a = AI.load()
        m = a.main()
        p = LN.to_rf2(np.array(ob.matrix_world.to_translation()))
        near = m[np.linalg.norm(a.pos[m] - p, axis=1).argmin()]
        self.start = max(0.0, a.score[near, 1] - self.length / 2)
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        ob = _active(context)
        a = AI.load()
        m = a.main()
        P = np.r_[a.pos[m], a.pos[m[:1]]]
        s = np.r_[0, np.cumsum(np.linalg.norm(np.diff(P, axis=0), axis=1))]
        at = (np.arange(0, self.length + 1e-6, self.spacing) + self.start - a.score[m[0], 1]) % s[-1]
        pts = np.stack([np.interp(at, s, P[:, k]) for k in range(3)], 1)
        with LN.object_mode(context):
            coll = collection()
            old = ob.rf2_cam.zones
            zcoll = old.users_collection[0] if old is not None and old.users_collection else coll
            new = _zone_object(ob.name + " Zones", pts, np.full(len(pts), self.radius), zcoll,
                               context.scene.rf2_track_tools.line_thickness)
            shared = old is not None and any(is_cam(o) and o != ob and o.rf2_cam.zones == old for o in bpy.data.objects)
            ob.rf2_cam.zones = new
            if old is not None and not shared:
                bpy.data.objects.remove(old)
            show_zones(context, coll, "ACTIVE", ob)
        return {"FINISHED"}


class RF2_OT_cam_add(Operator):
    """Add a camera at the current view. Settings are copied from the active CAM camera"""
    bl_idname = "rf2.cam_add"
    bl_label = "Add Camera Here"
    bl_options = {"REGISTER", "UNDO"}
    name: StringProperty(name="Name", default="TRACKING_NEW")
    kind: EnumProperty(name="Type", items=(("TrackingCam", "Tracking", "Follows the car"),
                                           ("StaticCam", "Static", "Keeps its direction")))

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        coll = collection()
        if coll is None:
            coll, z = bpy.data.collections.new("CAM New"), bpy.data.collections.new("CAM Zones New")
            context.scene.collection.children.link(coll)
            coll.children.link(z)
            coll["rf2_cam_layout"], coll["rf2_cam_crlf"] = json.dumps(["", "\n"]), True
        zcoll = coll.children[0] if coll.children else coll
        src = _active(context)
        rv = getattr(context.space_data, "region_3d", None) if context.space_data else None
        m = rv.view_matrix.inverted() if rv else Matrix.Translation(context.scene.cursor.location)
        body = DEFAULT
        if src is not None:
            body = "".join((e.raw if e.value == e.orig else "  %s=%s" % (e.key, e.value)) + "\n"
                           for e in src.rf2_cam.entries
                           if e.key not in (ZONES, "") and e.key.lower() != "controlpoint")
        with LN.object_mode(context):
            ob = _make_camera(context, coll, zcoll, self.kind, self.name.strip() or "CAMERA", body, -1, "")
            r = m.to_3x3().normalized()
            ob.matrix_basis = Matrix.Translation(m.to_translation()) @ r.to_4x4()
            a = AI.load() if AI.collection() else None
            spot = np.array([context.scene.cursor.location[:]], dtype=float)
            if a is not None:
                w = a.main()
                spot = LN.to_blender(a.pos[w[np.linalg.norm(
                    a.pos[w] - LN.to_rf2(np.array(ob.matrix_basis.to_translation())), axis=1).argmin()]])[None]
            old = ob.rf2_cam.zones
            ob.rf2_cam.zones = _zone_object(ob.name + " Zones", LN.to_rf2(spot), np.array([25.0]), zcoll,
                                            context.scene.rf2_track_tools.line_thickness)
            bpy.data.objects.remove(old)
            _activate(context, ob)
            show_zones(context, coll, "ACTIVE", ob)
        return {"FINISHED"}


class RF2_OT_cam_copy(Operator):
    """Copy this camera together with its zones"""
    bl_idname = "rf2.cam_copy"
    bl_label = "Copy Camera"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return _active(context) is not None

    def execute(self, context):
        src = _active(context)
        with LN.object_mode(context):
            ob = src.copy()
            ob.data = src.data.copy()
            src.users_collection[0].objects.link(ob)
            ob.rf2_cam.uid = -1
            z = src.rf2_cam.zones
            if z is not None:
                c = z.copy()
                c.data = z.data.copy()
                (z.users_collection[0] if z.users_collection else src.users_collection[0]).objects.link(c)
                ob.rf2_cam.zones = c
            _activate(context, ob)
            show_zones(context, collection(), "ACTIVE", ob)
        return {"FINISHED"}


class VIEW3D_PT_rf2_cam(Panel):
    bl_label = "rF2 Cameras (CAM)"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "rFactor 2"
    bl_order = 3
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        l = self.layout
        row = l.row(align=True)
        row.operator(AI.RF2_OT_track_file_load.bl_idname, text="Load Cameras of Track", icon="IMPORT").kind = "cam"
        row.operator(IMPORT_OT_rf2_cam.bl_idname, text="", icon="FILE_FOLDER")
        l.operator(RF2_OT_cam_add.bl_idname, icon="ADD")
        coll = collection()
        if coll is None:
            return
        row = l.row(align=True)
        row.operator(RF2_OT_cam_step.bl_idname, text="Previous", icon="TRIA_LEFT").step = -1
        row.operator(RF2_OT_cam_step.bl_idname, text="Next", icon="TRIA_RIGHT").step = 1
        row = l.row(align=True)
        row.label(text="Zones:")
        for m, t in (("ACTIVE", "This"), ("ALL", "All"), ("NONE", "None")):
            row.operator(RF2_OT_cam_zones.bl_idname, text=t).mode = m
        ob = _active(context)
        if ob is None:
            l.label(text="Select a camera to edit it.")
        else:
            st = ob.rf2_cam
            box = l.box()
            box.prop(st, "name")
            box.prop(st, "kind")
            row = box.row(align=True)
            row.operator(RF2_OT_cam_view.bl_idname, icon="VIEW_CAMERA")
            row.operator(RF2_OT_cam_copy.bl_idname, text="Copy", icon="DUPLICATE")
            col = box.column(align=True)
            col.operator(RF2_OT_cam_zones_edit.bl_idname, icon="EDITMODE_HLT")
            col.operator(RF2_OT_cam_radius.bl_idname, icon="MESH_CIRCLE")
            col.operator(RF2_OT_cam_zones_track.bl_idname, icon="CURVE_PATH")
            col = box.column(align=True)
            for e in st.entries:
                k = e.key.lower()
                if e.key and e.key != ZONES and k not in ("position", "orientation") \
                        and (st.show_all or k not in HIDDEN):
                    col.prop(e, "value", text=e.key)
            box.prop(st, "show_all")
        row = l.row(align=True)
        row.label(text="Render:", icon="RENDER_STILL")
        for m, t in (("ACTIVE", "This"), ("SELECTED", "Selected"), ("ALL", "All")):
            row.operator(RF2_OT_cam_render.bl_idname, text=t).scope = m
        l.operator(EXPORT_OT_rf2_cam.bl_idname, text="Export CAM", icon="EXPORT")


props = (RF2CamEntry, RF2Camera)
classes = (IMPORT_OT_rf2_cam, EXPORT_OT_rf2_cam, RF2_OT_cam_view, RF2_OT_cam_render, RF2_OT_cam_step, RF2_OT_cam_zones,
           RF2_OT_cam_zones_edit, RF2_OT_cam_radius, RF2_OT_cam_zones_track, RF2_OT_cam_add, RF2_OT_cam_copy,
           VIEW3D_PT_rf2_cam)
