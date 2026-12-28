# SPDX-License-Identifier: GPL-3.0-or-later
"""Knowledge about the rFactor 2 PBR track shaders (pure Python, no bpy).

Per shader: the texture slots (name as used in the material JSON), which preprocessor flag
switches the map on (@Null) / off (@Undef), which flag chooses its UV set, its UV_Scale key,
its slot id (TexChannel), whether it is a colour (sRGB) map and the engine default texture.
`verified=False` marks details that could not be confirmed from a real file yet.
"""

import copy
import functools
import json
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Slot:
    key: str
    label: str
    map_flag: str = ""        # preprocessor flag that enables the map
    uv_flag: str = ""         # preprocessor flag choosing UV_A..UV_D / WorldPlanar
    scale: str = ""           # key in cbParameters/UV_Scale
    chan: int = -1            # TexChannel / slot id (inactive placeholders are named ":<chan>")
    srgb: bool = False
    default: str = ""         # texture the engine uses when the map is unused
    runtime: str = ""         # engine-provided texture, not user editable
    suffixes: tuple = ()      # file name suffixes that usually identify this map
    verified: bool = True


SHADERS = {
    "L2IBLSTANDARD": (
        Slot("albedoMap", "Albedo", "ALBEDOMAP", "ALBEDOUV", "Albedo", 0, True, "_DEFTEX_ALB_BC7", suffixes=("alb", "alba")),
        Slot("detailMap", "Detail", "DETAILMAP", "DETAILUV", "", 1, False, "_DEFTEX_DCA_BC7", suffixes=("dc", "dca"), verified=False),
        Slot("aoSpecularMap", "AO / Specular", "AOSPECMAP", "AOSPECUV", "aoSpec", 2, False, "_DEFTEX_AOS_BC5", suffixes=("aos",)),
        Slot("metalRoughMap", "Metal / Rough", "METALLICROUGHNESSMAP", "METALROUGHUV", "MetalRough", 3, suffixes=("mr",)),
        Slot("normalMap", "Normal", "NORMALMAP", "NORMALUV", "Normal", 4, suffixes=("nm",)),
        Slot("emissiveMap", "Emissive / Retro", "EMISSIVEMAP", "EMISSIVEUV", "Emissive", 5, True, "_DEFTEX_WHITE_BC7", suffixes=("em", "ema")),
        Slot("altAoSpecularMap", "Alt AO / Specular", "AOSPECALTMAP", "AOSPECALTUV", "", 6, False, "_DEFTEX_AOS_BC5", suffixes=("aos",), verified=False),
    ),
    "L2IBLSTANDARDBLEND": (
        Slot("albedoMap", "Albedo", "ALBEDOMAP", "ALBEDOUV", "Albedo", 0, True, suffixes=("alb", "alba", "albr")),
        Slot("albedoAltMap", "Albedo Alt (function map)", "ALBEDOALTMAP", "ALBEDOALTUV", "AlbedoAlt", 1, suffixes=("ova", "ov", "mua")),
        Slot("aoSpecularMap", "AO / Specular", "AOSPECMAP", "AOSPECUV", "aoSpec", 2, suffixes=("aos",)),
        Slot("metalRoughMap", "Metal / Rough", "METALLICROUGHNESSMAP", "METALROUGHUV", "MetalRough", 3, suffixes=("mr",)),
        Slot("metalRoughAltMap", "Metal / Rough Alt", "METALLICROUGHNESSALTMAP", "METALROUGHALTUV", "MetalRoughAlt", 4, suffixes=("mr",)),
        Slot("normalMap", "Normal", "NORMALMAP", "NORMALUV", "Normal", 5, suffixes=("nm",)),
        Slot("normalAltMap", "Normal Alt", "NORMALALTMAP", "NORMALALTUV", "NormalAlt", 6, suffixes=("nm",)),
        Slot("emissiveMap", "Emissive / Retro", "EMISSIVEMAP", "EMISSIVEUV", "Emissive", 7, True, suffixes=("em", "ema")),
        Slot("altAoSpecularMap", "Alt AO / Specular", "AOSPECALTMAP", "AOSPECALTUV", "", 8, suffixes=("aos",), verified=False),
        Slot("detailMap", "Detail", "DETAILMAP", "DETAILUV", "", 9, suffixes=("dc", "dca"), verified=False),
    ),
    "L2IBLROAD": (
        Slot("albedoMap", "Albedo + Rough", "ALBEDOROUGHMAP", "ALBEDOROUGHUV", "Albedo", 0, True, suffixes=("albr", "alb")),
        Slot("overlayMap", "Overlay", "OVERLAYMAP", "OVERLAYUV", "Overlay", 1, suffixes=("ova", "ov")),
        Slot("grooveMap", "Groove", "GROOVEMASK", "GROOVEUV", "Groove", 2, suffixes=("gr",)),
        Slot("roadDetailsMap", "Road Details", "ROADDETAILSMAP", "ROADDETAILSUV", "RoadDetails", 3, suffixes=("rdt",)),
        Slot("marbleDustMaskMap", "Marble / Dust Mask", "MARBLEDUSTMASK", "MARBLEDUSTMASKUV", "MarbleDust", 4, suffixes=("mdm",)),
        Slot("aoSpecularMap", "AO / Specular", "AOSPECMAP", "AOSPECUV", "aoSpec", 5, suffixes=("aos",)),
        Slot("normalMap", "Normal", "NORMALMAP", "NORMALUV", "Normal", 6, suffixes=("nm",)),
        Slot("blendWetMaskMap", "Blend / Wet Mask", "BLENDWETMASK", "BLENDWETUV", "BlendWet", -1, suffixes=("bwm", "owm")),
        Slot("decalMap", "Decal", "DECALMAP", "DECALUV", "Decal", -1, True, verified=False),
        Slot("normalAltMap", "Normal Alt", "NORMALALTMAP", "NORMALALTUV", "NormalAlt", -1, suffixes=("nm",), verified=False),
        Slot("raindropTexture", "Raindrop (engine)", runtime="RAINDROPMAP_STATIC"),
        Slot("planarMapper", "Planar mapper (engine)", runtime="PLANARMAPPER"),
        Slot("sBlurredRefTexture", "Blurred reflection (engine)", runtime="BLURREDREF"),
    ),
    "L2IBLCURB": (
        Slot("albedoMap", "Albedo + Rough", "ALBEDOROUGHMAP", "ALBEDOROUGHUV", "Albedo", 0, True, suffixes=("albr", "alb")),
        Slot("marbleDustMaskMap", "Marble / Dust Mask", "MARBLEDUSTMASK", "MARBLEDUSTMASKUV", "MarbleDust", 1, suffixes=("mdm",)),
        Slot("grooveMap", "Groove", "GROOVEMASK", "GROOVEUV", "Groove", 2, suffixes=("gr",)),
        Slot("roadDetailsMap", "Road Details", "ROADDETAILSMAP", "ROADDETAILSUV", "RoadDetails", 3, suffixes=("rdt",)),
        Slot("albedoAltMap", "Albedo Alt", "ALBEDOALTMAP", "ALBEDOALTUV", "AlbedoAlt", 4, True, suffixes=("albr", "alb")),
        Slot("aoSpecularMap", "AO / Specular", "AOSPECMAP", "AOSPECUV", "aoSpec", 5, suffixes=("aos",)),
        Slot("normalMap", "Normal", "NORMALMAP", "NORMALUV", "Normal", 6, suffixes=("nm",)),
        Slot("blendWetMaskMap", "Blend / Wet Mask", "BLENDWETMASK", "BLENDWETUV", "BlendWet", -1, suffixes=("bwm", "owm")),
        Slot("raindropTexture", "Raindrop (engine)", runtime="RAINDROPMAP_STATIC"),
        Slot("planarMapper", "Planar mapper (engine)", runtime="PLANARMAPPER"),
        Slot("sBlurredRefTexture", "Blurred reflection (engine)", runtime="BLURREDREF"),
    ),
    "L2IBLTERRAIN": (
        Slot("albedoRoughAMap", "Albedo + Rough A", "", "ALBEDOAUV", "AlbedoA", 0, True, suffixes=("albr", "alba")),
        Slot("albedoRoughBMap", "Albedo + Rough B", "", "ALBEDOBUV", "AlbedoB", 1, True, suffixes=("albr", "alba")),
        Slot("patternMap", "Pattern", "", "PATTERNUV", "Pattern", 2, suffixes=("pt",)),
        Slot("mixSpecularMap", "Mix / Specular", "", "MIXSPECUV", "MixSpecularA", 3, suffixes=("mx",)),
        Slot("albedoRoughCMap", "Albedo + Rough C", "", "ALBEDOCUV", "AlbedoC", 4, True, suffixes=("albr", "alba")),
        Slot("normalAMap", "Normal A", "", "NORMALAUV", "NormalA", 5, suffixes=("nm",)),
        Slot("normalBMap", "Normal B", "", "NORMALBUV", "NormalB", 6, suffixes=("nm",)),
        Slot("splatterMap", "Splatter", "", "SPLATTERUV", "Splatter", 7, suffixes=("spl",)),
        Slot("splatterOverlayMap", "Splatter Overlay", "SPLATTEROVERLAYMAP", "SPLATTEROVERLAYUV", "", 8, suffixes=("ova",), verified=False),
        Slot("albedoRoughDMap", "Albedo + Rough D", "", "ALBEDODUV", "AlbedoD", 9, True, suffixes=("albr", "alba")),
        Slot("emissiveMap", "Emissive", "EMISSIVEMAP", "EMISSIVEUV", "", -1, True, verified=False),
    ),
    "L2IBLCARBODY": (
        Slot("albedoSpec", "Albedo + Specular", chan=0, srgb=True),
        Slot("damage", "Damage", chan=1, srgb=True, suffixes=("damage",)),
        Slot("region", "Region Map", chan=2, suffixes=("region",)),
        Slot("aoSpecMask", "AO / Specular Mask", chan=3, suffixes=("aos",)),
        Slot("damageNormalMap", "Damage Normal", chan=5),
        Slot("metalFlakes", "Metal Flakes", chan=7),
        Slot("refMapper", "Reflections (engine)", runtime="CUBICMAPPER"),
        Slot("raindropTexture", "Raindrop (engine)", runtime="RAINDROPMAP"),
        Slot("irradSpecular", "Specular probe (engine)", runtime="IRRADIANCE"),
    ),
    # older shaders: no map flags and no ":<chan>" placeholders
    "L2DIFFUSET0": (Slot("sTex0", "Diffuse", srgb=True, suffixes=("alb", "d")),),
    "L2DASHBOARD": (Slot("sTex0", "Texture", srgb=True),),
    "L2HIGHLUMSUN": (Slot("sTex0", "Glow texture", srgb=True),),
    "L2TRACKSIDELIVETVMONITOR": (Slot("sTex0", "Screen texture", srgb=True),),
    "L2DIGITALFLAGEMISSIVE": (
        Slot("sTex0", "Texture", srgb=True),
        Slot("sTex1", "Texture 2", srgb=True),
    ),
    "L2MULTIGRASS": (
        Slot("sCleanGrass", "Clean grass", srgb=True),
        Slot("sRoughGrass", "Rough grass", srgb=True),
        Slot("sDirt", "Dirt", srgb=True),
        Slot("sGrassNormal", "Grass normal"),
        Slot("sDirtNormal", "Dirt normal"),
        Slot("sMultiPattern", "Multi pattern"),
    ),
}

# ---------------------------------------------------------------------------
# what the Material Editor offers per shader: flags with their names and values, parameters with range and default
# ---------------------------------------------------------------------------

_schema = {}


def schema(shader):
    if not _schema:
        with open(os.path.join(os.path.dirname(__file__), "rf2_editor_schema.json"), encoding="utf-8") as fh:
            _schema.update(json.load(fh))
    return _schema.get(str(shader or "").upper()) or {"flags": [], "params": {}}


@dataclass(frozen=True)
class Flag:
    label: str
    default: str
    values: tuple
    first: bool = False       # starts a new group


@functools.lru_cache(None)
def flag_info(shader):
    """{flag: Flag} in the order of the Material Editor."""
    return {f[0]: Flag(f[1], f[2], tuple(f[3]), len(f) > 4) for f in schema(shader)["flags"]}


def _is_value(p):
    """A parameter ({"r": range, "d": default}) and not a group of parameters."""
    return all(k in ("r", "d") for k in p)


def param_info(shader, path):
    """Members of a parameter group, e.g. ("cbParameters", "Groove")."""
    p = schema(shader)["params"]
    for k in path:
        p = p.get(k)
        if not isinstance(p, dict) or _is_value(p):
            return {}
    return p


def param_range(p):
    return p.get("r") if p and _is_value(p) else None


def defaults(p):
    """Default of a parameter, or of a whole group; None if the shader does not tell one."""
    if _is_value(p):
        return copy.deepcopy(p.get("d"))
    out = {k: defaults(v) for k, v in p.items()}
    return {k: v for k, v in out.items() if v is not None}


def group_defaults(shader, path):
    return defaults(param_info(shader, path)) or {}


# terrain: the number of maps in use is stored as a count instead of one flag per map
TERRAIN_COUNTS = {
    "ALBEDOMAPS": ("albedoRoughAMap", "albedoRoughBMap", "albedoRoughCMap", "albedoRoughDMap"),
    "NORMALMAPS": ("normalAMap", "normalBMap"),
}

TEX_FLAGS_FULL = ["CUBETF_AUTOMIPMAP", "CUBETF_TRILINEAR", "CUBETF_OWNEDBYMATERIAL", "CUBETF_NOZBUFFERREQUIRED"]


def slots(shader):
    return SHADERS.get(shader, ())


def slot(shader, key):
    k = (key or "").lower()
    return next((s for s in slots(shader) if s.key.lower() == k), None)


def is_default_texture(name):
    return not name or str(name).upper().startswith("_DEFTEX")


def is_stub(entry):
    return str(entry.get("Name", "")).startswith(":")


def texture_in_use(entry):
    return (not entry.get("inactive") and not entry.get("runtime")
            and bool(entry.get("Texture")) and not is_default_texture(entry.get("Texture")))


def update_map_flags(d, keys=None):
    """Switch map flags on/off according to whether the slot has a texture. keys: only these slots
    (the ones just edited) - real files often keep a flag on for an engine default texture, so
    untouched slots are left alone. Only flags that already exist in the JSON are touched.
    Returns the changed flags."""
    sh = d.get("shader", "")
    pf = d.get("preprocessorFlags")
    if not isinstance(pf, dict):
        return {}
    used = {str(t.get("Name", "")).lower() for t in (d.get("textures") or []) if texture_in_use(t)}
    only = None if keys is None else {str(k).lower() for k in keys}
    changed = {}
    for s in slots(sh):
        if only is not None and s.key.lower() not in only:
            continue
        if s.map_flag and s.map_flag in pf:
            want = "@Null" if s.key.lower() in used else "@Undef"
            if s.key.lower() == next((x.key.lower() for x in slots(sh) if x.chan == 0), "") and want == "@Undef":
                continue                      # the albedo map can't be switched off (engine default)
            if pf[s.map_flag] != want:
                pf[s.map_flag] = want
                changed[s.map_flag] = want
    if sh == "L2IBLTERRAIN":
        for flag, tkeys in TERRAIN_COUNTS.items():
            if flag in pf and (only is None or only & {k.lower() for k in tkeys}):
                filled = [i + 1 for i, k in enumerate(tkeys) if k.lower() in used]
                want = str(max(filled) if filled else 1)
                if pf[flag] != want:
                    pf[flag] = want
                    changed[flag] = want
    return changed


def new_entry(shader, key, texture, like=None):
    """Texture entry for a slot, in the style of the material's other entries."""
    s = slot(shader, key)
    colour_style = like is not None and like.get("StageType") in ("CUBETST_SRGB", "CUBETST_LINEAR")
    srgb = s.srgb if s else ("normal" not in key.lower() and "mask" not in key.lower())
    if colour_style:
        stage = "CUBETST_SRGB" if srgb else "CUBETST_LINEAR"
    else:
        stage = "CUBETST_DIFFUSEMAP" if srgb else "CUBETST_BUMPMAP"
    return {"AnisoLevel": 0, "ChromaColor": 0, "Flags": list(TEX_FLAGS_FULL), "FrameCount": 1, "MipBias": 0,
            "MipLevels": -1, "Name": key, "ShaderPass": 0, "ShadowMipBias": 0, "StageType": stage,
            "TexChannel": max(s.chan, 0) if s else 0, "Texture": texture, "hasDefault": True,
            "inactive": False, "runtime": False}


def stub_entry(chan, srgb=False):
    """Inactive placeholder, named by slot id as the game's own files do."""
    return {"AnisoLevel": 0, "ChromaColor": 0, "Flags": None, "FrameCount": 1, "MipBias": 0, "MipLevels": 1,
            "Name": ":%d" % chan, "ShaderPass": 0, "ShadowMipBias": 0,
            "StageType": "CUBETST_DIFFUSEMAP" if srgb else "CUBETST_BUMPMAP", "TexChannel": 0, "Texture": "",
            "hasDefault": False, "inactive": True, "runtime": False}


def add_texture(d, key, texture=""):
    """Put a texture into slot `key`: reuse the slot's entry, else its ':<chan>' placeholder, else append."""
    sh = d.get("shader", "")
    texs = d["textures"] = d.get("textures") or []
    s = slot(sh, key)
    like = next((t for t in texs if not is_stub(t) and not t.get("runtime")), None)
    for t in texs:
        if str(t.get("Name", "")).lower() == key.lower() and not t.get("runtime"):
            t["Texture"], t["inactive"], t["hasDefault"] = texture, False, True
            if t.get("Flags") is None:
                t["Flags"] = list(TEX_FLAGS_FULL)
            update_map_flags(d, [key])
            return t
    if s is not None and s.chan >= 0:
        for i, t in enumerate(texs):
            if t.get("Name") == ":%d" % s.chan:
                texs[i] = new_entry(sh, key, texture, like)
                update_map_flags(d, [key])
                return texs[i]
    e = new_entry(sh, key, texture, like)
    texs.append(e)
    update_map_flags(d, [key])
    return e


def remove_texture(d, index):
    """Remove a slot: known slots become a ':<chan>' placeholder (as the game writes them)."""
    texs = (d.get("textures") or [])
    if not 0 <= index < len(texs):
        return
    t = texs[index]
    s = slot(d.get("shader", ""), t.get("Name"))
    if s is not None and s.chan >= 0 and not s.runtime:
        texs[index] = stub_entry(s.chan, s.srgb)
    else:
        del texs[index]
    update_map_flags(d, [t.get("Name", "")])


def autofill(shader, filenames, taken=()):
    """{slot key: file name} by file suffix (_alb, _nm, _aos ...). Several files with the same suffix
    fill matching slots in order (two _nm files -> normal A and B)."""
    import os
    out, taken = {}, {t.lower() for t in taken}
    for f in sorted(filenames, key=str.lower):
        suf = os.path.splitext(os.path.basename(f))[0].lower().rsplit("_", 1)[-1]
        for s in slots(shader):
            if s.runtime or s.key.lower() in taken or s.key in out:
                continue
            if suf in s.suffixes:
                out[s.key] = f
                break
    return out
