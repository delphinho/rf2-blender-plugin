# SPDX-License-Identifier: GPL-3.0-or-later
"""rFactor 2 GMT / SCN importer for Blender."""

bl_info = {
    "name": "rFactor 2 GMT Import/Export",
    "author": "Claude",
    "version": (1, 4, 1),
    "blender": (4, 2, 0),
    "location": "File > Import/Export > rFactor 2",
    "description": "Import/export rFactor 2 GMT meshes, SCN scenes and material JSONs",
    "category": "Import-Export",
}

import json
import os
import time
from struct import error as struct_error

import bpy
from bpy.props import BoolProperty, CollectionProperty, EnumProperty, FloatProperty, StringProperty
from bpy.types import Operator, OperatorFileListElement
from bpy_extras.io_utils import ImportHelper
from mathutils import Matrix

from . import gmt_format, rf2_materials, rf2_export, rf2_matjson, rf2_scn, rf2_anim, rf2_rdt, ac_import
from . import rf2_billboard, rf2_visibility
from . import rf2_lines, rf2_aiw, rf2_cam, rf2_rdtgen, rf2_vehicle, rf2_vehexport, rf2_editor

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


def _ci_join(root, parts):
    """Join path parts, matching each folder name case-insensitively (SCN paths are written on
    Windows; Linux file systems are case sensitive)."""
    cur = root
    for part in parts:
        nxt = os.path.join(cur, part)
        if not os.path.isdir(nxt) and os.path.isdir(cur):
            low = part.lower()
            nxt = next((os.path.join(cur, e) for e in os.listdir(cur) if e.lower() == low), nxt)
        cur = nxt
    return cur


def resolve_rel_dirs(root, rel_paths):
    out = []
    for p in rel_paths:
        r = _norm_rel(p)
        full = root if r in ("", ".") else _ci_join(root, r.split("/"))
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


def _json_albedo_fallback(mat, mdef, finder):
    """The GMT may name an old texture that no longer exists: show the albedo of the material JSON then."""
    node = next((n for n in mat.node_tree.nodes if n.type == "TEX_IMAGE"), None)
    if node is None or node.image is None or not node.image.get("gmt_missing"):
        return
    t = rf2_materials.albedo_entry(mdef)
    name = str(t.get("Texture") or "") if t else ""
    path = name and (finder.find(name, TEX_EXTS) or rf2_materials.first_frame(finder, name, TEX_EXTS))
    if path:
        try:
            node.image = bpy.data.images.load(path, check_existing=True)
        except RuntimeError:
            pass


def _get_material(gm, finder, cache, alpha, matlib=None, missing=None, flip_green=True,
                  json_preview=False):
    mdef = matlib.get(gm.name) if matlib is not None else None
    livery = matlib if isinstance(matlib, rf2_vehicle.Livery) else None
    if mdef is not None:
        # the JSON is always stored losslessly; json_preview only decides how it looks in Blender
        key = ("json", gm.name.upper())
        mat = cache.get(key)
        if mat is None:
            if json_preview:
                mat = rf2_materials.build_material(
                    rf2_materials.with_livery(mdef, livery.textures(gm)) if livery else mdef, finder, TEX_EXTS,
                    missing if missing is not None else set(), flip_green,
                    **rf2_matjson.preview_options(bpy.context.scene))
                mat["rf2_preview"] = True
            else:
                mat = _gmt_material(gm, finder, alpha, livery)
                _json_albedo_fallback(mat, mdef, finder)
            mat["gmt_name"] = gm.name
            mat["gmt_textures"] = ";".join(gm.textures)
            rf2_matjson.attach_json(mat, mdef["_raw"], mdef["_path"])
            rf2_matjson.build_entries(mat)
            rf2_matjson.set_cutout_silently(mat, rf2_materials.json_cutout(mdef))
            if livery:
                livery.tag(mat, gm)
            cache[key] = mat
        return mat

    tex = gm.textures[0] if gm.textures else ""
    key = (gm.name.lower(), tex.lower())
    mat = cache.get(key)
    if mat is not None:
        return mat
    mat = _gmt_material(gm, finder, alpha, livery)
    if livery:
        livery.tag(mat, gm)
    rf2_matjson.set_cutout_silently(mat, gm.cutout)
    cache[key] = mat
    return mat


def _gmt_material(gm, finder, alpha, livery=None):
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

    skin = livery.livery_file(gm.name) if livery else None
    nodes = []
    for slot, tname in enumerate(gm.textures):
        if slot == 0 and skin:
            tname = os.path.basename(skin)
        path = finder.find(tname, TEX_EXTS) or rf2_materials.first_frame(finder, tname, TEX_EXTS)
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
        nodes.append((node, tname))
        if slot == 0 and bsdf is not None:
            nt.links.new(rf2_materials.classic_node(nt, node.outputs["Color"], gm.shader), bsdf.inputs["Base Color"])
            if alpha and (gm.cutout or gm.blended):
                nt.links.new(node.outputs["Alpha"], bsdf.inputs["Alpha"])
                if hasattr(mat, "surface_render_method"):
                    mat.surface_render_method = "DITHERED"
                elif hasattr(mat, "blend_method"):
                    mat.blend_method = "HASHED"
        # further texture stages (normal/detail maps) are added but left unconnected
    if livery and bsdf is not None and nodes:
        rf2_materials.gmt_look(mat, gm, bsdf, nodes)
    return mat


def _weld(pos, tris, tri_mat, extra=None):
    """One Blender vertex per exact position. Triangles lying exactly on top of another one (the back
    side of double sided cards) get their own layer of vertices, so both sides keep their normals.
    extra: optional (n,k) uint8 per GMT vertex that must also match (bone weights)."""
    import numpy as np
    if not len(tris):
        return pos[:0], tris, tris, tri_mat, 0
    pk = np.ascontiguousarray(pos, dtype=np.float32).view(np.uint8).reshape(len(pos), 12)
    if extra is not None:
        pk = np.hstack([pk, np.ascontiguousarray(extra, dtype=np.uint8)])
    pk = np.ascontiguousarray(pk).view(np.dtype((np.void, pk.shape[1]))).ravel()
    _, pid = np.unique(pk, return_inverse=True)
    pid = pid.ravel()
    tp = pid[tris]                                     # position ids per corner
    srt = np.sort(tp, axis=1)
    _, first_tri, tinv = np.unique(srt, axis=0, return_index=True, return_inverse=True)
    tinv = tinv.ravel()
    layer = np.zeros(len(tris), np.int64)
    # 2nd, 3rd ... triangle on the same three positions -> layer 1, 2 ...
    order = np.lexsort((np.arange(len(tris)), tinv))
    grp = tinv[order]
    starts = np.r_[0, np.flatnonzero(np.diff(grp)) + 1]
    run = np.arange(len(order)) - np.repeat(starts, np.diff(np.r_[starts, len(order)]))
    layer[order] = run
    key = pid[tris] * (int(layer.max()) + 1) + layer[:, None]      # (position, layer) per corner
    uk, first_c, kinv = np.unique(key.ravel(), return_index=True, return_inverse=True)
    kinv = kinv.ravel()
    o = np.argsort(first_c, kind="stable")
    rank = np.empty_like(o)
    rank[o] = np.arange(len(o))
    ctri = rank[kinv].reshape(-1, 3)
    verts = pos[tris.ravel()[first_c[o]]]
    keep = (ctri[:, 0] != ctri[:, 1]) & (ctri[:, 1] != ctri[:, 2]) & (ctri[:, 0] != ctri[:, 2])
    return verts, ctri[keep], tris[keep], tri_mat[keep], int((~keep).sum())


def _add_skin(ob, gmesh, ctri, tris, nv):
    """Skinned (animated) GMT: one vertex group per bone, the bone table is kept on the object."""
    import base64
    import numpy as np
    vmap = np.full(nv, -1, np.int64)                   # Blender vertex -> a GMT vertex
    vmap[ctri.ravel()] = tris.ravel()
    idx, w = gmt_format.skin_to_weights(gmesh.skin)
    groups = [ob.vertex_groups.new(name=n or "bone%d" % i) for i, n in enumerate(gmesh.bone_names)]
    for bv in range(nv):
        gv = vmap[bv]
        if gv < 0:
            continue
        for k in range(4):
            if w[gv, k] > 0 and idx[gv, k] < len(groups):
                groups[idx[gv, k]].add([bv], float(w[gv, k]), "ADD")
    ob["gmt_bones"] = base64.b64encode(gmesh.bone_table).decode("ascii")


def build_object(gmesh, name, context, collection, finder, mat_cache, opts, missing):
    import numpy as np

    pos = gmesh.positions
    if opts.scale != 1.0:
        pos = pos * opts.scale
    tris = gmesh.triangles
    tri_mat = gmesh.tri_material
    weld = getattr(opts, "weld", True)
    pics = rf2_billboard.find(gmesh, opts.matlib)
    has_pics = bool(pics.any())
    vert_src = None

    if weld and has_pics:                              # the corners of a billboard lie on one point: never merge them
        verts, ctri, t0, m0, dropped = _weld(pos, tris[~pics], tri_mat[~pics],
                                             gmesh.skin if gmesh.skinned else None)
        own, ids = np.unique(tris[pics], return_inverse=True)
        n0 = len(verts)
        ctri = np.concatenate([ctri, ids.reshape(-1, 3) + n0])
        verts = np.concatenate([verts, pos[own]])
        tris, tri_mat = np.concatenate([t0, tris[pics]]), np.concatenate([m0, tri_mat[pics]])
        vert_src = np.concatenate([np.full(n0, -1, np.int64), own])
        pics = np.arange(len(tris)) >= len(t0)
    elif weld:
        verts, ctri, tris, tri_mat, dropped = _weld(pos, tris, tri_mat,
                                                    gmesh.skin if gmesh.skinned else None)
    else:
        verts, ctri, dropped = pos, tris, 0
        if has_pics:
            vert_src = np.full(len(pos), -1, np.int64)
            vert_src[tris[pics].ravel()] = tris[pics].ravel()
    corner_pic = np.repeat(pics, 3) if has_pics else None
    corner = tris.ravel()                              # GMT vertex index per corner
    nv = len(verts)
    nt = len(ctri)

    me = bpy.data.meshes.new(name)
    me.vertices.add(nv)
    me.vertices.foreach_set("co", np.ascontiguousarray(verts, dtype=np.float32).ravel())
    me.loops.add(nt * 3)
    me.loops.foreach_set("vertex_index", ctri.astype(np.int32).ravel())
    me.polygons.add(nt)
    me.polygons.foreach_set("loop_start", np.arange(0, nt * 3, 3, dtype=np.int32))

    # materials
    mats_used = sorted(set(tri_mat.tolist())) if nt else []
    slot_of = {}
    for mi in mats_used:
        if 0 <= mi < len(gmesh.materials):
            gm = gmesh.materials[mi]
            matlib = opts.matlib
            if matlib is None or matlib.get(gm.name) is None:
                own = isinstance(matlib, rf2_vehicle.Livery) and matlib.livery_file(gm.name)
                for t in gm.textures[1 if own else 0:]:
                    if (finder.find(t, TEX_EXTS) is None and not t.upper().startswith(rf2_materials.ENGINE_TEXTURES)
                            and rf2_materials.first_frame(finder, t, TEX_EXTS) is None):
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
        for mi, s_ in slot_of.items():
            lut[mi] = s_
        me.polygons.foreach_set("material_index", lut[tri_mat])

    # UVs (per corner)
    uv_sets = gmesh.uvs if opts.all_uvs else gmesh.uvs[:1]
    for k, uv in enumerate(uv_sets):
        layer = me.uv_layers.new(name=rf2_materials.UV_LAYER_NAMES[k])
        layer.data.foreach_set("uv", np.ascontiguousarray(uv[corner], dtype=np.float32).ravel())

    terrain = any(m is not None and m.get("rf2_shader") == "L2IBLTERRAIN" for m in me.materials)
    if opts.vertex_colors and (terrain or not np.all(gmesh.colors == 1.0)):
        if weld:
            ca = me.color_attributes.new("Col", "BYTE_COLOR", "CORNER")
            ca.data.foreach_set("color", np.ascontiguousarray(gmesh.colors[corner], dtype=np.float32).ravel())
        else:
            ca = me.color_attributes.new("Col", "BYTE_COLOR", "POINT")
            ca.data.foreach_set("color", gmesh.colors.ravel())

    me.update(calc_edges=True)
    if not weld:
        # (validate() would delete the back faces of double sided cards once vertices are welded)
        me.validate(clean_customdata=False)

    if has_pics and len(me.loops) == nt * 3 and len(me.vertices) == nv:
        rf2_billboard.store(me, gmesh, vert_src, corner, corner_pic, opts.scale)
    if nt:
        me.polygons.foreach_set("use_smooth", ~pics if len(pics) == len(me.polygons)
                                else np.ones(len(me.polygons), dtype=bool))
    if opts.custom_normals and nt:
        if weld and len(me.loops) == nt * 3:
            want = np.ascontiguousarray(gmesh.normals[corner])
            if has_pics:                               # zero: the normal of the unfolded picture
                want[corner_pic] = 0.0
            me.normals_split_custom_set(want.tolist())
            me.update()
            got = np.empty(len(me.loops) * 3, np.float32)
            me.corner_normals.foreach_get("vector", got)
            off = np.abs(got.reshape(-1, 3) - want).max(1)
            if (off[~corner_pic] if has_pics else off).max(initial=0.0) > 0.01:
                # Blender could not keep every normal on the welded mesh: build it unwelded instead
                bpy.data.meshes.remove(me)
                opts2 = _Opts()
                opts2.__dict__.update(opts.__dict__)
                opts2.weld = False
                return build_object(gmesh, name, context, collection, finder, mat_cache, opts2, missing)
        elif not weld and len(me.vertices) == nv:
            want = gmesh.normals.copy()
            if has_pics:
                want[vert_src >= 0] = 0.0
            me.normals_split_custom_set_from_vertices(want.tolist())
    me.update()

    me["gmt_flags"] = int(gmesh.flags)
    me["gmt_name"] = gmesh.name

    ob = bpy.data.objects.new(name, me)
    if gmesh.skinned and gmesh.skin is not None:
        _add_skin(ob, gmesh, ctri, tris, nv)
    # moveable objects: vertices are relative to origin + pivot (GMT space, Y up)
    o, pv = gmesh.origin, gmesh.pivot
    loc = (o[0] + pv[0], o[2] + pv[2], o[1] + pv[1])
    if any(loc):
        # (matrix_world, not location: the change tracking reads it before Blender updates the scene)
        ob.matrix_world = Matrix.Translation([c * opts.scale for c in loc])
    collection.objects.link(ob)
    if has_pics:
        rf2_billboard.add_modifier(ob)
    if dropped:
        ob["rf2_dropped_triangles"] = dropped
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
    ob["gmt_lod_in"] = float(gmesh.lod_in)
    if any(gmesh.origin) or any(gmesh.pivot):
        ob["gmt_origin"] = [float(c) for c in gmesh.origin]
        ob["gmt_pivot"] = [float(c) for c in gmesh.pivot]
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
    o.weld = op.weld
    o.texture_dir = op.texture_dir
    o.use_json = op.use_json_materials
    o.flip_green = op.flip_normal_green
    o.skeleton = op.use_skeleton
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
        name="Alpha Cutout", default=True,
        description="Show alpha cutout (chroma key) materials as see-through in Blender")
    weld: BoolProperty(
        name="Merge Vertices", default=True,
        description="One Blender vertex per position (easier to edit). Normals, UVs and colours stay "
                    "per corner, so nothing is lost. Off = one Blender vertex per GMT vertex")
    use_json_materials: BoolProperty(
        name="JSON Material Preview", default=True,
        description="Show materials as described by the rFactor 2 material JSON files (MaterialPath) "
                    "instead of the simple GMT material (approximation). The JSON data is always "
                    "imported and editable in Material Properties, whatever this is set to")
    use_skeleton: BoolProperty(
        name="Skeleton + Animations", default=True,
        description="Animated (skinned) meshes get an armature, and the ANM files of their SCN "
                    "instance (AnimFile=) are loaded as Actions, so the motion plays in Blender")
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
        col.prop(self, "weld")
        col.prop(self, "import_all_uvs")
        col.prop(self, "import_vertex_colors")
        col.prop(self, "use_custom_normals")
        col.prop(self, "use_alpha")
        col.prop(self, "use_skeleton")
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
        if opts.skeleton:
            _add_rigs(self, context, objs, None, opts)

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

    game_colors: BoolProperty(
        name="Unchanged Texture Colours", default=True,
        description="Set the scene's view transform to Standard. Blender's default (AgX) makes grass, kerbs and "
                    "other strong colours paler than their textures")
    load_spectators: BoolProperty(
        name="Load Spectators", default=True,
        description="Instances whose name starts with Crowd and billboards with a crowd material. Off: they are left "
                    "out, but stay in the SCN when it is exported. The sidebar (rF2 Scene) can load them later")
    only: StringProperty(default="", options={"HIDDEN", "SKIP_SAVE"})      # load just these instances of the SCN
    like_game: BoolProperty(
        name="Hide Stand-In Models", default=True,
        description="Hide far models (LODIn) where a nearer one is there, and objects that are only for the circuit "
                    "detail Low (VisGroups). They are imported and exported anyway; the sidebar (rF2 Scene) shows them")
    sky: BoolProperty(
        name="Create Sky and Sun", default=False,
        description="Sky and sun for the place, date and start time in the GDB file. Can be changed in the sidebar "
                    "(rF2 Scene)")
    load_aiw: BoolProperty(
        name="AIW (Waypoints, Paths, Corridors)", default=True,
        description="Also load the AIW file that lies next to the SCN")
    load_cam: BoolProperty(
        name="CAM (Cameras)", default=True,
        description="Also load the CAM file that lies next to the SCN")

    locations_dir: StringProperty(
        name="Locations Folder", subtype="DIR_PATH", default="",
        description="Folder the SCN's SearchPath entries are relative to "
                    "(rFactor 2: ...\\ModDev\\Locations). Leave empty to detect it automatically")

    add_to_scene: BoolProperty(
        name="Add to Current SCN", default=True,
        description="This scene already has an SCN: add the objects of this file to it. On export they "
                    "are written into the scene's SCN as new instances (with their AnimFile lines), and "
                    "its SearchPath/MaterialPath entries are added. Off: this file becomes the scene's SCN")

    def draw(self, context):
        layout = self.layout
        if context.scene.get("rf2_scn_text"):
            box = layout.box()
            box.label(text="Scene SCN: " + os.path.basename(context.scene.get("rf2_scn_path", "")))
            box.prop(self, "add_to_scene")
        layout.label(text="Locations folder (empty = auto):")
        layout.prop(self, "locations_dir", text="")
        self.draw_common(layout)
        layout.prop(self, "load_spectators")
        layout.prop(self, "import_hidden")
        layout.prop(self, "like_game")
        layout.prop(self, "game_colors")
        layout.prop(self, "sky")
        box = layout.box()
        box.label(text="Load as well")
        box.prop(self, "load_aiw")
        box.prop(self, "load_cam")

    @staticmethod
    def _is_crowd(inst, path, opts, cache):
        if rf2_billboard.CROWD_NAME.match(inst.name):
            return True
        if path not in cache:
            try:
                cache[path] = rf2_billboard.CROWD_BYTES.search(open(path, "rb").read()) is not None \
                    and rf2_billboard.is_crowd_mesh(gmt_format.read_gmt(path), opts.matlib)
            except (gmt_format.GMTError, OSError, ValueError):
                cache[path] = False
        return cache[path]

    def _load_track_files(self, context, opts):
        """AIW and CAM next to the SCN. Problems with them never stop the import of the track."""
        for on, ext, mod in ((self.load_aiw, ".aiw", rf2_aiw), (self.load_cam, ".cam", rf2_cam)):
            path = rf2_aiw.track_file(context.scene, ext) if on else ""
            if not path:
                continue
            old = mod.collection()
            if old is not None and os.path.normcase(old.get("rf2_%s_path" % ext[1:], "")) == os.path.normcase(
                    os.path.abspath(path)):
                self.report({"INFO"}, "%s is already loaded and was kept" % os.path.basename(path))
                continue
            if abs(opts.scale - 1.0) > 1e-9:
                self.report({"WARNING"}, "%s not loaded: it needs an import scale of 1" % os.path.basename(path))
                continue
            try:
                mod.build(context, path)
                self.report({"INFO"}, "%s loaded" % os.path.basename(path))
            except Exception as ex:
                self.report({"WARNING"}, "%s not loaded: %s" % (os.path.basename(path), ex))

    def execute(self, context):
        scn_path = self.filepath
        try:
            scn = gmt_format.read_scn(scn_path)
        except OSError as ex:
            self.report({"ERROR"}, str(ex))
            return {"CANCELLED"}
        instances, mas_files = scn.instances, scn.mas_files
        only = set(self.only.split("\n")) if self.only else None
        if only:
            instances = [i for i in instances if i.name in only]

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
        merging = (self.add_to_scene and bool(sc.get("rf2_scn_text"))
                   and bpy.data.texts.get(sc.get("rf2_scn_text", "")) is not None
                   and os.path.normcase(os.path.abspath(scn_path))
                   != os.path.normcase(os.path.abspath(sc.get("rf2_scn_path", ""))))
        if merging:
            # paths the merged objects need, written into the scene's SCN on export
            for key, vals in (("rf2_merge_search", scn.search_paths), ("rf2_merge_material", scn.material_paths)):
                have = [v for v in str(sc.get(key, "")).split("\n") if v]
                for v in vals:
                    if v.lower() not in (h.lower() for h in have):
                        have.append(v)
                sc[key] = "\n".join(have)
            if loc_root and sc.get("rf2_locations_root") and os.path.normcase(loc_root) != \
                    os.path.normcase(sc["rf2_locations_root"]):
                self.report({"WARNING"}, "This SCN is in another Locations folder: its SearchPath entries "
                                         "will not resolve from the scene's SCN")
        elif not only:
            txt = bpy.data.texts.new("rf2_" + os.path.basename(scn_path))
            txt.from_string(scn_text.replace("\r\n", "\n"))
            sc["rf2_scn_text"] = txt.name
            sc["rf2_scn_path"] = os.path.abspath(scn_path)
            sc["rf2_scn_crlf"] = "\r\n" in scn_text
            sc["rf2_locations_root"] = loc_root
            for key in ("rf2_merge_search", "rf2_merge_material"):
                if key in sc:
                    del sc[key]
        anim_spans = {}
        for sp in rf2_scn.parse_spans(scn_text):
            anim_spans.setdefault(sp.name.lower(), sp)
        rf2_matjson.add_scene_dirs(sc, "rf2_material_dirs", mdirs)
        rf2_matjson.add_scene_dirs(sc, "rf2_tex_dirs", [opts.texture_dir] + dirs + _texture_dirs(base, ""))
        imported_names = []

        scene_name = os.path.splitext(os.path.basename(scn_path))[0]
        root = bpy.data.collections.get(scene_name + "_spectators") if only else None
        if root is None:
            root = bpy.data.collections.new(scene_name + ("_spectators" if only else ""))
            (context.scene.collection if only else context.collection or context.scene.collection).children.link(root)
        hidden_coll = None
        left_out = []

        t0 = time.time()
        mat_cache = {}
        missing_tex = set()
        missing_mesh = []
        failed = []
        objs = []
        loaded = {}

        jobs = [(inst, mf) for inst in instances for mf in inst.mesh_files]
        crowd_files = {}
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
            crowd = render and self._is_crowd(inst, path, opts, crowd_files)
            if crowd and not self.load_spectators:
                left_out.append(inst.name)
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
                    for k in ("gmt_file", "gmt_source", "gmt_name", "gmt_lod", "gmt_hash", "gmt_lod_in",
                              "gmt_origin", "gmt_pivot", "gmt_bones"):
                        if k in src_ob:
                            ob[k] = src_ob[k]
                    ob.location = src_ob.location
                    ob["rf2_import_name"] = ob.name
                    if any(rf2_billboard.is_modifier(m) for m in src_ob.modifiers):
                        rf2_billboard.add_modifier(ob)
                else:
                    ob = import_gmt_file(path, context, coll, opts, mat_cache, tex_finder,
                                         obj_name=name, missing=missing_tex)
                    loaded[path] = ob
                for k, v in inst.props.items():
                    ob["scn_" + k] = v
                if merging:
                    # not an instance of the scene's SCN yet: exported as a new instance
                    ob["rf2_merged_from"] = os.path.basename(scn_path)
                    ob["rf2_merged_instance"] = inst.name
                    if "scn_instance" in ob:
                        del ob["scn_instance"]
                else:
                    ob["scn_instance"] = inst.name
                sp = anim_spans.get(inst.name.lower())
                if sp is not None:
                    al = rf2_scn.anim_lines(scn_text, sp)
                    if al:
                        ob["scn_anims"] = "\n".join(al)
                rf2_visibility.apply_shadows(ob)
                if crowd:
                    ob[rf2_visibility.SPECTATOR] = True
                imported_names.append(inst.name)
                objs.append(ob)
            except (gmt_format.GMTError, OSError, ValueError) as ex:
                failed.append("%s: %s" % (mf, ex))
        wm.progress_end()
        if only:
            imported_names = [n for n in str(sc.get("rf2_imported_instances", "")).split("\n") if n] + (
                [] if merging else imported_names)
        if not merging or only:
            sc["rf2_imported_instances"] = "\n".join(imported_names)
        if not only:
            rest = rf2_visibility.skipped(sc) if merging else []
            if left_out:
                keep = {k: getattr(self, k) for k in _CommonProps.__annotations__}
                keep.update(locations_dir=loc_root, import_hidden=self.import_hidden)
                rest.append([os.path.abspath(scn_path), list(dict.fromkeys(left_out)), keep])
                self.report({"INFO"}, "%d spectator object(s) not loaded" % len(left_out))
            if rest:
                sc[rf2_visibility.SKIPPED] = json.dumps(rest)
            elif rf2_visibility.SKIPPED in sc:
                del sc[rf2_visibility.SKIPPED]
        if opts.skeleton:
            _add_rigs(self, context, objs, _FileFinder(dirs), opts)

        context.view_layer.update()
        st = context.scene.rf2_track_tools
        if not merging and not only:
            st.session, st.crowd = "RACE", True
            st.detail, st.lod = ("FULL", "BEST") if self.like_game else ("ALL", "ALL")
        hidden = rf2_visibility.apply(context.scene)
        if hidden:
            self.report({"INFO"}, "%d object(s) of other detail levels or distances hidden (sidebar, rF2 Scene)" % hidden)
        _select(context, objs)
        _report_missing(self, missing_tex)
        if missing_mesh:
            hint = " (packed in MAS archives?)" if mas_files else ""
            self.report({"WARNING"}, "%d GMT file(s) not found%s: %s" % (
                len(missing_mesh), hint, ", ".join(missing_mesh[:6])))
        for f in failed:
            self.report({"WARNING"}, f)
        self.report({"INFO"}, "Imported %d object(s) from %s in %.1fs%s" % (
            len(objs), os.path.basename(scn_path), time.time() - t0,
            " - added to %s" % os.path.basename(sc.get("rf2_scn_path", "")) if merging else ""))
        if not merging and not only:
            self._load_track_files(context, opts)
            if self.game_colors:
                rf2_rdtgen.set_game_colors(context.scene, True)
            if self.sky:
                context.scene.rf2_track_tools.sky = True
        if hidden_coll is not None:
            hidden_coll.hide_viewport = True           # one click in the sidebar (rF2 Scene) shows them
        return {"FINISHED"} if objs else {"CANCELLED"}


class IMPORT_OT_rf2_vehicle(Operator, ImportHelper, _CommonProps):
    """Import a car from its VEH file (with livery) or GEN file. The car's GMTs must lie in folders, not in a MAS"""
    bl_idname = "import_scene.rf2_vehicle"
    bl_label = "Import rFactor 2 Vehicle"
    bl_options = {"REGISTER", "UNDO", "PRESET"}

    filename_ext = ".veh"
    filter_glob: StringProperty(default="*.veh;*.gen", options={"HIDDEN"})
    detail: EnumProperty(
        name="Detail", default="MAX",
        items=[(d, n, "") for d, n in zip(rf2_vehicle.DETAIL, ("Maximum", "High", "Medium", "Low"))],
        description="Car detail setting of the game: chooses the <MAX>, <HIGH>, <MED> or <LOW> lines of the GEN")
    distance: FloatProperty(
        name="Viewing Distance", default=0.0, min=0.0, subtype="DISTANCE",
        description="Meshes the game shows at this distance (LODIn / LODOut). 0 = the best meshes")
    genstring: StringProperty(
        name="GenString", default="",
        description="Replaces the GenString of the VEH (chooses parts such as rims). Empty = as in the VEH")
    cockpit: BoolProperty(
        name="Cockpit View Meshes", default=False,
        description="Also the COCKPIT instance, which the game shows only to the driver (hidden collection)")
    helpers: BoolProperty(
        name="Collision and Shadow Meshes", default=False,
        description="Also meshes the game does not draw as such: collision body, ambient shadows (hidden collection)")
    at_cursor: BoolProperty(
        name="Place at 3D Cursor", default=True,
        description="The car stands with its tyres on the 3D cursor. Off: where its GMTs are")
    sky: BoolProperty(
        name="Create Sky and Sun", default=False,
        description="Sky and sun for the scene. Time of day and strength can be changed in the sidebar (rF2 Scene). "
                    "A sky that is already there stays as it is")
    game_colors: BoolProperty(
        name="Unchanged Texture Colours", default=True,
        description="Set the scene's view transform to Standard, because Blender's default (AgX) makes strong colours "
                    "paler. Without effect if a track is loaded: its setting stays")

    def draw(self, context):
        layout = self.layout
        for p in ("detail", "distance", "genstring", "cockpit", "helpers", "at_cursor", "sky", "game_colors"):
            layout.prop(self, p)
        self.draw_common(layout)

    def execute(self, context):
        path = self.filepath
        folder = os.path.dirname(os.path.abspath(path))
        try:
            veh = {}
            gen = path
            if path.lower().endswith(".veh"):
                veh = rf2_vehicle.parse_veh(rf2_vehicle.read_text(path))
                gen = rf2_vehicle.find_file(veh.get("graphics", ""), folder) if veh.get("graphics") else None
                if gen is None:
                    self.report({"ERROR"}, "Graphics file %s not found (inside a MAS archive?)"
                                % (veh.get("graphics") or "of this VEH"))
                    return {"CANCELLED"}
            insts, paths, mas = rf2_vehicle.parse_gen(rf2_vehicle.read_text(gen),
                                                      self.genstring or veh.get("genstring", ""), self.detail)
        except OSError as ex:
            self.report({"ERROR"}, str(ex))
            return {"CANCELLED"}
        jobs = [j for j in rf2_vehicle.parts(insts, self.distance)
                if j[3] == "car" or self.cockpit and j[3] == "cockpit" or self.helpers and j[3] == "helper"]
        dirs = rf2_vehicle.search_dirs(paths, os.path.dirname(gen), folder)
        opts = _collect_opts(self)
        finder = _FileFinder([opts.texture_dir] + dirs)
        found = [(ins, finder.find(fn), fn, at, kind) for ins, fn, at, kind in jobs]
        lost = [f[2] for f in found if not f[1]]
        if not jobs or len(lost) == len(jobs):
            self.report({"ERROR"}, "None of the %d meshes of this car lies in a folder%s" % (
                len(jobs), " - they are inside a MAS archive, which can't be read" if mas else ""))
            return {"CANCELLED"}
        opts.matlib = rf2_vehicle.Livery(veh, folder, dirs, finder)

        name = os.path.splitext(os.path.basename(path))[0]
        root_coll = bpy.data.collections.new(name)
        (context.collection or context.scene.collection).children.link(root_coll)
        colls = {"car": root_coll}
        root = bpy.data.objects.new(name, None)
        root.empty_display_type, root.empty_display_size = "ARROWS", 1.0
        root[rf2_vehicle.ROOT], root["rf2_helper"] = name, True
        root["rf2_vehicle_file"] = os.path.abspath(path)
        root_coll.objects.link(root)

        t0, cache, missing, objs, failed = time.time(), {}, set(), [], []
        wm = context.window_manager
        wm.progress_begin(0, len(found))
        for i, (ins, p, fn, at, kind) in enumerate(found):
            wm.progress_update(i)
            if not p:
                continue
            if kind not in colls:
                c = colls[kind] = bpy.data.collections.new("%s_%s" % (name, {"helper": "nonrender"}.get(kind, kind)))
                root_coll.children.link(c)
                c.hide_render = True
            try:
                ob = import_gmt_file(p, context, colls[kind], opts, cache, finder,
                                     obj_name=os.path.splitext(fn)[0], missing=missing)
            except (gmt_format.GMTError, OSError, ValueError) as ex:
                failed.append("%s: %s" % (fn, ex))
                continue
            ob[rf2_vehicle.CAR], ob["rf2_vehicle_instance"] = name, ins.name
            ob["scn_Moveable"], ob[rf2_vehexport.MESH] = "True", fn
            if ins.anims:
                ob["scn_anims"] = "\n".join("AnimFile=" + a for a in ins.anims)
            objs.append(ob)
        wm.progress_end()
        context.view_layer.update()
        for ob in [o for o in objs if o.get("gmt_bones")] if opts.skeleton else []:
            self._driver(context, ob, finder, opts, failed)
        for ob in objs:
            top = ob if ob.parent is None else ob.parent
            top.parent = root
        if self.at_cursor and objs:
            shown = [o for o in objs if o.users_collection[0] is root_coll]
            root.location = context.scene.cursor.location
            root.location.z -= rf2_vehicle.ground_height(shown)
        rf2_vehexport.remember(root, gen, path if veh else "", self.genstring or veh.get("genstring", ""), self.detail,
                               dirs, [[o["rf2_vehicle_instance"], o[rf2_vehexport.MESH]] for o in objs])
        for kind, c in colls.items():
            if kind != "car":
                c.hide_viewport = True
        if self.game_colors and not context.scene.get("rf2_scn_text"):
            rf2_rdtgen.set_game_colors(context.scene, True)
        if self.sky and not context.scene.rf2_track_tools.sky:
            context.scene.rf2_track_tools.sky = True
        _select(context, [root])
        _report_missing(self, missing)
        for f in failed:
            self.report({"WARNING"}, f)
        if lost:
            self.report({"WARNING"}, "%d GMT file(s) not found%s: %s" % (
                len(lost), " (packed in MAS archives?)" if mas else "", ", ".join(lost[:6])))
        self.report({"INFO"}, "Imported %s: %d mesh(es) in %.1fs" % (name, len(objs), time.time() - t0))
        return {"FINISHED"} if objs else {"CANCELLED"}

    def _driver(self, context, ob, finder, opts, failed):
        """Skeleton for an animated part. Steering animations stop with the wheel straight."""
        for fn in rf2_anim.anim_files(ob):
            path = finder.find(fn)
            if not path:
                continue
            try:
                import base64
                names = gmt_format.bone_names(base64.b64decode(ob["gmt_bones"]))
                rig = rf2_anim.build_armature(context, ob, scale=opts.scale,
                                              parents=rf2_anim.anm_parents(rf2_anim.read_anm(path), names))
                rig[rf2_vehicle.CAR] = ob[rf2_vehicle.CAR]
                rig.show_in_front, rig.hide_viewport = False, True
                act = rf2_anim.load_anm_on(rig, path, context.scene, {}, opts.scale)
                rf2_vehicle.straight_pose(rig, act)
            except (ValueError, OSError, RuntimeError, struct_error) as ex:
                failed.append("%s: %s" % (fn, ex))
            return


def _add_rigs(op, context, objs, anm_finder, opts):
    """Armature for every animated mesh; ANM files of its SCN instance loaded as Actions."""
    cache, actions, missing, failed, n = {}, [], set(), [], 0
    for ob in objs:
        if not ob.get("gmt_bones") or rf2_anim.rig_of(ob) is not None:
            continue
        parents = None
        for fn in rf2_anim.anim_files(ob):
            path = anm_finder.find(fn) if anm_finder else None
            if path:
                try:
                    import base64
                    names = gmt_format.bone_names(base64.b64decode(ob["gmt_bones"]))
                    parents = rf2_anim.anm_parents(rf2_anim.read_anm(path), names)
                except (ValueError, OSError, struct_error):
                    parents = None
                break
        try:
            rig = rf2_anim.build_armature(context, ob, scale=opts.scale, parents=parents)
        except (ValueError, RuntimeError) as ex:
            failed.append("%s: %s" % (ob.name, ex))
            continue
        n += 1
        first = None
        for fn in rf2_anim.anim_files(ob):
            path = anm_finder.find(fn) if anm_finder else None
            if not path:
                missing.add(fn)
                continue
            try:
                act = rf2_anim.load_anm_on(rig, path, context.scene, cache, opts.scale)
            except (ValueError, OSError, struct_error) as ex:
                failed.append("%s: %s" % (fn, ex))
                continue
            actions.append(act)
            first = first or act
        if first is not None:                  # the first AnimFile of the instance is shown
            rig.animation_data.action = first
            if len(first.slots):
                rig.animation_data.action_slot = first.slots[0]
    if actions:
        rf2_anim.apply_scene_range(context.scene, actions)
    if n:
        op.report({"INFO"}, "%d animated mesh(es) with skeleton, %d animation(s) loaded"
                  % (n, len(set(actions))))
    if missing:
        op.report({"WARNING"}, "%d ANM file(s) not found: %s" % (len(missing), ", ".join(sorted(missing)[:6])))
    for f in failed:
        op.report({"WARNING"}, f)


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
    self.layout.operator(rf2_vehexport.EXPORT_OT_rf2_vehicle.bl_idname, text="rFactor 2 Vehicle (.gen / .veh / .gmt)")
    self.layout.operator(rf2_aiw.EXPORT_OT_rf2_aiw.bl_idname, text="rFactor 2 AI Waypoints (.aiw)")
    self.layout.operator(rf2_cam.EXPORT_OT_rf2_cam.bl_idname, text="rFactor 2 Cameras (.cam)")


def menu_object(self, context):
    self.layout.separator()
    self.layout.operator(rf2_export.OBJECT_OT_rf2_select_modified.bl_idname)
    self.layout.operator(rf2_export.OBJECT_OT_rf2_reset_tracking.bl_idname)


def menu_import(self, context):
    self.layout.operator(IMPORT_OT_rf2_gmt.bl_idname, text="rFactor 2 GMT (.gmt)")
    self.layout.operator(IMPORT_OT_rf2_scn.bl_idname, text="rFactor 2 Scene (.scn)")
    self.layout.operator(IMPORT_OT_rf2_vehicle.bl_idname, text="rFactor 2 Vehicle (.veh / .gen)")
    self.layout.operator(rf2_aiw.IMPORT_OT_rf2_aiw.bl_idname, text="rFactor 2 AI Waypoints (.aiw)")
    self.layout.operator(rf2_cam.IMPORT_OT_rf2_cam.bl_idname, text="rFactor 2 Cameras (.cam)")
    self.layout.operator(ac_import.IMPORT_OT_ac_kn5.bl_idname, text="Assetto Corsa Model for rFactor 2 (.kn5)")


class IO_FH_rf2_gmt(bpy.types.FileHandler):
    bl_idname = "IO_FH_rf2_gmt"
    bl_label = "rFactor 2 GMT"
    bl_import_operator = "import_scene.rf2_gmt"
    bl_file_extensions = ".gmt"

    @classmethod
    def poll_drop(cls, context):
        return context.area is not None and context.area.type == "VIEW_3D"


class IO_FH_rf2_vehicle(bpy.types.FileHandler):
    bl_idname = "IO_FH_rf2_vehicle"
    bl_label = "rFactor 2 Vehicle"
    bl_import_operator = "import_scene.rf2_vehicle"
    bl_file_extensions = ".veh;.gen"

    @classmethod
    def poll_drop(cls, context):
        return context.area is not None and context.area.type == "VIEW_3D"


classes = (IMPORT_OT_rf2_gmt, IMPORT_OT_rf2_scn, IMPORT_OT_rf2_vehicle, IO_FH_rf2_gmt, IO_FH_rf2_vehicle,
           rf2_export.EXPORT_OT_rf2_gmt, rf2_export.OBJECT_OT_rf2_reset_tracking,
           rf2_export.OBJECT_OT_rf2_select_modified, rf2_export.OBJECT_OT_rf2_scn_prop_add,
           rf2_export.OBJECT_PT_rf2_instance) + rf2_anim.classes + ac_import.classes + (
           rf2_aiw.classes + rf2_cam.classes + rf2_rdtgen.classes + rf2_editor.classes + rf2_vehexport.classes)
track_props = rf2_cam.props + rf2_rdtgen.props + rf2_vehexport.props


def register():
    rf2_matjson.register()
    rf2_rdt.register()
    for c in track_props + classes:
        bpy.utils.register_class(c)
    bpy.types.Object.rf2_part = bpy.props.PointerProperty(type=rf2_vehexport.RF2VehiclePart)
    bpy.types.Object.rf2_cam = bpy.props.PointerProperty(type=rf2_cam.RF2Camera)
    bpy.types.Scene.rf2_track_tools = bpy.props.PointerProperty(type=rf2_rdtgen.RF2TrackTools)
    bpy.types.Scene.rf2_material_editor = bpy.props.PointerProperty(type=rf2_editor.RF2MaterialEditor)
    bpy.types.TOPBAR_MT_file_import.append(menu_import)
    bpy.types.TOPBAR_MT_file_export.append(menu_export)
    bpy.types.VIEW3D_MT_object.append(menu_object)


def unregister():
    bpy.types.VIEW3D_MT_object.remove(menu_object)
    bpy.types.TOPBAR_MT_file_export.remove(menu_export)
    bpy.types.TOPBAR_MT_file_import.remove(menu_import)
    del bpy.types.Object.rf2_cam
    del bpy.types.Object.rf2_part
    del bpy.types.Scene.rf2_track_tools
    del bpy.types.Scene.rf2_material_editor
    for c in reversed(track_props + classes):
        bpy.utils.unregister_class(c)
    rf2_rdt.unregister()
    rf2_matjson.unregister()
