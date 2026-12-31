# SPDX-License-Identifier: GPL-3.0-or-later
"""Show the objects of a track like the game does: circuit detail (VisGroups), viewing distance (LODIn / LODOut)
and shadows (ShadowCaster, ShadowObject). Only changes what Blender shows; exports write every object as before."""

import contextlib
import json

import bpy
import numpy as np
from bpy.types import Operator
from mathutils import Vector

MARK = "rf2_vis_hidden"                     # hidden by this module and not by the user
SPECTATOR = "rf2_spectator"
SKIPPED = "rf2_skipped_spectators"          # scene: [[SCN path, [instance names], import options], ...] as JSON
# VisGroups say where an object is left out: 1 below Full, 2 below High, 4 below Medium. 8 is replaced by 16 on Low
DETAIL = {"FULL": 0, "HIGH": 1, "MEDIUM": 1 + 2, "LOW": 1 + 2 + 4 + 8}
SESSION = {"PRACTICE": 64, "RACE": 256}


def prop(ob, name):
    """SCN property of an object, without regard to upper and lower case"""
    v = ob.get("scn_" + name)
    if v is None:
        low = "scn_" + name.lower()
        v = next((ob[k] for k in ob.keys() if k.lower() == low), None)
    return None if v is None else str(v)


def _num(v, default):
    try:
        return float(str(v).strip("() \t"))
    except ValueError:
        return default


def lod(ob):
    """(LODIn, LODOut) in metres; the SCN wins over the GMT, 0 = no limit"""
    lo, hi = prop(ob, "LODIn"), prop(ob, "LODOut")
    a = _num(lo, 0.0) if lo is not None else float(ob.get("gmt_lod_in", 0.0) or 0.0)
    b = _num(hi, 0.0) if hi is not None else float(ob.get("gmt_lod", 0.0) or 0.0)
    return a, b if b > 0 else float("inf")


def track_objects(scene):
    return [o for o in scene.objects if o.type == "MESH" and ("scn_instance" in o or "rf2_merged_instance" in o)
            and not o.get("rf2_helper") and not o.get("rf2_vehicle")
            and (prop(o, "Render") or "True").strip().lower() != "false"]


def _boxes(obs):
    lo, hi = np.empty((len(obs), 3)), np.empty((len(obs), 3))
    for i, o in enumerate(obs):
        c = np.array([o.matrix_world @ Vector(v) for v in o.bound_box])
        lo[i], hi[i] = c.min(0), c.max(0)
    return lo, hi


def _stand_ins(obs, lods, ok):
    """Far models that have a nearer model of the same thing: it ends about where they begin and overlaps them"""
    lo, hi = _boxes(obs)
    a, b = np.array([l[0] for l in lods]), np.array([l[1] for l in lods])
    out = np.zeros(len(obs), bool)
    for i in np.flatnonzero((a > 0) & ok):
        near = ok & (a < a[i]) & (b >= 0.5 * a[i]) & (b <= 1.5 * a[i] + 1.0)
        out[i] = bool((near & (lo <= hi[i]).all(1) & (hi >= lo[i]).all(1)).any())
    return out


def apply(scene):
    """Hide and show the track objects as chosen in the panel. Returns the number of hidden objects"""
    st, obs = scene.rf2_track_tools, track_objects(scene)
    if not obs:
        return 0
    vis = np.array([int(_num(prop(o, "VisGroups"), 0)) for o in obs])
    ok = np.ones(len(obs), bool)
    if st.detail in DETAIL:
        ok &= (vis & DETAIL[st.detail]) == 0
        if st.detail != "LOW":
            ok &= (vis & 31) != 16
    ok &= (vis & SESSION.get(st.session, 0)) == 0
    if not st.crowd:
        ok &= ~np.array([bool(o.get(SPECTATOR)) for o in obs])
    lods = [lod(o) for o in obs]
    show = ok.copy()
    if st.lod == "BEST":
        show &= ~_stand_ins(obs, lods, ok)
    elif st.lod == "CAMERA" and scene.camera is not None:
        eye = np.array(scene.camera.matrix_world.translation)
        lo, hi = _boxes(obs)
        d = np.linalg.norm((lo + hi) / 2 - eye, axis=1)
        show &= np.array([l[0] <= x <= l[1] for l, x in zip(lods, d)])
    for o, on in zip(obs, show):
        if on and MARK in o:
            o.hide_viewport = o.hide_render = False
            del o[MARK]
        elif not on and MARK not in o and not (o.hide_viewport or o.hide_render):
            o.hide_viewport = o.hide_render = True
            o[MARK] = True
    return int((~show).sum())


def apply_shadows(ob):
    """ShadowObject: casts a shadow, but is not seen itself. Neither ShadowObject nor ShadowCaster: no shadow"""
    body = prop(ob, "ShadowObject") is not None
    ob.visible_shadow = body or prop(ob, "ShadowCaster") is not None
    ob.visible_camera = ob.visible_diffuse = ob.visible_glossy = ob.visible_transmission = not body


def update(self, context):
    apply(self.id_data)


@contextlib.contextmanager
def all_shown(scene):
    """For exports: Blender does not calculate modifiers of hidden objects"""
    obs = [o for o in scene.objects if o.get(MARK)]
    for o in obs:
        o.hide_viewport = False
    try:
        yield
    finally:
        for o in obs:
            o.hide_viewport = True


def skipped(scene):
    try:
        return json.loads(scene.get(SKIPPED, "[]"))
    except ValueError:
        return []


class RF2_OT_load_spectators(Operator):
    """Load the spectators that were left out when the SCN was imported"""
    bl_idname = "rf2.load_spectators"
    bl_label = "Load Spectators"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        scene, left, n = context.scene, [], 0
        for path, names, opts in skipped(scene):
            before = len(scene.objects)
            try:
                bpy.ops.import_scene.rf2_scn(filepath=path, only="\n".join(names), load_spectators=True, **opts)
            except (RuntimeError, TypeError) as ex:
                self.report({"WARNING"}, str(ex).strip())
            if len(scene.objects) == before:
                left.append([path, names, opts])
            n += len(scene.objects) - before
        if left:
            scene[SKIPPED] = json.dumps(left)
        elif SKIPPED in scene:
            del scene[SKIPPED]
        scene.rf2_track_tools.crowd = True
        self.report({"INFO"} if n else {"WARNING"}, "%d spectator object(s) loaded" % n)
        return {"FINISHED"} if n else {"CANCELLED"}


class RF2_OT_visibility_update(Operator):
    """Apply detail, viewing distance and shadow settings again, after the camera or SCN properties have changed"""
    bl_idname = "rf2.visibility_update"
    bl_label = "Update"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        if context.scene.rf2_track_tools.lod == "CAMERA" and context.scene.camera is None:
            self.report({"WARNING"}, "The scene has no active camera")
            return {"CANCELLED"}
        for o in track_objects(context.scene):
            apply_shadows(o)
        self.report({"INFO"}, "%d object(s) hidden" % apply(context.scene))
        return {"FINISHED"}


def draw(layout, st, scene):
    col = layout.column(align=True)
    col.prop(st, "session")
    col.prop(st, "detail")
    row = col.row(align=True)
    row.prop(st, "lod")
    row.operator(RF2_OT_visibility_update.bl_idname, text="", icon="FILE_REFRESH")
    if st.lod == "CAMERA" and scene.camera is None:
        layout.label(text="No active camera", icon="ERROR")


classes = (RF2_OT_visibility_update, RF2_OT_load_spectators)
