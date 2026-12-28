# SPDX-License-Identifier: GPL-3.0-or-later
"""Cars: reads VEH and GEN files and puts the car into the scene, with the textures and material JSONs of its
livery. A car is something to look at and to edit; it never becomes a part of the track's SCN."""

import json
import os
import re

import bpy

from . import rf2_materials as RM
from . import rf2_shaders as SH

CAR = "rf2_vehicle"            # property on objects and materials that belong to a car
ROOT = "rf2_vehicle_root"      # the empty that carries the whole car
DETAIL = ("MAX", "HIGH", "MED", "LOW")
_ATTR = re.compile(r'\{|\}|([A-Za-z_][A-Za-z0-9_]*)[ \t]*=[ \t]*(\([^)\r\n]*\)|"[^"\r\n]*"|[^\s{}]+)?')
_TAG = re.compile(r"^\s*<(MAX|HIGH|MED|LOW|SPIN|NOTSPIN|DASHLOW|DASHHIGH)>\s*", re.I)


def is_car(ob):
    return bool(ob.get(CAR))


def read_text(path):
    with open(path, "rb") as fh:
        return fh.read().decode("latin-1")


# ---------------------------------------------------------------------------
# VEH
# ---------------------------------------------------------------------------

def parse_veh(text):
    """{lower case key: value}; the first entry of a key counts."""
    out = {}
    for line in text.splitlines():
        m = re.match(r'\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?:"([^"]*)"|([^\r\n]*))', line)
        if m:
            v = m.group(2) if m.group(2) is not None else m.group(3).split("//")[0].strip()
            out.setdefault(m.group(1).lower(), v)
    return out


# ---------------------------------------------------------------------------
# GEN
# ---------------------------------------------------------------------------

class GenInstance:
    def __init__(self, name, parent=None):
        self.name, self.parent = name, parent
        self.props, self.meshes, self.anims = {}, [], []      # meshes: [(file name, {attribute: value})]


def expand_line(line, genstring="", detail="MAX", slot="000"):
    """A GEN line as the game would write it into its scene, or None if it does not apply."""
    line = line.split("//")[0]
    while True:
        m = _TAG.match(line)
        if m is None:
            break
        tag = m.group(1).upper()
        if tag in DETAIL and tag != detail or tag in ("SPIN", "DASHLOW"):
            return None
        line = line[m.end():]
    line = re.sub(r"<ID>", slot, line, flags=re.I)

    def chars(m):
        pos = [int(c) for c in m.group(1)]
        return "".join(genstring[p - 1] for p in pos) if all(0 < p <= len(genstring) for p in pos) else m.group(0)
    return re.sub(r"<([1-9]+)>", chars, line)


def parse_gen(text, genstring="", detail="MAX"):
    """(instances, search paths, MAS files). Nested instances become a flat list with `parent` set.
    Mesh names with an unresolved token (parts chosen by the upgrade menu) are left out."""
    paths, mas, insts, stack, pending = [], [], [], [], None
    for raw in text.splitlines():
        line = expand_line(raw, genstring, detail)
        if line is None or not line.strip():
            continue
        m = re.match(r"\s*(SearchPath|MASFile|MaterialPath)\s*=\s*(.*)", line, re.I)
        if m:
            (mas if m.group(1).lower() == "masfile" else paths).append(m.group(2).strip().strip('"'))
            continue
        attrs = None                                 # attributes behind a MeshFile belong to it
        for t in _ATTR.finditer(line):
            tok = t.group(0)
            if tok == "{":
                stack.append(pending)
                pending = None
            elif tok == "}":
                if stack:
                    stack.pop()
            else:
                key, val = t.group(1), (t.group(2) or "").strip('"')
                low = key.lower()
                top = next((s for s in reversed(stack) if s is not None), None)
                if low == "instance":
                    pending = GenInstance(val, top)
                    insts.append(pending)
                    attrs = None
                elif low == "meshfile":
                    attrs = {}
                    if top is not None and val and "<" not in val:
                        top.meshes.append((val, attrs))
                elif low == "animfile":
                    attrs = None
                    if top is not None and "<" not in val:
                        top.anims.append(val)
                elif attrs is not None:
                    attrs[key] = val
                elif top is not None:
                    top.props.setdefault(key, val)
    return insts, paths, mas


def _number(v, default):
    try:
        return float(str(v).strip("() \t"))
    except ValueError:
        return default


def _attr(attrs, name, default=""):
    return next((v for k, v in attrs.items() if k.lower() == name.lower()), default)


def visible_at(attrs, dist=0.0):
    lo, hi = _number(_attr(attrs, "LODIn", 0), 0.0), _number(_attr(attrs, "LODOut", 1e9), 1e9)
    return lo <= dist < hi


def parts(insts, dist=0.0):
    """[(instance, mesh file, attributes, kind)], kind: car, cockpit (own view of the cockpit camera) or helper
    (collision and shadow meshes)."""
    out, seen = [], set()
    for ins in insts:
        up, inside = ins, False
        while up is not None:
            inside = inside or up.name.upper() == "COCKPIT"
            up = up.parent
        for fn, at in ins.meshes:
            helper = _attr(at, "Render").lower() == "false" or _attr(at, "AmbientObject").lower().startswith("(true")
            if not helper and not visible_at(at, dist):
                continue
            kind = "helper" if helper else "cockpit" if inside else "car"
            key = (kind, fn.lower(), "" if kind == "helper" else ins.name.upper())
            if key not in seen:
                seen.add(key)
                out.append((ins, fn, at, kind))
    return out


# ---------------------------------------------------------------------------
# files
# ---------------------------------------------------------------------------

def _norm(p):
    return p.replace("\\", "/").strip().strip("/")


def _ancestors(d, n=6):
    d, out = os.path.normpath(d), []
    for _ in range(n):
        out.append(d)
        if os.path.basename(d).lower() == "vehicles" or os.path.dirname(d) == d:
            break
        d = os.path.dirname(d)
    return out


def _ci(root, rel):
    """rel below root, names matched without regard to case; None if it does not exist."""
    cur = root
    for part in _norm(rel).split("/"):
        nxt = os.path.join(cur, part)
        if not os.path.exists(nxt):
            if not os.path.isdir(cur):
                return None
            nxt = next((os.path.join(cur, e) for e in os.listdir(cur) if e.lower() == part.lower()), None)
            if nxt is None:
                return None
        cur = nxt
    return cur


def find_file(rel, start):
    """A file named in a VEH: relative to the Vehicles folder, or just its name in one of the car's folders."""
    for d in _ancestors(start):
        for r in dict.fromkeys((rel, os.path.basename(_norm(rel)))):
            p = _ci(d, r)
            if p and os.path.isfile(p):
                return p
    return None


def search_dirs(paths, gen_dir, veh_dir):
    out = [veh_dir, gen_dir]
    for p in paths:
        base = veh_dir if re.search(r"<TEAMDIR>", p, re.I) else None
        rel = _norm(re.sub(r"<(VEHDIR|TEAMDIR)>", "", p, flags=re.I))
        for d in [base] if base else _ancestors(gen_dir):
            q = d if rel in ("", ".") and base else _ci(d, rel) if rel not in ("", ".") else None
            if q and os.path.isdir(q):
                out.append(q)
                break
    for d in (gen_dir, veh_dir):
        for e in os.listdir(d):
            if e.lower() in ("maps", "teams", "materials", "textures") and os.path.isdir(os.path.join(d, e)):
                out.append(os.path.join(d, e))
    return list(dict.fromkeys(os.path.normpath(d) for d in out))


# ---------------------------------------------------------------------------
# livery
# ---------------------------------------------------------------------------

class Livery:
    """Textures and material JSONs of one car. Has the interface of MaterialLibrary.

    Materials whose name starts with WC take their texture from the livery: WCCARBODY uses <livery>.dds, WCHELMET
    <livery>HELMET.dds, WCEXTRA0 <livery> + the VEH's Extra0. The body also has <livery>_region.dds and
    <livery>.json; what that JSON leaves open comes from the VEH's MaterialOverride and the car's own JSONs."""

    def __init__(self, veh, veh_dir, dirs, finder):
        self.veh, self.dir, self.finder = veh, veh_dir, finder
        name = os.path.basename(_norm(veh.get("defaultlivery", "")))
        self.prefix = os.path.splitext(name)[0] if name.lower().endswith((".dds", ".bmp", ".tga", ".png")) else name
        lib = RM.MaterialLibrary(dirs)
        # a team folder holds one JSON per livery, all with the same material name
        self.defs = {k: d for k, d in lib.defs.items() if not k.startswith("WC")
                     or os.path.splitext(os.path.basename(d["_path"]))[0].upper() == k}
        self.by_file = {os.path.splitext(os.path.basename(d["_path"]))[0].upper(): d for d in lib.defs.values()}
        for k, d in lib.defs.items():
            if os.path.splitext(os.path.basename(d["_path"]))[0].upper() == k:
                self.by_file[k] = d
        self.override = self.by_file.get(os.path.splitext(veh.get("materialoverride", ""))[0].upper())

    def __bool__(self):
        return True                     # also without any JSON: the livery still brings its textures

    def suffix(self, name):
        """Part of the livery file names that belongs to a material; None: no livery material."""
        m = re.match(r"WC([A-Z0-9]+)", (name or "").upper())
        if m is None:
            return None
        s = m.group(1)
        if s == "CARBODY":
            return ""
        x = re.match(r"EXTRA(\d)$", s)
        return self.veh.get("extra" + x.group(1)) or s if x else s

    def _team(self, name):
        s = self.suffix(name)
        return self.by_file.get((self.prefix + s).upper()) if s is not None and self.prefix else None

    def _base(self, name):
        """The car's own JSON of a material."""
        o = self.override
        if o is not None and str(o.get("name", "")).upper().split("_")[0] == (name or "").upper().split("_")[0]:
            return o
        return self.defs.get((name or "").upper())

    def get(self, name):
        return self._team(name) or self._base(name)

    def textures(self, gm):
        """{slot: texture} the JSON of this material does not name itself, and the texture of the livery."""
        out = {}
        mdef = self.get(gm.name)
        if mdef is None:
            return out
        shader = mdef.get("shader", "")
        have = {str(t.get("Name", "")).lower() for t in mdef.get("textures") or [] if t.get("Texture")}
        base = self._base(gm.name)
        if base is not None and base is not mdef:
            for t in base.get("textures") or []:
                if t.get("Texture") and not t.get("runtime") and not str(t.get("Name", ":")).startswith(":"):
                    out[t["Name"]] = t["Texture"]
        for s in SH.slots(shader):
            if 0 <= s.chan < len(gm.textures) and not s.runtime and s.key not in out:
                out[s.key] = gm.textures[s.chan]
        out = {k: v for k, v in out.items() if k.lower() not in have}
        main, region = self.livery_file(gm.name), None
        if main:
            first = next((s.key for s in SH.slots(shader) if s.chan == 0), None)
            if first is None:
                t = RM.albedo_entry(mdef)
                first = t.get("Name") if t else None
            if first:
                out[first] = os.path.basename(main)
            region = self.finder.find(self.prefix + (self.suffix(gm.name) or "") + "_region", (".dds", ".tga"))
        if region and SH.slot(shader, "region") is not None:
            out["region"] = os.path.basename(region)
        return out

    def livery_file(self, name):
        s = self.suffix(name)
        if s is None or not self.prefix:
            return None
        return self.finder.find(self.prefix + s, (".dds", ".tga", ".bmp", ".png"))

    def tag(self, mat, gm):
        """Remember on the material what its JSON does not say."""
        mat[CAR] = self.veh.get("description") or self.prefix or "car"
        mat["rf2_tex_dirs"] = "|".join(self.finder.dirs)
        tex = self.textures(gm)
        if tex:
            mat["rf2_livery"] = json.dumps(tex)
        if self.suffix(gm.name) is not None and self.prefix:
            team = self._team(gm.name)
            mat["rf2_json_target"] = team["_path"] if team else os.path.join(
                self.dir, self.prefix + self.suffix(gm.name) + ".json")


# ---------------------------------------------------------------------------
# placing
# ---------------------------------------------------------------------------

def straight_pose(rig, act):
    """Driver animations run through the whole steering lock: show the middle (wheel straight), not frame 1."""
    from . import rf2_anim
    a, b = act.frame_range
    mid = (a + b) / 2.0
    pose = {}
    for fc in rf2_anim.fcurves(act):
        pose.setdefault(fc.data_path, {})[fc.array_index] = fc.evaluate(mid)
    rig.animation_data.action = None
    for path, vals in pose.items():
        m = re.match(r'pose\.bones\["(.*)"\]\.(\w+)$', path)
        pb = rig.pose.bones.get(m.group(1)) if m else None
        if pb is not None:
            v = list(getattr(pb, m.group(2)))
            for i, x in vals.items():
                v[i] = x
            setattr(pb, m.group(2), v)


def ground_height(objs):
    """Lowest point of the car's visible meshes."""
    low = None
    for ob in objs:
        me = ob.data
        if ob.type != "MESH" or not len(me.vertices) or ob.get("gmt_bones"):
            continue
        z = min((ob.matrix_basis @ v.co).z for v in me.vertices)
        low = z if low is None else min(low, z)
    return low or 0.0


class at_origin:
    """While active, cars stand at the origin, so that their GMTs are written in the car's own space."""

    def __init__(self, scene):
        self.roots = [o for o in scene.objects if o.get(ROOT)]

    def __enter__(self):
        self.old = [o.matrix_world.copy() for o in self.roots]
        for o in self.roots:
            o.matrix_world.identity()
        if self.roots:
            bpy.context.view_layer.update()

    def __exit__(self, *_):
        for o, m in zip(self.roots, self.old):
            o.matrix_world = m
        if self.roots:
            bpy.context.view_layer.update()
        return False
