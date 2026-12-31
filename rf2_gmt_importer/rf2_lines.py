# SPDX-License-Identifier: GPL-3.0-or-later
"""Helper objects for AIW and CAM: line and circle meshes that are visible in every shading mode (geometry
nodes turn edges into thin tubes) and are never exported as track geometry."""

import re

import bpy
import numpy as np

HELPER = "rf2_helper"          # objects with this property are ignored by the GMT export and the RDT generator
TUBE_GROUP = "rF2 Helper Lines"
ZONE_GROUP = "rF2 Camera Zones"


def is_helper(ob):
    return bool(ob.get(HELPER)) or bool(ob.get("rf2_vehicle"))


def nonrender_collections():
    """Collections of the SCN import that hold the instances with Render=False"""
    return [c for c in bpy.data.collections if re.search(r"_nonrender(\.\d+)?$", c.name) and not is_helper(c)]


def is_nonrender(ob):
    """Invisible walls, timing lines and so on: Render=False in the SCN, or not rendered in Blender"""
    v = next((str(ob[k]) for k in ob.keys() if k.lower() in ("scn_render", "render")), "")
    return v.strip().lower() in ("false", "0") or (
        ob.hide_render and not ob.get("rf2_vis_hidden")) or any(c.hide_render for c in ob.users_collection)


def to_blender(p):
    """rF2 (x, y up, z) -> Blender (x, z, y)"""
    return np.asarray(p, dtype=np.float64)[..., [0, 2, 1]]


to_rf2 = to_blender             # the swap is its own inverse


def material(name, color):
    m = bpy.data.materials.get(name)
    if m is not None:
        return m
    m = bpy.data.materials.new(name)
    if bpy.app.version < (5, 0, 0):
        m.use_nodes = True
    nt = m.node_tree
    nt.nodes.clear()
    em, out = nt.nodes.new("ShaderNodeEmission"), nt.nodes.new("ShaderNodeOutputMaterial")
    em.location = (-200, 0)
    em.inputs["Color"].default_value = tuple(color) + (1.0,)
    nt.links.new(em.outputs[0], out.inputs[0])
    m.diffuse_color = tuple(color) + (1.0,)
    m[HELPER] = True
    return m


def area_material(name, color, alpha=0.5):
    """See-through colour that does not depend on the light"""
    m = bpy.data.materials.get(name)
    if m is not None:
        return m
    m = material(name, color)
    nt = m.node_tree
    em = next(n for n in nt.nodes if n.type == "EMISSION")
    out = next(n for n in nt.nodes if n.type == "OUTPUT_MATERIAL")
    mix, clear = nt.nodes.new("ShaderNodeMixShader"), nt.nodes.new("ShaderNodeBsdfTransparent")
    mix.inputs[0].default_value = alpha
    nt.links.new(clear.outputs[0], mix.inputs[1])
    nt.links.new(em.outputs[0], mix.inputs[2])
    nt.links.new(mix.outputs[0], out.inputs[0])
    m.diffuse_color = tuple(color) + (alpha,)
    if hasattr(m, "surface_render_method"):
        m.surface_render_method = "BLENDED"
    return m


def ground(context):
    """Function (x, y, z near the surface) -> height of the visible surface there, or None"""
    from mathutils import Vector
    scene, dg, down, skip = context.scene, context.evaluated_depsgraph_get(), Vector((0, 0, -1)), {}

    def look(x, y, z, up=1.0, reach=4.0):
        o = Vector((x, y, z + up))
        for _ in range(12):
            left = reach - (z + up - o.z)
            if left <= 0:
                return None
            ok, loc, _n, _i, ob, _m = scene.ray_cast(dg, o, down, distance=left)
            if not ok:
                return None
            k = skip.get(ob.name)
            if k is None:
                k = skip[ob.name] = is_helper(ob.original) or is_nonrender(ob.original)
            if not k:
                return loc.z
            o.z = loc.z - 0.002
        return None
    return look


def _group(name, zones):
    g = bpy.data.node_groups.get(name)
    if g is not None:
        return g
    g = bpy.data.node_groups.new(name, "GeometryNodeTree")
    g.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    s = g.interface.new_socket("Thickness", in_out="INPUT", socket_type="NodeSocketFloat")
    s.default_value, s.min_value = 0.2, 0.0
    s = g.interface.new_socket("Lift", in_out="INPUT", socket_type="NodeSocketFloat")
    s.default_value = 0.15
    g.interface.new_socket("Material", in_out="INPUT", socket_type="NodeSocketMaterial")
    g.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    N, L = g.nodes, g.links
    gin, gout = N.new("NodeGroupInput"), N.new("NodeGroupOutput")
    prof = N.new("GeometryNodeCurvePrimitiveCircle")
    prof.inputs["Resolution"].default_value = 4
    half = N.new("ShaderNodeMath")
    half.operation = "MULTIPLY"
    half.inputs[1].default_value = 0.5
    L.new(gin.outputs["Thickness"], half.inputs[0])
    L.new(half.outputs[0], prof.inputs["Radius"])
    tube = N.new("GeometryNodeCurveToMesh")
    L.new(prof.outputs["Curve"], tube.inputs["Profile Curve"])
    if zones:
        circ, attr = N.new("GeometryNodeCurvePrimitiveCircle"), N.new("GeometryNodeInputNamedAttribute")
        circ.inputs["Resolution"].default_value = 48
        circ.inputs["Radius"].default_value = 1.0
        attr.data_type = "FLOAT"
        attr.inputs["Name"].default_value = "radius"
        inst, real = N.new("GeometryNodeInstanceOnPoints"), N.new("GeometryNodeRealizeInstances")
        L.new(gin.outputs["Geometry"], inst.inputs["Points"])
        L.new(circ.outputs["Curve"], inst.inputs["Instance"])
        L.new(attr.outputs["Attribute"], inst.inputs["Scale"])
        L.new(inst.outputs["Instances"], real.inputs["Geometry"])
        L.new(real.outputs["Geometry"], tube.inputs["Curve"])
    else:
        m2c = N.new("GeometryNodeMeshToCurve")
        L.new(gin.outputs["Geometry"], m2c.inputs["Mesh"])
        L.new(m2c.outputs["Curve"], tube.inputs["Curve"])
    move, up, mat = N.new("GeometryNodeSetPosition"), N.new("ShaderNodeCombineXYZ"), N.new("GeometryNodeSetMaterial")
    L.new(gin.outputs["Lift"], up.inputs["Z"])
    L.new(tube.outputs["Mesh"], move.inputs["Geometry"])
    L.new(up.outputs["Vector"], move.inputs["Offset"])
    L.new(move.outputs["Geometry"], mat.inputs["Geometry"])
    L.new(gin.outputs["Material"], mat.inputs["Material"])
    L.new(mat.outputs["Geometry"], gout.inputs["Geometry"])
    for i, n in enumerate(N):
        n.location = (180 * i - 900, -60 * (i % 4))
    return g


def _set_input(mod, group, name, value):
    ident = next(i.identifier for i in group.interface.items_tree
                 if getattr(i, "in_out", "") == "INPUT" and i.name == name)
    props = getattr(mod, "properties", None)          # Blender 5.2 and later
    if props is not None and hasattr(props, "inputs"):
        getattr(props.inputs, ident).value = value
    else:
        mod[ident] = value


def add_modifier(ob, mat, zones=False, thickness=0.2, lift=0.15):
    g = _group(ZONE_GROUP if zones else TUBE_GROUP, zones)
    mod = ob.modifiers.new("rF2 Display", "NODES")
    mod.node_group = g
    mod.show_in_editmode = True
    _set_input(mod, g, "Thickness", thickness)
    _set_input(mod, g, "Lift", lift)
    _set_input(mod, g, "Material", mat)
    if not len(ob.data.materials):
        ob.data.materials.append(mat)
    return mod


def set_thickness(value):
    for ob in bpy.data.objects:
        if is_helper(ob):
            for mod in ob.modifiers:
                if mod.type == "NODES" and mod.node_group and mod.node_group.name in (TUBE_GROUP, ZONE_GROUP):
                    _set_input(mod, mod.node_group, "Thickness", value)
                    ob.update_tag()


def mesh_object(name, co, edges, collection):
    me = bpy.data.meshes.new(name)
    me.from_pydata([tuple(map(float, p)) for p in co], [tuple(map(int, e)) for e in edges], [])
    ob = bpy.data.objects.new(name, me)
    ob[HELPER] = True
    ob.hide_render = True
    collection.objects.link(ob)
    return ob


def int_attribute(me, name, values):
    a = me.attributes.get(name) or me.attributes.new(name, "INT", "POINT")
    a.data.foreach_set("value", np.asarray(values, dtype=np.int32))


def float_attribute(me, name, values):
    a = me.attributes.get(name) or me.attributes.new(name, "FLOAT", "POINT")
    a.data.foreach_set("value", np.asarray(values, dtype=np.float32))


def read_attribute(me, name, dtype, default=0):
    out = np.full(len(me.vertices), default, dtype)
    a = me.attributes.get(name)
    if a is not None and a.domain == "POINT" and len(a.data) == len(out):
        a.data.foreach_get("value", out)
    return out


def coords(ob):
    """World coordinates of the vertices, also while the object is being edited."""
    if ob.mode == "EDIT":
        ob.update_from_editmode()
    n = len(ob.data.vertices)
    co = np.empty(n * 3, np.float32)
    ob.data.vertices.foreach_get("co", co)
    mw = np.array(ob.matrix_basis if ob.parent is None else ob.matrix_world, dtype=np.float64)
    return co.reshape(-1, 3).astype(np.float64) @ mw[:3, :3].T + mw[:3, 3]


def set_coords(ob, co):
    ob.matrix_basis.identity()
    ob.data.vertices.foreach_set("co", np.ascontiguousarray(co, dtype=np.float32).ravel())
    ob.data.update()


def selected(ob):
    if ob.mode == "EDIT":
        ob.update_from_editmode()
    s = np.zeros(len(ob.data.vertices), bool)
    ob.data.vertices.foreach_get("select", s)
    return s


class object_mode:
    """Leave edit mode for the block, then return to it with the same selection."""

    def __init__(self, context):
        self.context = context

    def __enter__(self):
        self.mode = self.context.mode
        if self.mode != "OBJECT" and bpy.ops.object.mode_set.poll():
            bpy.ops.object.mode_set(mode="OBJECT")

    def __exit__(self, *exc):
        if self.mode == "EDIT_MESH" and bpy.ops.object.mode_set.poll():
            bpy.ops.object.mode_set(mode="EDIT")


def remove_collection(coll):
    for ob in list(coll.all_objects):
        data = ob.data
        bpy.data.objects.remove(ob)
        if data is not None and data.users == 0:
            (bpy.data.meshes if isinstance(data, bpy.types.Mesh) else bpy.data.cameras).remove(data)
    for c in list(coll.children_recursive):
        bpy.data.collections.remove(c)
    bpy.data.collections.remove(coll)


def store_text(name, text):
    t = bpy.data.texts.new(name)
    t.from_string(text.replace("\r\n", "\n"))
    return t


def read_file(path):
    """(text with \\n, uses CRLF, ends with a newline)"""
    with open(path, "rb") as fh:
        raw = fh.read().decode("latin-1")
    return raw.replace("\r\n", "\n"), "\r\n" in raw


def write_file(path, text, crlf):
    """Write atomically; a file that is replaced is kept once as <name>.bak"""
    import os
    data = (text.replace("\n", "\r\n") if crlf else text).encode("latin-1", errors="replace")
    if os.path.isfile(path):
        with open(path, "rb") as fh:
            old = fh.read()
        if old != data and not os.path.exists(path + ".bak"):
            with open(path + ".bak", "wb") as fh:
                fh.write(old)
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)
