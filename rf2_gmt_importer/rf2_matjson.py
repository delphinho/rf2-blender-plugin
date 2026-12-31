# SPDX-License-Identifier: GPL-3.0-or-later
"""rFactor 2 material JSON support: lossless storage on Blender materials, a generic editor
for every field (Material Properties > rFactor 2 Material), shader switching, texture slots,
preview rebuilding and writing the JSON files back in rF2 Material Editor format."""

import copy
import hashlib
import json
import os
import re

import bpy
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty, FloatProperty,
                       FloatVectorProperty, IntProperty, StringProperty)
from bpy.types import Operator, Panel, PropertyGroup

from . import rf2_jsonfmt as F
from . import rf2_materials
from . import rf2_shaders as SH
from . import rf2_surface
from . import gmt_format

TEX_EXTS = (".dds", ".tga", ".png", ".bmp", ".jpg", ".jpeg")
_SUFFIX = re.compile(r"\.\d{3}$")

UV_ITEMS = [(x, x, "") for x in ("UV_A", "UV_B", "UV_C", "UV_D", "WorldPlanar")]
BLEND_VALUES = ("CUBEAB_ZERO", "CUBEAB_ONE", "CUBEAB_SRCCOLOR", "CUBEAB_INVSRCCOLOR",
                "CUBEAB_SRCALPHA", "CUBEAB_INVSRCALPHA", "CUBEAB_DESTALPHA", "CUBEAB_INVDESTALPHA",
                "CUBEAB_DESTCOLOR", "CUBEAB_INVDESTCOLOR", "CUBEAB_SRCALPHASAT",
                "CUBEAB_DSTALPHA", "CUBEAB_INVDSTALPHA", "CUBEAB_DSTCOLOR", "CUBEAB_INVDSTCOLOR")
BLEND_ITEMS = [(x, x.replace("CUBEAB_", ""), "") for x in BLEND_VALUES]
STAGE_VALUES = ("CUBETST_SRGB", "CUBETST_LINEAR", "CUBETST_DIFFUSEMAP", "CUBETST_RAINDROPMAP_STATIC",
                "CUBETST_BUMPMAP", "CUBETST_SPECULARMAP", "CUBETST_DETAILMAP")
STAGE_ITEMS = [(x, x.replace("CUBETST_", ""), "") for x in STAGE_VALUES]

_suspend = 0          # >0 while entries are being (re)built: no write-back
SLOT_ALIASES = (
    {"stex0", "albedomap", "albedoroughmap", "albedoroughamap", "diffusemap"},
    {"normalmap", "normalamap", "bumpmap"},
)
_templates_cache = {}


def base_name(name):
    return _SUFFIX.sub("", name)


def material_rf2_name(mat):
    """Material name as written into the GMT and the JSON (they must match).
    Keeps the original GMT name unless the user renamed the material in Blender."""
    orig = mat.get("gmt_name", "") if mat is not None else ""
    cur = base_name(mat.name) if mat is not None else "DEFAULT"
    if orig and cur.upper() in (orig.upper(), base_name(orig).upper()):
        return orig
    return cur


# ---------------------------------------------------------------------------
# storage
# ---------------------------------------------------------------------------

def canonical_hash(d):
    return hashlib.sha1(json.dumps(d, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def has_json(mat):
    return mat is not None and bool(mat.get("rf2_json"))


def get_json(mat):
    try:
        return json.loads(mat["rf2_json"])
    except (KeyError, ValueError, TypeError):
        return None


def set_json(mat, d):
    mat["rf2_json"] = F.dumps(d)
    mat["rf2_shader"] = d.get("shader", "")


def attach_json(mat, text, path=""):
    """Store an original JSON (exact text) on a material. The hash is the 'unchanged' baseline."""
    d = json.loads(text)
    mat["rf2_json"] = text
    mat["rf2_json_orig"] = text
    mat["rf2_json_hash"] = canonical_hash(d)
    mat["rf2_json_file"] = path
    mat["rf2_shader"] = d.get("shader", "")


def is_modified(mat):
    d = get_json(mat)
    if d is None:
        return False
    return canonical_hash(d) != mat.get("rf2_json_hash", "")


def mark_saved(mat, path=None):
    d = get_json(mat)
    if d is not None:
        mat["rf2_json_hash"] = canonical_hash(d)
        mat["rf2_json_orig"] = mat["rf2_json"]
    if path:
        mat["rf2_json_file"] = path


def json_text_for_export(mat, gmt_material_name=None):
    """Exact original text if unchanged, otherwise rF2 Material Editor formatting."""
    d = get_json(mat)
    if d is None:
        return None
    if gmt_material_name and d.get("name") != gmt_material_name:
        d["name"] = gmt_material_name
    if canonical_hash(d) == mat.get("rf2_json_hash") and mat.get("rf2_json_orig"):
        return mat["rf2_json_orig"]
    return F.dumps(d)


# ---------------------------------------------------------------------------
# texture lookup + preview
# ---------------------------------------------------------------------------

class TexFinder:
    def __init__(self, dirs):
        self.index = {}
        for d in dirs:
            if d and os.path.isdir(d):
                try:
                    for fn in os.listdir(d):
                        self.index.setdefault(fn.lower(), os.path.join(d, fn))
                except OSError:
                    pass

    def find(self, name, exts=TEX_EXTS):
        base = os.path.basename(str(name).replace("\\", "/")).lower()
        if base in self.index:
            return self.index[base]
        stem = os.path.splitext(base)[0]
        for s in (base, stem):
            for e in exts:
                if s + e in self.index:
                    return self.index[s + e]
        return None


def scene_dirs(scene, key):
    v = scene.get(key, "") if scene else ""
    return [p for p in str(v).split("|") if p]


def add_scene_dirs(scene, key, dirs):
    cur = scene_dirs(scene, key)
    for d in dirs:
        if d and d not in cur:
            cur.append(d)
    scene[key] = "|".join(cur)


def tex_finder_for(mat, scene):
    dirs = [p for p in str(mat.get("rf2_tex_dirs", "")).split("|") if p] + scene_dirs(scene, "rf2_tex_dirs")
    jf = mat.get("rf2_json_file", "")
    if jf:
        jd = os.path.dirname(jf)
        dirs += [jd, os.path.dirname(jd), os.path.join(os.path.dirname(jd), "MAPs"),
                 os.path.join(os.path.dirname(jd), "Maps")]
    return TexFinder(dirs)


def preview_options(scene):
    ps = getattr(scene, "rf2_preview_settings", None)
    if ps is None:
        return {}
    return {"road_details": ps.road_details, "night": ps.night, "emission_scale": ps.emission_scale}


def _rebuild_where(test, scene):
    for m in bpy.data.materials:
        if m.get("rf2_preview") and has_json(m) and test(get_json(m) or {}):
            rebuild_preview(m, scene)


def _on_road_details(self, context):
    _rebuild_where(lambda d: (d.get("preprocessorFlags") or {}).get("ROADDETAILSMAP", "@Undef") != "@Undef",
                   self.id_data)


def _on_glow(self, context):
    _rebuild_where(lambda d: (d.get("preprocessorFlags") or {}).get("EMISSIVEMODE", "@Undef") != "@Undef",
                   self.id_data)


def _on_frame(self, context):
    if not _suspend and self.id_data.get("rf2_preview"):
        rebuild_preview(self.id_data, context.scene if context else None)


class RF2PreviewSettings(PropertyGroup):
    road_details: BoolProperty(name="Road Details", default=True, update=_on_road_details,
                               description="Show rubber and dust of the road details map (roadDetailsMap) "
                                           "on road and kerb materials")
    night: BoolProperty(name="Night Lights", default=False, update=_on_glow,
                        description="Let materials glow whose EMISSIVEMODE is Night (windows, lamps)")
    show_without_rdt: BoolProperty(name="Show Materials without Road Details Map", default=False)
    emission_scale: FloatProperty(name="Emission", default=0.03, min=0.0, soft_max=0.5, precision=3,
                                  update=_on_glow,
                                  description="Brightness of glowing materials in Blender relative to their rF2 "
                                              "Scalar. Preview only, the JSON is not changed")


def rebuild_preview(mat, scene=None, flip_green=True):
    d = get_json(mat)
    if d is None:
        return set()
    if mat.get("rf2_livery"):
        d = rf2_materials.with_livery(d, json.loads(mat["rf2_livery"]))
    scene = scene or bpy.context.scene
    missing = set()
    args = (d, tex_finder_for(mat, scene), TEX_EXTS, missing, flip_green)
    opts = dict(frame=mat.rf2.preview_frame, **preview_options(scene))
    if mat.get("rf2_preview") and getattr(mat, "node_tree", None):
        tmp = bpy.data.materials.new(mat.name)          # (the name decides whether it is foliage)
        try:
            rf2_materials.build_material(*args, mat=tmp, **opts)
            done = _transfer(tmp.node_tree, mat.node_tree)
        finally:
            bpy.data.materials.remove(tmp)
        if done:
            return missing
    rf2_materials.build_material(*args, mat=mat, **opts)
    mat["rf2_preview"] = True
    return missing


# ---------------------------------------------------------------------------
# templates / shader switching
# ---------------------------------------------------------------------------

def bundled_templates():
    if "bundled" not in _templates_cache:
        path = os.path.join(os.path.dirname(__file__), "shader_templates.json")
        try:
            with open(path, "r", encoding="utf-8") as fh:
                _templates_cache["bundled"] = json.load(fh)
        except (OSError, ValueError):
            _templates_cache["bundled"] = {}
    return _templates_cache["bundled"]


def available_templates(scene=None):
    """shader -> template dict. Materials of the loaded track win over the bundled ones."""
    out = {k: copy.deepcopy(v) for k, v in bundled_templates().items()}
    if scene is not None:
        for d in scene_dirs(scene, "rf2_material_dirs"):
            if not os.path.isdir(d):
                continue
            for fn in sorted(os.listdir(d)):
                if not fn.lower().endswith(".json"):
                    continue
                try:
                    with open(os.path.join(d, fn), "r", encoding="utf-8-sig") as fh:
                        j = json.load(fh)
                except (OSError, ValueError):
                    continue
                sh = j.get("shader") if isinstance(j, dict) else None
                if sh and sh not in out:
                    j["name"] = ""
                    for t in (j.get("textures") or []):
                        if not str(t.get("Texture", "")).startswith("_"):
                            t["Texture"] = ""
                    out[sh] = j
    return out


def switch_shader(old, template):
    """New JSON from template, keeping everything of the old material that still applies."""
    new = copy.deepcopy(template)
    new["name"] = old.get("name", "")
    old_tex = {t.get("Name"): t for t in (old.get("textures") or [])}
    new["textures"] = [copy.deepcopy(old_tex[t.get("Name")]) if t.get("Name") in old_tex else t
                       for t in (new.get("textures") or [])]
    # slots with different names but the same meaning (e.g. sTex0 -> albedoMap)
    for group in SLOT_ALIASES:
        src = next((old_tex[n] for n in old_tex if n.lower() in group and old_tex[n].get("Texture")), None)
        if src is None:
            continue
        for t in new["textures"]:
            if str(t.get("Name", "")).lower() in group and not t.get("Texture"):
                t["Texture"] = src["Texture"]
                break
    pf_old = (old.get("preprocessorFlags") or {})
    for k in list((new.get("preprocessorFlags") or {})):
        if k in pf_old:
            new["preprocessorFlags"][k] = pf_old[k]

    def merge(dst, src):
        for k, v in dst.items():
            if k in src:
                if isinstance(v, dict) and isinstance(src[k], dict):
                    merge(v, src[k])
                elif type(v) is type(src[k]) or (isinstance(v, (int, float)) and isinstance(src[k], (int, float))):
                    if not isinstance(v, list) or len(v) == len(src[k]):
                        dst[k] = copy.deepcopy(src[k])
    merge((new.get("parameters") or {}), (old.get("parameters") or {}))
    return new


# ---------------------------------------------------------------------------
# alpha cutout (chroma key)
# ---------------------------------------------------------------------------

def _albedo_image_node(mat):
    nt = getattr(mat, "node_tree", None)
    if nt is None:
        return None, None
    bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf is None:
        return None, None
    return rf2_materials.image_node_behind(bsdf.inputs.get("Base Color")), bsdf


def apply_cutout_preview(mat, on):
    node, bsdf = _albedo_image_node(mat)
    if bsdf is None:
        return
    links = mat.node_tree.links
    for l in [l for l in links if l.to_socket == bsdf.inputs["Alpha"]]:
        links.remove(l)
    leaf = rf2_surface.foliage_node(mat.node_tree)
    for l in [l for l in links if leaf is not None and l.to_socket == leaf.inputs["Alpha"]]:
        links.remove(l)
    if on and node is not None:
        links.new(node.outputs["Alpha"], bsdf.inputs["Alpha"])
        if leaf is not None:
            links.new(node.outputs["Alpha"], leaf.inputs["Alpha"])
        if hasattr(mat, "surface_render_method"):
            mat.surface_render_method = "DITHERED"


def set_json_cutout(d, on):
    t = rf2_materials.albedo_entry(d)
    if t is None:
        return False
    fl = t.get("Flags")
    if not isinstance(fl, list):
        fl = t["Flags"] = list(SH.TEX_FLAGS_FULL)
    if on and "CUBETF_CHROMAKEY" not in fl:
        fl.insert(fl.index("CUBETF_TRILINEAR") + 1 if "CUBETF_TRILINEAR" in fl else len(fl), "CUBETF_CHROMAKEY")
    elif not on and "CUBETF_CHROMAKEY" in fl:
        fl.remove("CUBETF_CHROMAKEY")
    return True


def _mark_objects_dirty(mat):
    """Objects using this material must be re-exported although their geometry did not change."""
    for ob in bpy.data.objects:
        if ob.type == "MESH" and any(sl.material == mat for sl in ob.material_slots):
            ob["rf2_gmt_dirty"] = True


def _on_cutout(self, context):
    if _suspend:
        return
    mat = self.id_data
    on = bool(self.cutout)
    apply_cutout_preview(mat, on)
    d = get_json(mat)
    if d is not None and set_json_cutout(d, on):
        set_json(mat, d)
        if entries_in_sync_relaxed(mat):
            build_entries(mat)
    if mat.get("gmt_block"):
        import base64
        raw = base64.b64decode(mat["gmt_block"])
        new = gmt_format.set_block_cutout(raw, on)
        if new != raw:
            mat["gmt_block"] = base64.b64encode(new).decode("ascii")
    _mark_objects_dirty(mat)


def set_cutout_silently(mat, on):
    global _suspend
    _suspend += 1
    try:
        mat.rf2.cutout = bool(on)
    finally:
        _suspend -= 1


def entries_in_sync_relaxed(mat):
    return len(mat.rf2.entries) > 0


# ---------------------------------------------------------------------------
# generic field editor
# ---------------------------------------------------------------------------

def _get_at(d, path):
    for p in path:
        d = d[p]
    return d


def _set_at(d, path, value):
    """Set a value. A flag or parameter the file does not have yet (shown with the shader's default) is added
    together with the rest of its group, in alphabetical order like the files of the Material Editor."""
    root, new = d, False
    for i, p in enumerate(path[:-1]):
        if isinstance(d, dict) and d.get(p) is None and p in ("preprocessorFlags", "parameters") or (
                isinstance(d, dict) and p not in d and path[0] == "parameters"):
            d[p] = SH.group_defaults(root.get("shader", ""), path[1:i + 1]) if path[0] == "parameters" else {}
            _sort_dict(d)
        d = d[p]
    new = isinstance(d, dict) and path[-1] not in d
    d[path[-1]] = value
    if new and path[0] in ("preprocessorFlags", "parameters"):
        _sort_dict(d)


def _sort_dict(d):
    items = sorted(d.items())
    d.clear()
    d.update(items)


def _is_color_key(key):
    k = key.lower()
    return any(w in k for w in ("colour", "color", "albedo", "tint"))


def _entry_value(e):
    k = e.kind
    if k == "NUM":
        v = e.f
        return int(round(v)) if e.was_int and abs(v - round(v)) < 1e-9 else float(v)
    if k == "INT":
        return int(e.i)
    if k == "BOOL":
        return bool(e.b)
    if k == "STR":
        return e.s
    if k == "RAW":
        return json.loads(e.s)
    if k == "LIST":
        return [x.strip() for x in e.s.split(",") if x.strip()]
    if k == "UV":
        return e.uv
    if k == "CHOICE":
        return e.choice
    if k == "TOGGLE":
        return "@Null" if e.b else "@Undef"
    if k == "BLEND":
        return e.blend
    if k == "STAGE":
        return e.stage
    if k in ("VEC", "COLOR"):
        src = e.c if k == "COLOR" else e.v
        out = []
        for idx in range(e.vlen):
            v = float(src[idx])
            orig_int = (e.int_mask >> idx) & 1
            out.append(int(round(v)) if orig_int and abs(v - round(v)) < 1e-9 else v)
        return out
    return None


_PREVIEW_HINTS = ("textures", "UV_Scale", "Material_Adjust", "Base_Material", "UV", "shader",
                  "srcBlend", "Emissive", "Groove", "Dust", "preprocessorFlags", "Terrain", "Normal_Blends",
                  "Normal_Intensity", "cbMaterialExt", "BaseMat", "Albedo_Blend", "No_Overlay_Base", "Decal", "Detail")


def _on_edit(self, context):
    if _suspend:
        return
    mat = self.id_data
    d = get_json(mat)
    if d is None:
        return
    path = json.loads(self.path)
    try:
        _set_at(d, path, _entry_value(self))
    except (KeyError, IndexError, TypeError, ValueError):
        return
    changed = {}
    if path and path[0] == "textures" and len(path) == 3 and path[2] in ("Texture", "inactive"):
        tex = d["textures"][path[1]] if isinstance(path[1], int) and path[1] < len(d["textures"]) else {}
        changed = SH.update_map_flags(d, [tex.get("Name", "")])   # the edited map: on with a texture, off without
    set_json(mat, d)
    mat.rf2.built_from = canonical_hash(d)     # the fields already show this value: the panel must stay as it is
    if changed:
        _sync_flag_entries(mat, changed)
    if mat.get("rf2_preview") and getattr(mat.rf2, "auto_preview", True):
        if any(h in self.path for h in _PREVIEW_HINTS):
            schedule_preview(mat)


_pending = set()


def schedule_preview(mat):
    """Refresh the preview right after the edit instead of inside it, at most a few times per second while a
    slider or the colour wheel is being dragged."""
    _pending.add(mat.name)
    if bpy.app.background:
        _run_previews()
    elif not bpy.app.timers.is_registered(_run_previews):
        bpy.app.timers.register(_run_previews, first_interval=0.06)


def _run_previews():
    names = list(_pending)
    _pending.clear()
    for n in names:
        mat = bpy.data.materials.get(n)
        if mat is not None and mat.get("rf2_preview"):
            try:
                rebuild_preview(mat)
            except Exception:  # never break editing because of the preview
                pass
    return None


def _links(nt, index):
    def num(sockets, s):
        return next(i for i, x in enumerate(sockets) if x == s)
    return sorted((index[l.from_node.name], num(l.from_node.outputs, l.from_socket),
                   index[l.to_node.name], num(l.to_node.inputs, l.to_socket)) for l in nt.links)


def _transfer(src, dst):
    """Copy values from one preview tree to another of the same build. False if they are built differently.
    Changing only values keeps the compiled shader, so sliders react at once."""
    a, b = list(src.nodes), list(dst.nodes)
    if len(a) != len(b) or len(src.links) != len(dst.links):
        return False
    for x, y in zip(a, b):
        if x.bl_idname != y.bl_idname or getattr(x, "operation", None) != getattr(y, "operation", None) \
                or getattr(x, "node_tree", None) != getattr(y, "node_tree", None):
            return False
    if _links(src, {n.name: i for i, n in enumerate(a)}) != _links(dst, {n.name: i for i, n in enumerate(b)}):
        return False
    for x, y in zip(a, b):
        for k in ("image", "uv_map", "layer_name", "label"):
            if hasattr(x, k) and getattr(x, k) != getattr(y, k):
                setattr(y, k, getattr(x, k))
        for i, j in zip(x.inputs, y.inputs):
            if hasattr(i, "default_value") and not j.is_linked:
                v = i.default_value
                if hasattr(v, "__len__") and not isinstance(v, str):
                    if tuple(v) != tuple(j.default_value):
                        j.default_value = tuple(v)
                elif v != j.default_value:
                    j.default_value = v
    return True


def _sync_flag_entries(mat, changed):
    """Show automatically switched flags in the editor without rebuilding it (we may be inside an
    update callback of one of its items)."""
    global _suspend
    _suspend += 1
    try:
        for e in mat.rf2.entries:
            if e.section == "flags" and e.label in changed:
                v = changed[e.label]
                if e.kind == "TOGGLE":
                    e.b = v == "@Null"
                elif e.kind == "CHOICE":
                    e.choice = v
                elif e.kind in ("STR",):
                    e.s = v
    finally:
        _suspend -= 1
    d = get_json(mat)
    if d is not None:
        mat.rf2.built_from = canonical_hash(d)


_choices = {}


def _choice_items(self, context):
    """Values of the shader's drop-down list. Blender needs the strings to stay alive, so they are kept here."""
    if self.options not in _choices:
        _choices[self.options] = [(v, "Disable" if v == "@Undef" else "Enable" if v == "@Null" else v, "")
                                  for v in self.options.split("|")]
    return _choices[self.options]


class RF2JsonEntry(PropertyGroup):
    path: StringProperty()
    section: StringProperty()
    label: StringProperty()
    kind: StringProperty()
    advanced: BoolProperty()
    was_int: BoolProperty()
    int_mask: IntProperty()
    vlen: IntProperty()
    f: FloatProperty(update=_on_edit, precision=4, step=1)
    # the same number as a slider, for values that go from 0 to 1 in the Material Editor
    unit: FloatProperty(get=lambda self: self.f, set=lambda self, v: setattr(self, "f", v),
                        soft_min=0.0, soft_max=1.0, precision=4, step=1)
    slider: BoolProperty()
    options: StringProperty()
    choice: EnumProperty(items=_choice_items, update=_on_edit)
    i: IntProperty(update=_on_edit)
    b: BoolProperty(update=_on_edit)
    s: StringProperty(update=_on_edit)
    v: FloatVectorProperty(size=4, update=_on_edit, precision=4, step=1)
    c: FloatVectorProperty(size=4, subtype="COLOR_GAMMA", soft_min=0.0, soft_max=1.0, update=_on_edit)
    uv: EnumProperty(items=UV_ITEMS, update=_on_edit)
    blend: EnumProperty(items=BLEND_ITEMS, update=_on_edit)
    stage: EnumProperty(items=STAGE_ITEMS, update=_on_edit)


class RF2MaterialSettings(PropertyGroup):
    entries: CollectionProperty(type=RF2JsonEntry)
    built_from: StringProperty()   # hash of the JSON the entries were built from
    show_general: BoolProperty(name="General", default=True)
    show_textures: BoolProperty(name="Textures", default=True)
    show_flags: BoolProperty(name="Shader Configuration (preprocessorFlags)", default=True)
    flipped: StringProperty()      # parameter groups that are not open / closed as usual, "|" separated
    show_params: BoolProperty(name="Parameters", default=True)
    show_other: BoolProperty(name="Other", default=False)
    show_advanced: BoolProperty(name="Advanced texture fields", default=False)
    show_rdt: BoolProperty(name="Show Fields", default=False,
                           description="Show the road details fields of this material")
    auto_preview: BoolProperty(name="Auto Preview", default=True,
                               description="Rebuild the preview nodes when textures, UVs or parameters change")
    preview_frame: IntProperty(name="Preview Frame", default=-1, min=-1, max=99, update=_on_frame,
                               description="Picture of an animated texture to show (-1: the texture without "
                                           "number). Preview only, the JSON is not changed")
    cutout: BoolProperty(name="Alpha Cutout", default=False, update=_on_cutout,
                         description="Albedo alpha cuts the surface out (fences, foliage): chroma-key flag "
                                     "in the GMT and CUBETF_CHROMAKEY in the material JSON")


_TEX_MAIN = ("Name", "Texture", "StageType", "inactive")


def _add(coll, path, section, label, value, key="", advanced=False, options=None, slider=False):
    e = coll.add()
    e.slider = slider
    e.path = json.dumps(path)
    e.section = section
    e.label = label
    e.advanced = advanced
    if options and isinstance(value, str) and set(options) != {"@Undef", "@Null"}:
        e.kind = "CHOICE"
        e.options = "|".join(options if value in options else list(options) + [value])
        e.choice = value
    elif isinstance(value, bool):
        e.kind = "BOOL"
        e.b = value
    elif isinstance(value, int) and key in ("sortOffset",) or (isinstance(value, int) and section.startswith("tex:")):
        e.kind = "INT"
        e.i = value
    elif isinstance(value, (int, float)):
        e.kind = "NUM"
        e.was_int = isinstance(value, int)
        e.f = float(value)
    elif isinstance(value, str):
        if key in ("srcBlend", "dstBlend") and value in BLEND_VALUES:
            e.kind = "BLEND"
            e.blend = value
        elif key == "StageType" and value in STAGE_VALUES:
            e.kind = "STAGE"
            e.stage = value
        elif section == "flags" and key.endswith("UV") and value in [i[0] for i in UV_ITEMS]:
            e.kind = "UV"
            e.uv = value
        elif section == "flags" and value in ("@Null", "@Undef"):
            e.kind = "TOGGLE"
            e.b = value == "@Null"
        else:
            e.kind = "STR"
            e.s = value
    elif isinstance(value, list) and all(isinstance(x, str) for x in value):
        e.kind = "LIST"
        e.s = ", ".join(value)
    elif isinstance(value, list) and 0 < len(value) <= 4 and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in value):
        e.vlen = len(value)
        e.int_mask = sum(1 << i for i, x in enumerate(value) if isinstance(x, int))
        vals = [float(x) for x in value] + [0.0] * (4 - len(value))
        if len(value) >= 3 and _is_color_key(key):
            e.kind = "COLOR"
            e.c = vals
        else:
            e.kind = "VEC"
            e.v = vals
    else:
        e.kind = "RAW"
        e.s = json.dumps(value)
    return e


def build_entries(mat):
    global _suspend
    d = get_json(mat)
    st = mat.rf2
    _suspend += 1
    try:
        st.entries.clear()
        if d is None:
            return
        for key in ("shader", "srcBlend", "dstBlend", "sortOffset", "refName", "flags"):
            if key in d and key != "shader":
                _add(st.entries, [key], "general", key, d[key], key)
        for ti, t in enumerate((d.get("textures") or [])):
            for k, v in t.items():
                _add(st.entries, ["textures", ti, k], "tex:%d" % ti, k, v, k, advanced=k not in _TEX_MAIN)
        # flags and parameters in the order of the game's Material Editor; what the file leaves out is shown with
        # the shader's default and only written when it is changed
        sh, pf = d.get("shader", ""), d.get("preprocessorFlags") or {}
        known = SH.flag_info(sh)
        for k in [k for k in known if k in pf or pf] + [k for k in pf if k not in known]:
            info = known.get(k)
            v = pf.get(k, info.default if info else "@Undef")
            uv = k.endswith("UV") and v in [i[0] for i in UV_ITEMS]
            _add(st.entries, ["preprocessorFlags", k], "flags", k, v, k, options=info.values if info and not uv else None)

        def walk(obj, path, section):
            info = SH.param_info(sh, path[1:]) if path[0] == "parameters" else {}
            names = [k for k in info if k in obj] + [k for k in obj if k not in info]
            if info and section.startswith("param:cb"):
                names = list(info) + [k for k in obj if k not in info]
            for sub in (False, True):                       # single values first, then the groups
                for k in names:
                    v = obj[k] if k in obj else SH.defaults(info[k])
                    if v is None or isinstance(v, dict) != sub or (sub and not v):
                        continue
                    if sub:
                        walk(v, path + [k], ("param:" if path[0] == "parameters" else "other:" + path[0] + "/")
                             + "/".join(path[1:] + [k]))
                    else:
                        rng = SH.param_range(info.get(k))
                        _add(st.entries, path + [k], section, k, v, k, slider=rng == [0, 1])
        walk((d.get("parameters") or {}), ["parameters"], "param:")
        known = {"name", "shader", "srcBlend", "dstBlend", "sortOffset", "refName", "flags",
                 "textures", "preprocessorFlags", "parameters"}
        for k, v in d.items():
            if k in known:
                continue
            if isinstance(v, dict):
                walk(v, [k], "other:" + k)
            else:
                _add(st.entries, [k], "other", k, v, k)
        st.built_from = canonical_hash(d)
    finally:
        _suspend -= 1


def entries_in_sync(mat):
    d = get_json(mat)
    return d is not None and mat.rf2.built_from == canonical_hash(d)


# ---------------------------------------------------------------------------
# operators
# ---------------------------------------------------------------------------

def _active_mat(context):
    ob = context.object
    return ob.active_material if ob else None


class _MatOperator:
    """Works on the material named in mat_name (set by the panel that draws the button), else on the active one."""
    mat_name: StringProperty(options={"HIDDEN", "SKIP_SAVE"})

    def material(self, context):
        return bpy.data.materials.get(self.mat_name) if self.mat_name else _active_mat(context)


def _slot_mat(op, context):
    # Blender calls this with the bare operator properties, which have no methods
    name = getattr(op, "mat_name", "")
    return bpy.data.materials.get(name) if name else _active_mat(context) if context else None


class RF2_OT_json_refresh(_MatOperator, Operator):
    """Rebuild the editor fields from the material's JSON"""
    bl_idname = "rf2.json_refresh"
    bl_label = "Refresh Fields"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        mat = self.material(context)
        if not has_json(mat):
            return {"CANCELLED"}
        build_entries(mat)
        return {"FINISHED"}


class RF2_OT_json_preview(_MatOperator, Operator):
    """Rebuild the Blender preview nodes from the JSON (approximation of the rF2 shader)"""
    bl_idname = "rf2.json_preview"
    bl_label = "Update Preview"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        mat = self.material(context)
        if not has_json(mat):
            return {"CANCELLED"}
        missing = rebuild_preview(mat, context.scene)
        if missing:
            self.report({"WARNING"}, "Textures not found: %s" % ", ".join(sorted(missing)[:6]))
        return {"FINISHED"}


class RF2_OT_json_preview_all(_MatOperator, Operator):
    """Rebuild the preview nodes of every material that has a JSON. Meshes and JSON data stay untouched"""
    bl_idname = "rf2.json_preview_all"
    bl_label = "Update All Previews"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        mats = [m for m in bpy.data.materials if has_json(m)]
        missing = set()
        for m in mats:
            missing |= rebuild_preview(m, context.scene) or set()
        if missing:
            self.report({"WARNING"}, "%d previews updated, textures not found: %s"
                        % (len(mats), ", ".join(sorted(missing)[:6])))
        else:
            self.report({"INFO"}, "%d previews updated" % len(mats))
        return {"FINISHED"}


def _template_items(self, context):
    temps = available_templates(context.scene if context else None)
    items = [(k, k, "") for k in sorted(temps)]
    return items or [("NONE", "No templates", "")]


class RF2_OT_json_change_shader(_MatOperator, Operator):
    """Switch the shader. Textures, flags and parameters that exist in both shaders are kept"""
    bl_idname = "rf2.json_change_shader"
    bl_label = "Change Shader"
    bl_options = {"REGISTER", "UNDO"}
    bl_property = "shader"

    shader: EnumProperty(name="Shader", items=_template_items)

    def invoke(self, context, event):
        context.window_manager.invoke_search_popup(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        mat = self.material(context)
        d = get_json(mat)
        temps = available_templates(context.scene)
        if d is None or self.shader not in temps:
            return {"CANCELLED"}
        set_json(mat, switch_shader(d, temps[self.shader]))
        build_entries(mat)
        if mat.get("rf2_preview"):
            rebuild_preview(mat, context.scene)
        self.report({"INFO"}, "Shader set to %s" % self.shader)
        return {"FINISHED"}


def find_existing_json(scene, name):
    for d in scene_dirs(scene, "rf2_material_dirs"):
        p = os.path.join(d, name + ".json")
        if os.path.isfile(p):
            return p
        if os.path.isdir(d):
            for fn in os.listdir(d):
                if fn.lower() == (name + ".json").lower():
                    return os.path.join(d, fn)
    return None


class RF2_OT_json_create(_MatOperator, Operator):
    """Give this material an rFactor 2 material JSON (loads an existing file of the same name if
    there is one in the MaterialPath, otherwise creates one from a shader template)"""
    bl_idname = "rf2.json_create"
    bl_label = "Create rF2 Material JSON"
    bl_options = {"REGISTER", "UNDO"}
    bl_property = "shader"

    shader: EnumProperty(name="Shader", items=_template_items)

    def invoke(self, context, event):
        mat = self.material(context)
        if mat is not None:
            name = material_rf2_name(mat)
            own = str(mat.get("rf2_json_target", ""))
            existing = (own if os.path.isfile(own) else None) if own else find_existing_json(context.scene, name)
            if existing:
                with open(existing, "rb") as fh:
                    attach_json(mat, fh.read().decode("utf-8-sig"), existing)
                build_entries(mat)
                self.report({"INFO"}, "Loaded existing %s" % os.path.basename(existing))
                return {"FINISHED"}
        context.window_manager.invoke_search_popup(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        mat = self.material(context)
        temps = available_templates(context.scene)
        if mat is None or self.shader not in temps:
            return {"CANCELLED"}
        d = copy.deepcopy(temps[self.shader])
        d["name"] = material_rf2_name(mat)
        # use the image connected to Base Color for the first albedo slot
        img = None
        if mat.node_tree:
            for n in mat.node_tree.nodes:
                if n.type == "TEX_IMAGE" and n.image:
                    img = n.image
                    break
        if img is not None:
            stem = os.path.splitext(os.path.basename(bpy.path.abspath(img.filepath) or img.name))[0]
            for t in (d.get("textures") or []):
                if t.get("Name", "").lower() in ("albedomap", "stex0", "albedoroughamap", "albedoroughmap"):
                    t["Texture"] = stem
                    break
        set_json(mat, d)
        mat["rf2_json_hash"] = ""     # new -> always exported
        mat["rf2_json_orig"] = ""
        mat["rf2_json_file"] = ""
        build_entries(mat)
        rebuild_preview(mat, context.scene)
        return {"FINISHED"}


class RF2_OT_json_load_file(_MatOperator, Operator):
    """Replace this material's JSON with a .json file (e.g. one downloaded from the rF2 Material Editor)"""
    bl_idname = "rf2.json_load_file"
    bl_label = "Load JSON File"
    bl_options = {"REGISTER", "UNDO"}

    filepath: StringProperty(subtype="FILE_PATH")
    filter_glob: StringProperty(default="*.json", options={"HIDDEN"})

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        mat = self.material(context)
        try:
            with open(self.filepath, "rb") as fh:
                d = json.loads(fh.read().decode("utf-8-sig"))
        except (OSError, ValueError) as ex:
            self.report({"ERROR"}, str(ex))
            return {"CANCELLED"}
        d["name"] = material_rf2_name(mat)
        if not mat.get("rf2_json_hash"):
            mat["rf2_json_hash"] = ""
        set_json(mat, d)
        build_entries(mat)
        rebuild_preview(mat, context.scene)
        return {"FINISHED"}


class RF2_OT_json_revert(_MatOperator, Operator):
    """Discard all JSON edits of this material (back to the last imported/exported state)"""
    bl_idname = "rf2.json_revert"
    bl_label = "Revert JSON"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        mat = self.material(context)
        if not mat or not mat.get("rf2_json_orig"):
            self.report({"WARNING"}, "No saved state to revert to")
            return {"CANCELLED"}
        mat["rf2_json"] = mat["rf2_json_orig"]
        build_entries(mat)
        if mat.get("rf2_preview"):
            rebuild_preview(mat, context.scene)
        return {"FINISHED"}


class RF2_OT_json_texture_pick(_MatOperator, Operator):
    """Choose the texture file for this slot (the JSON stores the file name without extension;
    the file must be in one of the track's texture folders, e.g. MAPs)"""
    bl_idname = "rf2.json_texture_pick"
    bl_label = "Pick Texture"
    bl_options = {"REGISTER", "UNDO"}

    index: IntProperty()
    filepath: StringProperty(subtype="FILE_PATH")
    filter_glob: StringProperty(default="*.dds;*.tga;*.png;*.bmp;*.jpg", options={"HIDDEN"})

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        mat = self.material(context)
        d = get_json(mat)
        if d is None or not (0 <= self.index < len((d.get("textures") or []))):
            return {"CANCELLED"}
        t = d["textures"][self.index]
        if SH.is_stub(t):
            self.report({"WARNING"}, "Empty placeholder slot - use Add Texture Slot")
            return {"CANCELLED"}
        t["Texture"] = os.path.splitext(os.path.basename(self.filepath))[0]
        t["inactive"] = False
        SH.update_map_flags(d, [t.get("Name", "")])
        set_json(mat, d)
        add_scene_dirs(context.scene, "rf2_tex_dirs", [os.path.dirname(self.filepath)])
        build_entries(mat)
        if mat.get("rf2_preview"):
            rebuild_preview(mat, context.scene)
        return {"FINISHED"}


def _slot_items(self, context):
    mat = _slot_mat(self, context)
    d = get_json(mat) if mat else None
    items = []
    if d:
        have = {str(t.get("Name", "")).lower() for t in (d.get("textures") or []) if not SH.is_stub(t)}
        for s in SH.slots(d.get("shader", "")):
            if s.runtime or s.key.lower() in have:
                continue
            items.append((s.key, s.label + ("" if s.verified else " (unverified)"), s.key))
    items.append(("CUSTOM", "Other (type a name)...", ""))
    return items


class RF2_OT_json_texture_add(_MatOperator, Operator):
    """Add a texture slot of this shader (switches its map on in the shader configuration)"""
    bl_idname = "rf2.json_texture_add"
    bl_label = "Add Texture Slot"
    bl_options = {"REGISTER", "UNDO"}

    slot: EnumProperty(name="Slot", items=_slot_items)
    slot_name: StringProperty(name="Custom Slot Name", default="")
    texture: StringProperty(name="Texture", default="", description="File name without extension")

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        self.layout.prop(self, "slot")
        if self.slot == "CUSTOM":
            self.layout.prop(self, "slot_name")
        self.layout.prop(self, "texture")

    def execute(self, context):
        mat = self.material(context)
        d = get_json(mat)
        key = self.slot_name.strip() if self.slot == "CUSTOM" else self.slot
        if d is None or not key:
            return {"CANCELLED"}
        SH.add_texture(d, key, os.path.splitext(self.texture.strip())[0])
        set_json(mat, d)
        build_entries(mat)
        if mat.get("rf2_preview"):
            rebuild_preview(mat, context.scene)
        return {"FINISHED"}


class RF2_OT_json_texture_remove(_MatOperator, Operator):
    """Remove this texture slot"""
    bl_idname = "rf2.json_texture_remove"
    bl_label = "Remove Texture Slot"
    bl_options = {"REGISTER", "UNDO"}

    index: IntProperty()

    def execute(self, context):
        mat = self.material(context)
        d = get_json(mat)
        if d is None or not (0 <= self.index < len((d.get("textures") or []))):
            return {"CANCELLED"}
        SH.remove_texture(d, self.index)          # known slots become a ':<chan>' placeholder
        set_json(mat, d)
        build_entries(mat)
        if mat.get("rf2_preview"):
            rebuild_preview(mat, context.scene)
        return {"FINISHED"}


class RF2_OT_json_flag_add(_MatOperator, Operator):
    """Add a shader configuration flag (preprocessorFlags), e.g. NORMALMAP = @Null"""
    bl_idname = "rf2.json_flag_add"
    bl_label = "Add Flag"
    bl_options = {"REGISTER", "UNDO"}

    key: StringProperty(name="Flag", default="")
    value: StringProperty(name="Value", default="@Null",
                          description="@Null = on, @Undef = off, UV_A..UV_D / WorldPlanar for *UV flags")

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        mat = self.material(context)
        d = get_json(mat)
        if d is None or not self.key.strip():
            return {"CANCELLED"}
        pf = d.get("preprocessorFlags") or {}
        pf[self.key.strip().upper()] = self.value.strip()
        d["preprocessorFlags"] = dict(sorted(pf.items()))
        set_json(mat, d)
        build_entries(mat)
        return {"FINISHED"}


class RF2_OT_json_export_active(_MatOperator, Operator):
    """Write this material's JSON file now (to its original file, or the MaterialPath)"""
    bl_idname = "rf2.json_export_active"
    bl_label = "Save JSON"
    bl_options = {"REGISTER"}

    def execute(self, context):
        mat = self.material(context)
        if not has_json(mat):
            return {"CANCELLED"}
        path = write_material_json(mat, context.scene, backup=True)
        if not path:
            self.report({"ERROR"}, "No MaterialPath known - use File > Export > rFactor 2 with a folder")
            return {"CANCELLED"}
        self.report({"INFO"}, "Saved %s" % path)
        return {"FINISHED"}


def material_json_path(mat, scene, folder=None):
    name = material_rf2_name(mat)
    own = str(mat.get("rf2_json_target", ""))      # car liveries: the file is named after the livery
    if own:
        return os.path.join(folder or os.path.dirname(own), os.path.basename(own))
    if folder:
        return os.path.join(folder, name + ".json")
    jf = mat.get("rf2_json_file", "")
    if jf and os.path.isdir(os.path.dirname(jf)):
        if os.path.splitext(os.path.basename(jf))[0].upper() == name.upper():
            return jf
        return os.path.join(os.path.dirname(jf), name + ".json")   # material was renamed
    dirs = [d for d in scene_dirs(scene, "rf2_material_dirs") if os.path.isdir(d)]
    return os.path.join(dirs[0], name + ".json") if dirs else None


def write_material_json(mat, scene, folder=None, backup=True):
    import shutil
    path = material_json_path(mat, scene, folder)
    if not path:
        return None
    text = json_text_for_export(mat, material_rf2_name(mat))
    if backup and os.path.isfile(path):
        shutil.copy2(path, path + ".bak")
    with open(path, "wb") as fh:
        fh.write(text.encode("utf-8"))
    if folder is None:
        mark_saved(mat, path)
    return path


# ---------------------------------------------------------------------------
# panel
# ---------------------------------------------------------------------------

def _draw_entry(layout, e, label=None):
    label = e.label if label is None else label
    k = e.kind
    if k == "NUM" and e.slider:
        layout.prop(e, "unit", text=label, slider=True)
    elif k == "NUM":
        layout.prop(e, "f", text=label)
    elif k == "CHOICE":
        layout.prop(e, "choice", text=label)
    elif k == "INT":
        layout.prop(e, "i", text=label)
    elif k in ("BOOL", "TOGGLE"):
        layout.prop(e, "b", text=label)
    elif k in ("STR", "LIST", "RAW"):
        layout.prop(e, "s", text=label)
    elif k == "UV":
        layout.prop(e, "uv", text=label)
    elif k == "BLEND":
        layout.prop(e, "blend", text=label)
    elif k == "STAGE":
        layout.prop(e, "stage", text=label)
    elif k == "COLOR":
        layout.prop(e, "c", text=label)
    elif k == "VEC":
        row = layout.row(align=True)
        row.label(text=label)
        for i in range(e.vlen):
            row.prop(e, "v", index=i, text="")


class MATERIAL_PT_rf2_json(Panel):
    bl_label = "rFactor 2 Material (JSON)"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "material"

    @classmethod
    def poll(cls, context):
        return _active_mat(context) is not None

    def draw(self, context):
        from . import rf2_editor
        rf2_editor.draw_editor(self.layout, context, _active_mat(context))


classes = (RF2JsonEntry, RF2MaterialSettings, RF2PreviewSettings, RF2_OT_json_refresh, RF2_OT_json_preview, RF2_OT_json_preview_all,
           RF2_OT_json_change_shader, RF2_OT_json_create, RF2_OT_json_load_file, RF2_OT_json_revert,
           RF2_OT_json_texture_pick, RF2_OT_json_texture_add, RF2_OT_json_texture_remove,
           RF2_OT_json_flag_add, RF2_OT_json_export_active, MATERIAL_PT_rf2_json)


def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.Material.rf2 = bpy.props.PointerProperty(type=RF2MaterialSettings)
    bpy.types.Scene.rf2_preview_settings = bpy.props.PointerProperty(type=RF2PreviewSettings)


def unregister():
    del bpy.types.Scene.rf2_preview_settings
    del bpy.types.Material.rf2
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
