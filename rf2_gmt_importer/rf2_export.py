# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender -> GMT conversion, change tracking (fingerprints) and the export operator."""

import base64
import hashlib
import os
import re
import shutil
import time

import bpy
import numpy as np
from bpy.props import BoolProperty, EnumProperty, StringProperty
from bpy.types import Operator

from . import gmt_format as G
from . import rf2_anim
from . import rf2_billboard, rf2_materials, rf2_vehicle, rf2_visibility
from . import rf2_matjson as MJ
from . import rf2_scn

UV_NAMES = ("UV_A", "UV_B", "UV_C", "UV_D")
_SUFFIX = re.compile(r"\.\d{3}$")


# ---------------------------------------------------------------------------
# mesh access
# ---------------------------------------------------------------------------

def _get_mesh(ob, depsgraph, apply_modifiers):
    """Return (mesh, cleanup_fn). Uses the evaluated mesh only when it differs."""
    # the rF2 skeleton (armature modifier) only animates: the GMT gets the undeformed bind pose
    mods = [m for m in ob.modifiers if m.type != "ARMATURE" and m.show_viewport]
    pictures = [m for m in mods if rf2_billboard.is_modifier(m)]       # display only: the GMT gets the points
    if apply_modifiers and depsgraph is not None and pictures and len(mods) > len(pictures):
        for m in pictures:
            m.show_viewport = False
        try:
            depsgraph.update()
            me = bpy.data.meshes.new_from_object(ob.evaluated_get(depsgraph), preserve_all_data_layers=True,
                                                 depsgraph=depsgraph)
        finally:
            for m in pictures:
                m.show_viewport = True
        return me, (lambda: bpy.data.meshes.remove(me))
    if apply_modifiers and depsgraph is not None and len(mods) > len(pictures):
        ev = ob.evaluated_get(depsgraph)
        me = ev.to_mesh()
        return me, ev.to_mesh_clear
    return ob.data, (lambda: None)


def _uv_layers(me):
    layers = list(me.uv_layers)
    named = [me.uv_layers.get(n) for n in UV_NAMES]
    if named[0] is not None:
        out = [l for l in named if l is not None]
        out += [l for l in layers if l not in out]
        return out[:4]
    return layers[:4]


def _corner_normals(me):
    n = len(me.loops)
    arr = np.empty(n * 3, np.float32)
    if hasattr(me, "corner_normals"):
        me.corner_normals.foreach_get("vector", arr)
    else:  # Blender < 4.1
        me.calc_normals_split()
        me.loops.foreach_get("normal", arr)
    return arr.reshape(-1, 3)


def _vertex_colors(me):
    """Per-loop RGBA float colours or None."""
    attrs = getattr(me, "color_attributes", None)
    if not attrs:
        return None
    ca = attrs.get("Col") or attrs.active_color
    if ca is None:
        return None
    n = len(ca.data)
    arr = np.empty(n * 4, np.float32)
    ca.data.foreach_get("color", arr)
    arr = arr.reshape(-1, 4)
    if ca.domain == "POINT":
        vi = np.empty(len(me.loops), np.int64)
        me.loops.foreach_get("vertex_index", vi)
        return arr[vi]
    if ca.domain == "CORNER":
        return arr
    return None


def _world_arrays(ob, me, relative=False):
    """Return dict with world-space per-vertex positions and per-loop data (Blender space).
    relative=True: rotation/scale applied, translation left out (moveable objects)."""
    nv = len(me.vertices)
    co = np.empty(nv * 3, np.float32)
    me.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3).astype(np.float64)
    mw = np.array(ob.matrix_world, dtype=np.float64)
    if relative:
        mw[:3, 3] = 0.0
    co = co @ mw[:3, :3].T + mw[:3, 3]
    nmat = np.linalg.inv(mw[:3, :3]).T

    loop_vi = np.empty(len(me.loops), np.int64)
    me.loops.foreach_get("vertex_index", loop_vi)
    cn = _corner_normals(me).astype(np.float64) @ nmat.T
    ln = np.linalg.norm(cn, axis=1)
    ln[ln == 0] = 1.0
    cn /= ln[:, None]

    uvs = []
    for layer in _uv_layers(me):
        a = np.empty(len(me.loops) * 2, np.float32)
        layer.data.foreach_get("uv", a)
        uvs.append(a.reshape(-1, 2))
    if np.linalg.det(mw[:3, :3]) < 0:
        flip = True  # negative scale flips winding
    else:
        flip = False
    return dict(co=co, loop_vi=loop_vi, cn=cn, uvs=uvs, flip=flip)


# ---------------------------------------------------------------------------
# fingerprint (change tracking)
# ---------------------------------------------------------------------------

def fingerprint(ob, depsgraph=None, apply_modifiers=True):
    """Hash of everything that ends up in the GMT geometry."""
    if ob.type != "MESH":
        return ""
    me, cleanup = _get_mesh(ob, depsgraph, apply_modifiers)
    try:
        w = _world_arrays(ob, me)
        h = hashlib.sha1()
        h.update(np.round(w["co"], 4).astype(np.float32).tobytes())
        h.update(w["loop_vi"].astype(np.int32).tobytes())
        h.update(np.round(w["cn"], 3).astype(np.float32).tobytes())
        for uv in w["uvs"]:
            h.update(np.round(uv, 5).astype(np.float32).tobytes())
        ls = np.empty(len(me.polygons), np.int32)
        me.polygons.foreach_get("loop_start", ls)
        mi = np.empty(len(me.polygons), np.int32)
        me.polygons.foreach_get("material_index", mi)
        h.update(ls.tobytes())
        h.update(mi.tobytes())
        for slot in ob.material_slots:
            h.update((slot.material.name if slot.material else "-").encode("utf-8", "replace"))
        return h.hexdigest()
    finally:
        cleanup()


# ---------------------------------------------------------------------------
# Blender object -> GMT sections
# ---------------------------------------------------------------------------

def _to_gmt(v):
    return v[..., [0, 2, 1]]


def _orthonormal(a, nrm):
    """Project vectors onto the plane of the normal and normalise (fallback: any perpendicular)."""
    a = a - nrm * np.sum(a * nrm, axis=1, keepdims=True)
    l = np.linalg.norm(a, axis=1)
    bad = l < 1e-9
    if bad.any():
        ref = np.where(np.abs(nrm[bad, 0:1]) < 0.9, [[1.0, 0, 0]], [[0, 1.0, 0]])
        a[bad] = np.cross(nrm[bad], ref)
        l[bad] = np.linalg.norm(a[bad], axis=1)
    l[l == 0] = 1.0
    return a / l[:, None]


def _vertex_skin(ob, me):
    """(nverts,8) skin bytes from the bone vertex groups (global bone ids, up to 4 influences)."""
    names = G.bone_names(base64.b64decode(ob["gmt_bones"]))
    lut = {}
    for vg in ob.vertex_groups:
        if vg.name in names:
            lut[vg.index] = names.index(vg.name)
    nv = len(me.vertices)
    K = 8
    idx = np.zeros((nv, K), np.int64)
    wt = np.zeros((nv, K))
    for v in me.vertices:
        gs = sorted(((g.weight, lut[g.group]) for g in v.groups if g.group in lut and g.weight > 0),
                    reverse=True)[:K]
        for k, (wv, bi) in enumerate(gs):
            idx[v.index, k], wt[v.index, k] = bi, wv
    return G.weights_to_skin(idx, wt)


def bone_transform(ob, relative=False):
    """The object's transform in GMT space, row-vector convention, for moving the bind pose."""
    mw = np.array(ob.matrix_world, dtype=np.float64)
    if relative:
        mw[:3, 3] = 0.0
    S = np.eye(4)[[0, 2, 1, 3]]                        # Blender <-> GMT axis swap
    return (S @ mw @ S).T


def is_relative(ob):
    """Moveable objects (and any GMT that came with an origin/pivot) keep their vertices relative to
    the object position, which goes into the GMT header."""
    if str(ob.get("scn_Moveable", "")).strip().lower() == "true":
        return True
    return any(ob.get("gmt_origin", (0, 0, 0))) or any(ob.get("gmt_pivot", (0, 0, 0)))


def object_to_sections(ob, depsgraph=None, apply_modifiers=True, relative=False):
    """Return (sections, slot_indices) in GMT space. Raises GMTError on problems."""
    me, cleanup = _get_mesh(ob, depsgraph, apply_modifiers)
    try:
        me.calc_loop_triangles()
        nt = len(me.loop_triangles)
        if nt == 0:
            raise G.GMTError("object has no faces")
        tl = np.empty(nt * 3, np.int64)
        me.loop_triangles.foreach_get("loops", tl)
        tl = tl.reshape(-1, 3)
        tmat = np.empty(nt, np.int64)
        me.loop_triangles.foreach_get("material_index", tmat)

        w = _world_arrays(ob, me, relative)
        if w["flip"]:
            tl = tl[:, [0, 2, 1]]
        skin = _vertex_skin(ob, me) if ob.get("gmt_bones") else None
        cols = _vertex_colors(me)
        nuv = max(1, len(w["uvs"]))
        pics = rf2_billboard.frames(me)
    finally:
        cleanup()

    sections = []
    slots = []
    for slot in sorted(set(tmat.tolist())):
        sel = tl[tmat == slot]                  # (m,3) loop indices
        L = sel.ravel()
        n = len(L)
        V = np.zeros(n, G.VERTEX_DTYPE)
        V["pos"] = _to_gmt(w["co"][w["loop_vi"][L]]).astype(np.float32)
        V["nrm"] = _to_gmt(w["cn"][L]).astype(np.float32)
        if pics is not None:
            V["nrm"][pics[0][L]] = pics[1][0][L][pics[0][L]]
        if skin is not None:
            V["unk"][:, 1:3] = skin[w["loop_vi"][L]].view("<u4").reshape(-1, 2)
        if cols is not None:
            c = np.clip(np.round(cols[L] * 255.0), 0, 255).astype(np.uint8)
            V["col"] = c[:, [2, 1, 0, 3]]       # RGBA -> BGRA
        else:
            V["col"] = 255
        for k in range(4):
            if k < len(w["uvs"]):
                uv = w["uvs"][k][L].astype(np.float32).copy()
                uv[:, 1] = 1.0 - uv[:, 1]
                V["uv"][:, k, :] = uv
        # snap nearly identical normals of the same position/UV/colour (Blender stores custom
        # normals with ~5e-4 precision) so shared vertices are not split
        K = V.copy()
        K["nrm"] = 0
        gkey = np.ascontiguousarray(K).view(np.dtype((np.void, K.dtype.itemsize))).ravel()
        _, gfirst, ginv = np.unique(gkey, return_index=True, return_inverse=True)
        ginv = ginv.ravel()
        rep = V["nrm"][gfirst][ginv]
        close = np.abs(V["nrm"] - rep).max(1) < 3e-3
        V["nrm"][close] = rep[close]
        # per-corner tangent frame, convention measured on original GMTs (GMT space, raw UVs):
        #   tan = normalize(e1*dv2 - e2*dv1), bin = normalize(e1*du2 - e2*du1)
        m = len(sel)
        cp = V["pos"].astype(np.float64).reshape(m, 3, 3)
        cu = V["uv"][:, 0, :].astype(np.float64).reshape(m, 3, 2)
        e1, e2 = cp[:, 1] - cp[:, 0], cp[:, 2] - cp[:, 0]
        d1, d2 = cu[:, 1] - cu[:, 0], cu[:, 2] - cu[:, 0]

        def _nz(a):
            l = np.linalg.norm(a, axis=1)
            l[l < 1e-20] = 1.0
            return a / l[:, None]
        ct = np.repeat(_nz(e1 * d2[:, 1, None] - e2 * d1[:, 1, None]), 3, axis=0)
        cb = np.repeat(_nz(e1 * d2[:, 0, None] - e2 * d1[:, 0, None]), 3, axis=0)
        if pics is not None:                                 # corners on one point have no frame of their own
            on = pics[0][L]
            ct[on], cb[on] = pics[1][1][L][on], pics[1][2][L][on]
        # split vertices whose corners have opposite tangent frames (mirrored UVs, double sided
        # cards): label each corner relative to the first corner with the same attributes
        gkey = np.ascontiguousarray(V).view(np.dtype((np.void, V.dtype.itemsize))).ravel()
        _, gfirst, ginv = np.unique(gkey, return_index=True, return_inverse=True)
        ginv = ginv.ravel()
        label = ((np.sum(ct * ct[gfirst][ginv], 1) < 0).astype(np.uint32) +
                 2 * (np.sum(cb * cb[gfirst][ginv], 1) < 0).astype(np.uint32))
        V["unk"][:, 0] = label
        # unique vertices (keep first-occurrence order)
        key = np.ascontiguousarray(V).view(np.dtype((np.void, V.dtype.itemsize)))
        _, first, inverse = np.unique(key, return_index=True, return_inverse=True)
        order = np.argsort(first)
        remap = np.empty_like(order)
        remap[order] = np.arange(len(order))
        corner_to_vert = remap[inverse.ravel()]
        verts = V[first[order]].copy()
        verts["unk"][:, 0] = 0
        palette = None
        if skin is not None:
            # bone indices in the vertex are section-local: index into this section's palette
            sb = verts["unk"][:, 1:3].copy().view(np.uint8).reshape(-1, 8)
            used = np.arange(4)[None, :] < sb[:, 7:8]
            palette = np.unique(sb[:, :4][used]) if used.any() else np.zeros(1, np.uint8)
            lut = np.zeros(256, np.uint8)
            lut[palette] = np.arange(len(palette))
            sb[:, :4] = np.where(used, lut[sb[:, :4]], 0)
            verts["unk"][:, 1:3] = sb.view("<u4").reshape(-1, 2)
            palette = palette.astype(np.uint8).tobytes()
        idx = corner_to_vert.reshape(-1, 3)
        # drop degenerate triangles (same vertex twice)
        good = (idx[:, 0] != idx[:, 1]) & (idx[:, 1] != idx[:, 2]) & (idx[:, 0] != idx[:, 2])
        idx = idx[good]
        if len(idx) == 0:
            continue
        nvx = len(verts)
        tacc = np.zeros((nvx, 3))
        bacc = np.zeros((nvx, 3))
        np.add.at(tacc, corner_to_vert, ct)
        np.add.at(bacc, corner_to_vert, cb)
        nrm = verts["nrm"].astype(np.float64)
        verts["tan"] = _orthonormal(tacc, nrm).astype(np.float32)
        verts["bin"] = _orthonormal(bacc, nrm).astype(np.float32)
        if pics is not None:
            c = L[first[order]]
            on = pics[0][c]
            verts["tan"][on], verts["bin"][on] = pics[1][1][c][on], pics[1][2][c][on]
        sections.append(G.GMTWriteSection(verts, idx, len(slots), palette))
        slots.append(slot)
    if not sections:
        raise G.GMTError("object has no valid triangles")
    return sections, slots


# ---------------------------------------------------------------------------
# materials
# ---------------------------------------------------------------------------

def _base_name(name):
    return _SUFFIX.sub("", name)


def _first_texture(mat):
    if mat is None or not getattr(mat, "node_tree", None):
        return None
    nodes = mat.node_tree.nodes
    # prefer the image connected to Base Color
    for n in nodes:
        if n.type == "BSDF_PRINCIPLED":
            tex = rf2_materials.image_node_behind(n.inputs.get("Base Color"))
            if tex is not None and tex.image:
                return tex.image
    for n in nodes:
        if n.type == "TEX_IMAGE" and n.image:
            return n.image
    return None


def material_block(mat):
    if mat is not None and mat.get("gmt_block"):
        raw = base64.b64decode(mat["gmt_block"])
        name = MJ.material_rf2_name(mat)
        if name != mat.get("gmt_name", ""):
            raw = G.rename_material_block(raw, name)  # user renamed the material
        return raw
    if mat is None:
        return G.make_material_block("DEFAULT", "DEFAULT.DDS")
    cut = bool(getattr(getattr(mat, "rf2", None), "cutout", False))
    img = _first_texture(mat)
    if img is not None:
        tex = os.path.basename(bpy.path.abspath(img.filepath)) if img.filepath else img.name
        if not os.path.splitext(tex)[1]:
            tex += ".dds"
    else:
        tex = _base_name(mat.name) + ".dds"
    return G.set_block_cutout(G.make_material_block(MJ.material_rf2_name(mat), tex.upper()), cut)


def store_material_block(mat, raw):
    if raw and not mat.get("gmt_block"):
        mat["gmt_block"] = base64.b64encode(raw).decode("ascii")


# ---------------------------------------------------------------------------
# export
# ---------------------------------------------------------------------------

def _anim_bounds(ob, relative):
    """GMT space box an animated mesh moves in (custom property rf2_anim_bounds, object space)."""
    b = ob.get("rf2_anim_bounds")
    if b is None or len(b) != 6 or not ob.get("gmt_bones"):
        return None
    c = np.array([(b[i], b[1 + j], b[2 + k], 1.0) for i in (0, 3) for j in (0, 3) for k in (0, 3)])
    mw = np.array(ob.matrix_world)
    if relative:
        mw[:3, 3] = 0.0
    p = _to_gmt((c @ mw.T)[:, :3])
    return p.min(0), p.max(0)


def export_object(ob, path, depsgraph=None, apply_modifiers=True, name=None, anchor=None, lod=None):
    """anchor: object whose position becomes the pivot (parts of one car instance share it)."""
    relative = is_relative(ob)
    sections, slots = object_to_sections(ob, depsgraph, apply_modifiers, relative)
    blocks = []
    for s in slots:
        mat = ob.material_slots[s].material if s < len(ob.material_slots) else None
        blocks.append(material_block(mat))
    name = name or ob.get("gmt_name") or os.path.splitext(os.path.basename(path))[0]
    lod = float(lod or ob.get("gmt_lod", 0.0) or 0.0)
    if lod <= 0:
        try:
            lod = float(str(ob.get("scn_LODOut", "")).strip("()"))
        except ValueError:
            lod = 0.0
    if lod <= 0:
        allv = np.concatenate([s.vertices["pos"] for s in sections])
        r = np.linalg.norm(allv.max(0) - allv.min(0)) / 2.0
        lod = float(min(10000.0, max(500.0, r * 16.0)))
    pivot = origin = (0.0, 0.0, 0.0)
    if relative:
        t = ob.matrix_world.translation
        if anchor is not None:
            t0, t = t, anchor.matrix_world.translation
            off = np.array([t0.x - t.x, t0.z - t.z, t0.y - t.y], np.float32)
            for s in sections:
                s.vertices["pos"] += off
        loc = (float(t.x), float(t.z), float(t.y))             # Blender -> GMT space
        origin = tuple(float(c) for c in ob.get("gmt_origin", (0.0, 0.0, 0.0)))
        pivot = tuple(loc[i] - origin[i] for i in range(3))
    bones = b""
    if ob.get("gmt_bones"):
        bones = G.transform_bone_table(base64.b64decode(ob["gmt_bones"]), bone_transform(ob, relative))
    data = G.write_gmt_bytes(name, sections, blocks, lod, float(ob.get("gmt_lod_in", 0.0) or 0.0),
                             pivot, origin, bone_table=bones, bounds=_anim_bounds(ob, relative))
    with open(path, "wb") as fh:
        fh.write(data)
    return sum(len(s.vertices) for s in sections), sum(len(s.indices) for s in sections)


_SAFE = re.compile(r"[^A-Za-z0-9_\-]")


def rf2_safe_name(name):
    """Name usable as SCN instance / GMT file name (Blender '.001' becomes '_001')."""
    return _SAFE.sub("_", name).strip("_") or "object"


def _anim_lines(ob):
    return [l for l in str(ob.get("scn_anims", "")).split("\n") if l.strip()]


def _scn_snippet(name, fn, props, ob=None):
    return rf2_scn.make_instance_block(name, [("MeshFile", fn)] + props, newline="\n",
                                       extra_lines=_anim_lines(ob) if ob is not None else ())


def _new_instance_props(ob):
    anims = "scn_anims" in ob
    props = [(k[4:], str(ob[k])) for k in ob.keys()
             if k.startswith("scn_") and k not in ("scn_instance", "scn_anims") and k[4:].lower() != "meshfile"
             and not (anims and k[4:].lower() in rf2_scn.ANIM_KEYS)]
    if not props:
        props = [("CollTarget", "True"), ("HATTarget", "False")]
    return props


class _Plan:
    """What should happen to one object."""
    __slots__ = ("ob", "orig_instance", "instance", "gmt_file", "gmt_dir", "is_new", "renamed",
                 "share_with")

    def __init__(self, ob):
        self.ob = ob
        self.orig_instance = None   # instance name in the current SCN text (None = new)
        self.instance = None        # instance name to write
        self.gmt_file = None        # target GMT file name
        self.gmt_dir = None         # folder of the original GMT (None = new)
        self.is_new = False
        self.renamed = False
        self.share_with = None      # another plan whose GMT this object just reuses (Alt+D copies)


def make_plans(objects, apply_renames=True, rename_gmt=True, reserved=()):
    """Resolve renames, duplicates (Shift+D/Alt+D copies keep the custom properties) and new objects.
    reserved: instance names that exist in the SCN text and must not be reused."""
    plans = [_Plan(ob) for ob in objects]
    groups = {}
    for p in plans:
        key = p.ob.get("scn_instance") or p.ob.get("gmt_source")
        if key and rf2_vehicle.is_car(p.ob):
            key = "%s|%s|%s" % (p.ob[rf2_vehicle.CAR], p.ob.get("rf2_vehicle_instance"), key)
        if key:
            groups.setdefault(str(key).lower(), []).append(p)
    owner_of = {}
    for key, ps in groups.items():
        owner = next((p for p in ps if p.ob.name == p.ob.get("rf2_import_name", "")), None)
        if owner is None:
            owner = sorted(ps, key=lambda p: p.ob.name)[0]
        for p in ps:
            owner_of[id(p)] = owner
    taken = {str(n).lower() for n in reserved}
    for p in plans:
        ob = p.ob
        owner = owner_of.get(id(p))
        if owner is not None and owner is not p:
            p.is_new = True
            # a linked copy (Alt+D) can reuse the GMT only where it stands: GMT vertices are in
            # world space (moveable objects keep theirs relative and store the position)
            same_place = np.allclose(np.array(ob.matrix_world), np.array(owner.ob.matrix_world), atol=1e-6)
            if ob.data is owner.ob.data and (same_place or is_relative(ob)):
                p.share_with = owner
        elif owner is None or not (ob.get("scn_instance") or rf2_vehicle.is_car(ob)):
            p.is_new = True
        if not p.is_new:
            p.orig_instance = ob.get("scn_instance") or None
            src = ob.get("gmt_source", "")
            p.gmt_dir = os.path.dirname(src) if src else None
            p.renamed = ob.name != ob.get("rf2_import_name", ob.name)
            if p.renamed and apply_renames:
                p.instance = rf2_safe_name(ob.name)
            else:
                p.instance = p.orig_instance or rf2_safe_name(_base_name(ob.name))
            if p.renamed and rename_gmt:
                p.gmt_file = rf2_safe_name(ob.name) + ".gmt"
            else:
                p.gmt_file = _gmt_filename(ob)
            taken.add(p.instance.lower())
    for p in plans:
        if p.is_new:
            if p.share_with is not None:
                p.gmt_file = p.share_with.gmt_file
                p.gmt_dir = p.share_with.gmt_dir
            base = rf2_safe_name(p.ob.name)
            mi = p.ob.get("rf2_merged_instance")
            if mi and p.ob.name == p.ob.get("rf2_import_name", ""):
                base = rf2_safe_name(str(mi))          # object from an added SCN: keep its name
            name, k = base, 1
            while name.lower() in taken:
                name = "%s_%d" % (base, k)
                k += 1
            taken.add(name.lower())
            p.instance = name
            if p.share_with is None:
                p.gmt_file = name + ".gmt"
    return plans


def _resolve_paths(scene, values):
    from . import resolve_rel_dirs
    root = scene.get("rf2_locations_root", "")
    return resolve_rel_dirs(root, values) if root else []


def prepare_merged(scene, plans, depsgraph, apply_modifiers):
    """Objects added from another SCN: an unchanged one keeps its GMT (found through the added
    SearchPath); a changed one gets a GMT name that exists in no search folder (rF2 takes the
    first file of that name it finds). Returns the plans whose GMT does not need to be written."""
    text = _scn_text(scene) or ""
    base_dirs = _resolve_paths(scene, rf2_scn.path_values(text, "SearchPath"))
    merged_dirs = _resolve_paths(scene, [v for v in str(scene.get("rf2_merge_search", "")).split("\n") if v])

    def exists(fn, dirs):
        return any(os.path.isfile(os.path.join(d, fn)) for d in dirs)

    keep = set()
    for p in plans:
        ob = p.ob
        if not (p.is_new and ob.get("rf2_merged_from")) or p.share_with is not None:
            continue
        orig = _gmt_filename(ob)
        unchanged = (ob.get("gmt_hash") == fingerprint(ob, depsgraph, apply_modifiers)
                     and not ob.get("rf2_gmt_dirty"))
        if unchanged and not exists(orig, base_dirs):
            p.gmt_file = orig
            src = ob.get("gmt_source", "")
            p.gmt_dir = os.path.dirname(src) if src else None
            keep.add(id(p))
            continue
        fn, k = p.gmt_file, 1
        stem = os.path.splitext(fn)[0]
        while exists(fn, base_dirs + merged_dirs) and os.path.normcase(fn) != "":
            fn = "%s_%d.gmt" % (stem, k)
            k += 1
        p.gmt_file = fn
    for p in plans:
        if p.share_with is not None:
            p.gmt_file = p.share_with.gmt_file
            p.gmt_dir = p.share_with.gmt_dir
            if id(p.share_with) in keep:
                keep.add(id(p))
    return keep


def _gmt_filename(ob):
    fn = ob.get("gmt_file") or (_base_name(ob.name) + ".gmt")
    if not fn.lower().endswith(".gmt"):
        fn += ".gmt"
    return fn


def _default_gmt_dir(scene_objects):
    dirs = {}
    for ob in scene_objects:
        src = ob.get("gmt_source")
        if src:
            d = os.path.dirname(src)
            dirs[d] = dirs.get(d, 0) + 1
    return max(dirs, key=dirs.get) if dirs else None


def _scn_text(scene):
    txt = bpy.data.texts.get(scene.get("rf2_scn_text", ""))
    if txt is None:
        return None
    t = txt.as_string()
    if scene.get("rf2_scn_crlf", True):
        t = t.replace("\r\n", "\n").replace("\n", "\r\n")
    return t


def build_scn(scene, plans_all, plans_scope, remove_deleted=False):
    """Return (new_text, stats) or (None, reason)."""
    text = _scn_text(scene)
    if text is None:
        return None, "no SCN imported in this scene"
    spans = {s.name.lower(): s for s in rf2_scn.parse_spans(text)}
    changes, renames, blocks, add_lines = {}, {}, [], {}
    for p in plans_all:
        if p.is_new or not p.orig_instance:
            continue
        span = spans.get(p.orig_instance.lower())
        if span is None:
            continue
        kv = {}
        for k in p.ob.keys():
            if not k.startswith("scn_") or k in ("scn_instance", "scn_anims"):
                continue
            key = k[4:]
            if key.lower() == "meshfile":
                continue
            occ = span.values(key)
            cur = str(p.ob[k])
            if not occ or occ[-1][1] != cur:
                kv[key] = cur
        mf = span.values("MeshFile")
        if len(mf) == 1 and mf[0][1].lower() != p.gmt_file.lower():
            kv["MeshFile"] = p.gmt_file
        if kv:
            changes[p.orig_instance] = kv
        have = {al.split()[0].split("=", 1)[1].strip().lower() for al in rf2_scn.anim_lines(text, span)}
        new_anims = [al for al in _anim_lines(p.ob)
                     if al.split()[0].lower().startswith("animfile=")
                     and al.split()[0].split("=", 1)[1].strip().lower() not in have]
        if new_anims:
            add_lines[p.orig_instance] = new_anims
        if p.instance.lower() != p.orig_instance.lower():
            renames[p.orig_instance] = p.instance
    merged = False
    for p in plans_scope:
        if p.is_new:
            blocks.append(rf2_scn.make_instance_block(p.instance, [("MeshFile", p.gmt_file)] +
                                                      _new_instance_props(p.ob),
                                                      extra_lines=_anim_lines(p.ob)))
            merged = merged or bool(p.ob.get("rf2_merged_from"))
    added_paths = 0
    if merged:
        # folders of the added SCN (its GMTs, ANMs, textures and material JSONs)
        for key, prop in (("SearchPath", "rf2_merge_search"), ("MaterialPath", "rf2_merge_material")):
            vals = [v for v in str(scene.get(prop, "")).split("\n") if v]
            text, n = rf2_scn.add_path_lines(text, key, vals)
            added_paths += n
    remove = set()
    if remove_deleted:
        kept = {p.orig_instance.lower() for p in plans_all if p.orig_instance}
        for n in str(scene.get("rf2_imported_instances", "")).split("\n"):
            if n and n.lower() not in kept:
                remove.add(n)
    new_text, stats = rf2_scn.patch_scn(text, changes, blocks, remove, renames, add_lines)
    if new_text is not None:
        stats["paths"] = added_paths
        stats["orphans"] = [p.ob.name for p in plans_all
                            if not p.is_new and p.orig_instance and p.orig_instance.lower() not in spans]
    return new_text, stats


class EXPORT_OT_rf2_gmt(Operator):
    """Export to rFactor 2: GMT meshes, the SCN scene and material JSON files - each optional"""
    bl_idname = "export_scene.rf2_gmt"
    bl_label = "Export rFactor 2"
    bl_options = {"REGISTER", "PRESET"}

    directory: StringProperty(subtype="DIR_PATH")
    filter_folder: BoolProperty(default=True, options={"HIDDEN"})
    filter_glob: StringProperty(default="*.gmt;*.scn;*.json", options={"HIDDEN"})

    export_gmt: BoolProperty(name="GMT Meshes", default=True)
    export_scn: BoolProperty(name="SCN Scene", default=True,
                             description="Write the SCN: changed instance properties, renamed and new "
                                         "objects. Everything else in the file stays exactly as it was")
    export_json: BoolProperty(name="Material JSONs", default=True,
                              description="Write the rF2 material JSON files of the exported objects' materials")

    scope: EnumProperty(
        name="Objects",
        items=(("SELECTED", "Selected", "Only selected objects"),
               ("VISIBLE", "Visible", "All visible mesh objects"),
               ("ALL", "All", "All mesh objects in the scene")),
        default="VISIBLE")
    only_modified: BoolProperty(
        name="Only Modified", default=False,
        description="GMTs: only objects whose geometry/UVs/material assignment changed, that were "
                    "renamed or are new. JSONs: only edited materials")
    target: EnumProperty(
        name="Write To",
        items=(("ORIGINAL", "Original Files", "Overwrite the files that were imported (GMT folder, "
                                              "SCN, MaterialPath). New GMTs go next to the others"),
               ("FOLDER", "Chosen Folder", "Write everything into the folder chosen in the file browser")),
        default="ORIGINAL")
    backup: BoolProperty(name="Backup (.bak)", default=True,
                         description="Keep a copy of every file before it is overwritten")
    apply_modifiers: BoolProperty(name="Apply Modifiers", default=True)
    apply_renames: BoolProperty(
        name="Renamed Objects -> Instance Names", default=True,
        description="An object renamed in Blender renames its SCN instance (and every IncludeIns "
                    "reference to it)")
    rename_gmt: BoolProperty(
        name="Renamed Objects -> GMT File Names", default=True,
        description="An object renamed in Blender is written to a GMT of the new name (MeshFile is "
                    "updated). The old GMT file is not deleted")
    remove_deleted: BoolProperty(
        name="Remove Deleted Objects from SCN", default=False,
        description="Remove the Instance blocks of imported objects that no longer exist in Blender. "
                    "References in groups/reflection mappers are left alone")

    def draw(self, context):
        l = self.layout
        col = l.column(heading="Export")
        col.prop(self, "export_gmt")
        r = col.row()
        r.enabled = bool(context.scene.get("rf2_scn_text"))
        r.prop(self, "export_scn")
        col.prop(self, "export_json")
        l.separator()
        l.prop(self, "target")
        l.prop(self, "scope")
        l.prop(self, "only_modified")
        l.prop(self, "backup")
        l.prop(self, "apply_modifiers")
        box = l.box()
        box.label(text="Renaming")
        box.prop(self, "apply_renames")
        box.prop(self, "rename_gmt")
        box.prop(self, "remove_deleted")

    def invoke(self, context, event):
        for ob in context.selected_objects or context.scene.objects:
            src = ob.get("gmt_source")
            if src:
                self.directory = os.path.dirname(src) + os.sep
                break
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def _objects(self, context):
        if self.scope == "SELECTED":
            obs = context.selected_objects
        elif self.scope == "VISIBLE":
            obs = [o for o in context.view_layer.objects if o.visible_get() or o.get(rf2_visibility.MARK)]
        else:
            obs = context.scene.objects
        if self.scope != "SELECTED" and context.scene.get("rf2_scn_text"):
            obs = [o for o in obs if not rf2_vehicle.is_car(o)]     # a car on a track is only there to look at
        return [o for o in obs if o.type == "MESH" and not o.get("rf2_helper")]

    def _backup(self, path):
        if self.backup and os.path.isfile(path):
            shutil.copy2(path, path + ".bak")

    def execute(self, context):
        with rf2_visibility.all_shown(context.scene):
            return self._run(context)

    def _run(self, context):
        scene = context.scene
        folder = bpy.path.abspath(self.directory) if self.directory else ""
        to_folder = self.target == "FOLDER"
        if to_folder and not os.path.isdir(folder):
            self.report({"ERROR"}, "Choose a valid output folder")
            return {"CANCELLED"}
        with rf2_vehicle.at_origin(context.scene), rf2_anim.rest_pose(context):      # the bind pose is exported, not the animation frame
            return self._execute(context)

    def _execute(self, context):
        scene = context.scene
        folder = bpy.path.abspath(self.directory) if self.directory else ""
        to_folder = self.target == "FOLDER"
        scope = self._objects(context)
        all_mesh = [o for o in scene.objects if o.type == "MESH" and not o.get("rf2_helper")
                    and (o in scope or not rf2_vehicle.is_car(o))]
        stext = _scn_text(scene)
        reserved = [sp.name for sp in rf2_scn.parse_spans(stext)] if stext else []
        plans_all = make_plans(all_mesh, self.apply_renames, self.rename_gmt, reserved)
        by_ob = {p.ob.name: p for p in plans_all}
        plans_scope = [by_ob[o.name] for o in scope if o.name in by_ob]
        depsgraph = context.evaluated_depsgraph_get()
        keep_gmt = prepare_merged(scene, plans_all, depsgraph, self.apply_modifiers)
        default_dir = _default_gmt_dir(all_mesh)
        t0 = time.time()
        report = {"gmt": 0, "skipped": 0, "json": 0, "scn": ""}
        failed, written_gmt = [], {}

        # ---------------- GMT ----------------
        if self.export_gmt:
            for p in plans_scope:
                ob = p.ob
                if p.share_with is not None:
                    continue           # Alt+D copy: same mesh data, the GMT is written once
                if id(p) in keep_gmt and not (to_folder and not self.only_modified):
                    report["skipped"] += 1
                    continue           # unchanged object of an added SCN: its GMT stays where it is
                fp = fingerprint(ob, depsgraph, self.apply_modifiers)
                changed = (not ob.get("gmt_hash") or ob.get("gmt_hash") != fp or p.is_new
                           or bool(ob.get("rf2_gmt_dirty"))
                           or p.gmt_file.lower() != _gmt_filename(ob).lower())
                if self.only_modified and not changed:
                    report["skipped"] += 1
                    continue
                if to_folder:
                    out_dir = folder
                else:
                    out_dir = p.gmt_dir or default_dir or folder
                if not out_dir or not os.path.isdir(out_dir):
                    failed.append("%s: no folder to write the GMT to" % ob.name)
                    continue
                path = os.path.join(out_dir, p.gmt_file)
                key = os.path.normcase(os.path.abspath(path))
                if key in written_gmt:
                    if written_gmt[key].data is not ob.data:
                        failed.append("%s: %s is already written by %s" % (ob.name, p.gmt_file,
                                                                            written_gmt[key].name))
                    continue
                try:
                    self._backup(path)
                    export_object(ob, path, depsgraph, self.apply_modifiers,
                                  name=os.path.splitext(p.gmt_file)[0])
                except (G.GMTError, OSError, ValueError) as ex:
                    failed.append("%s: %s" % (ob.name, ex))
                    continue
                written_gmt[key] = ob
                report["gmt"] += 1
                if not to_folder:
                    ob["gmt_hash"] = fp
                    if "rf2_gmt_dirty" in ob:
                        del ob["rf2_gmt_dirty"]
                    ob["gmt_source"] = path
                    ob["gmt_file"] = p.gmt_file
                    ob["gmt_name"] = os.path.splitext(p.gmt_file)[0]

        # ---------------- JSON ----------------
        if self.export_json:
            mats = []
            for p in plans_scope:
                for slot in p.ob.material_slots:
                    m = slot.material
                    if m is not None and MJ.has_json(m) and m not in mats:
                        mats.append(m)
            for m in mats:
                unchanged = not MJ.is_modified(m) and bool(m.get("rf2_json_hash"))
                # an unchanged JSON is never rewritten in place (it would be identical anyway);
                # into a separate folder it is copied unless "Only Modified" is on
                if unchanged and (self.only_modified or not to_folder):
                    continue
                try:
                    path = MJ.write_material_json(m, scene, folder if to_folder else None, self.backup)
                except OSError as ex:
                    failed.append("%s.json: %s" % (m.name, ex))
                    continue
                if not path:
                    failed.append("%s: no MaterialPath known - export to a folder" % m.name)
                    continue
                report["json"] += 1

        # ---------------- SCN ----------------
        if self.export_scn and scene.get("rf2_scn_text"):
            new_text, stats = build_scn(scene, [p for p in plans_all if not rf2_vehicle.is_car(p.ob)],
                                        [p for p in plans_scope if not rf2_vehicle.is_car(p.ob)],
                                        self.remove_deleted)
            if new_text is None:
                failed.append("SCN: %s" % stats)
            else:
                orig_path = scene.get("rf2_scn_path", "")
                path = os.path.join(folder, os.path.basename(orig_path)) if to_folder else orig_path
                try:
                    self._backup(path)
                    with open(path, "wb") as fh:
                        fh.write(new_text.encode("latin-1", errors="replace"))
                    report["scn"] = "%s (%d changed, %d renamed, %d references, %d new, %d removed%s)" % (
                        os.path.basename(path), stats["changed"], stats["renamed"], stats["references"],
                        stats["added"], stats["removed"],
                        ", %d search/material paths added" % stats["paths"] if stats.get("paths") else "")
                    if stats.get("orphans"):
                        failed.append("SCN: %d object(s) belong to an instance that is not in %s and were "
                                      "not written: %s" % (len(stats["orphans"]), os.path.basename(path),
                                                           ", ".join(stats["orphans"][:6])))
                    if not to_folder:
                        # the written file is the new baseline
                        txt = bpy.data.texts.get(scene["rf2_scn_text"])
                        txt.from_string(new_text.replace("\r\n", "\n"))
                        names = set(str(scene.get("rf2_imported_instances", "")).split("\n"))
                        for p in plans_all:
                            if p.orig_instance and p.instance != p.orig_instance:
                                names.discard(p.orig_instance)
                                names.add(p.instance)
                            if p.orig_instance or p in plans_scope:
                                if p.is_new and p not in plans_scope:
                                    continue
                                p.ob["scn_instance"] = p.instance
                                p.ob["rf2_import_name"] = p.ob.name
                                p.ob["gmt_file"] = p.gmt_file
                                for k in ("rf2_merged_from", "rf2_merged_instance"):
                                    if k in p.ob:
                                        del p.ob[k]
                                names.add(p.instance)
                        scene["rf2_imported_instances"] = "\n".join(sorted(n for n in names if n))
                except OSError as ex:
                    failed.append("SCN: %s" % ex)
        elif self.export_gmt:
            # no SCN in this scene: offer Instance entries for new objects as a text block
            snippets = [_scn_snippet(p.instance, p.gmt_file, _new_instance_props(p.ob), p.ob)
                        for p in plans_scope if p.is_new and not rf2_vehicle.is_car(p.ob)]
            if snippets:
                txt = bpy.data.texts.get("rf2_scn_additions") or bpy.data.texts.new("rf2_scn_additions")
                txt.write("".join(snippets))
                self.report({"INFO"}, "SCN entries for %d new object(s) in text block 'rf2_scn_additions'"
                            % len(snippets))

        for f in failed:
            self.report({"WARNING"}, f)
        msg = "GMT: %d written, %d unchanged" % (report["gmt"], report["skipped"])
        if self.export_json:
            msg += " | JSON: %d" % report["json"]
        if report["scn"]:
            msg += " | SCN: %s" % report["scn"]
        self.report({"INFO"}, msg + " | %.1fs" % (time.time() - t0))
        return {"FINISHED"}




class OBJECT_OT_rf2_reset_tracking(Operator):
    """Treat the selected objects as unchanged (use their current state as the new baseline)"""
    bl_idname = "object.rf2_reset_tracking"
    bl_label = "rFactor 2: Mark as Unchanged"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        with rf2_vehicle.at_origin(context.scene), rf2_anim.rest_pose(context):
            return self._run(context)

    def _run(self, context):
        dg = context.evaluated_depsgraph_get()
        n = 0
        for ob in context.selected_objects:
            if ob.type == "MESH" and not ob.get("rf2_helper"):
                ob["gmt_hash"] = fingerprint(ob, dg)
                if "rf2_gmt_dirty" in ob:
                    del ob["rf2_gmt_dirty"]
                n += 1
        self.report({"INFO"}, "%d object(s) marked as unchanged" % n)
        return {"FINISHED"}


class OBJECT_OT_rf2_select_modified(Operator):
    """Select all mesh objects that would be exported with 'Only Modified Objects'"""
    bl_idname = "object.rf2_select_modified"
    bl_label = "rFactor 2: Select Modified"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        with rf2_vehicle.at_origin(context.scene), rf2_anim.rest_pose(context):
            return self._run(context)

    def _run(self, context):
        dg = context.evaluated_depsgraph_get()
        n = 0
        for ob in context.view_layer.objects:
            if ob.type != "MESH" or ob.get("rf2_helper"):
                continue
            mod = (not ob.get("gmt_hash") or ob.get("gmt_hash") != fingerprint(ob, dg)
                   or bool(ob.get("rf2_gmt_dirty")))
            ob.select_set(mod)
            n += mod
        self.report({"INFO"}, "%d modified/new object(s)" % n)
        return {"FINISHED"}


class OBJECT_OT_rf2_scn_prop_add(Operator):
    """Add an SCN instance property to the active object (e.g. HATTarget = True)"""
    bl_idname = "object.rf2_scn_prop_add"
    bl_label = "Add SCN Property"
    bl_options = {"REGISTER", "UNDO"}

    key: EnumProperty(name="Property", items=[(k, k, "") for k in (
        "CollTarget", "HATTarget", "Render", "LODIn", "LODOut", "ShadowCaster", "ShadowReceiver",
        "ShadowGroups", "VisGroups", "Response", "Deformable", "Moveable", "Reflect")] + [("CUSTOM", "Custom...", "")])
    custom: StringProperty(name="Custom Name")
    value: StringProperty(name="Value", default="True")

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        ob = context.object
        key = self.custom.strip() if self.key == "CUSTOM" else self.key
        if not ob or not key:
            return {"CANCELLED"}
        ob["scn_" + key] = self.value
        return {"FINISHED"}


class OBJECT_PT_rf2_instance(bpy.types.Panel):
    bl_label = "rFactor 2 Instance (SCN)"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "object"

    @classmethod
    def poll(cls, context):
        return (context.object is not None and context.object.type == "MESH"
                and not context.object.get("rf2_helper") and not rf2_vehicle.is_car(context.object))

    def draw(self, context):
        ob = context.object
        l = self.layout
        col = l.column(align=True)
        inst = ob.get("scn_instance")
        if inst:
            renamed = ob.name != ob.get("rf2_import_name", ob.name)
            col.label(text="Instance: %s" % inst + ("  ->  %s (renamed)" % rf2_safe_name(ob.name) if renamed else ""),
                      icon="OUTLINER_OB_MESH")
        else:
            col.label(text="New instance: %s" % rf2_safe_name(ob.name), icon="ADD")
        col.label(text="GMT: %s" % (ob.get("gmt_file") or rf2_safe_name(ob.name) + ".gmt"), icon="FILE")
        if ob.get("rf2_merged_from"):
            col.label(text="Added from %s - written as a new instance" % ob["rf2_merged_from"], icon="IMPORT")
        if ob.get("gmt_bones"):
            col.label(text="Animated mesh: %d bones (bind pose moves with the object)" %
                      (len(ob.vertex_groups)), icon="ARMATURE_DATA")
        anims = _anim_lines(ob)
        keys = sorted(k for k in ob.keys() if k.startswith("scn_") and k not in ("scn_instance", "scn_anims")
                      and not (anims and k[4:].lower() in rf2_scn.ANIM_KEYS))
        if anims:
            ab = l.box()
            for a in anims:
                ab.label(text=a, icon="ACTION")
        box = l.box()
        if not keys:
            box.label(text="No SCN properties (new objects get CollTarget=True HATTarget=False)")
        for k in keys:
            box.prop(ob, '["%s"]' % k, text=k[4:])
        l.operator(OBJECT_OT_rf2_scn_prop_add.bl_idname, icon="ADD")
