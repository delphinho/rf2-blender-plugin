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


def _uv_source(slot, preflags):
    pf = {k.upper(): v for k, v in preflags.items()}
    for c in _candidates(slot):
        v = pf.get(c.upper() + "UV")
        if v:
            return v
    return "UV_A"


def _uv_scale(slot, uvscale):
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

    textures = [t for t in mdef.get("textures", []) if t.get("Texture") and not t.get("runtime") and not t.get("inactive")]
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
            missing.add(tname)
            img = bpy.data.images.get(tname) or bpy.data.images.new(tname, 8, 8)
            img["gmt_missing"] = True
        node.image = img
        if "LINEAR" in str(t.get("StageType", "")).upper() or "normal" in slot.lower():
            try:
                img.colorspace_settings.name = "Non-Color"
            except TypeError:
                pass
        links.new(vector_for(_uv_source(slot, preflags), _uv_scale(slot, uvscale)), node.inputs["Vector"])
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
        links.new(node.outputs["Color"], bsdf.inputs["Base Color"])
        src = str(mdef.get("srcBlend", "")).upper()
        if "albedorough" in sl:
            links.new(node.outputs["Alpha"], bsdf.inputs["Roughness"])
        elif "SRCALPHA" in src or sl == "stex0":
            links.new(node.outputs["Alpha"], bsdf.inputs["Alpha"])
            if hasattr(mat, "surface_render_method"):
                mat.surface_render_method = "DITHERED"
        if "EMISSIVE" in str(mdef.get("shader", "")).upper() and "Emission Color" in bsdf.inputs:
            links.new(node.outputs["Color"], bsdf.inputs["Emission Color"])
            bsdf.inputs["Emission Strength"].default_value = 1.0

    if normal and bsdf:
        normal.location = (-700, -100)
        nm = nodes.new("ShaderNodeNormalMap")
        nm.location = (-250, -150)
        nm.inputs["Strength"].default_value = nint
        color_out = normal.outputs["Color"]
        if flip_green:  # rF2 uses DirectX normal maps, Blender expects OpenGL
            sep = nodes.new("ShaderNodeSeparateColor")
            sep.location = (-480, -100)
            inv = nodes.new("ShaderNodeMath")
            inv.operation = "SUBTRACT"
            inv.inputs[0].default_value = 1.0
            inv.location = (-480, -260)
            comb = nodes.new("ShaderNodeCombineColor")
            comb.location = (-360, -100)
            links.new(color_out, sep.inputs["Color"])
            links.new(sep.outputs["Red"], comb.inputs["Red"])
            links.new(sep.outputs["Green"], inv.inputs[1])
            links.new(inv.outputs["Value"], comb.inputs["Green"])
            links.new(sep.outputs["Blue"], comb.inputs["Blue"])
            color_out = comb.outputs["Color"]
        links.new(color_out, nm.inputs["Color"])
        links.new(nm.outputs["Normal"], bsdf.inputs["Normal"])

    if extra:
        frame = nodes.new("NodeFrame")
        frame.label = "rF2 extra maps (not connected)"
        for i, n in enumerate(extra):
            n.location = (-800, -500 - i * 280)
            n.parent = frame
    return mat
