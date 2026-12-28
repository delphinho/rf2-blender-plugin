# SPDX-License-Identifier: GPL-3.0-or-later
"""Optional: build Blender materials from rFactor 2 material JSON files (MaterialPath).

This is an approximation for previewing - rF2 shaders (L2IBLROAD, L2IBLTERRAIN, ...)
cannot be reproduced exactly. Albedo, normal map and roughness/specular values are
connected; all other texture slots are added as labelled, unconnected image nodes with
the correct UV channel and UV scale.
"""

import json
import os
import re

import bpy

UV_LAYER_NAMES = ("UV_A", "UV_B", "UV_C", "UV_D")
ALBEDO_SLOTS = ("albedomap", "albedoroughmap", "albedoroughamap", "stex0", "diffusemap")
NORMAL_GROUP = "rF2 Normal Decode"


def albedo_entry(mdef):
    """The texture entry that carries the albedo (and the chroma-key cutout flag)."""
    texs = [t for t in (mdef.get("textures") or []) if not t.get("runtime")]
    for t in texs:
        if str(t.get("Name", "")).lower() in ALBEDO_SLOTS:
            return t
    for t in texs:
        if t.get("StageType") in ("CUBETST_DIFFUSEMAP", "CUBETST_SRGB") and not t.get("inactive"):
            return t
    return texs[0] if texs else None


def json_cutout(mdef):
    t = albedo_entry(mdef)
    return bool(t and "CUBETF_CHROMAKEY" in (t.get("Flags") or []))


def roughness_in_albedo_alpha(mdef, slot_name):
    pf = mdef.get("preprocessorFlags", {}) or {}
    flag = any(pf.get(k) not in (None, "@Undef") for k in ("ROUGHNESSALBEDOALPHA", "ROUGHNESSALBEDOLPHA"))
    return "albedorough" in slot_name or flag


def normal_decode_group():
    """Node group: two-channel (BC5) normal map -> full normal (rebuilds blue from red/green),
    optional green flip (DirectX -> OpenGL)."""
    g = bpy.data.node_groups.get(NORMAL_GROUP)
    if g is not None:
        return g
    g = bpy.data.node_groups.new(NORMAL_GROUP, "ShaderNodeTree")
    g.interface.new_socket("Color", in_out="INPUT", socket_type="NodeSocketColor")
    g.interface.new_socket("Flip Green", in_out="INPUT", socket_type="NodeSocketFloat")
    g.interface.new_socket("Color", in_out="OUTPUT", socket_type="NodeSocketColor")
    N, L = g.nodes, g.links
    gin, gout = N.new("NodeGroupInput"), N.new("NodeGroupOutput")
    sep, comb = N.new("ShaderNodeSeparateColor"), N.new("ShaderNodeCombineColor")
    gin.location, sep.location, comb.location, gout.location = (-1000, 0), (-800, 0), (600, 0), (800, 0)
    L.new(gin.outputs["Color"], sep.inputs["Color"])
    k = [0]

    def M(op, a, b=None, c=None):
        n = N.new("ShaderNodeMath")
        n.operation = op
        n.location = (-600 + 120 * k[0], -220)
        k[0] += 1
        for i, v in enumerate((a, b, c)):
            if v is None:
                continue
            if hasattr(v, "node"):
                L.new(v, n.inputs[i])
            else:
                n.inputs[i].default_value = v
        return n.outputs[0]

    r, gg = sep.outputs["Red"], sep.outputs["Green"]
    g2 = M("MULTIPLY_ADD", M("MULTIPLY_ADD", gg, -2.0, 1.0), gin.outputs["Flip Green"], gg)   # G or 1-G
    x = M("MULTIPLY_ADD", r, 2.0, -1.0)
    y = M("MULTIPLY_ADD", g2, 2.0, -1.0)
    z = M("SQRT", M("MAXIMUM", M("SUBTRACT", 1.0, M("ADD", M("MULTIPLY", x, x), M("MULTIPLY", y, y))), 0.0))
    L.new(r, comb.inputs["Red"])
    L.new(g2, comb.inputs["Green"])
    L.new(M("MULTIPLY_ADD", z, 0.5, 0.5), comb.inputs["Blue"])
    L.new(comb.outputs["Color"], gout.inputs["Color"])
    return g
NORMAL_SLOTS = ("normalmap", "normalamap")


class MaterialLibrary:
    """Index of *.json material definitions, keyed by upper-case material name."""

    def __init__(self, dirs):
        self.defs = {}
        for d in dirs:
            if not d or not os.path.isdir(d):
                continue
            for fn in os.listdir(d):
                if not fn.lower().endswith(".json"):
                    continue
                path = os.path.join(d, fn)
                try:
                    with open(path, "rb") as fh:
                        raw = fh.read()
                    text = raw.decode("utf-8-sig", errors="replace")
                    j = json.loads(text)
                except (OSError, ValueError):
                    continue
                if not isinstance(j, dict) or "shader" not in j:
                    continue
                j["_path"] = path
                j["_raw"] = text
                for key in (str(j.get("name", "")), os.path.splitext(fn)[0]):
                    if key:
                        self.defs.setdefault(key.upper(), j)

    def __len__(self):
        return len(self.defs)

    def get(self, name):
        return self.defs.get((name or "").upper())


def _candidates(slot):
    base = re.sub(r"map$", "", slot.lower())
    cands = [base]
    for a, b in (("rough", ""), ("mask", ""), ("specular", "spec")):
        for c in list(cands):
            if a in c:
                cands.append(c.replace(a, b))
    cands.append(base + "rough")
    return list(dict.fromkeys(cands))


def _known(slot, shader):
    from . import rf2_shaders
    return rf2_shaders.slot(shader, slot) if shader else None


def _uv_source(slot, preflags, shader=None):
    k = _known(slot, shader)
    if k is not None and k.uv_flag and preflags.get(k.uv_flag) not in (None, "@Null", "@Undef"):
        return preflags[k.uv_flag]
    pf = {k.upper(): v for k, v in preflags.items()}
    for c in _candidates(slot):
        v = pf.get(c.upper() + "UV")
        if v:
            return v
    return "UV_A"


def _uv_scale(slot, uvscale, shader=None):
    k = _known(slot, shader)
    if k is not None and k.scale and k.scale in uvscale:
        return uvscale[k.scale]
    low = {k.lower(): v for k, v in uvscale.items()}
    cands = _candidates(slot)
    for c in cands:
        if c in low:
            return low[c]
    for c in cands:
        for k, v in low.items():
            if k.startswith(c):
                return v
    return None


def _param(cb, *path, default=None):
    for group in ("Material_Adjust", "Base_Material", "BaseMat"):
        g = cb.get(group)
        if isinstance(g, dict):
            for p in path:
                if p in g and isinstance(g[p], (int, float)):
                    return float(g[p])
    return default


def albedo_tint(cb):
    """AlbedoTint as a linear RGB factor, or None if it changes nothing. The rF2 shaders multiply the
    linear albedo by tint * tint; L2IBLTERRAIN stores one number instead of a colour."""
    for group in ("Material_Adjust", "Base_Material", "BaseMat"):
        g = cb.get(group)
        t = g.get("AlbedoTint") if isinstance(g, dict) else None
        if isinstance(t, (int, float)) and not isinstance(t, bool):
            t = [t, t, t]
        if isinstance(t, list) and len(t) >= 3 and all(isinstance(x, (int, float)) for x in t[:3]):
            rgb = tuple(float(x) * float(x) for x in t[:3])
            return None if all(abs(x - 1.0) < 1e-6 for x in rgb) else rgb
    return None


def tint_node(nt, color_out, rgb):
    """Multiply a colour output by a linear RGB factor; returns the tinted output."""
    n = nt.nodes.new("ShaderNodeVectorMath")
    n.operation = "MULTIPLY"
    n.label = "AlbedoTint (squared, as in rF2)"
    n.inputs[1].default_value = rgb
    nt.links.new(color_out, n.inputs[0])
    return n


def image_node_behind(sock):
    """The image node that feeds a socket, directly or through the tint node."""
    if sock is None or not sock.is_linked:
        return None
    n = sock.links[0].from_node
    if n.type == "VECT_MATH" and n.inputs[0].is_linked:
        n = n.inputs[0].links[0].from_node
    return n if n.type == "TEX_IMAGE" else None


def build_material(mdef, finder, tex_exts, missing, flip_green=True, mat=None):
    """Create (or, with mat=..., rebuild in place) a preview node tree from a material JSON."""
    if mat is None:
        name = mdef.get("name") or os.path.splitext(os.path.basename(mdef.get("_path", "rf2")))[0]
        mat = bpy.data.materials.new(name)
    mat["rf2_shader"] = mdef.get("shader", "")
    if bpy.app.version < (5, 0, 0):
        mat.use_nodes = True
    nt = mat.node_tree
    nodes, links = nt.nodes, nt.links
    nodes.clear()
    out = nodes.new("ShaderNodeOutputMaterial")
    out.location = (300, 300)
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (0, 300)
    links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    if hasattr(mat, "surface_render_method"):
        mat.surface_render_method = "DITHERED"

    preflags = mdef.get("preprocessorFlags", {}) or {}
    cb = (mdef.get("parameters", {}) or {}).get("cbParameters", {}) or {}
    uvscale = cb.get("UV_Scale", {}) or {}

    rough = _param(cb, "Roughness", default=0.6)
    spec = _param(cb, "Specular", default=0.5)
    metal = _param(cb, "Metallic", default=0.0)
    nint = _param(cb, "NormalIntensity", default=1.0)
    if bsdf:
        bsdf.inputs["Roughness"].default_value = max(0.0, min(1.0, rough))
        if "Specular IOR Level" in bsdf.inputs:
            bsdf.inputs["Specular IOR Level"].default_value = max(0.0, min(1.0, spec))
        bsdf.inputs["Metallic"].default_value = max(0.0, min(1.0, metal)) if "Base_Material" in cb else 0.0

    uv_nodes = {}

    def vector_for(source, scale):
        key = (source, tuple(scale) if scale else None)
        if key in uv_nodes:
            return uv_nodes[key]
        if source.lower() == "worldplanar":
            geo = nodes.new("ShaderNodeNewGeometry")
            geo.location = (-1300, -200 * len(uv_nodes))
            out = geo.outputs["Position"]
        else:
            uvn = nodes.new("ShaderNodeUVMap")
            idx = "ABCD".find(source[-1:].upper()) if source.upper().startswith("UV_") else 0
            uvn.uv_map = UV_LAYER_NAMES[max(0, idx)]
            uvn.location = (-1300, -200 * len(uv_nodes))
            out = uvn.outputs["UV"]
        if scale and (scale[0] != 1 or scale[1] != 1):
            mp = nodes.new("ShaderNodeMapping")
            mp.location = (-1100, -200 * len(uv_nodes))
            mp.inputs["Scale"].default_value = (float(scale[0]), float(scale[1]), 1.0)
            links.new(out, mp.inputs["Vector"])
            out = mp.outputs["Vector"]
        uv_nodes[key] = out
        return out

    textures = [t for t in (mdef.get("textures") or []) if t.get("Texture") and not t.get("runtime")
                and not t.get("inactive") and not str(t.get("Name", "")).startswith(":")]
    albedo = normal = None
    extra = []
    for t in textures:
        slot = str(t.get("Name", ""))
        tname = str(t["Texture"])
        node = nodes.new("ShaderNodeTexImage")
        node.label = "%s: %s" % (slot, tname)
        path = finder.find(tname, tex_exts)
        img = None
        if path:
            try:
                img = bpy.data.images.load(path, check_existing=True)
            except RuntimeError:
                img = None
        if img is None:
            if not tname.upper().startswith("_DEFTEX"):
                missing.add(tname)
            img = bpy.data.images.get(tname) or bpy.data.images.new(tname, 8, 8)
            img["gmt_missing"] = True
        node.image = img
        if "LINEAR" in str(t.get("StageType", "")).upper() or "normal" in slot.lower():
            try:
                img.colorspace_settings.name = "Non-Color"
            except TypeError:
                pass
        sh = mdef.get("shader", "")
        links.new(vector_for(_uv_source(slot, preflags, sh), _uv_scale(slot, uvscale, sh)), node.inputs["Vector"])
        sl = slot.lower()
        if albedo is None and sl in ALBEDO_SLOTS:
            albedo = (node, sl)
        elif normal is None and sl in NORMAL_SLOTS:
            normal = node
        else:
            extra.append(node)

    if albedo and bsdf:
        node, sl = albedo
        node.location = (-500, 300)
        color = node.outputs["Color"]
        tint = albedo_tint(cb)
        if tint:
            tn = tint_node(nt, color, tint)
            tn.location = (-200, 420)
            color = tn.outputs["Vector"]
        links.new(color, bsdf.inputs["Base Color"])
        src = str(mdef.get("srcBlend", "")).upper()
        if json_cutout(mdef) or "SRCALPHA" in src:
            links.new(node.outputs["Alpha"], bsdf.inputs["Alpha"])
            if hasattr(mat, "surface_render_method"):
                mat.surface_render_method = "DITHERED"
        elif roughness_in_albedo_alpha(mdef, sl):
            try:
                node.image.alpha_mode = "CHANNEL_PACKED"   # alpha is data (roughness)
            except (AttributeError, TypeError):
                pass
            links.new(node.outputs["Alpha"], bsdf.inputs["Roughness"])
        if "EMISSIVE" in str(mdef.get("shader", "")).upper() and "Emission Color" in bsdf.inputs:
            links.new(color, bsdf.inputs["Emission Color"])
            bsdf.inputs["Emission Strength"].default_value = 1.0

    if normal and bsdf:
        normal.location = (-700, -100)
        nm = nodes.new("ShaderNodeNormalMap")
        nm.location = (-250, -150)
        nm.inputs["Strength"].default_value = nint
        color_out = normal.outputs["Color"]
        # rebuild blue for two-channel (BC5) maps; flip green: rF2 uses DirectX maps, Blender OpenGL
        dec = nodes.new("ShaderNodeGroup")
        dec.node_tree = normal_decode_group()
        dec.label = "Normal decode (BC5 / DirectX)"
        dec.location = (-470, -150)
        dec.inputs["Flip Green"].default_value = 1.0 if flip_green else 0.0
        links.new(color_out, dec.inputs["Color"])
        color_out = dec.outputs["Color"]
        links.new(color_out, nm.inputs["Color"])
        links.new(nm.outputs["Normal"], bsdf.inputs["Normal"])

    if extra:
        frame = nodes.new("NodeFrame")
        frame.label = "rF2 extra maps (not connected)"
        for i, n in enumerate(extra):
            n.location = (-800, -500 - i * 280)
            n.parent = frame
    return mat
