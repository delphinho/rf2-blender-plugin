# SPDX-License-Identifier: GPL-3.0-or-later
"""Billboards: pictures that rF2 turns towards the camera (BILLBOARD flag of the material, e.g. spectators).
In the GMT all corners of a picture lie on one point; the fourth UV set holds the distance of each corner to that
point in metres. The mesh keeps these points, a Geometry Nodes modifier only unfolds the pictures for display:
    corner = point + right x U + up x V,  right = up x (camera - point), level and of length 1
as in the compiled vertex shader (V as stored in the file)."""

import re

import bpy
import numpy as np

GROUP, MODIFIER = "rF2 Billboards", "rF2 Billboards"
OFFSET = "rf2_billboard"                    # per vertex: U, V in Blender units, 1 = part of a billboard
FRAME = ("rf2_bb_normal", "rf2_bb_tangent", "rf2_bb_binormal")      # per corner, GMT space, only for the export


def find(gmesh, matlib=None):
    """Mask of the triangles that are billboards: corners on one point, but apart in the fourth UV set"""
    tris = gmesh.triangles
    out = np.zeros(len(tris), dtype=bool)
    if len(gmesh.uvs) < 4 or not len(tris):
        return out
    p, uv = gmesh.positions[tris], gmesh.uvs[3][tris]
    flat = (p[:, 0] == p[:, 1]).all(1) & (p[:, 0] == p[:, 2]).all(1)
    a, b = uv[:, 1] - uv[:, 0], uv[:, 2] - uv[:, 0]
    out = flat & (np.abs(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]) > 1e-9)
    for i in np.unique(gmesh.tri_material[out]) if matlib is not None and out.any() else ():
        d = matlib.get(gmesh.materials[i].name) if 0 <= i < len(gmesh.materials) else None
        if d and not is_billboard(d):
            out &= gmesh.tri_material != i
    return out


CROWD_NAME = re.compile(r"(crowd|spectator)(?!s?_?(barrier|fence|control))", re.I)
CROWD_MATERIAL = re.compile(r"crowd|spectator|people|audience", re.I)
CROWD_BYTES = re.compile(CROWD_MATERIAL.pattern.encode(), re.I)            # quick look into the file first


def is_crowd_mesh(gmesh, matlib=None):
    """Billboards with a spectator material, e.g. CROWD_SIT. Not a grandstand that has spectators in its mesh"""
    pics = find(gmesh, matlib)
    return bool(len(pics)) and bool(pics.all()) and any(CROWD_MATERIAL.search(gmesh.materials[i].name) for i in np.unique(gmesh.tri_material[pics])
               if 0 <= i < len(gmesh.materials))


def is_billboard(mdef):
    return (mdef.get("preprocessorFlags") or {}).get("BILLBOARD", "@Undef") not in ("@Undef", "@Null", None)


def group():
    g = bpy.data.node_groups.get(GROUP)
    if g is not None:
        return g
    g = bpy.data.node_groups.new(GROUP, "GeometryNodeTree")
    g.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    g.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    if hasattr(g, "is_modifier"):
        g.is_modifier = True
    N, L = g.nodes, g.links

    def node(kind, x, y, **kw):
        n = N.new(kind)
        n.location = (x, y)
        for k, v in kw.items():
            setattr(n, k, v)
        return n

    def vec(op, x, y, *src):
        n = node("ShaderNodeVectorMath", x, y, operation=op)
        for i, s in enumerate(src):
            if s is not None:
                L.new(s, n.inputs[i])
        return n
    gin, gout = node("NodeGroupInput", 0, 300), node("NodeGroupOutput", 1500, 300)
    cam = node("GeometryNodeInputActiveCamera", -200, -100)
    info = node("GeometryNodeObjectInfo", 0, -100, transform_space="RELATIVE")
    L.new(cam.outputs[0], info.inputs["Object"])
    to_cam = vec("SUBTRACT", 200, -100, info.outputs["Location"], node("GeometryNodeInputPosition", 0, -350).outputs[0])
    sep = node("ShaderNodeSeparateXYZ", 380, -100)
    L.new(to_cam.outputs[0], sep.inputs[0])
    neg = node("ShaderNodeMath", 560, -200, operation="MULTIPLY")
    neg.inputs[1].default_value = -1.0
    L.new(sep.outputs["X"], neg.inputs[0])
    side = node("ShaderNodeCombineXYZ", 740, -100)          # (y, -x, 0): up x direction in rF2's left-handed space
    L.new(sep.outputs["Y"], side.inputs["X"])
    L.new(neg.outputs[0], side.inputs["Y"])
    right = vec("NORMALIZE", 920, -100, side.outputs[0])
    attr = node("GeometryNodeInputNamedAttribute", 380, -400, data_type="FLOAT_VECTOR")
    attr.inputs["Name"].default_value = OFFSET
    val = next(o for o in attr.outputs if o.name == "Attribute" and o.enabled)
    uv = node("ShaderNodeSeparateXYZ", 740, -400)
    L.new(val, uv.inputs[0])
    wide = vec("SCALE", 1100, -100, right.outputs[0])
    L.new(uv.outputs["X"], wide.inputs["Scale"])
    high = node("ShaderNodeCombineXYZ", 1100, -300)
    L.new(uv.outputs["Y"], high.inputs["Z"])
    put = node("GeometryNodeSetPosition", 1300, 300)
    L.new(gin.outputs[0], put.inputs["Geometry"])
    L.new(uv.outputs["Z"], put.inputs["Selection"])
    L.new(vec("ADD", 1280, -100, wide.outputs[0], high.outputs[0]).outputs[0], put.inputs["Offset"])
    L.new(put.outputs[0], gout.inputs[0])
    return g


def store(me, gmesh, vert_src, corner, corner_bb, scale):
    """Offsets and the original tangent frames. vert_src: GMT vertex of each Blender vertex, -1 = no billboard"""
    on = vert_src >= 0
    data = np.zeros((len(vert_src), 3), np.float32)
    data[on, 0] = gmesh.uvs[3][vert_src[on], 0] * scale
    data[on, 1] = (1.0 - gmesh.uvs[3][vert_src[on], 1]) * scale
    data[on, 2] = 1.0
    me.attributes.new(OFFSET, "FLOAT_VECTOR", "POINT").data.foreach_set("vector", data.ravel())
    for name, src in zip(FRAME, (gmesh.normals[:, [0, 2, 1]], gmesh.tangents, gmesh.binormals)):
        v = np.where(corner_bb[:, None], src[corner], 0.0).astype(np.float32)
        me.attributes.new(name, "FLOAT_VECTOR", "CORNER").data.foreach_set("vector", v.ravel())


def frames(me):
    """(corner mask, [normal, tangent, binormal]) of the stored billboard corners, or None"""
    at = [me.attributes.get(n) for n in FRAME]
    if any(a is None or a.domain != "CORNER" or a.data_type != "FLOAT_VECTOR" for a in at):
        return None
    out = []
    for a in at:
        v = np.empty(len(me.loops) * 3, np.float32)
        a.data.foreach_get("vector", v)
        out.append(v.reshape(-1, 3))
    return (np.abs(out[0]).max(1) > 0), out


def add_modifier(ob, show=True):
    mod = ob.modifiers.new(MODIFIER, "NODES")
    mod.node_group = group()
    mod.show_viewport = mod.show_render = show
    return mod


def is_modifier(m):
    return m.type == "NODES" and m.node_group is not None and m.node_group.name.split(".")[0] == GROUP


def modifiers():
    return [m for o in bpy.data.objects if o.type == "MESH" for m in o.modifiers if is_modifier(m)]


def show(on):
    for m in modifiers():
        m.show_viewport = m.show_render = on


def shown():
    return any(m.show_viewport for m in modifiers())
