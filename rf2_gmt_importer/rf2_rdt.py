# SPDX-License-Identifier: GPL-3.0-or-later
"""One panel for everything around the road details map (roadDetailsMap, "RDT"): lists all materials that
use one and edits their dust, rubber and mapping values. The fields are the ones of the material panel."""

import copy
import json

import bpy
from bpy.props import BoolProperty, StringProperty
from bpy.types import Operator, Panel

from . import rf2_matjson as MJ
from . import rf2_shaders as SH

SLOT = "roadDetailsMap"
_cache = {}


def _json(mat):
    """Read-only JSON of a material; parsed again only when its text changed (panels redraw often)."""
    raw = mat.get("rf2_json")
    if not raw:
        return None
    hit = _cache.get(mat.name)
    if hit is None or hit[0] != raw:
        try:
            hit = (raw, json.loads(raw))
        except ValueError:
            return None
        _cache[mat.name] = hit
    return hit[1]


def rdt_entry(d):
    for t in d.get("textures") or []:
        if str(t.get("Name", "")).lower() == SLOT.lower() and t.get("Texture") and not t.get("inactive"):
            return t
    return None


def uses_rdt(d):
    return (d.get("preprocessorFlags") or {}).get("ROADDETAILSMAP", "@Undef") != "@Undef" and rdt_entry(d) is not None


def materials():
    """(materials with a road details map, materials whose shader could use one)"""
    used, free = [], []
    for m in bpy.data.materials:
        d = _json(m) if m.users else None
        if d is None or SH.slot(d.get("shader", ""), SLOT) is None:
            continue
        (used if uses_rdt(d) else free).append(m)
    return used, free


def _params(d):
    return (d.get("parameters") or {}).get("cbParameters") or {}


def _store(mat, d, scene):
    MJ.set_json(mat, d)
    MJ.build_entries(mat)
    if mat.get("rf2_preview"):
        MJ.rebuild_preview(mat, scene)


class RF2_OT_rdt_load(Operator):
    """Load the editing fields of all listed materials"""
    bl_idname = "rf2.rdt_load"
    bl_label = "Load Fields"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        for m in materials()[0]:
            if not MJ.entries_in_sync(m):
                MJ.build_entries(m)
        return {"FINISHED"}


class RF2_OT_rdt_copy(Operator):
    """Copy values of this material to all other materials with a road details map"""
    bl_idname = "rf2.rdt_copy"
    bl_label = "Copy to All"
    bl_options = {"REGISTER", "UNDO"}

    material: StringProperty(options={"HIDDEN"})
    dust: BoolProperty(name="Dust", default=True, description="Strength, colour and surface of the dust")
    groove: BoolProperty(name="Rubber", default=False, description="Colour and surface of the rubber")
    texture: BoolProperty(name="Road Details Texture and Mapping", default=False)

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        src = bpy.data.materials.get(self.material)
        s = MJ.get_json(src) if src else None
        if s is None or not uses_rdt(s):
            return {"CANCELLED"}
        n = 0
        for m in materials()[0]:
            if m == src:
                continue
            d = MJ.get_json(m)
            old = json.dumps(d)
            for on, group in ((self.dust, "Dust"), (self.groove, "Groove")):
                a, b = _params(s).get(group), _params(d).get(group)
                if on and isinstance(a, dict) and isinstance(b, dict):
                    b.update({k: copy.deepcopy(v) for k, v in a.items() if k in b})
            if self.texture:
                copy_mapping(s, d)
            if json.dumps(d) != old:
                _store(m, d, context.scene)
                n += 1
        self.report({"INFO"}, "%d material(s) changed" % n)
        return {"FINISHED"}


def copy_mapping(s, d):
    """Give d the road details texture, UV set and scale of s."""
    entry = copy.deepcopy(rdt_entry(s))
    if rdt_entry(d) is None:
        SH.add_texture(d, SLOT, entry["Texture"])
    old = rdt_entry(d)
    entry["TexChannel"] = old.get("TexChannel", entry.get("TexChannel", 0))
    old.clear()
    old.update(entry)
    pf, ps = d.get("preprocessorFlags") or {}, s.get("preprocessorFlags") or {}
    for k in ("ROADDETAILSMAP", "ROADDETAILSUV"):
        if k in ps:
            pf[k] = ps[k]
    d["preprocessorFlags"] = dict(sorted(pf.items()))
    scale = (_params(s).get("UV_Scale") or {}).get("RoadDetails")
    cb = _params(d)
    if scale is not None and cb:
        uv = cb.get("UV_Scale") or {}
        uv["RoadDetails"] = copy.deepcopy(scale)
        cb["UV_Scale"] = dict(sorted(uv.items(), key=lambda kv: (kv[0][:1].islower(), kv[0])))


def usual_source():
    """A material with the road details texture that most materials use."""
    by_tex = {}
    for m in materials()[0]:
        by_tex.setdefault(str(rdt_entry(_json(m))["Texture"]).lower(), []).append(m)
    return max(by_tex.values(), key=len)[0] if by_tex else None


class RF2_OT_rdt_enable(Operator):
    """Use the road details map on this material: texture and mapping as on most other materials"""
    bl_idname = "rf2.rdt_enable"
    bl_label = "Use Road Details Map"
    bl_options = {"REGISTER", "UNDO"}

    material: StringProperty(options={"HIDDEN"})

    def execute(self, context):
        m = bpy.data.materials.get(self.material)
        d, src = (MJ.get_json(m) if m else None), usual_source()
        if d is None or src is None:
            self.report({"WARNING"}, "No material with a road details map to copy from")
            return {"CANCELLED"}
        copy_mapping(MJ.get_json(src), d)
        _store(m, d, context.scene)
        m.rf2.show_rdt = True
        self.report({"INFO"}, "Texture and mapping copied from %s" % src.name)
        return {"FINISHED"}


class RF2_OT_rdt_disable(Operator):
    """Take the road details map off this material"""
    bl_idname = "rf2.rdt_disable"
    bl_label = "Remove Road Details Map"
    bl_options = {"REGISTER", "UNDO"}

    material: StringProperty(options={"HIDDEN"})

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        m = bpy.data.materials.get(self.material)
        d = MJ.get_json(m) if m else None
        e = rdt_entry(d) if d else None
        if e is None:
            return {"CANCELLED"}
        SH.remove_texture(d, next(i for i, t in enumerate(d["textures"]) if t is e))
        _store(m, d, context.scene)
        return {"FINISHED"}


class RF2_OT_rdt_select(Operator):
    """Select all objects that use this material"""
    bl_idname = "rf2.rdt_select"
    bl_label = "Select Objects"
    bl_options = {"REGISTER", "UNDO"}

    material: StringProperty(options={"HIDDEN"})

    def execute(self, context):
        m = bpy.data.materials.get(self.material)
        obs = [o for o in context.view_layer.objects if o.type == "MESH" and o.visible_get()
               and any(sl.material == m for sl in o.material_slots)]
        if m is None or not obs:
            self.report({"WARNING"}, "No visible object uses this material")
            return {"CANCELLED"}
        for o in context.view_layer.objects:
            if o.select_get():
                o.select_set(False)
        for o in obs:
            o.select_set(True)
            for i, sl in enumerate(o.material_slots):
                if sl.material == m:
                    o.active_material_index = i
                    break
        context.view_layer.objects.active = obs[0]
        return {"FINISHED"}


# (heading, [(path below the JSON root, label)])
CB = ("parameters", "cbParameters")
FIELDS = (
    ("Dust", ((CB + ("Dust", "OverallScale"), "Strength"),
              (CB + ("Dust", "Albedo"), "Colour"),
              (CB + ("Dust", "Roughness"), "Roughness"),
              (CB + ("Dust", "MarbleScale"), "Dust from RealRoad Marbles"),
              (CB + ("UV_Scale", "MarbleDust"), "Pattern Scale"),
              (("preprocessorFlags", "DUSTEFFECTS"), "Dust On"))),
    ("Rubber", ((CB + ("Groove", "Albedo"), "Colour"),
                (CB + ("Groove", "Roughness"), "Roughness"),
                (CB + ("UV_Scale", "Groove"), "Pattern Scale"),
                (("preprocessorFlags", "GROOVEUV"), "Pattern UV"),
                (("preprocessorFlags", "RRGROOVE"), "RealRoad Rubber"),
                (("preprocessorFlags", "RRMARBLES"), "RealRoad Marbles"))),
)


def _draw_material(layout, mat, d):
    st = mat.rf2
    box = layout.box()
    row = box.row(align=True)
    row.prop(st, "show_rdt", text=mat.name, icon="TRIA_DOWN" if st.show_rdt else "TRIA_RIGHT", emboss=False)
    if MJ.is_modified(mat):
        row.label(text="", icon="FILE_TICK")
    row.operator(RF2_OT_rdt_select.bl_idname, text="", icon="RESTRICT_SELECT_OFF").material = mat.name
    row.operator(RF2_OT_rdt_copy.bl_idname, text="", icon="PASTEDOWN").material = mat.name
    row.operator(RF2_OT_rdt_disable.bl_idname, text="", icon="X").material = mat.name
    if not MJ.entries_in_sync(mat):
        if st.show_rdt:
            box.operator(RF2_OT_rdt_load.bl_idname, icon="FILE_REFRESH")
        return
    by_path = {tuple(json.loads(e.path)): e for e in st.entries}
    strength = by_path.get(FIELDS[0][1][0][0])
    if not st.show_rdt:
        if strength is not None:
            box.prop(strength, "f", text="Dust Strength")
        return
    for title, fields in FIELDS:
        col = box.column(align=True)
        col.label(text=title)
        for path, label in fields:
            e = by_path.get(path)
            if e is not None:
                MJ._draw_entry(col, e, label)
    col = box.column(align=True)
    col.label(text="Road Details Map")
    ti = next((i for i, t in enumerate(d["textures"]) if t is rdt_entry(d)), -1)
    e = by_path.get(("textures", ti, "Texture"))
    if e is not None:
        MJ._draw_entry(col, e, "Texture")
    e = by_path.get(("preprocessorFlags", "ROADDETAILSUV"))
    if e is not None:
        MJ._draw_entry(col, e, "UV")
    scale = (_params(d).get("UV_Scale") or {}).get("RoadDetails")
    world = (d.get("preprocessorFlags") or {}).get("ROADDETAILSUV") == "WorldPlanar"
    if world and isinstance(scale, list) and len(scale) == 2 and all(scale):
        # shown as metres: the scale itself is too small for a number field and must stay exact
        col.label(text="Covers %s x %s m" % tuple("%g" % round(1.0 / abs(x), 3) for x in scale))
    else:
        e = by_path.get(CB + ("UV_Scale", "RoadDetails"))
        if e is not None:
            MJ._draw_entry(col, e, "Scale")


def draw(layout, context):
    used, free = materials()
    ps = getattr(context.scene, "rf2_preview_settings", None)
    if ps is not None and used:
        layout.prop(ps, "road_details", text="Show in Preview")
    if not used:
        layout.label(text="No material uses a road details map.")
    groups = {}
    for m in used:
        d = _json(m)
        groups.setdefault(str(rdt_entry(d)["Texture"]), []).append((m, d))
    for tex in sorted(groups, key=str.lower):
        layout.label(text="%s  (%d)" % (tex, len(groups[tex])), icon="TEXTURE")
        for m, d in sorted(groups[tex], key=lambda x: x[0].name.lower()):
            _draw_material(layout, m, d)
    if free and used and ps is not None:
        box = layout.box()
        box.prop(ps, "show_without_rdt", text="Without Road Details Map (%d)" % len(free),
                 icon="TRIA_DOWN" if ps.show_without_rdt else "TRIA_RIGHT", emboss=False)
        if ps.show_without_rdt:
            for m in sorted(free, key=lambda x: x.name.lower()):
                row = box.row(align=True)
                row.label(text=m.name, icon="MATERIAL")
                row.operator(RF2_OT_rdt_select.bl_idname, text="", icon="RESTRICT_SELECT_OFF").material = m.name
                row.operator(RF2_OT_rdt_enable.bl_idname, text="Use", icon="ADD").material = m.name


class VIEW3D_PT_rf2_rdt(Panel):
    bl_label = "rF2 Road Details (RDT)"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "rFactor 2"
    bl_order = 1

    def draw(self, context):
        draw(self.layout, context)


class SCENE_PT_rf2_rdt(Panel):
    bl_label = "rFactor 2 Road Details (RDT)"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "scene"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        draw(self.layout, context)


classes = (RF2_OT_rdt_load, RF2_OT_rdt_copy, RF2_OT_rdt_enable, RF2_OT_rdt_disable, RF2_OT_rdt_select,
           VIEW3D_PT_rf2_rdt, SCENE_PT_rf2_rdt)


def register():
    for c in classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
    _cache.clear()
