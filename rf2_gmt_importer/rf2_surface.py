# SPDX-License-Identifier: GPL-3.0-or-later
"""Preview nodes for L2IBLSTANDARD, L2IBLSTANDARDBLEND, L2IBLWATER and for foliage. The formulas come from the
compiled shaders: how the second albedo, normal and roughness map are blended, which channel of the maps means
what, and how the sliders of Material_Adjust act on them."""

import re

import bpy

PBR = ("L2IBLSTANDARD", "L2IBLSTANDARDBLEND")
WATER = "L2IBLWATER"
SLOTS = {"L2IBLSTANDARD": ("aospecularmap", "metalroughmap"),
         "L2IBLSTANDARDBLEND": ("aospecularmap", "metalroughmap", "metalroughaltmap", "albedoaltmap", "normalaltmap",
                                "blendmap"),
         WATER: ("normalbmap", "noisemap")}
FOLIAGE = "rF2 Foliage"
_OFF = (None, "@Undef")
_PLANT = re.compile(r"TREE|BUSH|SHRUB|LEAF|LEAV|FOLIA|GRAS|PLANT|TWIG|BRANCH|CONIF|PINE|PALM|FLOWER|HEDGE|IVY|FERN|"
                    r"REED|VEGET|TUFT|WEED|FOREST", re.I)


def _nodes(tree):
    from .rf2_materials import _Nodes
    return _Nodes(tree)


def _group(name, inputs, output, build):
    g = bpy.data.node_groups.get(name)
    if g is not None:
        return g
    g = bpy.data.node_groups.new(name, "ShaderNodeTree")
    for n, kind, default in inputs:
        s = g.interface.new_socket(n, in_out="INPUT", socket_type="NodeSocket" + kind)
        if default is not None:
            s.default_value = default
    g.interface.new_socket(output[0], in_out="OUTPUT", socket_type="NodeSocket" + output[1])
    t = _nodes(g)
    gin, gout = t.N.new("NodeGroupInput"), t.N.new("NodeGroupOutput")
    t.L.new(build(t, gin.outputs), gout.inputs[0])
    gout.location = (500 + 170 * (t.k // 6), 0)
    return g


def _use(nt, group, x, y, **src):
    n = nt.nodes.new("ShaderNodeGroup")
    n.node_tree, n.label, n.location = group, group.name, (x, y)
    for k, v in src.items():
        s = n.inputs[k.replace("_", " ")]
        if v is None:
            continue
        if hasattr(v, "node"):
            nt.links.new(v, s)
        else:
            s.default_value = v
    return n.outputs[0]


def _op(t, function, a, b):
    """The *FUNCTION flags; a is the first map, b the second"""
    if function == "Overlay":
        return t.overlay(a, b)
    if function == "Multiply":
        return t.m("MULTIPLY", a, b)
    if function == "MultiplySquare":
        return t.m("MULTIPLY", a, t.m("MULTIPLY", b, b))
    if function in ("Add", "Subtract"):
        return t.m(function.upper(), a, b)
    return t.m("ADD", b, 0.0)                    # Switch: b, or a where the mask says so


def albedo_blend(function):
    def build(t, i):
        a, b = t.sep(i["A"]), t.sep(i["B"])
        return t.comb([t.lerp(_op(t, function, x, y), x, i["Mask"]) for x, y in zip(a, b)])
    return _group("rF2 Albedo " + function, (("A", "Color", None), ("B", "Color", None), ("Mask", "Float", 0.0)),
                  ("Color", "Color"), build)


def value_blend(function):
    def build(t, i):
        return t.lerp(_op(t, function, i["A"], i["B"]), i["A"], i["Mask"])
    return _group("rF2 Value " + function, (("A", "Float", 0.5), ("B", "Float", 0.5), ("Mask", "Float", 0.0)),
                  ("Value", "Float"), build)


def normal_blend(function):
    """Overlay is "reoriented normal mapping" in the shader, Switch mixes the two maps by the mask"""
    def build(t, i):
        m = t.m
        a, b = [[m("MULTIPLY_ADD", c, 2.0, -1.0) for c in t.sep(i[k])] for k in "AB"]
        if function == "Overlay":
            p = [a[0], a[1], m("MULTIPLY", a[2], 2.0)]
            u = [m("MULTIPLY", b[0], -1.0), m("MULTIPLY", b[1], -1.0), m("MULTIPLY_ADD", b[2], 2.0, -1.0)]
            d = m("ADD", m("MULTIPLY_ADD", p[0], u[0], m("MULTIPLY", p[1], u[1])), m("MULTIPLY", p[2], u[2]))
            r = [m("SUBTRACT", m("MULTIPLY", x, d), m("MULTIPLY", y, p[2])) for x, y in zip(p, u)]
        else:
            r = [t.lerp(y, x, i["Mask"]) for x, y in zip(a, b)]
        ln = m("SQRT", m("ADD", m("MULTIPLY_ADD", r[0], r[0], m("MULTIPLY", r[1], r[1])), m("MULTIPLY", r[2], r[2])))
        ln = m("MAXIMUM", ln, 1e-6)
        return t.comb([m("MULTIPLY_ADD", m("DIVIDE", c, ln), 0.5, 0.5) for c in r])
    flat = (0.5, 0.5, 1.0, 1.0)
    return _group("rF2 Normal " + function, (("A", "Color", flat), ("B", "Color", flat), ("Mask", "Float", 0.0)),
                  ("Color", "Color"), build)


def _alpha_is_data(node):
    try:
        node.image.alpha_mode = "CHANNEL_PACKED"
    except (AttributeError, TypeError):
        pass


class Surface:
    """The connected maps of one material"""

    def __init__(self, nt, shader, preflags, cb, slots, slot_info):
        self.nt, self.shader, self.pf, self.cb, self.used = nt, shader, preflags, cb, []
        self.slots = {}
        for k, n in slots.items():
            info = slot_info(k, shader)
            if not (info is not None and info.map_flag and preflags.get(info.map_flag) == "@Undef"):
                self.slots[k] = n

    def value(self, section, name, default):
        g = self.cb.get(section)
        v = g.get(name) if isinstance(g, dict) else None
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else default

    def on(self, *flags):
        return any(self.pf.get(f) not in _OFF for f in flags)

    def function(self, name):
        f = self.pf.get(name)
        return None if f in (None, "@Undef", "@Null") else str(f)

    def take(self, slot, x, y):
        n = self.slots.get(slot)
        if n is not None and n not in self.used:
            n.location = (x, y)
            self.used.append(n)
        return n

    def math(self, op, x, y, *src):
        n = self.nt.nodes.new("ShaderNodeMath")
        n.operation, n.location = op, (x, y)
        for v, s in zip(src, n.inputs):
            if hasattr(v, "node"):
                self.nt.links.new(v, s)
            else:
                s.default_value = v
        return n.outputs[0]

    def channels(self, node, x, y):
        n = self.nt.nodes.new("ShaderNodeSeparateColor")
        n.location = (x, y)
        self.nt.links.new(node.outputs["Color"], n.inputs[0])
        return n.outputs

    def mask(self, albedo):
        """1 = only the first map, 0 = the function's result"""
        if hasattr(self, "_mask"):
            return self._mask
        kind, out = self.function("BLENDMASK"), 0.0
        alt = self.slots.get("albedoaltmap")
        if kind == "BlendMap_R" and "blendmap" in self.slots:
            out = self.channels(self.take("blendmap", -1000, 1000), -720, 1000)[0]
        elif kind in ("VertexAlpha", "VertexColor_R"):
            col = self.nt.nodes.new("ShaderNodeVertexColor")
            col.layer_name, col.location = "Col", (-1000, 1000)
            out = col.outputs["Alpha"]
            if kind == "VertexColor_R":
                s = self.nt.nodes.new("ShaderNodeSeparateColor")
                s.location = (-820, 1000)
                self.nt.links.new(col.outputs["Color"], s.inputs[0])
                out = s.outputs[0]
        elif kind == "AlbedoA_A" and albedo is not None:
            _alpha_is_data(albedo)
            out = self.math("SUBTRACT", -720, 1000, 1.0, albedo.outputs["Alpha"])
        elif kind == "AlbedoB_A" and alt is not None:
            _alpha_is_data(alt)
            out = self.math("SUBTRACT", -720, 1000, 1.0, alt.outputs["Alpha"])
        self._mask = out
        return out

    def color(self, color_out, albedo):
        alt, f = self.slots.get("albedoaltmap"), self.function("ALBEDOFUNCTION")
        if alt is None or f is None:
            return color_out
        _alpha_is_data(alt)
        self.take("albedoaltmap", -800, 650)
        return _use(self.nt, albedo_blend(f), -460, 480, A=color_out, B=alt.outputs["Color"], Mask=self.mask(albedo))

    def normal(self, color_out, decode):
        """color_out: decoded first normal map; decode(image node) decodes the second one"""
        alt, f = self.slots.get("normalaltmap"), self.function("NORMALFUNCTION")
        if alt is None or f is None:
            return color_out
        self.take("normalaltmap", -800, -420)
        return _use(self.nt, normal_blend("Overlay" if f == "Overlay" else "Switch"), -360, -320, A=color_out,
                    B=decode(alt), Mask=self.mask(None) if f != "Overlay" else 0.0)

    def reflection(self, bsdf, albedo, rough_in_alpha):
        """Metallic, roughness and specular: map or Base_Material value, then the sliders of Material_Adjust"""
        nt, base = self.nt, "Base_Material"
        mr, spec = self.take("metalroughmap", -800, 0), self.take("aospecularmap", -800, 330)
        metal, rough = self.value(base, "Metallic", 0.0), self.value(base, "Roughness", 0.5)
        if mr is not None:
            ch = self.channels(mr, -520, 0)
            metal, rough = ch[0], ch[1]
        elif rough_in_alpha and albedo is not None:
            _alpha_is_data(albedo)
            rough = albedo.outputs["Alpha"]
        f, alt = self.function("ROUGHNESSFUNCTION"), self.slots.get("albedoaltmap")
        if f and self.shader == "L2IBLSTANDARDBLEND":
            if "metalroughaltmap" in self.slots:
                b = self.channels(self.take("metalroughaltmap", -1100, 0), -950, 0)[1]
            elif alt is not None and self.on("ROUGHNESSALBEDOALTALPHA"):
                b = alt.outputs["Alpha"]
                if self.function("ALBEDOFUNCTION") == "Overlay" and albedo is not None:   # the shader overlays all four
                    b = _use(nt, value_blend("Overlay"), -640, 160, A=albedo.outputs["Alpha"], B=b)
            else:
                b = self.value(base, "RoughnessAlt", 0.5)
            rough = _use(nt, value_blend(f), -460, 120, A=rough, B=b, Mask=self.mask(albedo))

        def slider(x, name, extra, y):               # below 0.5 it scales the value, above it moves it towards 1
            v = self.value("Material_Adjust", name, 0.5)
            lift = min(max(2 * v - 1, 0.0), 1.0)
            k = min(max(2 * v, 0.0), 1.0) * (1 - lift)
            if hasattr(x, "node"):
                n = self.math("MULTIPLY_ADD", -200, y, x, k, lift + extra)
                n.node.use_clamp, n.node.label = True, name
                nt.links.new(n, bsdf.inputs[name])
            else:
                bsdf.inputs[name].default_value = min(max(x * k + lift + extra, 0.0), 1.0)
        slider(metal, "Metallic", 0.0, 40)
        slider(rough, "Roughness", 0.05, -120)       # the shader adds 0.05 before squaring
        k = self.value("Material_Adjust", "Specular", 1.0) ** 2
        if spec is not None:
            s = self.math("MULTIPLY", -200, 200, self.channels(spec, -520, 330)[0], k)
            s.node.use_clamp, s.node.label = True, "Specular"
            nt.links.new(s, bsdf.inputs["Specular IOR Level"])
        else:
            bsdf.inputs["Specular IOR Level"].default_value = min(max(k * self.value(base, "Specular", 1.0), 0.0), 1.0)

    # -- water ----------------------------------------------------------------------------------------------------

    def water_normal(self, color_out, decode, albedo):
        b, noise = self.take("normalbmap", -800, -420), self.take("noisemap", -800, -720)
        if b is None:
            return color_out
        depth = albedo.outputs["Alpha"] if albedo is not None and self.pf.get("ALBEDOALPHA") == "DepthMap" else 1.0
        zone = [(self.value(z, "Depth", d), self.value(z, "NormalIntensity", k)) for z, d, k in
                (("Shore", 0.0, 0.1), ("Shallow", 0.2, 0.5), ("Deep", 1.0, 1.5))]
        k = zone[2][1]
        if hasattr(depth, "node"):
            _alpha_is_data(albedo)

            def step(a, c, y):
                return self.math("MINIMUM", -560, y, 1.0, self.math("MAXIMUM", -720, y, 0.0, self.math(
                    "MULTIPLY_ADD", -880, y, depth, 1 / max(c - a, 0.01), -a / max(c - a, 0.01))))
            near, far = step(zone[0][0], zone[1][0], -1000), step(zone[1][0], zone[2][0], -1200)
            k = self.math("MULTIPLY_ADD", -400, -1200, far, zone[2][1] - zone[1][1], zone[1][1] - zone[0][1])
            k = self.math("MULTIPLY_ADD", -240, -1100, k, near, zone[0][1])
        return _use(self.nt, water_group(), -360, -420, A=color_out, B=decode(b),
                    Noise=noise.outputs["Color"] if noise is not None else None, Intensity=k)


def water_group():
    def build(t, i):
        m, n = t.m, t.sep(i["Noise"])
        total = [None] * 3
        for key, s in zip("AB", n):
            k = m("MULTIPLY", s, i["Intensity"])
            x, y = [m("MULTIPLY", m("MULTIPLY_ADD", c, 2.0, -1.0), k) for c in t.sep(i[key])[:2]]
            q = m("MULTIPLY_ADD", x, x, m("MULTIPLY", y, y))
            v = [x, y, m("SQRT", m("MAXIMUM", m("SUBTRACT", 1.0, q), 0.0))]
            ln = m("SQRT", m("MAXIMUM", q, 1.0))                 # steeper than level: normalised by the shader
            v = [m("DIVIDE", c, ln) for c in v]
            total = v if total[0] is None else [m("ADD", a, b) for a, b in zip(total, v)]
        ln = m("SQRT", m("ADD", m("MULTIPLY_ADD", total[0], total[0], m("MULTIPLY", total[1], total[1])),
                         m("MULTIPLY", total[2], total[2])))
        ln = m("MAXIMUM", ln, 1e-6)
        return t.comb([m("MULTIPLY_ADD", m("DIVIDE", c, ln), 0.5, 0.5) for c in total])
    flat = (0.5, 0.5, 1.0, 1.0)
    return _group("rF2 Water Normal", (("A", "Color", flat), ("B", "Color", flat), ("Noise", "Color", (1.0,) * 4),
                                       ("Intensity", "Float", 1.0)), ("Color", "Color"), build)


# ---------------------------------------------------------------------------
# foliage
# ---------------------------------------------------------------------------

def is_foliage(name, shader, cutout):
    up = str(name).upper()
    return cutout and str(shader).upper().startswith("L2IBL") and bool(
        str(shader).upper() == "L2IBLVEGETATION" or _PLANT.search(up)) and "BARK" not in up and "TRUNK" not in up


def foliage_group():
    """rF2 lights both sides of a leaf with the one normal stored in the file. Blender turns the normal round on
    the back and lets no light through, so leaves with upright normals get black. Diffuse + Translucent with the
    stored normal gives colour x N.L for every direction of view and light, like the shader."""
    g = bpy.data.node_groups.get(FOLIAGE)
    if g is not None:
        return g
    g = bpy.data.node_groups.new(FOLIAGE, "ShaderNodeTree")
    for n, kind in (("Color", "Color"), ("Alpha", "Float"), ("Normal", "Vector")):
        s = g.interface.new_socket(n, in_out="INPUT", socket_type="NodeSocket" + kind)
        if n == "Alpha":
            s.default_value = 1.0
    g.interface.new_socket("Shader", in_out="OUTPUT", socket_type="NodeSocketShader")
    N, L = g.nodes, g.links

    def node(kind, x, y):
        n = N.new(kind)
        n.location = (x, y)
        return n
    gin, gout = node("NodeGroupInput", 0, 0), node("NodeGroupOutput", 1200, 0)
    sign = node("ShaderNodeMath", 200, -200)
    sign.operation, sign.inputs[1].default_value, sign.inputs[2].default_value = "MULTIPLY_ADD", -2.0, 1.0
    L.new(node("ShaderNodeNewGeometry", 0, -250).outputs["Backfacing"], sign.inputs[0])
    nrm = node("ShaderNodeVectorMath", 400, -150)
    nrm.operation = "SCALE"
    L.new(gin.outputs["Normal"], nrm.inputs[0])
    L.new(sign.outputs[0], nrm.inputs["Scale"])
    add = node("ShaderNodeAddShader", 800, 0)
    for i, kind in enumerate(("ShaderNodeBsdfDiffuse", "ShaderNodeBsdfTranslucent")):
        n = node(kind, 600, 80 - 160 * i)
        L.new(gin.outputs["Color"], n.inputs["Color"])
        L.new(nrm.outputs[0], n.inputs["Normal"])
        L.new(n.outputs[0], add.inputs[i])
    mix = node("ShaderNodeMixShader", 1000, 0)
    L.new(gin.outputs["Alpha"], mix.inputs[0])
    L.new(node("ShaderNodeBsdfTransparent", 800, 150).outputs[0], mix.inputs[1])
    L.new(add.outputs[0], mix.inputs[2])
    L.new(mix.outputs[0], gout.inputs[0])
    return g


def make_foliage(nt, bsdf, out):
    """Show the colour, alpha and normal that go into the main shader node through the foliage group"""
    n = nt.nodes.new("ShaderNodeGroup")
    n.node_tree, n.label, n.location = foliage_group(), FOLIAGE, (60, 620)
    for a, b in (("Base Color", "Color"), ("Alpha", "Alpha"), ("Normal", "Normal")):
        s = bsdf.inputs[a]
        if s.is_linked:
            nt.links.new(s.links[0].from_socket, n.inputs[b])
    if not bsdf.inputs["Normal"].is_linked:
        geo = nt.nodes.new("ShaderNodeNewGeometry")
        geo.location = (-200, 760)
        nt.links.new(geo.outputs["Normal"], n.inputs["Normal"])
    nt.links.new(n.outputs[0], out.inputs["Surface"])


def foliage_node(nt):
    return next((n for n in nt.nodes if n.type == "GROUP" and n.node_tree is not None
                 and n.node_tree.name.split(".")[0] == FOLIAGE), None)
