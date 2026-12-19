# SPDX-License-Identifier: GPL-3.0-or-later
"""rFactor 2 GMT / SCN importer for Blender."""

bl_info = {
    "name": "rFactor 2 GMT Import/Export",
    "author": "Claude",
    "version": (1, 3, 0),
    "blender": (4, 2, 0),
    "location": "File > Import/Export > rFactor 2",
    "description": "Import/export rFactor 2 GMT meshes, SCN scenes and material JSONs",
    "category": "Import-Export",
}

import os
import time

import bpy
from bpy.props import BoolProperty, CollectionProperty, FloatProperty, StringProperty
from bpy.types import Operator, OperatorFileListElement
from bpy_extras.io_utils import ImportHelper

from . import gmt_format, rf2_materials, rf2_export, rf2_matjson, rf2_scn

TEX_EXTS = (".dds", ".tga", ".png", ".bmp", ".jpg", ".jpeg")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

class _FileFinder:
    """Case-insensitive file lookup in a list of directories (cached)."""

    def __init__(self, dirs):
        self.dirs = []
        seen = set()
        for d in dirs:
            if not d:
                continue
            d = os.path.normpath(bpy.path.abspath(d))
            key = os.path.normcase(d)
            if key in seen or not os.path.isdir(d):
                continue
            seen.add(key)
            self.dirs.append(d)
        self._index = None

    def _build(self):
        self._index = {}
        for d in self.dirs:
            try:
                for fn in os.listdir(d):
                    self._index.setdefault(fn.lower(), os.path.join(d, fn))
            except OSError:
                pass

    def find(self, name, alt_exts=()):
        if self._index is None:
            self._build()
        base = os.path.basename(name.replace("\\", "/")).lower()
        hit = self._index.get(base)
        if hit:
            return hit
        stem = os.path.splitext(base)[0]
        for s in (base, stem):
            for ext in alt_exts:
                hit = self._index.get(s + ext)
                if hit:
                    return hit
        return None


def _norm_rel(p):
    return p.replace("\\", "/").strip().strip("/")


def find_locations_root(scn_dir, rel_paths, max_up=6):
    """Find the folder the SCN's SearchPath/MaterialPath entries are relative to.

    rFactor 2 resolves them relative to ModDev/Locations. We walk up from the SCN
    folder and pick the ancestor under which most of the paths exist.
    """
    rels = [_norm_rel(p) for p in rel_paths if _norm_rel(p) not in ("", ".")]
    best, best_score = None, 0
    d = os.path.normpath(scn_dir)
    for _ in range(max_up + 1):
        score = sum(1 for r in rels if os.path.isdir(os.path.join(d, *r.split("/"))))
        if score > best_score:
            best, best_score = d, score
        if os.path.basename(d).lower() == "locations" and score:
            break
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return best


def resolve_rel_dirs(root, rel_paths):
    out = []
    for p in rel_paths:
        r = _norm_rel(p)
        full = root if r in ("", ".") else os.path.join(root, *r.split("/"))
        if os.path.isdir(full):
            out.append(full)
    return out


def _texture_dirs(base_dir, extra):
    dirs = [extra, base_dir]
    parent = os.path.dirname(base_dir)
    dirs.append(parent)
    # typical mod layouts: sibling folders with textures (e.g. ../FBX, ../Maps, ../Textures)
    for d in (base_dir, parent):
        try:
            for sub in os.listdir(d):
                p = os.path.join(d, sub)
                if os.path.isdir(p) and sub.lower() in (
                        "maps", "textures", "texture", "tex", "dds", "fbx", "gmt", "gmts", "materials"):
                    dirs.append(p)
        except OSError:
            pass
    return dirs


def _get_material(gm, finder, cache, alpha, matlib=None, missing=None, flip_green=True,
                  json_preview=False):
    mdef = matlib.get(gm.name) if matlib is not None else None
    if mdef is not None:
        # the JSON is always stored losslessly; json_preview only decides how it looks in Blender
        key = ("json", gm.name.upper())
        mat = cache.get(key)
        if mat is None:
            if json_preview:
                mat = rf2_materials.build_material(
                    mdef, finder, TEX_EXTS, missing if missing is not None else set(), flip_green)
                mat["rf2_preview"] = True
            else:
                mat = _gmt_material(gm, finder, alpha)
            mat["gmt_name"] = gm.name
            mat["gmt_textures"] = ";".join(gm.textures)
            rf2_matjson.attach_json(mat, mdef["_raw"], mdef["_path"])
            rf2_matjson.build_entries(mat)
            cache[key] = mat
        return mat

    tex = gm.textures[0] if gm.textures else ""
    key = (gm.name.lower(), tex.lower())
    mat = cache.get(key)
    if mat is not None:
        return mat
    mat = _gmt_material(gm, finder, alpha)
    cache[key] = mat
    return mat


def _gmt_material(gm, finder, alpha):
    name = gm.name or "GMT_Material"
    mat = bpy.data.materials.new(name)
    mat["gmt_name"] = gm.name
    mat["gmt_shader"] = gm.shader
    mat["gmt_textures"] = ";".join(gm.textures)
    if not getattr(mat, "node_tree", None) or bpy.app.version < (5, 0, 0):
        mat.use_nodes = True
    nt = mat.node_tree
    bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf is not None:
        bsdf.inputs["Roughness"].default_value = 0.8

    for slot, tname in enumerate(gm.textures):
        path = finder.find(tname, TEX_EXTS)
        node = nt.nodes.new("ShaderNodeTexImage")
        node.location = (-450, 300 - slot * 300)
        node.label = tname
        if path:
            try:
                node.image = bpy.data.images.load(path, check_existing=True)
            except RuntimeError:
                node.image = None
        if node.image is None:
            img = bpy.data.images.get(tname) or bpy.data.images.new(tname, 8, 8)
            img["gmt_missing"] = True
            node.image = img
        if slot == 0 and bsdf is not None:
            nt.links.new(node.outputs["Color"], bsdf.inputs["Base Color"])
            if alpha:
                nt.links.new(node.outputs["Alpha"], bsdf.inputs["Alpha"])
                if hasattr(mat, "surface_render_method"):
                    mat.surface_render_method = "DITHERED"
                elif hasattr(mat, "blend_method"):
                    mat.blend_method = "HASHED"
        # further texture stages (normal/detail maps) are added but left unconnected
    return mat


def build_object(gmesh, name, context, collection, finder, mat_cache, opts, missing):
    import numpy as np

    pos = gmesh.positions
    if opts.scale != 1.0:
        pos = pos * opts.scale
    tris = gmesh.triangles
    nv = len(pos)
    nt = len(tris)

    me = bpy.data.meshes.new(name)
    me.vertices.add(nv)
    me.vertices.foreach_set("co", pos.ravel())
    me.loops.add(nt * 3)
    me.loops.foreach_set("vertex_index", tris.ravel())
    me.polygons.add(nt)
    me.polygons.foreach_set("loop_start", np.arange(0, nt * 3, 3, dtype=np.int32))

    # materials
    mats_used = sorted(set(gmesh.tri_material.tolist())) if nt else []
    slot_of = {}
    for mi in mats_used:
        if 0 <= mi < len(gmesh.materials):
            gm = gmesh.materials[mi]
            matlib = opts.matlib
            if matlib is None or matlib.get(gm.name) is None:
                for t in gm.textures:
                    if finder.find(t, TEX_EXTS) is None:
                        missing.add(t)
            mat = _get_material(gm, finder, mat_cache, opts.use_alpha, matlib, missing,
                                opts.flip_green, opts.use_json)
            rf2_export.store_material_block(mat, gm.raw)
        else:
            mat = None
        slot_of[mi] = len(me.materials)
        me.materials.append(mat)
    if nt and len(mats_used) > 1:
        lut = np.zeros(max(mats_used) + 1, np.int32)
        for mi, s in slot_of.items():
            lut[mi] = s
        me.polygons.foreach_set("material_index", lut[gmesh.tri_material])

    # UVs (per loop)
    uv_sets = gmesh.uvs if opts.all_uvs else gmesh.uvs[:1]
    flat_idx = tris.ravel()
    for k, uv in enumerate(uv_sets):
        layer = me.uv_layers.new(name=rf2_materials.UV_LAYER_NAMES[k])
        layer.data.foreach_set("uv", uv[flat_idx].ravel())

    if opts.vertex_colors and not np.all(gmesh.colors == 1.0):
        ca = me.color_attributes.new("Col", "BYTE_COLOR", "POINT")
        ca.data.foreach_set("color", gmesh.colors.ravel())

    me.update(calc_edges=True)
    me.validate(clean_customdata=False)

    if nt:
        me.polygons.foreach_set("use_smooth", np.ones(len(me.polygons), dtype=bool))
    if opts.custom_normals and nt and len(me.vertices) == nv:
        me.normals_split_custom_set_from_vertices(gmesh.normals.tolist())
    me.update()

    me["gmt_flags"] = int(gmesh.flags)
    me["gmt_name"] = gmesh.name

    ob = bpy.data.objects.new(name, me)
    collection.objects.link(ob)
    return ob


def import_gmt_file(path, context, collection, opts, mat_cache, finder=None, obj_name=None,
                    missing=None):
    gmesh = gmt_format.read_gmt(path)
    if finder is None:
        finder = _FileFinder(_texture_dirs(os.path.dirname(path), opts.texture_dir))
    name = obj_name or gmesh.name or os.path.splitext(os.path.basename(path))[0]
    if missing is None:
        missing = set()
    ob = build_object(gmesh, name, context, collection, finder, mat_cache, opts, missing)
    _tag_object(ob, path, gmesh)
    return ob


def _tag_object(ob, path, gmesh):
    """Remember where the object came from + a fingerprint for 'only modified' export."""
    ob["gmt_file"] = os.path.basename(path)
    ob["rf2_import_name"] = ob.name
    ob["gmt_source"] = os.path.abspath(path)
    ob["gmt_name"] = gmesh.name
    ob["gmt_lod"] = float(gmesh.lod_out)
    ob["gmt_hash"] = rf2_export.fingerprint(ob)


class _Opts:
    pass


def _collect_opts(op):
    o = _Opts()
    o.scale = op.global_scale
    o.all_uvs = op.import_all_uvs
    o.vertex_colors = op.import_vertex_colors
    o.custom_normals = op.use_custom_normals
    o.use_alpha = op.use_alpha
    o.texture_dir = op.texture_dir
    o.use_json = op.use_json_materials
    o.flip_green = op.flip_normal_green
    o.matlib = None
    return o


# ---------------------------------------------------------------------------
# operators
# ---------------------------------------------------------------------------

class _CommonProps:
    global_scale: FloatProperty(
        name="Scale", default=1.0, min=0.0001, max=1000.0,
        description="Scale factor (rFactor 2 units are metres)")
    import_all_uvs: BoolProperty(
        name="All UV Sets", default=True,
        description="Import every UV set stored in the GMT (otherwise only the first)")
    import_vertex_colors: BoolProperty(
        name="Vertex Colours", default=True,
        description="Import vertex colours when they are not plain white")
    use_custom_normals: BoolProperty(
        name="Custom Normals", default=True,
        description="Use the normals stored in the GMT (keeps the original smoothing)")
    use_alpha: BoolProperty(
        name="Texture Alpha", default=True,
        description="Connect the texture alpha channel to the material alpha")
    use_json_materials: BoolProperty(
        name="JSON Material Preview", default=False,
        description="Show materials as described by the rFactor 2 material JSON files (MaterialPath) "
                    "instead of the simple GMT material (approximation). The JSON data is always "
                    "imported and editable in Material Properties, whatever this is set to")
    flip_normal_green: BoolProperty(
        name="DirectX Normal Maps", default=True,
        description="Invert the green channel of normal maps (rF2 uses DirectX normal maps)")
    texture_dir: StringProperty(
        name="Texture Folder", subtype="DIR_PATH", default="",
        description="Additional folder to search for DDS textures. "
                    "The GMT folder, its parent and sibling folders are searched automatically")

    def draw_common(self, layout):
        col = layout.column()
        col.prop(self, "global_scale")
        col.prop(self, "import_all_uvs")
        col.prop(self, "import_vertex_colors")
        col.prop(self, "use_custom_normals")
        col.prop(self, "use_alpha")
        col.label(text="Texture folder (optional):")
        col.prop(self, "texture_dir", text="")
        box = layout.box()
        box.prop(self, "use_json_materials")
        sub = box.column()
        sub.active = self.use_json_materials
        sub.prop(self, "flip_normal_green")


def _report_missing(op, missing):
    if missing:
        names = sorted(missing)
        txt = ", ".join(names[:8]) + (" ..." if len(names) > 8 else "")
        op.report({"WARNING"}, "%d texture(s) not found: %s" % (len(names), txt))


class IMPORT_OT_rf2_gmt(Operator, ImportHelper, _CommonProps):
    """Import one or more rFactor 2 GMT mesh files"""
    bl_idname = "import_scene.rf2_gmt"
    bl_label = "Import rFactor 2 GMT"
    bl_options = {"REGISTER", "UNDO", "PRESET"}

    filename_ext = ".gmt"
    filter_glob: StringProperty(default="*.gmt", options={"HIDDEN"})
    files: CollectionProperty(type=OperatorFileListElement, options={"HIDDEN", "SKIP_SAVE"})
    directory: StringProperty(subtype="DIR_PATH", options={"HIDDEN", "SKIP_SAVE"})

    into_collection: BoolProperty(
        name="New Collection", default=True,
        description="Put the imported objects into a new collection when importing several files")
    material_dir: StringProperty(
        name="Material Folder", subtype="DIR_PATH", default="",
        description="Folder with rF2 material JSON files. A 'Materials' folder next to the "
                    "GMT folder is found automatically")

    def draw(self, context):
        self.draw_common(self.layout)
        if self.use_json_materials:
            self.layout.prop(self, "material_dir")
        self.layout.prop(self, "into_collection")

    def execute(self, context):
        paths = []
        if self.files and self.directory:
            paths = [os.path.join(self.directory, f.name) for f in self.files if f.name]
        if not paths:
            paths = [self.filepath]
        paths = [p for p in paths if p.lower().endswith(".gmt")]
        if not paths:
            self.report({"ERROR"}, "No .gmt files selected")
            return {"CANCELLED"}

        opts = _collect_opts(self)
        coll = context.collection or context.scene.collection
        if self.into_collection and len(paths) > 1:
            new = bpy.data.collections.new(os.path.basename(os.path.normpath(os.path.dirname(paths[0]))) or "GMT")
            coll.children.link(new)
            coll = new

        # material JSONs: always loaded when found (lossless), preview is optional
        mdirs = []
        for d in {os.path.dirname(p) for p in paths}:
            for root in (d, os.path.dirname(d)):
                cand = os.path.join(root, "Materials")
                if os.path.isdir(cand):
                    mdirs.append(cand)
        if self.material_dir:
            mdirs.insert(0, bpy.path.abspath(self.material_dir))
        opts.matlib = rf2_materials.MaterialLibrary(mdirs)
        if not len(opts.matlib):
            if opts.use_json:
                self.report({"WARNING"}, "No rF2 material JSON files found - using GMT materials")
            opts.matlib = None
        rf2_matjson.add_scene_dirs(context.scene, "rf2_material_dirs", mdirs)
        tdirs = set()
        for d in {os.path.dirname(p) for p in paths}:
            tdirs.update(_texture_dirs(d, opts.texture_dir))
        rf2_matjson.add_scene_dirs(context.scene, "rf2_tex_dirs", sorted(x for x in tdirs if x))

        t0 = time.time()
        mat_cache = {}
        finders = {}
        missing = set()
        objs = []
        failed = []
        wm = context.window_manager
        wm.progress_begin(0, len(paths))
        for i, p in enumerate(paths):
            d = os.path.dirname(p)
            if d not in finders:
                finders[d] = _FileFinder(_texture_dirs(d, opts.texture_dir))
            try:
                objs.append(import_gmt_file(p, context, coll, opts, mat_cache, finders[d],
                                            missing=missing))
            except (gmt_format.GMTError, OSError, ValueError) as ex:
                failed.append("%s: %s" % (os.path.basename(p), ex))
            wm.progress_update(i + 1)
        wm.progress_end()

        _select(context, objs)
        _report_missing(self, missing)
        for f in failed:
            self.report({"WARNING"}, f)
        self.report({"INFO"}, "Imported %d GMT file(s) in %.1fs" % (len(objs), time.time() - t0))
        return {"FINISHED"} if objs else {"CANCELLED"}


class IMPORT_OT_rf2_scn(Operator, ImportHelper, _CommonProps):
    """Import all GMT meshes referenced by an rFactor 2 SCN file"""
    bl_idname = "import_scene.rf2_scn"
    bl_label = "Import rFactor 2 Scene"
    bl_options = {"REGISTER", "UNDO", "PRESET"}

    filename_ext = ".scn"
    filter_glob: StringProperty(default="*.scn", options={"HIDDEN"})

    import_hidden: BoolProperty(
        name="Non-render Objects", default=True,
        description="Also import instances with Render=False (timing lines, collision helpers). "
                    "They are placed in a separate collection, hidden in renders")

    locations_dir: StringProperty(
        name="Locations Folder", subtype="DIR_PATH", default="",
        description="Folder the SCN's SearchPath entries are relative to "
                    "(rFactor 2: ...\\ModDev\\Locations). Leave empty to detect it automatically")

    def draw(self, context):
        layout = self.layout
        layout.label(text="Locations folder (empty = auto):")
        layout.prop(self, "locations_dir", text="")
        self.draw_common(layout)
        layout.prop(self, "import_hidden")

    def execute(self, context):
        scn_path = self.filepath
        try:
            scn = gmt_format.read_scn(scn_path)
        except OSError as ex:
            self.report({"ERROR"}, str(ex))
            return {"CANCELLED"}
        instances, mas_files = scn.instances, scn.mas_files

        opts = _collect_opts(self)
        base = os.path.dirname(scn_path)

        # resolve SearchPath / MaterialPath relative to the Locations folder
        loc_root = bpy.path.abspath(self.locations_dir) if self.locations_dir else ""
        if loc_root and not os.path.isdir(loc_root):
            self.report({"WARNING"}, "Locations folder not found: %s" % loc_root)
            loc_root = ""
        if not loc_root and (scn.search_paths or scn.material_paths):
            loc_root = find_locations_root(base, scn.search_paths + scn.material_paths) or ""
        search_dirs = resolve_rel_dirs(loc_root, scn.search_paths) if loc_root else []
        if scn.search_paths and not search_dirs:
            self.report({"WARNING"}, "SearchPath entries could not be resolved - set the "
                                     "Locations folder in the import options")
        elif loc_root:
            self.report({"INFO"}, "Locations folder: %s (%d search paths)" % (loc_root, len(search_dirs)))

        dirs = [base] + search_dirs
        mesh_finder = _FileFinder(dirs + _texture_dirs(base, ""))
        tex_finder = _FileFinder([opts.texture_dir] + dirs + _texture_dirs(base, ""))

        # material JSONs (MaterialPath): always loaded losslessly, preview optional
        mdirs = resolve_rel_dirs(loc_root, scn.material_paths) if loc_root else []
        mdirs += [os.path.join(d, "Materials") for d in dirs if os.path.isdir(os.path.join(d, "Materials"))]
        opts.matlib = rf2_materials.MaterialLibrary(mdirs)
        if not len(opts.matlib):
            if opts.use_json:
                self.report({"WARNING"}, "No rF2 material JSON files found (MaterialPath) - "
                                         "using GMT materials")
            opts.matlib = None

        # remember everything needed for a lossless SCN / JSON export later
        sc = context.scene
        with open(scn_path, "rb") as fh:
            raw = fh.read()
        scn_text = raw.decode("latin-1")
        txt = bpy.data.texts.new("rf2_" + os.path.basename(scn_path))
        txt.from_string(scn_text.replace("\r\n", "\n"))
        sc["rf2_scn_text"] = txt.name
        sc["rf2_scn_path"] = os.path.abspath(scn_path)
        sc["rf2_scn_crlf"] = "\r\n" in scn_text
        sc["rf2_locations_root"] = loc_root
        rf2_matjson.add_scene_dirs(sc, "rf2_material_dirs", mdirs)
        rf2_matjson.add_scene_dirs(sc, "rf2_tex_dirs", [opts.texture_dir] + dirs + _texture_dirs(base, ""))
        imported_names = []

        scene_name = os.path.splitext(os.path.basename(scn_path))[0]
        root = bpy.data.collections.new(scene_name)
        (context.collection or context.scene.collection).children.link(root)
        hidden_coll = None

        t0 = time.time()
        mat_cache = {}
        missing_tex = set()
        missing_mesh = []
        failed = []
        objs = []
        loaded = {}

        jobs = [(inst, mf) for inst in instances for mf in inst.mesh_files]
        wm = context.window_manager
        wm.progress_begin(0, max(1, len(jobs)))
        for i, (inst, mf) in enumerate(jobs):
            wm.progress_update(i)
            render = inst.props.get("Render", "True").lower() != "false"
            if not render and not self.import_hidden:
                continue
            path = mesh_finder.find(mf)
            if not path:
                missing_mesh.append(mf)
                continue
            if render:
                coll = root
            else:
                if hidden_coll is None:
                    hidden_coll = bpy.data.collections.new(scene_name + "_nonrender")
                    root.children.link(hidden_coll)
                    hidden_coll.hide_render = True
                coll = hidden_coll
            name = inst.name if len(inst.mesh_files) == 1 else "%s_%s" % (
                inst.name, os.path.splitext(mf)[0])
            try:
                if path in loaded:
                    # same mesh used twice: share the data block
                    src_ob = loaded[path]
                    ob = bpy.data.objects.new(name, src_ob.data)
                    coll.objects.link(ob)
                    for k in ("gmt_file", "gmt_source", "gmt_name", "gmt_lod", "gmt_hash"):
                        ob[k] = src_ob[k]
                    ob["rf2_import_name"] = ob.name
                else:
                    ob = import_gmt_file(path, context, coll, opts, mat_cache, tex_finder,
                                         obj_name=name, missing=missing_tex)
                    loaded[path] = ob
                for k, v in inst.props.items():
                    ob["scn_" + k] = v
                ob["scn_instance"] = inst.name
                imported_names.append(inst.name)
                objs.append(ob)
            except (gmt_format.GMTError, OSError, ValueError) as ex:
                failed.append("%s: %s" % (mf, ex))
        wm.progress_end()
        sc["rf2_imported_instances"] = "\n".join(imported_names)

        _select(context, objs)
        _report_missing(self, missing_tex)
        if missing_mesh:
            hint = " (packed in MAS archives?)" if mas_files else ""
            self.report({"WARNING"}, "%d GMT file(s) not found%s: %s" % (
                len(missing_mesh), hint, ", ".join(missing_mesh[:6])))
        for f in failed:
            self.report({"WARNING"}, f)
        self.report({"INFO"}, "Imported %d object(s) from %s in %.1fs" % (
            len(objs), os.path.basename(scn_path), time.time() - t0))
        return {"FINISHED"} if objs else {"CANCELLED"}


def _select(context, objs):
    if not objs:
        return
    try:
        for ob in context.view_layer.objects.selected:
            ob.select_set(False)
        for ob in objs:
            ob.select_set(True)
        context.view_layer.objects.active = objs[-1]
    except (RuntimeError, AttributeError, ReferenceError):
        pass


# ---------------------------------------------------------------------------
# registration
# ---------------------------------------------------------------------------

def menu_export(self, context):
    self.layout.operator(rf2_export.EXPORT_OT_rf2_gmt.bl_idname, text="rFactor 2 (.gmt / .scn / .json)")


def menu_object(self, context):
    self.layout.separator()
    self.layout.operator(rf2_export.OBJECT_OT_rf2_select_modified.bl_idname)
    self.layout.operator(rf2_export.OBJECT_OT_rf2_reset_tracking.bl_idname)


def menu_import(self, context):
    self.layout.operator(IMPORT_OT_rf2_gmt.bl_idname, text="rFactor 2 GMT (.gmt)")
    self.layout.operator(IMPORT_OT_rf2_scn.bl_idname, text="rFactor 2 Scene (.scn)")


class IO_FH_rf2_gmt(bpy.types.FileHandler):
    bl_idname = "IO_FH_rf2_gmt"
    bl_label = "rFactor 2 GMT"
    bl_import_operator = "import_scene.rf2_gmt"
    bl_file_extensions = ".gmt"

    @classmethod
    def poll_drop(cls, context):
        return context.area is not None and context.area.type == "VIEW_3D"


classes = (IMPORT_OT_rf2_gmt, IMPORT_OT_rf2_scn, IO_FH_rf2_gmt,
           rf2_export.EXPORT_OT_rf2_gmt, rf2_export.OBJECT_OT_rf2_reset_tracking,
           rf2_export.OBJECT_OT_rf2_select_modified, rf2_export.OBJECT_OT_rf2_scn_prop_add,
           rf2_export.OBJECT_PT_rf2_instance)


def register():
    rf2_matjson.register()
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.TOPBAR_MT_file_import.append(menu_import)
    bpy.types.TOPBAR_MT_file_export.append(menu_export)
    bpy.types.VIEW3D_MT_object.append(menu_object)


def unregister():
    bpy.types.VIEW3D_MT_object.remove(menu_object)
    bpy.types.TOPBAR_MT_file_export.remove(menu_export)
    bpy.types.TOPBAR_MT_file_import.remove(menu_import)
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
    rf2_matjson.unregister()
