# SPDX-License-Identifier: GPL-3.0-or-later
"""Material editor in the 3D View sidebar, one panel for the track and one for cars. Order, names, value ranges and
drop-down lists are those of rFactor 2's own Material Editor."""

import json
import os

import bpy
from bpy.props import BoolProperty, EnumProperty, IntProperty, PointerProperty, StringProperty
from bpy.types import Operator, Panel, PropertyGroup, UIList

from . import rf2_materials
from . import rf2_matjson as MJ
from . import rf2_rdt
from . import rf2_shaders as SH
from .rf2_vehicle import CAR

FILTERS = (("Anisotropic", "CUBETF_ANISOTROPIC"), ("Trilinear", "CUBETF_TRILINEAR"), ("Default", ""))
FLAGS = (("Chroma Transparency", "CUBETF_CHROMAKEY"), ("No Detail Reduction", "CUBETF_NOREDUCEDETAIL"))


def belongs(mat, car):
    if mat.get(CAR):
        return car
    return not car and bool(mat.get("gmt_name") or mat.get("rf2_json"))


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------

class RF2_UL_materials(UIList):
    bl_idname = "RF2_UL_materials"

    def draw_item(self, context, layout, data, item, icon, active_data, active_prop, index):
        row = layout.split(factor=0.62, align=True)
        row.label(text=item.name, icon="MATERIAL" if MJ.has_json(item) else "DOT", translate=False)
        row = row.row(align=True)
        sub = row.row()
        sub.active = False
        sub.label(text=str(item.get("rf2_shader") or item.get("gmt_shader") or ""), translate=False)
        if MJ.has_json(item) and MJ.is_modified(item):
            row.label(text="", icon="FILE_TICK")

    def filter_items(self, context, data, propname):
        items, H = getattr(data, propname), bpy.types.UI_UL_list
        want = self.filter_name.lower()
        car = self.list_id == "car"
        flags = [self.bitflag_filter_item if belongs(m, car) and (
            not want or want in m.name.lower() or want in str(m.get("rf2_shader") or m.get("gmt_shader") or "").lower())
            else 0 for m in items]
        return flags, H.sort_items_by_name(items, "name")


def _index(prop):
    def get(self):
        m = getattr(self, prop)
        return bpy.data.materials.find(m.name) if m is not None else -1

    def put(self, i):
        setattr(self, prop, bpy.data.materials[i] if 0 <= i < len(bpy.data.materials) else None)
    return IntProperty(get=get, set=put)


class RF2MaterialEditor(PropertyGroup):
    track: PointerProperty(type=bpy.types.Material)
    car: PointerProperty(type=bpy.types.Material)
    track_index: _index("track")
    car_index: _index("car")
    pictures: BoolProperty(name="Texture Pictures", default=True,
                           description="Show a small picture of every texture")


# ---------------------------------------------------------------------------
# operators
# ---------------------------------------------------------------------------

class RF2_OT_editor_pick(Operator):
    """Edit the material of the active object (in Edit Mode: of the active face)"""
    bl_idname = "rf2.editor_pick"
    bl_label = "Material of Active Object"
    car: BoolProperty(options={"HIDDEN"})

    @classmethod
    def poll(cls, context):
        return MJ._active_mat(context) is not None

    def execute(self, context):
        mat = MJ._active_mat(context)
        if not belongs(mat, self.car):
            self.report({"WARNING"}, "%s is not a material of %s" % (mat.name, "a car" if self.car else "the track"))
            return {"CANCELLED"}
        setattr(context.scene.rf2_material_editor, "car" if self.car else "track", mat)
        return {"FINISHED"}


class RF2_OT_json_group(MJ._MatOperator, Operator):
    """Open or close this group"""
    bl_idname = "rf2.json_group"
    bl_label = "Open / Close"
    bl_options = {"INTERNAL"}
    group: StringProperty()

    def execute(self, context):
        st = self.material(context).rf2
        have = [g for g in st.flipped.split("|") if g]
        st.flipped = "|".join(g for g in have if g != self.group) if self.group in have else "|".join(have + [self.group])
        return {"FINISHED"}


def _changed(mat, d, scene):
    MJ.set_json(mat, d)
    MJ.build_entries(mat)
    if mat.get("rf2_preview"):
        MJ.rebuild_preview(mat, scene)


class RF2_OT_json_texture_flag(MJ._MatOperator, Operator):
    """Change this setting of the texture"""
    bl_idname = "rf2.json_texture_flag"
    bl_label = "Texture Setting"
    bl_options = {"REGISTER", "UNDO", "INTERNAL"}
    index: IntProperty()
    kind: EnumProperty(items=[("FILTER", "Filter", ""), ("FLAG", "Flag", "")])
    flag: StringProperty()

    def execute(self, context):
        mat = self.material(context)
        d = MJ.get_json(mat)
        if d is None or not 0 <= self.index < len(d.get("textures") or []):
            return {"CANCELLED"}
        t = d["textures"][self.index]
        fl = [f for f in t.get("Flags") or []]
        if self.kind == "FILTER":
            fl = [f for f in fl if f not in (x[1] for x in FILTERS)] + ([self.flag] if self.flag else [])
        elif self.flag == "CUBETF_CHROMAKEY" and t is rf2_materials.albedo_entry(d):
            mat.rf2.cutout = self.flag not in fl       # also switches the GMT material
            return {"FINISHED"}
        elif self.flag in fl:
            fl.remove(self.flag)
        else:
            fl.append(self.flag)
        t["Flags"] = fl
        _changed(mat, d, context.scene)
        return {"FINISHED"}


class RF2_OT_json_texture_default(MJ._MatOperator, Operator):
    """Remove the texture from this slot, so that the shader's default is used"""
    bl_idname = "rf2.json_texture_default"
    bl_label = "Set Default"
    bl_options = {"REGISTER", "UNDO"}
    index: IntProperty()

    def execute(self, context):
        mat = self.material(context)
        d = MJ.get_json(mat)
        if d is None or not 0 <= self.index < len(d.get("textures") or []):
            return {"CANCELLED"}
        t = d["textures"][self.index]
        t["Texture"] = ""
        SH.update_map_flags(d, [t.get("Name", "")])
        _changed(mat, d, context.scene)
        return {"FINISHED"}


class RF2_OT_json_download(MJ._MatOperator, Operator):
    """Write a copy of this material's JSON to a file of your choice"""
    bl_idname = "rf2.json_download"
    bl_label = "Download"
    filepath: StringProperty(subtype="FILE_PATH")
    filter_glob: StringProperty(default="*.json", options={"HIDDEN"})
    check_existing: BoolProperty(default=True, options={"HIDDEN"})

    def invoke(self, context, event):
        mat = self.material(context)
        path = MJ.material_json_path(mat, context.scene)
        self.filepath = os.path.basename(path) if path else MJ.material_rf2_name(mat) + ".json"
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        mat = self.material(context)
        text = MJ.json_text_for_export(mat, MJ.material_rf2_name(mat)) if mat else None
        if text is None:
            return {"CANCELLED"}
        path = bpy.path.ensure_ext(bpy.path.abspath(self.filepath), ".json")
        try:
            with open(path, "wb") as fh:
                fh.write(text.encode("utf-8"))
        except OSError as ex:
            self.report({"ERROR"}, str(ex))
            return {"CANCELLED"}
        self.report({"INFO"}, "Saved %s" % path)
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# drawing
# ---------------------------------------------------------------------------

def _op(layout, idname, mat, **kw):
    props = {k: kw.pop(k) for k in ("index", "flag", "kind", "group", "car") if k in kw}
    op = layout.operator(idname, **kw)
    op.mat_name = mat.name
    for k, v in props.items():
        setattr(op, k, v)
    return op


def _picture(mat, slot):
    """Image of a slot in the preview nodes."""
    nt = mat.node_tree
    for n in nt.nodes if nt else ():
        if n.type == "TEX_IMAGE" and n.image and n.label.startswith(slot + ": ") and not n.image.get("gmt_missing"):
            return n.image
    return None


def _usually_open(sec):
    if sec.startswith("StandardInfo"):
        return False
    parts = sec.split("/")
    return not (parts[0] == "cbMaterialExt" and len(parts) > 1 and parts[1] != "Black")


def draw_editor(layout, context, mat):
    """The page of one material."""
    st = mat.rf2
    d = MJ.get_json(mat) if MJ.has_json(mat) else None
    if d is None:
        layout.label(text="Shader: %s" % (mat.get("gmt_shader") or "?"), translate=False)
        layout.label(text="Material without JSON: all values are in the GMT", icon="INFO")
        layout.prop(st, "cutout")
        _op(layout, "rf2.json_create", mat, icon="ADD")
        _op(layout, "rf2.json_load_file", mat, text="Upload File", icon="IMPORT")
        return
    col = layout.column(align=True)
    row = col.row(align=True)
    _op(row, "rf2.json_download", mat, icon="EXPORT")
    _op(row, "rf2.json_load_file", mat, text="Upload File", icon="IMPORT")
    row = col.row(align=True)
    _op(row, "rf2.json_preview", mat, text="Apply", icon="FILE_REFRESH")
    _op(row, "rf2.json_export_active", mat, text="Save To /ModDev", icon="FILE_TICK")
    _op(row, "rf2.json_revert", mat, text="", icon="LOOP_BACK")
    if not MJ.entries_in_sync(mat):
        _op(layout, "rf2.json_refresh", mat, text="Load fields for editing", icon="FILE_REFRESH")
        return
    groups = {}
    for e in st.entries:
        groups.setdefault(e.section, []).append(e)
    general = {e.label: e for e in groups.get("general", [])}

    box = layout.box()
    row = box.row(align=True)
    row.label(text="Shader:")
    _op(row, "rf2.json_change_shader", mat, text=str(d.get("shader", "?")), icon="DOWNARROW_HLT")
    if "refName" in general:
        MJ._draw_entry(box, general["refName"], "Mapper")
    path = MJ.material_json_path(mat, context.scene)
    box.label(text="Source: %s" % (path or "unknown - export to a folder"), translate=False)
    mod = MJ.is_modified(mat) or not mat.get("rf2_json_hash")
    box.label(text="Changed, not saved yet" if mod else "Saved", icon="ERROR" if mod else "CHECKMARK")

    def section(prop, title):
        b = layout.box()
        b.prop(st, prop, text=title, icon="TRIA_DOWN" if getattr(st, prop) else "TRIA_RIGHT", emboss=False)
        if not getattr(st, prop):
            return None
        b.use_property_split, b.use_property_decorate = True, False
        return b

    info = SH.flag_info(d.get("shader", ""))
    if info or groups.get("flags"):
        b = section("show_flags", "Shader Configuration")
        if b:
            col = b.column(align=True)
            for e in groups.get("flags", []):
                f = info.get(e.label)
                if f and f.first:
                    col.separator()
                MJ._draw_entry(col, e, f.label if f else e.label)
            _op(b, "rf2.json_flag_add", mat, icon="ADD")

    b = section("show_params", "Parameters")
    if b:
        flipped = set(st.flipped.split("|"))
        closed = []
        for sec, entries in groups.items():
            if not sec.startswith("param:"):
                continue
            name = sec[6:]
            if any(name.startswith(c + "/") for c in closed):
                continue
            is_open = _usually_open(name) != (name in flipped)
            if name == "StandardInfo" and not is_open:
                closed.append(name)
            g = b.box()
            _op(g, "rf2.json_group", mat, group=name, text=name.replace("cbParameters/", "").replace("cbMaterialExt/", ""),
                icon="TRIA_DOWN" if is_open else "TRIA_RIGHT", emboss=False, translate=False)
            if is_open:
                col = g.column(align=True)
                for e in entries:
                    MJ._draw_entry(col, e)

    b = section("show_general", "Material Parameters")
    if b:
        for key, title in (("srcBlend", "SrcBlend"), ("dstBlend", "DstBlend"), ("sortOffset", "Sort Offset"),
                           ("flags", "Flags")):
            if key in general:
                MJ._draw_entry(b, general[key], title)
        b.prop(st, "cutout")

    livery = json.loads(mat["rf2_livery"]) if mat.get("rf2_livery") else {}
    texs = list(d.get("textures") or [])
    b = section("show_textures", "Textures")
    if b:
        b.use_property_split = False
        ed = getattr(context.scene, "rf2_material_editor", None)
        named = {k.lower() for k in livery}
        for k, v in livery.items():
            row = b.row()
            img = _picture(mat, k) if ed is None or ed.pictures else None
            if img is not None:
                row.template_icon(icon_value=row.icon(img), scale=3.0)
            c = row.column()
            c.label(text=k, icon="TEXTURE", translate=False)
            c.label(text=v + "  (livery)", translate=False)
        for i, t in enumerate(texs):
            if str(t.get("Name", "")).lower() in named and not st.show_advanced:
                continue
            _draw_texture(b, mat, d, st, ed, groups, i, t)
        row = b.row()
        _op(row, "rf2.json_texture_add", mat, icon="ADD")
        row.prop(st, "show_advanced", text="All Fields")
        if ed is not None:
            b.prop(ed, "pictures")

    others = [s for s in groups if s.startswith("other")]
    if others:
        b = section("show_other", "Other")
        if b:
            for sec in others:
                for e in groups[sec]:
                    MJ._draw_entry(b, e)

    b = layout.box()
    b.label(text="Preview in Blender", icon="SHADING_RENDERED")
    b.prop(st, "auto_preview", text="Update Automatically")
    if rf2_materials.frame_count(d) > 1:
        b.prop(st, "preview_frame")
    _op(b, "rf2.json_preview_all", mat, text="Update All Materials", icon="FILE_REFRESH")
    ps = getattr(context.scene, "rf2_preview_settings", None)
    if ps is not None:
        row = b.row(align=True)
        row.prop(ps, "road_details", toggle=True)
        row.prop(ps, "night", toggle=True)
        b.prop(ps, "emission_scale")


def _draw_texture(layout, mat, d, st, ed, groups, i, t):
    if not st.show_advanced and (t.get("runtime") or t.get("inactive") or SH.is_stub(t)):
        return                                     # the Material Editor does not list these either
    name = str(t.get("Name", ""))
    box = layout.box()
    head = box.row(align=True)
    head.label(text="%s (%s): %s" % (name, str(t.get("StageType", "")).lower()[8:] or "?", t.get("Texture") or "default"),
               translate=False)
    if t.get("hasDefault"):
        _op(head, "rf2.json_texture_default", mat, index=i)
    _op(head, "rf2.json_texture_remove", mat, text="", icon="X", index=i)
    row = box.row()
    img = _picture(mat, name) if ed is None or ed.pictures else None
    if img is not None:
        row.template_icon(icon_value=row.icon(img), scale=4.5)
    col = row.column(align=True)
    entries = {e.label: e for e in groups.get("tex:%d" % i, [])}
    if "Texture" in entries:
        r = col.row(align=True)
        r.prop(entries["Texture"], "s", text="File")
        _op(r, "rf2.json_texture_pick", mat, text="", icon="FILEBROWSER", index=i)
    flags = t.get("Flags") or []
    now = next((label for label, f in FILTERS if f in flags), "Default")
    r = col.row(align=True)
    for label, f in FILTERS:
        _op(r, "rf2.json_texture_flag", mat, text=label, depress=label == now, index=i, kind="FILTER", flag=f)
    for label, f in FLAGS:
        _op(col, "rf2.json_texture_flag", mat, text=label, index=i, kind="FLAG", flag=f, emboss=False,
            icon="CHECKBOX_HLT" if f in flags else "CHECKBOX_DEHLT")
    if st.show_advanced:
        col = box.column(align=True)
        for e in groups.get("tex:%d" % i, []):
            if e.label not in ("Texture", "Flags"):
                MJ._draw_entry(col, e)


def _draw_panel(layout, context, car):
    ed = context.scene.rf2_material_editor
    if not any(belongs(m, car) for m in bpy.data.materials):
        layout.label(text="Import a vehicle first" if car else "Import a track (SCN) first", icon="INFO")
        return
    key = "car" if car else "track"
    layout.template_list("RF2_UL_materials", key, bpy.data, "materials", ed, key + "_index", rows=7)
    mat = getattr(ed, key)
    row = layout.row(align=True)
    row.operator("rf2.editor_pick", icon="EYEDROPPER").car = car
    if mat is None:
        return
    row.operator(rf2_rdt.RF2_OT_rdt_select.bl_idname, text="Select Objects",
                 icon="RESTRICT_SELECT_OFF").material = mat.name
    layout.label(text="Material - " + mat.name, icon="MATERIAL", translate=False)
    draw_editor(layout, context, mat)


class _Sidebar:
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "rF2 Materials"


class VIEW3D_PT_rf2_track_materials(_Sidebar, Panel):
    bl_label = "Track Materials"
    bl_order = 0

    def draw(self, context):
        _draw_panel(self.layout, context, False)


class VIEW3D_PT_rf2_car_materials(_Sidebar, Panel):
    bl_label = "Car Materials"
    bl_order = 1

    def draw(self, context):
        _draw_panel(self.layout, context, True)


classes = (RF2_UL_materials, RF2MaterialEditor, RF2_OT_editor_pick, RF2_OT_json_group, RF2_OT_json_texture_flag,
           RF2_OT_json_texture_default, RF2_OT_json_download, VIEW3D_PT_rf2_track_materials, VIEW3D_PT_rf2_car_materials)
