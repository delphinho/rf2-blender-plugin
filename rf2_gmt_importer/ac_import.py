"""Import Assetto Corsa models (.kn5) with their animations as rFactor 2 objects.

Animated nodes (declared in the track's extension/ext_config.ini) become one skinned rF2 mesh with an
armature and an ANM file; everything else becomes ordinary meshes. The normal rF2 export then writes
GMT, SCN and material JSON."""

import base64
import copy
import os
import re
import struct

import bpy
from bpy.props import BoolProperty, CollectionProperty, FloatProperty, StringProperty
from bpy.types import Operator, OperatorFileListElement
from bpy_extras.io_utils import ImportHelper

from . import ac_convert as C
from . import ac_kn5 as AC
from . import gmt_format as G
from . import rf2_anim
from . import rf2_matjson as MJ
from . import rf2_shaders as SH

LOD_OUT = 10000.0


def _safe(text):
    return re.sub(r"[^A-Za-z0-9_\-]+", "_", text).strip("_") or "x"


def _prefixed(stem, name):
    n = _safe(name)
    return n if n.lower().startswith(stem.lower()) else "%s_%s" % (stem, n)


def write_textures(kn5, folder, stem, wanted, warnings):
    """Write the embedded textures; returns {KN5 texture name (lower): file name}."""
    os.makedirs(folder, exist_ok=True)
    out = {}
    for t in kn5.textures:
        if t["name"].lower() not in wanted or not t["data"]:
            continue
        base, ext = os.path.splitext(t["name"])
        if t["data"][:4] == b"DDS ":
            ext = ".dds"
        fn = _prefixed(stem, base) + ext.lower()
        with open(os.path.join(folder, fn), "wb") as fh:
            fh.write(t["data"])
        out[t["name"].lower()] = fn
        if ext.lower() != ".dds":
            warnings.append("%s is not a DDS file - convert it for rF2" % fn)
    return out


def material_json(m, name, files):
    """rF2 material JSON (L2IBLSTANDARD) for a KN5 material."""
    d = copy.deepcopy(MJ.bundled_templates()["L2IBLSTANDARD"])
    d["name"] = name
    maps = {k.lower(): v for k, v in m["maps"].items()}

    def tex(slot, key):
        fn = files.get(maps.get(slot, "").lower())
        if fn:
            SH.add_texture(d, key, os.path.splitext(fn)[0])
        return bool(fn)
    tex("txdiffuse", "albedoMap")
    tex("txnormal", "normalMap")
    base = d["parameters"]["cbParameters"]["Base_Material"]
    exp = m["props"].get("ksSpecularEXP", (10.0,))[0]
    base["Roughness"] = round(min(0.9, max(0.3, (2.0 / (max(exp, 0.0) + 2.0)) ** 0.25)), 3)
    if m["blend"] == 1:
        d["srcBlend"], d["dstBlend"] = "CUBEAB_SRCALPHA", "CUBEAB_INVSRCALPHA"
        if "CUBEMAT_ALPHACHANNEL" not in d["flags"]:
            d["flags"].insert(0, "CUBEMAT_ALPHACHANNEL")
    return d


def is_cutout(m):
    return m["blend"] != 1 and (m["alpha_tested"] or m["blend"] == 2 or "AT" in m["shader"].split("ksPerPixel")[-1])


class _Builder:
    def __init__(self, op, context, kn5, stem, folder, build_object, opts, finder_cls):
        self.op, self.context, self.kn5, self.stem = op, context, kn5, stem
        self.warnings = []
        self.build_object, self.opts = build_object, opts
        self.cache = {}
        self.done = {}
        self.folder = folder
        self.maps = os.path.join(folder, "MAPs")
        self.finder_cls = finder_cls
        self.finder = None

    def prepare(self, used_materials):
        wanted = set()
        for i in used_materials:
            if 0 <= i < len(self.kn5.materials):
                maps = self.kn5.materials[i]["maps"]
                wanted |= {v.lower() for k, v in maps.items() if k.lower() in ("txdiffuse", "txnormal")}
        self.files = write_textures(self.kn5, self.maps, self.stem, wanted, self.warnings)
        MJ.add_scene_dirs(self.context.scene, "rf2_tex_dirs", [self.maps])
        self.finder = self.finder_cls([self.maps])

    def gmt_material(self, i):
        if not 0 <= i < len(self.kn5.materials):
            return G.GMTMaterial("DEFAULT", "L2DIFFUSET0", [], G.make_material_block("DEFAULT", "DEFAULT.DDS"))
        m = self.kn5.materials[i]
        name = _prefixed(self.stem, m["name"]).upper()[:60]
        maps = {k.lower(): v for k, v in m["maps"].items()}
        tex = self.files.get(maps.get("txdiffuse", "").lower(), "DEFAULT.DDS").upper()
        raw = G.set_block_cutout(G.make_material_block(name, tex), is_cutout(m))
        return G.GMTMaterial(name, "L2DIFFUSET0", [tex], raw)

    def add(self, gm, mat_ids, collection, name):
        missing = set()
        ob = self.build_object(gm, name, self.context, collection, self.finder, self.cache, self.opts, missing)
        # by name: build_object only makes slots for the materials that are used
        ids = {g.name: i for g, i in zip(gm.materials, mat_ids)}
        for slot in ob.material_slots:
            mat = slot.material
            i = ids.get(mat.get("gmt_name", ""), -1) if mat is not None else -1
            if mat is None or mat.name in self.done or not 0 <= i < len(self.kn5.materials):
                continue
            self.done[mat.name] = True
            m = self.kn5.materials[i]
            d = material_json(m, mat["gmt_name"], self.files)
            if is_cutout(m):
                MJ.set_json_cutout(d, True)
            MJ.set_json(mat, d)
            mat["rf2_json_hash"] = mat["rf2_json_orig"] = mat["rf2_json_file"] = ""
            MJ.build_entries(mat)
            MJ.rebuild_preview(mat, self.context.scene)
            if m["blend"] == 1 and hasattr(mat, "surface_render_method"):
                mat.surface_render_method = "BLENDED"
        ob["gmt_name"] = _safe(name)[:60]
        return ob


class IMPORT_OT_ac_kn5(Operator, ImportHelper):
    """Import an Assetto Corsa model with its animations, ready for the rFactor 2 export"""
    bl_idname = "import_scene.rf2_ac_kn5"
    bl_label = "Import Assetto Corsa KN5"
    bl_options = {"REGISTER", "UNDO"}

    filename_ext = ".kn5"
    filter_glob: StringProperty(default="*.kn5", options={"HIDDEN"})
    files: CollectionProperty(type=OperatorFileListElement, options={"HIDDEN", "SKIP_SAVE"})
    directory: StringProperty(subtype="DIR_PATH", options={"HIDDEN", "SKIP_SAVE"})

    use_animation: BoolProperty(
        name="Animations", default=True,
        description="Turn the nodes animated in extension/ext_config.ini into animated rF2 meshes")
    use_static: BoolProperty(
        name="Static Meshes", default=True, description="Import everything that is not animated")
    use_hidden: BoolProperty(
        name="Invisible Meshes", default=False, description="Also import meshes AC does not draw")
    rev_per_s: FloatProperty(
        name="Rotor Speed (rev/s)", default=4.0, min=0.01, max=14.0,
        description="Turning speed of rotors and wind wheels. AC drives them with the wind, rF2 "
                    "needs a fixed speed. Rounded to whole turns per loop")
    config: StringProperty(
        name="ext_config.ini", default="", subtype="FILE_PATH",
        description="Leave empty to find it in the track folder")
    out_dir: StringProperty(
        name="Output Folder", default="", subtype="DIR_PATH",
        description="Textures (MAPs) and animations (ANIMs) are written here. "
                    "Empty = a folder rf2_<name> next to the KN5")

    def draw(self, context):
        col = self.layout.column()
        for p in ("use_animation", "use_static", "use_hidden", "rev_per_s"):
            col.prop(self, p)
        for p in ("out_dir", "config"):
            col.label(text=self.bl_rna.properties[p].name + " (optional):")
            col.prop(self, p, text="")

    def execute(self, context):
        paths = [os.path.join(self.directory, f.name) for f in self.files if f.name] or [self.filepath]
        n_an = n_st = 0
        warnings = []
        for p in paths:
            try:
                a, s, w = self.import_one(context, p)
            except (AC.KN5Error, G.GMTError, OSError, struct.error, ValueError) as ex:
                self.report({"ERROR"}, "%s: %s" % (os.path.basename(p), ex))
                continue
            n_an, n_st = n_an + a, n_st + s
            warnings += w
        for w in warnings[:8]:
            self.report({"WARNING"}, w)
        if not n_an and not n_st:
            return {"CANCELLED"}
        self.report({"INFO"}, "%d animated and %d static object(s) imported" % (n_an, n_st))
        return {"FINISHED"}

    def import_one(self, context, path):
        from . import _FileFinder, _Opts, build_object
        kn5 = AC.read_kn5(path)
        stem = _safe(os.path.splitext(os.path.basename(path))[0])
        folder = bpy.path.abspath(self.out_dir) if self.out_dir else os.path.join(os.path.dirname(path), "rf2_" + stem)
        cfg = bpy.path.abspath(self.config) if self.config else AC.find_ext_config(path)
        warnings = []
        specs = flows = ()
        if self.use_animation:
            if cfg:
                specs, flows = AC.ext_config_animations(cfg), AC.ext_config_uv_flow(cfg)
            else:
                warnings.append("no ext_config.ini found - %s is imported without animations" % stem)

        spins = C.find_spins(kn5.root, specs, flows, kn5.materials)
        tops = {}                                # id(node) -> (node, spec)
        for s in specs:
            n = kn5.root.find(s.node)
            if n is None:
                continue
            if s.ksanim or s.spin_axis is not None:
                tops[id(n)] = (n, s)
            elif s.unsupported:
                warnings.append("%s: %s cannot be converted" % (s.node, s.unsupported))
        for n in kn5.root.walk():                # scrolled discs that are not below an animated node
            if id(n) in spins and id(n) not in tops:
                tops[id(n)] = (n, AC.AnimSpec(n.name))

        def inside(n):                           # below (not at) an animated node
            n = n.parent
            while n is not None:
                if id(n) in tops:
                    return True
                n = n.parent
            return False
        roots = [(n, s) for n, s in tops.values() if not inside(n)]

        opts = _Opts()
        opts.__dict__.update(scale=1.0, all_uvs=True, vertex_colors=False, custom_normals=True,
                             use_alpha=True, weld=True, texture_dir="", use_json=False,
                             flip_green=True, skeleton=True, matlib=None)
        b = _Builder(self, context, kn5, stem, folder, build_object, opts, _FileFinder)

        jobs = []
        for n, s in roots:
            tracks = {}
            if s.ksanim:
                kp = AC.find_ksanim(s.ksanim, path, cfg)
                if not kp:
                    warnings.append("%s not found" % s.ksanim)
                    continue
                tracks = AC.read_ksanim(kp)
            name = stem if len(roots) == 1 else _prefixed(stem, n.name)
            a = C.convert_animated(kn5, n, tracks, s.duration, spins, s.cubic, self.rev_per_s, name,
                                   self.use_hidden)
            if a is None:
                continue
            warnings += a.warnings
            if len(a.pos) > G.MAX_VERTS:
                continue
            jobs.append(a)
        statics = []
        if self.use_static:
            for m in C.meshes_under(kn5.root, self.use_hidden):
                if id(m) not in tops and not inside(m):
                    statics.append(m)
        if not jobs and not statics:
            return 0, 0, warnings + ["%s: nothing to import" % stem]

        b.prepare({i for a in jobs for i in a.materials} | {m.material for m in statics})
        coll = bpy.data.collections.new(stem)
        context.scene.collection.children.link(coll)

        scene = context.scene
        if jobs and not bpy.data.actions:        # ANM files are 30 fps
            scene.render.fps, scene.render.fps_base = 30, 1.0
        acts = []
        for a in jobs:
            gm = C.to_gmt_mesh(a.name, a.pos, a.nrm, a.uv, a.tri, a.tri_material,
                               [b.gmt_material(i) for i in a.materials], a.bone_table, a.bone_of_vertex, LOD_OUT)
            ob = b.add(gm, a.materials, coll, a.name)
            ob["rf2_anim_bounds"] = [float(v) for v in (*a.bounds[0], *a.bounds[1])]
            ob["gmt_lod"] = LOD_OUT
            os.makedirs(os.path.join(folder, "ANIMs"), exist_ok=True)
            fn = rf2_anim._safe_file_name(a.name)
            ap = os.path.join(folder, "ANIMs", fn)
            rf2_anim.write_anm(ap, a.anm)
            for k, v in (("CollTarget", "False"), ("HATTarget", "False"),
                         ("ShadowCaster", "(Static,Solid)"), ("LODOut", "(%.1f)" % LOD_OUT)):
                ob["scn_" + k] = v
            rf2_anim.add_anim_line(ob, fn)
            parents = {x["name"]: x["parent"] for x in a.anm["bones"] if x["parent"] != C.SCENE_ROOT}
            rig = rf2_anim.build_armature(context, ob, parents=parents)
            acts.append(rf2_anim.load_anm_on(rig, ap, scene))
        for m in statics:
            pos, nrm, uv, tri = C.mesh_arrays(m)
            gm = C.to_gmt_mesh(m.name, pos, nrm, uv, tri, C.np.zeros(len(tri), int), [b.gmt_material(m.material)])
            ob = b.add(gm, [m.material], coll, _safe(m.name))
            if m.lod_out > 0:
                ob["scn_LODOut"] = "(%.1f)" % m.lod_out
            ob["scn_CollTarget"], ob["scn_HATTarget"] = "False", "False"
            ob["scn_ShadowCaster"] = "(Static,Solid)"
        if acts:
            rf2_anim.apply_scene_range(scene, acts)
        return len(jobs), len(statics), warnings + b.warnings


classes = (IMPORT_OT_ac_kn5,)
