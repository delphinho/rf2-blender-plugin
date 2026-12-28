# SPDX-License-Identifier: GPL-3.0-or-later
"""Optional: build Blender materials from rFactor 2 material JSON files (MaterialPath).

This is an approximation for previewing - lighting, weather and RealRoad of the rF2 shaders
cannot be reproduced. Albedo, normal map, roughness/specular values and the road details are
connected, L2IBLTERRAIN has its complete texture blending; all other texture slots are added as
labelled, unconnected image nodes with the correct UV channel and UV scale.
"""

import json
import os
import re

import bpy

UV_LAYER_NAMES = ("UV_A", "UV_B", "UV_C", "UV_D")
ALBEDO_SLOTS = ("albedomap", "albedoroughmap", "albedoroughamap", "stex0", "diffusemap")
NORMAL_GROUP = "rF2 Normal Decode"
TERRAIN_SLOTS = ("albedoroughamap", "albedoroughbmap", "albedoroughcmap", "albedoroughdmap", "splattermap",
                 "splatteroverlaymap", "mixspecularmap", "patternmap", "normalamap", "normalbmap")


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
    """The image node that feeds a colour socket, directly or through the road detail and tint nodes."""
    for _ in range(6):
        if sock is None or not sock.is_linked:
            return None
        n = sock.links[0].from_node
        if n.type == "TEX_IMAGE":
            return n
        if n.type not in ("VECT_MATH", "GROUP"):
            return None
        sock = n.inputs[0]
    return None


ROAD_GROUP = "rF2 Road Details"


def road_details_group():
    """Node group with the dry part of the L2IBLROAD / L2IBLCURB surface: static groove (rubber) and dust
    from the road details map (R dust, G groove). RealRoad rubber, marbles and water are left out."""
    g = bpy.data.node_groups.get(ROAD_GROUP)
    if g is not None:
        return g
    g = bpy.data.node_groups.new(ROAD_GROUP, "ShaderNodeTree")

    def sock(name, kind, default=None, out=False):
        s = g.interface.new_socket(name, in_out="OUTPUT" if out else "INPUT", socket_type="NodeSocket" + kind)
        if default is not None:
            s.default_value = default
    black = (0.0, 0.0, 0.0, 1.0)
    sock("Color", "Color", (0.2, 0.2, 0.2, 1.0))
    sock("Roughness", "Float", 0.6)
    sock("Road Details", "Color", black)
    sock("Groove Map", "Color", black)
    sock("Dust Mask", "Color", black)
    sock("Groove Color", "Color", black)
    sock("Groove Roughness", "Float", 0.6)
    sock("Dust Color", "Color", (0.4, 0.3, 0.1, 1.0))
    sock("Dust Roughness", "Float", 0.8)
    sock("Dust Amount", "Float", 0.0)
    sock("Color", "Color", out=True)
    sock("Roughness", "Float", out=True)
    N, L = g.nodes, g.links
    gin, gout = N.new("NodeGroupInput"), N.new("NodeGroupOutput")
    gin.location, gout.location = (-1400, 0), (900, 0)
    I = gin.outputs
    k = [0]

    def sep(color):
        n = N.new("ShaderNodeSeparateColor")
        n.location = (-1150, 200 - 160 * k[0])
        k[0] += 1
        L.new(color, n.inputs[0])
        return n.outputs

    def M(op, a, b=None, c=None, clamp=False):
        n = N.new("ShaderNodeMath")
        n.operation, n.use_clamp = op, clamp
        n.location = (-1000 + 130 * k[0], -300)
        k[0] += 1
        for i, v in enumerate((a, b, c)):
            if v is None:
                continue
            if hasattr(v, "node"):
                L.new(v, n.inputs[i])
            else:
                n.inputs[i].default_value = v
        return n.outputs[0]

    def lerp_color(a, b, fac):
        n = N.new("ShaderNodeMix")
        n.data_type, n.clamp_factor = "RGBA", True
        n.location = (-700 + 100 * k[0], 300)
        ins = [x for x in n.inputs if x.enabled]       # Factor, A, B of the colour version
        for v, x in zip((fac, a, b), ins):
            L.new(v, x)
        return next(x for x in n.outputs if x.enabled)

    def lerp(a, b, fac):
        return M("MULTIPLY_ADD", M("SUBTRACT", b, a), fac, a)

    rdt, gr, mask = sep(I["Road Details"]), sep(I["Groove Map"]), sep(I["Dust Mask"])
    amount = rdt["Green"]
    light = M("MULTIPLY", gr["Red"], M("MINIMUM", M("MULTIPLY", amount, 1.5), 1.0))
    heavy = M("MULTIPLY", M("MULTIPLY", M("MAXIMUM", M("SUBTRACT", amount, 0.5), 0.0), 2.0), gr["Green"])
    groove = M("MAXIMUM", light, heavy)
    dust = M("MULTIPLY", M("MULTIPLY", M("SUBTRACT", rdt["Red"], mask["Green"]), 2.0, clamp=True),
             M("MULTIPLY", I["Dust Amount"], 0.5))
    col = lerp_color(I["Color"], I["Groove Color"], groove)
    col = lerp_color(col, I["Dust Color"], dust)
    rough = lerp(lerp(I["Roughness"], I["Groove Roughness"], groove), I["Dust Roughness"], dust)
    L.new(col, gout.inputs["Color"])
    L.new(rough, gout.inputs["Roughness"])
    return g


TERRAIN_GROUP = "rF2 Terrain Blend"
TERRAIN_LAYERS = "ABCD"


def terrain_group():
    """Node group with the texture blending of L2IBLTERRAIN, rebuilt from the compiled shader:
    weight B/C/D = saturate((splatter R/G/B - mix) / MixMapBias), mix = 0.6 * MixSpecularA.r + 0.4 * MixSpecularB.r,
    albedo = A, then towards B, C and D by these weights, then overlaid with the pattern map."""
    g = bpy.data.node_groups.get(TERRAIN_GROUP)
    if g is not None:
        return g
    g = bpy.data.node_groups.new(TERRAIN_GROUP, "ShaderNodeTree")
    grey, flat, white = (0.5, 0.5, 0.5, 1.0), (0.5, 0.5, 1.0, 1.0), (1.0, 1.0, 1.0, 1.0)

    def sock(name, kind="Float", default=0.0, out=False):
        s = g.interface.new_socket(name, in_out="OUTPUT" if out else "INPUT", socket_type="NodeSocket" + kind)
        if not out:
            s.default_value = default
    for x in TERRAIN_LAYERS:
        sock("Albedo " + x, "Color", grey)
        sock("Alpha " + x, default=0.5)
        if x != "A":
            sock("Use " + x)
    sock("Splatter", "Color", grey)
    sock("Splatter Overlay", "Color", grey)
    sock("Overlay Alpha", default=1.0)
    sock("Overlay Strength")
    sock("Vertex Color", "Color", white)
    sock("Vertex Alpha", default=1.0)
    sock("VC Detail")
    sock("VC Multiply")
    sock("Mix A", "Color", grey)
    sock("Mix B", "Color", grey)
    sock("Pattern", "Color", grey)
    sock("Mix Map Bias", default=0.25)
    sock("Pattern Strength")
    sock("Normal A", "Color", flat)
    sock("Normal B", "Color", flat)
    for x in TERRAIN_LAYERS:
        sock("Normal Blend " + x)
        sock("Normal Intensity " + x, default=1.0)
    sock("Normal Intensity", default=1.0)
    sock("Flip Green", default=1.0)
    sock("Roughness", default=0.5)
    sock("Specular", default=0.5)
    sock("Specular Tinting", default=0.75)
    sock("Color", "Color", out=True)
    sock("Roughness", out=True)
    sock("Specular Level", out=True)
    sock("Specular Tint", "Color", out=True)
    sock("Normal", "Color", out=True)
    N, L = g.nodes, g.links
    gin, gout = N.new("NodeGroupInput"), N.new("NodeGroupOutput")
    I = gin.outputs
    k = [0]

    def place(n):
        n.location = (300 + 170 * (k[0] // 6), 400 - 190 * (k[0] % 6))
        k[0] += 1
        return n

    def connect(vals, sockets):
        for v, x in zip(vals, sockets):
            if v is None:
                continue
            if hasattr(v, "node"):
                L.new(v, x)
            else:
                x.default_value = v

    def M(op, a, b=None, c=None, clamp=False):
        n = place(N.new("ShaderNodeMath"))
        n.operation, n.use_clamp = op, clamp
        connect((a, b, c), n.inputs)
        return n.outputs[0]

    def sep(color):
        n = place(N.new("ShaderNodeSeparateColor"))
        L.new(color, n.inputs[0])
        return [n.outputs[i] for i in range(3)]

    def comb(rgb):
        n = place(N.new("ShaderNodeCombineColor"))
        connect(rgb, n.inputs)
        return n.outputs[0]

    def lerp(a, b, f):
        return M("MULTIPLY_ADD", M("SUBTRACT", b, a), f, a)

    def overlay(a, b):
        """a below 0.5: 2ab, else 1 - 2(1-a)(1-b)"""
        low = M("MULTIPLY", M("MULTIPLY", a, b), 2.0)
        high = M("SUBTRACT", 1.0, M("MULTIPLY", M("MULTIPLY", M("SUBTRACT", 1.0, a), M("SUBTRACT", 1.0, b)), 2.0))
        return lerp(high, low, M("LESS_THAN", a, 0.5))

    # an object without vertex colours delivers 0, 0, 0, 0 - rF2 has white there
    vr, vg, vb = sep(I["Vertex Color"])
    none = M("LESS_THAN", M("ADD", M("ADD", vr, vg), M("ADD", vb, I["Vertex Alpha"])), 1e-6)
    vc = [M("ADD", x, none) for x in (vr, vg, vb)]
    valpha = M("ADD", I["Vertex Alpha"], none, clamp=True)

    ma, mb = sep(I["Mix A"]), sep(I["Mix B"])
    mix = M("MULTIPLY_ADD", ma[0], 0.6, M("MULTIPLY", mb[0], 0.4))
    occl = M("MULTIPLY", ma[1], mb[1])
    occl = M("MULTIPLY", occl, lerp(1.0, I["Overlay Alpha"], M("GREATER_THAN", I["Overlay Strength"], 0.0)))
    bias = M("MAXIMUM", I["Mix Map Bias"], 1e-5)
    weights = []
    for x, sp, ov, col in zip("BCD", sep(I["Splatter"]), sep(I["Splatter Overlay"]), vc):
        sp = overlay(sp, M("MULTIPLY_ADD", M("SUBTRACT", ov, 0.5), I["Overlay Strength"], 0.5))
        sp = M("MULTIPLY_ADD", M("MULTIPLY_ADD", col, 2.0, -1.0), I["VC Detail"], sp)
        sp = M("MULTIPLY", sp, lerp(1.0, col, I["VC Multiply"]))
        w = M("DIVIDE", M("SUBTRACT", sp, mix), bias, clamp=True)
        weights.append(M("MULTIPLY", w, I["Use " + x]))

    def layered(vals):
        out = vals[0]
        for v, w in zip(vals[1:], weights):
            out = lerp(out, v, w)
        return out

    channels = [sep(I["Albedo " + x]) for x in TERRAIN_LAYERS]
    alpha = layered([I["Alpha " + x] for x in TERRAIN_LAYERS])
    pr, pg, _pb = sep(I["Pattern"])
    pattern = lerp(0.5, lerp(pr, pg, valpha), I["Pattern Strength"])
    rgb = [overlay(layered([c[i] for c in channels]), pattern) for i in range(3)]
    L.new(comb(rgb), gout.inputs["Color"])

    # Roughness 0..0.5 scales the map, 0.5..1 pulls it towards 1; the highlight uses (r + 0.05)^2
    r2 = M("MULTIPLY", I["Roughness"], 2.0)
    base = M("MULTIPLY", alpha, M("MINIMUM", r2, 1.0))
    rough = lerp(base, 1.0, M("SUBTRACT", r2, 1.0, clamp=True))
    L.new(M("ADD", rough, 0.05, clamp=True), gout.inputs["Roughness"])
    L.new(M("MULTIPLY", M("MULTIPLY", I["Specular"], I["Specular"]), occl), gout.inputs["Specular Level"])
    L.new(comb([lerp(1.0, c, I["Specular Tinting"]) for c in rgb]), gout.inputs["Specular Tint"])

    blend = layered([I["Normal Blend " + x] for x in TERRAIN_LAYERS])
    strength = M("MULTIPLY", layered([I["Normal Intensity " + x] for x in TERRAIN_LAYERS]), I["Normal Intensity"])
    na, nb = sep(I["Normal A"]), sep(I["Normal B"])
    x = M("MULTIPLY", M("MULTIPLY_ADD", lerp(na[0], nb[0], blend), 2.0, -0.996078), strength)
    y = M("MULTIPLY", M("MULTIPLY_ADD", lerp(na[1], nb[1], blend), 2.0, -0.996078), strength)
    z = M("SQRT", M("MAXIMUM", M("SUBTRACT", 1.0, M("MULTIPLY_ADD", x, x, M("MULTIPLY", y, y))), 0.0))
    y = M("MULTIPLY", y, M("MULTIPLY_ADD", I["Flip Green"], -2.0, 1.0))
    L.new(comb([M("MULTIPLY_ADD", c, 0.5, 0.5) for c in (x, y, z)]), gout.inputs["Normal"])
    gin.location, gout.location = (0, 0), (500 + 170 * (k[0] // 6), 0)
    return g


def _count(preflags, flag, default):
    try:
        return int(preflags.get(flag, default))
    except (TypeError, ValueError):
        return default


def _terrain_nodes(mat, bsdf, slot_nodes, mix_b, preflags, cb, flip_green):
    """Connect the images of a L2IBLTERRAIN material through the blend group."""
    nt = mat.node_tree
    nodes, links = nt.nodes, nt.links
    grp = nodes.new("ShaderNodeGroup")
    grp.node_tree = terrain_group()
    grp.label = TERRAIN_GROUP
    grp.location, grp.width = (-500, 400), 220
    I = grp.inputs

    def image(slot, color, alpha=None):
        n = slot_nodes.get(slot)
        if n is not None:
            links.new(n.outputs["Color"], I[color])
            if alpha:
                links.new(n.outputs["Alpha"], I[alpha])
        return n is not None

    def value(section, name, default):
        g = cb.get(section)
        v = g.get(name) if isinstance(g, dict) else None
        return float(v) if isinstance(v, (int, float)) else default

    layers = _count(preflags, "ALBEDOMAPS", 1)
    for i, x in enumerate(TERRAIN_LAYERS):
        if i < layers and image("albedorough%smap" % x.lower(), "Albedo " + x, "Alpha " + x) and i:
            I["Use " + x].default_value = 1.0
        I["Normal Blend " + x].default_value = value("Normal_Blends", "Albedo" + x, 0.0)
        I["Normal Intensity " + x].default_value = value("Normal_Intensity", "Albedo" + x, 1.0)
    image("splattermap", "Splatter")
    if preflags.get("SPLATTEROVERLAYMAP", "@Undef") != "@Undef" and image(
            "splatteroverlaymap", "Splatter Overlay", "Overlay Alpha"):
        I["Overlay Strength"].default_value = value("Terrain", "SplatterOverlay", 1.0)
    image("mixspecularmap", "Mix A")
    if mix_b is not None:
        links.new(mix_b.outputs["Color"], I["Mix B"])
    image("patternmap", "Pattern")
    image("normalamap", "Normal A")
    if _count(preflags, "NORMALMAPS", 1) < 2 or not image("normalbmap", "Normal B"):
        for x in TERRAIN_LAYERS:
            I["Normal Blend " + x].default_value = 0.0
    col = nodes.new("ShaderNodeVertexColor")
    col.layer_name, col.location = "Col", (-800, 900)
    links.new(col.outputs["Color"], I["Vertex Color"])
    links.new(col.outputs["Alpha"], I["Vertex Alpha"])
    vc = str(preflags.get("SPLATTERVC", "@Undef")).lower()
    I["VC Detail"].default_value = 1.0 if vc == "detail" else 0.0
    I["VC Multiply"].default_value = 1.0 if vc == "multiply" else 0.0
    I["Mix Map Bias"].default_value = value("Terrain", "MixMapBias", 0.25)
    I["Pattern Strength"].default_value = value("Terrain", "PatternStrength", 0.0)
    I["Normal Intensity"].default_value = value("Material_Adjust", "NormalIntensity", 1.0)
    I["Flip Green"].default_value = 1.0 if flip_green else 0.0
    I["Roughness"].default_value = value("Material_Adjust", "Roughness", 0.5)
    I["Specular"].default_value = value("Material_Adjust", "Specular", 0.5)
    I["Specular Tinting"].default_value = value("Material_Adjust", "SpecularTinting", 0.75)

    O = grp.outputs
    color, tint = O["Color"], albedo_tint(cb)
    if tint:
        tn = tint_node(nt, color, tint)
        tn.location = (-200, 480)
        color = tn.outputs["Vector"]
    links.new(color, bsdf.inputs["Base Color"])
    links.new(O["Roughness"], bsdf.inputs["Roughness"])
    if "Specular IOR Level" in bsdf.inputs:
        links.new(O["Specular Level"], bsdf.inputs["Specular IOR Level"])
        links.new(O["Specular Tint"], bsdf.inputs["Specular Tint"])
    nm = nodes.new("ShaderNodeNormalMap")
    nm.location = (-220, 100)
    nm.uv_map = "UV_A"                # rF2 uses the tangents of the mesh, also for WorldPlanar maps
    links.new(O["Normal"], nm.inputs["Color"])
    links.new(nm.outputs["Normal"], bsdf.inputs["Normal"])


# engine default textures (_DefTex_...) are not on disk; colour by the name
def _builtin_color(tname):
    n = tname.lower()
    if "grey" in n or "gray" in n:
        return (0.5, 0.5, 0.5, 1.0)
    if "white" in n:
        return (1.0, 1.0, 1.0, 1.0)
    if "norm" in n or n.endswith("_nm"):
        return (0.5, 0.5, 1.0, 1.0)
    return None


def _load_image(path, data):
    """Image datablock for a file. If the file is already in use with the other colour space (colour and data),
    a second datablock is made instead of changing the first."""
    img = bpy.data.images.load(path, check_existing=True)
    have = img.get("rf2_data")
    if have is None and img.users:
        have = img.colorspace_settings.name == "Non-Color"
    if have is None or bool(have) == data:
        img["rf2_data"] = data
        return img
    img["rf2_data"] = bool(have)
    full = bpy.path.abspath(path)
    for other in bpy.data.images:
        if other.get("rf2_data") is not None and bool(other["rf2_data"]) == data \
                and bpy.path.abspath(other.filepath) == full:
            return other
    img = bpy.data.images.load(path, check_existing=False)
    img["rf2_data"] = data
    return img


def _squared(c, default):
    """Shader colours are stored as square roots of the linear value."""
    if isinstance(c, list) and len(c) >= 3 and all(isinstance(x, (int, float)) for x in c[:3]):
        return tuple(float(x) ** 2 for x in c[:3]) + (1.0,)
    return default


def first_frame(finder, tname, tex_exts):
    """First picture (name00) of an animated texture that has no file under its plain name."""
    stem = os.path.splitext(os.path.basename(str(tname).replace("\\", "/")))[0]
    return finder.find(stem + "00", tex_exts)


def frame_count(mdef):
    """Largest number of frames of the material's animated textures (1 = none)."""
    n = 1
    for t in mdef.get("textures") or []:
        c = t.get("FrameCount")
        if isinstance(c, int) and not t.get("inactive"):
            n = max(n, c)
    return n


def emissive_strength(mdef, night, scale):
    """Preview strength of the material's own light, 0 if it does not glow. rF2 emits
    albedo * mask * Colour * Scalar / pi; "Night" materials only glow after dark."""
    mode = (mdef.get("preprocessorFlags") or {}).get("EMISSIVEMODE")
    if mode in (None, "@Undef", "@Null") or (str(mode).lower() == "night" and not night):
        return 0.0
    em = ((mdef.get("parameters") or {}).get("cbParameters") or {}).get("Emissive")
    v = em.get("Scalar") if isinstance(em, dict) else None
    return max(0.0, float(v)) / 3.14159265 * scale if isinstance(v, (int, float)) else 0.0


def build_material(mdef, finder, tex_exts, missing, flip_green=True, mat=None, road_details=True, night=False,
                   emission_scale=0.03, frame=-1):
    """Create (or, with mat=..., rebuild in place) a preview node tree from a material JSON.
    frame: picture of animated textures to show, -1 = the texture without a number."""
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
        world = source.lower() == "worldplanar"
        if world:
            geo = nodes.new("ShaderNodeNewGeometry")
            geo.location = (-1300, -200 * len(uv_nodes))
            out = geo.outputs["Position"]
        else:
            uvn = nodes.new("ShaderNodeUVMap")
            idx = "ABCD".find(source[-1:].upper()) if source.upper().startswith("UV_") else 0
            uvn.uv_map = UV_LAYER_NAMES[max(0, idx)]
            uvn.location = (-1300, -200 * len(uv_nodes))
            out = uvn.outputs["UV"]
        su, sv = (float(scale[0]), float(scale[1])) if scale else (1.0, 1.0)
        if world or su != 1 or sv != 1:
            # rF2 counts V from the top of the texture, Blender from the bottom
            mp = nodes.new("ShaderNodeMapping")
            mp.location = (-1100, -200 * len(uv_nodes))
            mp.inputs["Scale"].default_value = (su, -sv if world else sv, 1.0)
            mp.inputs["Location"].default_value = (0.0, 1.0 if world else 1.0 - sv, 0.0)
            links.new(out, mp.inputs["Vector"])
            out = mp.outputs["Vector"]
        uv_nodes[key] = out
        return out

    sh = mdef.get("shader", "")
    glow = emissive_strength(mdef, night, emission_scale)
    glow_mask = preflags.get("EMISSIVEMAP") not in (None, "@Undef")
    details = road_details and preflags.get("ROADDETAILSMAP", "@Undef") != "@Undef"
    maps = {}
    terrain = str(sh).upper() == "L2IBLTERRAIN"
    slot_nodes, mix_b = {}, None
    textures = [t for t in (mdef.get("textures") or []) if t.get("Texture") and not t.get("runtime")
                and not t.get("inactive") and not str(t.get("Name", "")).startswith(":")]
    albedo = normal = None
    extra = []
    for t in textures:
        slot = str(t.get("Name", ""))
        tname = str(t["Texture"])
        node = nodes.new("ShaderNodeTexImage")
        node.label = "%s: %s" % (slot, tname)
        fc = t.get("FrameCount")
        path = None
        if isinstance(fc, int) and fc > 1 and frame >= 0:
            path = finder.find("%s%02d" % (tname, min(frame, fc - 1)), tex_exts)
        path = path or finder.find(tname, tex_exts)
        path = path or first_frame(finder, tname, tex_exts)
        img = None
        data = (any(w in str(t.get("StageType", "")).upper() for w in ("LINEAR", "BUMPMAP"))
                or "normal" in slot.lower())
        if path:
            try:
                img = _load_image(path, data)
            except RuntimeError:
                img = None
        if img is None:
            if not tname.upper().startswith("_DEFTEX"):
                missing.add(tname)
            img = bpy.data.images.get(tname) or bpy.data.images.new(tname, 8, 8)
            img["gmt_missing"] = True
            if _builtin_color(tname):
                img.generated_color = _builtin_color(tname)
        node.image = img
        if data:
            try:
                img.colorspace_settings.name = "Non-Color"
            except TypeError:
                pass
        links.new(vector_for(_uv_source(slot, preflags, sh), _uv_scale(slot, uvscale, sh)), node.inputs["Vector"])
        sl = slot.lower()
        if terrain and sl in TERRAIN_SLOTS:
            slot_nodes[sl] = node
            node.location = (-900, 700 - 290 * len(slot_nodes))
            try:
                img.alpha_mode = "CHANNEL_PACKED"    # alpha is a data channel
            except (AttributeError, TypeError):
                pass
            if sl == "mixspecularmap":               # the shader reads this map twice, at two scales
                mix_b = nodes.new("ShaderNodeTexImage")
                mix_b.label = "%s (second scale): %s" % (slot, tname)
                mix_b.image = img
                mix_b.location = (-1250, 700)
                links.new(vector_for(_uv_source(slot, preflags, sh), uvscale.get("MixSpecularB")),
                          mix_b.inputs["Vector"])
            continue
        if albedo is None and sl in ALBEDO_SLOTS:
            albedo = (node, sl)
        elif normal is None and sl in NORMAL_SLOTS:
            normal = node
        elif (details and sl in ("roaddetailsmap", "groovemap", "marbledustmaskmap")) or (
                glow and glow_mask and sl == "emissivemap"):
            maps[sl] = node
            try:
                img.alpha_mode = "CHANNEL_PACKED"    # alpha is a data channel
            except (AttributeError, TypeError):
                pass
        else:
            extra.append(node)

    if terrain and "albedoroughamap" in slot_nodes:
        _terrain_nodes(mat, bsdf, slot_nodes, mix_b, preflags, cb, flip_green)
    if albedo and bsdf:
        node, sl = albedo
        node.location = (-500, 300)
        color = node.outputs["Color"]
        rough_out = None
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
            rough_out = node.outputs["Alpha"]
        if "roaddetailsmap" in maps:
            grp = nodes.new("ShaderNodeGroup")
            grp.node_tree = road_details_group()
            grp.label = ROAD_GROUP
            grp.location = (-420, 480)
            links.new(color, grp.inputs["Color"])
            grp.inputs["Roughness"].default_value = bsdf.inputs["Roughness"].default_value
            if rough_out is not None:
                links.new(rough_out, grp.inputs["Roughness"])
            for key, inp in (("roaddetailsmap", "Road Details"), ("groovemap", "Groove Map"),
                             ("marbledustmaskmap", "Dust Mask")):
                if key in maps:
                    links.new(maps[key].outputs["Color"], grp.inputs[inp])
            gv, dv = cb.get("Groove") or {}, cb.get("Dust") or {}
            grp.inputs["Groove Color"].default_value = _squared(gv.get("Albedo"), (0.0, 0.0, 0.0, 1.0))
            grp.inputs["Dust Color"].default_value = _squared(dv.get("Albedo"), (0.4, 0.3, 0.1, 1.0))
            grp.inputs["Groove Roughness"].default_value = float(gv.get("Roughness", 0.6))
            grp.inputs["Dust Roughness"].default_value = float(dv.get("Roughness", 0.8))
            dusty = preflags.get("DUSTEFFECTS", "@Null") != "@Undef"
            grp.inputs["Dust Amount"].default_value = float(dv.get("OverallScale", 0.0)) if dusty else 0.0
            color, rough_out = grp.outputs["Color"], grp.outputs["Roughness"]
        if rough_out is not None:
            links.new(rough_out, bsdf.inputs["Roughness"])
        tint = albedo_tint(cb)
        if tint:
            tn = tint_node(nt, color, tint)
            tn.location = (-200, 420)
            color = tn.outputs["Vector"]
        links.new(color, bsdf.inputs["Base Color"])
        if glow and "Emission Color" in bsdf.inputs:
            col = (cb.get("Emissive") or {}).get("Colour")
            em = nodes.new("ShaderNodeVectorMath")
            em.operation, em.label = "MULTIPLY", "Emissive: albedo x Colour"
            em.location = (-200, 180)
            em.inputs[1].default_value = tuple(float(x) for x in col[:3]) if isinstance(col, list) and len(col) >= 3 \
                else (1.0, 1.0, 1.0)
            links.new(color, em.inputs[0])
            light = em.outputs["Vector"]
            if "emissivemap" in maps:
                sp = nodes.new("ShaderNodeSeparateColor")
                sp.location = (-420, 60)
                links.new(maps["emissivemap"].outputs["Color"], sp.inputs[0])
                ms = nodes.new("ShaderNodeVectorMath")
                ms.operation, ms.label = "SCALE", "x emissive mask (green)"
                ms.location = (-200, 40)
                links.new(light, ms.inputs[0])
                links.new(sp.outputs["Green"], ms.inputs["Scale"])
                light = ms.outputs["Vector"]
            links.new(light, bsdf.inputs["Emission Color"])
            bsdf.inputs["Emission Strength"].default_value = glow
        elif "EMISSIVE" in str(sh).upper() and "Emission Color" in bsdf.inputs:
            links.new(color, bsdf.inputs["Emission Color"])
            bsdf.inputs["Emission Strength"].default_value = 1.0
    for i, n in enumerate(maps.values()):
        n.location = (-800, 700 + i * 290)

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
