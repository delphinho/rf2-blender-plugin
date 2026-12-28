# SPDX-License-Identifier: GPL-3.0-or-later
"""Export of cars: GMTs, material JSONs, GEN, VEH and livery textures. GEN and VEH are patched in the original text:
only lines that have to change are touched, everything else stays byte for byte."""

import base64
import json
import os
import re
import shutil

import bpy
import numpy as np
from bpy.props import BoolProperty, EnumProperty, FloatProperty, PointerProperty, StringProperty
from bpy.types import Operator, Panel, PropertyGroup

from . import gmt_format as G
from . import rf2_anim, rf2_dds
from . import rf2_export as EX
from . import rf2_matjson as MJ
from . import rf2_vehicle as V

PARTS = "rf2_vehicle_parts"           # on the empty: [[instance, mesh file], ...] as imported
MESH = "rf2_gen_mesh"                 # on a part: its mesh file as named in the GEN
INST = "rf2_vehicle_instance"
_TEX = (".dds", ".tga", ".png", ".bmp", ".jpg")


# ---------------------------------------------------------------------------
# GEN text
# ---------------------------------------------------------------------------

class _Block:
    def __init__(self, name, parent):
        self.name, self.parent = name, parent
        self.open = self.close = -1           # position of the braces
        self.refs = []                        # [(start, end, name in the text, name the game uses)]


def scan(text, genstring="", detail="MAX"):
    """Instances of a GEN with the text positions of their MeshFile values, for all detail levels."""
    blocks, stack, pending, pos = [], [], None, 0
    for raw in text.splitlines(keepends=True):
        code = raw.split("//")[0]
        head = V._TAG.match(code)
        off = 0
        while head is not None:
            off += head.end()
            head = V._TAG.match(code[off:])
        if not re.match(r"\s*(SearchPath|MASFile|MaterialPath)\s*=", code[off:], re.I):
            for t in V._ATTR.finditer(code, off):
                tok = t.group(0)
                if tok == "{":
                    if pending is not None:
                        pending.open = pos + t.start()
                    stack.append(pending)
                    pending = None
                elif tok == "}":
                    if stack:
                        top = stack.pop()
                        if top is not None:
                            top.close = pos + t.start()
                elif t.group(2):
                    key, val = t.group(1).lower(), t.group(2)
                    top = next((s for s in reversed(stack) if s is not None), None)
                    if key == "instance":
                        pending = _Block(V.expand_line(val, genstring, detail) or val, top)
                        blocks.append(pending)
                    elif key == "meshfile" and top is not None:
                        top.refs.append((pos + t.start(2), pos + t.end(2), val.strip('"'),
                                         (V.expand_line(val, genstring, detail) or val).strip('"')))
        pos += len(raw)
    return [b for b in blocks if b.open >= 0 and b.close >= 0]


def _find(blocks, name):
    return next((b for b in blocks if b.name.lower() == (name or "").lower()), None)


def patch_gen(text, renames=(), removed=(), added=(), genstring="", detail="MAX"):
    """renames: [(instance, old file, new file)], removed: [(instance, file)],
    added: [(instance, file, attributes)] - an instance that does not exist is created inside the car.
    Returns (text, problems)."""
    blocks = scan(text, genstring, detail)
    nl = "\r\n" if "\r\n" in text else "\n"
    edits, problems, drop = [], [], set()

    def line(p):
        a = text.rfind("\n", 0, p) + 1
        e = text.find("\n", p)
        return a, len(text) if e < 0 else e + 1
    for inst, old, new in renames:
        hits = [r for b in blocks if b.name.lower() == inst.lower() for r in b.refs if r[3].lower() == old.lower()]
        for a, e, raw, _ in hits:
            edits.append((a, e, '"%s"' % new if text[a] == '"' else new))
        if not hits:
            problems.append("%s not found in instance %s" % (old, inst))
    for inst, fn in removed:
        for b in blocks:
            for a, e, raw, name in b.refs if b.name.lower() == inst.lower() else ():
                if name.lower() != fn.lower():
                    continue
                s = line(a)[0]
                if "{" in text[s:line(a)[1]].split("//")[0] or "}" in text[s:line(a)[1]].split("//")[0]:
                    problems.append("%s: its line also holds a brace, remove it by hand" % fn)
                elif s not in drop:
                    drop.add(s)
                    edits.append((s, s, "//"))
    fresh = {}
    for inst, fn, attrs in added:
        b = _find(blocks, inst)
        if b is None:
            fresh.setdefault(inst, []).append((fn, attrs))
            continue
        if b.refs:
            a, e = line(b.refs[-1][0])
            code = text[a:e]
            tag = V._TAG.match(code)
            indent = re.match(r"[ \t]*", code[tag.end():] if tag else code).group(0)
            indent = indent or ("  " if tag else "")
        else:
            e = line(b.close)[0]
            indent = re.match(r"[ \t]*", text[e:]).group(0) + "  "
        lead = "" if text[e - 1:e] == "\n" else nl
        edits.append((e, e, "%s%sMeshFile=%s %s%s" % (lead, indent, fn, attrs, nl)))
    if fresh:
        car = next((b for b in blocks if b.parent is None), None)
        if car is None:
            problems.append("no car instance found in the GEN")
        else:
            e = line(car.close)[0]
            out = ""
            for inst, meshes in fresh.items():
                out += nl + "  Instance=%s%s  {%s    Moveable=True%s" % (inst, nl, nl, nl)
                out += "".join("    MeshFile=%s %s%s" % (fn, attrs, nl) for fn, attrs in meshes) + "  }" + nl
            edits.append((e, e, out))
    for a, e, rep in sorted(edits, key=lambda x: (x[0], x[1]), reverse=True):
        text = text[:a] + rep + text[e:]
    return text, problems


# ---------------------------------------------------------------------------
# VEH text
# ---------------------------------------------------------------------------

def patch_veh(text, values):
    """Set entries of a VEH; quotes, comments and everything else stay as they are."""
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    for key, val in values.items():
        for i, l in enumerate(lines):
            m = re.match(r'(\s*%s\s*=\s*)("[^"]*"|[^\r\n/]*?)(\s*(?://[^\r\n]*)?[\r\n]*)$' % re.escape(key), l, re.I)
            if m:
                quoted = m.group(2).startswith('"')
                lines[i] = m.group(1) + ('"%s"' % val if quoted else str(val)) + m.group(3)
                break
        else:
            at = next((i for i, l in enumerate(lines) if re.match(r"\s*DefaultLivery\s*=", l, re.I)), -1) + 1
            lines.insert(at, '%s="%s"%s' % (key, val, nl))
    return "".join(lines)


# ---------------------------------------------------------------------------
# the car in Blender
# ---------------------------------------------------------------------------

def root_of(ob):
    while ob is not None:
        if ob.get(V.ROOT):
            return ob
        ob = ob.parent
    return None


def car_of(context):
    """The car of the active object, or the only car of the scene."""
    r = root_of(context.object)
    if r is None:
        rs = [o for o in context.scene.objects if o.get(V.ROOT)]
        r = rs[0] if len(rs) == 1 else None
    return r


def meshes_of(root):
    return [o for o in root.children_recursive if o.type == "MESH" and not o.get("rf2_helper")]


def remember(root, gen, veh, genstring, detail, dirs, parts):
    """Keep what the export needs on the empty (the texts byte for byte)."""
    for key, path in (("gen", gen), ("veh", veh)):
        if path:
            with open(path, "rb") as fh:
                root["rf2_%s_raw" % key] = base64.b64encode(fh.read()).decode("ascii")
            root["rf2_%s_path" % key] = os.path.abspath(path)
    root["rf2_genstring"], root["rf2_detail"] = genstring, detail
    root["rf2_dirs"], root[PARTS] = "|".join(dirs), json.dumps(parts)


def _text(root, key):
    raw = root.get("rf2_%s_raw" % key)
    return base64.b64decode(raw).decode("latin-1") if raw else None


class Part:
    def __init__(self, ob):
        self.ob = ob
        self.old = ob.get(MESH)                 # None: new
        self.inst = ob.get(INST) or ""
        self.file = self.old or ""
        self.anchor = None


def plan(root, renames=True):
    """(parts, renames, removed) of a car; the file name of every part is settled."""
    text, notes = _text(root, "gen") or "", []
    blocks = scan(text, root.get("rf2_genstring", ""), root.get("rf2_detail", "MAX"))
    parts = [Part(o) for o in meshes_of(root)]
    groups = {}
    for p in parts:
        if p.old:
            groups.setdefault((p.inst.lower(), p.old.lower()), []).append(p)
    for ps in groups.values():                  # copies keep the properties: only one is the original
        ps.sort(key=lambda p: (p.ob.name != p.ob.get("rf2_import_name", ""), p.ob.name))
        for p in ps[1:]:
            p.old, p.file = None, ""
    used = {r[3].lower() for b in blocks for r in b.refs} | {r[2].lower() for b in blocks for r in b.refs}
    used |= {p.file.lower() for p in parts if p.file}
    for d in str(root.get("rf2_dirs", "")).split("|"):
        if os.path.isdir(d):
            used |= {f.lower() for f in os.listdir(d) if f.lower().endswith(".gmt")}

    def free(name):
        base = EX.rf2_safe_name(name)
        n, k = base + ".gmt", 1
        while n.lower() in used:
            n, k = "%s_%d.gmt" % (base, k), k + 1
        used.add(n.lower())
        return n
    changed, by_old = [], {}
    for p in parts:
        ob = p.ob
        if p.old is None:
            st = ob.rf2_part
            p.inst = st.instance.strip() or p.inst or EX.rf2_safe_name(ob.name)
            p.file = free(ob.name)
            continue
        if renames and EX._base_name(ob.name).lower() != EX._base_name(ob.get("rf2_import_name", ob.name)).lower():
            raw = [r for b in blocks if b.name.lower() == p.inst.lower() for r in b.refs if r[3].lower() == p.old.lower()]
            if any("<" in r[2] for r in raw):
                notes.append("%s keeps its file name: the GEN builds it from the GenString" % ob.name)
                continue
            if p.old.lower() in by_old:         # the same file in two instances stays one file
                p.file = by_old[p.old.lower()]
            else:
                p.file = by_old[p.old.lower()] = free(ob.name)
            changed.append((p.inst, p.old, p.file))
    have = {(p.inst.lower(), p.old.lower()) for p in parts if p.old}
    removed = [(i, f) for i, f in json.loads(root.get(PARTS, "[]")) if (i.lower(), f.lower()) not in have]
    first = {}
    for p in parts:
        if p.old:
            first.setdefault(p.inst.lower(), p)
    for p in parts:                             # a new part in an existing instance shares its pivot
        if p.old is None and p.inst.lower() in first:
            p.anchor = first[p.inst.lower()].ob
    return parts, changed, removed, notes


def part_attributes(ob):
    st = ob.rf2_part
    return "CollTarget=False HATTarget=False ShadowCaster=%s LODIn=(%g) LODOut=(%g) Reflect=%s" % (
        "(True, Solid)" if st.shadow else "False", st.lod_in, st.lod_out, "True" if st.reflect else "False")


# ---------------------------------------------------------------------------
# operators
# ---------------------------------------------------------------------------

def _pixels(img):
    """Image as uint8 RGBA, first row = top."""
    w, h = img.size
    a = np.empty(w * h * 4, np.float32)
    img.pixels.foreach_get(a)
    return np.round(np.clip(a.reshape(h, w, 4)[::-1], 0, 1) * 255).astype(np.uint8)


def _write_dds(img, path):
    w, h = img.size
    if w != h or w & (w - 1):
        raise ValueError("%s is %d x %d: a livery must be square with a side of 1024, 2048, 4096 ..." % (img.name, w, h))
    rf2_dds.write(path, _pixels(img))


class EXPORT_OT_rf2_vehicle(Operator):
    """Export the car of the active object: GMTs, material JSONs, GEN and, for a new livery, VEH and textures"""
    bl_idname = "export_scene.rf2_vehicle"
    bl_label = "Export rFactor 2 Vehicle"
    bl_options = {"PRESET"}

    directory: StringProperty(subtype="DIR_PATH")
    filter_folder: BoolProperty(default=True, options={"HIDDEN"})
    target: EnumProperty(
        name="Write To", default="FOLDER",
        items=(("FOLDER", "Chosen Folder", "Write into the folder chosen in the file browser, with the car's own "
                                           "subfolders. The originals stay untouched"),
               ("ORIGINAL", "Original Files", "Overwrite the files the car was imported from")))
    export_gmt: BoolProperty(name="GMT Meshes", default=True)
    export_json: BoolProperty(name="Material JSONs", default=True)
    export_gen: BoolProperty(name="GEN File", default=True,
                             description="Enter new, renamed and removed parts. The rest of the file stays as it is")
    export_veh: BoolProperty(name="VEH File", default=True,
                             description="Only written into a chosen folder, or for a new livery")
    export_textures: BoolProperty(
        name="Painted Livery", default=True,
        description="Write livery textures that were painted in Blender and not saved yet as DDS")
    only_modified: BoolProperty(name="Only Modified", default=True,
                                description="Only GMTs of changed, renamed and new parts, only edited JSONs")
    apply_renames: BoolProperty(name="Renamed Objects → GMT Names", default=True)
    remove_deleted: BoolProperty(
        name="Remove Deleted Parts", default=False,
        description="Comment out the MeshFile lines of imported parts that no longer exist in Blender. Their versions "
                    "for greater distances have lines of their own and stay")
    apply_modifiers: BoolProperty(name="Apply Modifiers", default=True)
    backup: BoolProperty(name="Backup (.bak)", default=True)
    new_livery: BoolProperty(name="As New Livery", default=False,
                             description="Write a new VEH with its own textures and JSON next to the old one")
    livery: StringProperty(name="File Name", description="Name of the new VEH, without ending")
    number: StringProperty(name="Number", description="Empty = as before")
    driver: StringProperty(name="Driver", description="Empty = as before")
    team: StringProperty(name="Team", description="Empty = as before")
    description: StringProperty(name="Description", description="Name in the car list. Empty = as before")

    @classmethod
    def poll(cls, context):
        return car_of(context) is not None

    def invoke(self, context, event):
        root = car_of(context)
        src = root.get("rf2_gen_path", "")
        if src:
            self.directory = os.path.dirname(src) + os.sep
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def draw(self, context):
        l, root = self.layout, car_of(context)
        l.label(text="Car: " + root.name, icon="AUTO")
        l.prop(self, "target")
        col = l.column(heading="Export")
        for p in ("export_gmt", "export_json", "export_gen", "export_veh", "export_textures"):
            col.prop(self, p)
        for p in ("only_modified", "apply_renames", "remove_deleted", "apply_modifiers", "backup"):
            l.prop(self, p)
        box = l.box()
        box.enabled = bool(root.get("rf2_veh_raw"))
        box.prop(self, "new_livery")
        if self.new_livery:
            for p in ("livery", "number", "driver", "team", "description"):
                box.prop(self, p)

    # -- files --
    def _path(self, original):
        """Where a file that belongs at `original` is written."""
        if self.target == "ORIGINAL":
            return original
        rel = os.path.basename(original)
        try:
            r = os.path.relpath(original, self.base)
            if not r.startswith(".."):
                rel = r
        except ValueError:
            pass
        return os.path.join(self.folder, rel)

    def _prepare(self, original):
        path = self._path(original)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if self.backup and os.path.isfile(path):
            shutil.copy2(path, path + ".bak")
        return path

    def _put(self, original, data):
        with open(self._prepare(original), "wb") as fh:
            fh.write(data)

    def execute(self, context):
        root = car_of(context)
        self.base = os.path.dirname(root.get("rf2_gen_path", "")) if root else ""
        self.folder = bpy.path.abspath(self.directory) if self.directory else ""
        if root is None or not root.get("rf2_gen_raw"):
            self.report({"ERROR"}, "Select a part of a car that was imported from its VEH or GEN file")
            return {"CANCELLED"}
        if self.target == "FOLDER" and not os.path.isdir(self.folder):
            self.report({"ERROR"}, "Choose a valid output folder")
            return {"CANCELLED"}
        name = self.livery.strip()
        if self.new_livery:
            if not root.get("rf2_veh_raw"):
                self.report({"ERROR"}, "A new livery needs a car that was imported from a VEH file")
                return {"CANCELLED"}
            if not name or re.search(r'[\\/:*?"<>|]', name):
                self.report({"ERROR"}, "Enter a file name for the new livery")
                return {"CANCELLED"}
            if os.path.exists(self._path(os.path.join(os.path.dirname(root["rf2_veh_path"]), name + ".veh"))):
                self.report({"ERROR"}, "%s.veh already exists" % name)
                return {"CANCELLED"}
        self.done, self.problems = [], []
        with V.at_origin(context.scene), rf2_anim.rest_pose(context):
            parts, renames, removed, notes = plan(root, self.apply_renames)
            self.problems += notes
            self._meshes(context, root, parts)
            self._gen(root, parts, renames, removed)
        self._livery(context, root, parts, name if self.new_livery else "")
        for p in self.problems[:12]:
            self.report({"WARNING"}, p)
        self.report({"INFO"}, "%s exported: %s" % (root.name, ", ".join(self.done) or "nothing changed"))
        return {"FINISHED"}

    # -- GMT and GEN --
    def _meshes(self, context, root, parts):
        if not self.export_gmt:
            return
        dg = context.evaluated_depsgraph_get()
        dirs = [os.path.dirname(p.ob["gmt_source"]) for p in parts if p.old and p.ob.get("gmt_source")]
        home = max(set(dirs), key=dirs.count) if dirs else self.base
        n, written = 0, set()
        for p in parts:
            ob = p.ob
            fp = EX.fingerprint(ob, dg, self.apply_modifiers)
            changed = p.old is None or p.file != p.old or ob.get("gmt_hash") != fp or bool(ob.get("rf2_gmt_dirty"))
            if (self.only_modified and not changed) or p.file.lower() in written:
                continue
            written.add(p.file.lower())
            src = ob.get("gmt_source", "") if p.old else ""
            original = os.path.join(os.path.dirname(src) if src else home, p.file)
            if src and p.file.lower() == os.path.basename(src).lower():
                original = src                                   # keep upper and lower case of the file
            before = ob.get("scn_Moveable")
            ob["scn_Moveable"] = "True"                          # car parts are always relative to their pivot
            try:
                EX.export_object(ob, self._prepare(original), dg, self.apply_modifiers,
                                 name=os.path.splitext(p.file)[0], anchor=p.anchor,
                                 lod=ob.rf2_part.lod_out if p.old is None else None)
            except (G.GMTError, OSError, ValueError) as ex:
                self.problems.append("%s: %s" % (ob.name, ex))
                continue
            finally:
                if before is None:
                    del ob["scn_Moveable"]
            n += 1
            if self.target == "ORIGINAL":
                ob["gmt_hash"], ob["gmt_source"], ob["gmt_file"] = fp, original, p.file
                ob["gmt_name"] = os.path.splitext(p.file)[0]
                ob["scn_Moveable"] = "True"
                if "rf2_gmt_dirty" in ob:
                    del ob["rf2_gmt_dirty"]
        if n:
            self.done.append("%d GMT" % n)

    def _gen(self, root, parts, renames, removed):
        if not self.export_gen:
            if any(p.old is None for p in parts) or renames:
                self.problems.append("The GEN was not written: new and renamed parts are missing in it")
            return
        old = _text(root, "gen")
        added = [(p.inst, p.file, part_attributes(p.ob)) for p in parts if p.old is None]
        text, problems = patch_gen(old, renames, removed if self.remove_deleted else (), added,
                                   root.get("rf2_genstring", ""), root.get("rf2_detail", "MAX"))
        self.problems += problems
        if removed and not self.remove_deleted:
            self.problems.append("%d deleted part(s) are still in the GEN (option Remove Deleted Parts)" % len(removed))
        if text != old or self.target == "FOLDER":
            self._put(root["rf2_gen_path"], text.encode("latin-1", "replace"))
            self.done.append("GEN (%d new, %d renamed, %d removed)" % (
                len(added), len(renames), len(removed) if self.remove_deleted else 0) if text != old else "GEN (unchanged)")
        if self.target == "ORIGINAL" and self.export_gmt:
            root["rf2_gen_raw"] = base64.b64encode(text.encode("latin-1", "replace")).decode("ascii")
            for p in parts:
                p.ob[MESH], p.ob[INST], p.ob[V.CAR] = p.file, p.inst, root.name
                p.ob["rf2_import_name"] = p.ob.name
            kept = [] if self.remove_deleted else [list(r) for r in removed]
            root[PARTS] = json.dumps([[p.inst, p.file] for p in parts] + kept)

    # -- livery --
    def _livery(self, context, root, parts, new):
        mats = {s.material for p in parts for s in p.ob.material_slots if s.material is not None}
        veh_path = root.get("rf2_veh_path", "")
        veh = _text(root, "veh")
        here = os.path.dirname(veh_path)
        name = os.path.basename(V._norm(V.parse_veh(veh or "").get("defaultlivery", "")))
        old = os.path.splitext(name)[0] if name.lower().endswith(_TEX) else name

        def renamed(fn):
            """File name of the new livery for a file of the old one."""
            return new + fn[len(old):] if new and old and fn.lower().startswith(old.lower()) else fn
        painted = self._painted(mats, old) if self.export_textures or new else {}
        if new and old:
            files = [f for d in dict.fromkeys(str(root.get("rf2_dirs", "")).split("|")) if os.path.isdir(d)
                     for f in (os.path.join(d, x) for x in os.listdir(d)) if self._of_livery(f, old)]
            n = 0
            for f in files:
                if os.path.basename(f).lower() in painted:
                    continue
                shutil.copy2(f, self._prepare(os.path.join(here, renamed(os.path.basename(f)))))
                n += 1
            self.done.append("%d textures" % (n + len(painted)))
        for key, (img, path) in painted.items():
            fn = os.path.splitext(renamed(os.path.basename(path)))[0] + ".dds"
            try:
                _write_dds(img, self._prepare(os.path.join(here if new else os.path.dirname(path), fn)))
            except (OSError, ValueError) as ex:
                self.problems.append(str(ex))
                continue
            if not new:
                self.done.append(fn)
                if self.target == "ORIGINAL" and path.lower().endswith(".dds"):
                    img.reload()                 # saved: it no longer counts as painted
        if self.export_json:
            n = 0
            for m in sorted((m for m in mats if MJ.has_json(m)), key=lambda m: m.name):
                path = MJ.material_json_path(m, context.scene)
                if not path:
                    self.problems.append("%s: no folder known for its JSON" % m.name)
                    continue
                own = bool(m.get("rf2_json_target")) and bool(new)
                changed = MJ.is_modified(m) or not m.get("rf2_json_hash")
                if own and (changed or os.path.isfile(path)):
                    d = MJ.get_json(m)
                    for t in d.get("textures") or []:
                        t["Texture"] = renamed(str(t.get("Texture") or "")) if t.get("Texture") else t.get("Texture")
                    self._put(os.path.join(here, renamed(os.path.basename(path))), MJ.F.dumps(d).encode("utf-8"))
                elif changed or not self.only_modified and self.target == "FOLDER" and not own:
                    self._put(path, MJ.json_text_for_export(m, MJ.material_rf2_name(m)).encode("utf-8"))
                    if self.target == "ORIGINAL":
                        MJ.mark_saved(m, path)
                else:
                    continue
                n += 1
            if n:
                self.done.append("%d JSON" % n)
        if veh is None or not self.export_veh:
            return
        if new:
            ending = os.path.splitext(name)[1] if name != old else ""
            vals = {"DefaultLivery": new + ending}
            for key, v in (("Number", self.number), ("Driver", self.driver), ("Team", self.team),
                           ("Description", self.description)):
                if v.strip():
                    vals[key] = v.strip().replace('"', "'")
            self._put(os.path.join(here, new + ".veh"), patch_veh(veh, vals).encode("latin-1", "replace"))
            self.done.append(new + ".veh")
        elif self.target == "FOLDER":
            self._put(veh_path, veh.encode("latin-1"))
            self.done.append("VEH (unchanged)")

    @staticmethod
    def _of_livery(path, old):
        """A texture of this livery: car_05.dds, car_05HELMET.dds, car_05_region.dds, but not car_051.dds or the
        files of car_05b.veh."""
        stem, ext = os.path.splitext(os.path.basename(path))
        if ext.lower() not in _TEX or not stem.lower().startswith(old.lower()):
            return False
        rest = stem[len(old):]
        if rest[:1].isdigit():
            return False
        d = os.listdir(os.path.dirname(path))
        others = [os.path.splitext(f)[0].lower() for f in d if f.lower().endswith(".veh")]
        return not any(len(o) > len(old) and o.startswith(old.lower()) and stem.lower().startswith(o) for o in others)

    @staticmethod
    def _painted(mats, old):
        """{file name: (image, path)} of livery textures with unsaved changes."""
        out = {}
        for m in mats:
            for n in m.node_tree.nodes if m.node_tree else ():
                img = n.image if n.type == "TEX_IMAGE" else None
                if img is None or not img.is_dirty or not img.has_data or img.get("gmt_missing"):
                    continue
                path = bpy.path.abspath(img.filepath)
                if old and os.path.basename(path).lower().startswith(old.lower()):
                    out[os.path.basename(path).lower()] = (img, path)
        return out


class RF2_OT_vehicle_add(Operator):
    """Make the selected meshes parts of the car. They stay where they are"""
    bl_idname = "rf2.vehicle_add"
    bl_label = "Add Selected to Car"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return any(o.type == "MESH" and root_of(o) is None for o in context.selected_objects)

    def execute(self, context):
        root = car_of(context) or next((root_of(o) for o in context.selected_objects if root_of(o)), None)
        if root is None:
            self.report({"ERROR"}, "Several cars in the scene: also select a part of the car it belongs to")
            return {"CANCELLED"}
        n = 0
        for o in context.selected_objects:
            if o.type == "MESH" and root_of(o) is None:
                w = o.matrix_world.copy()
                o.parent = root
                o.matrix_parent_inverse.identity()
                o.matrix_world = w
                o[V.CAR] = root.name
                n += 1
        self.report({"INFO"}, "%d part(s) added to %s" % (n, root.name))
        return {"FINISHED"}


_items = []


def _instances(self, context):
    root = car_of(context) if context else None
    _items.clear()
    names = []
    if root is not None:
        for b in scan(_text(root, "gen") or "", root.get("rf2_genstring", ""), root.get("rf2_detail", "MAX")):
            if b.name not in names:
                names.append(b.name)
    _items.extend((n, n, "") for n in names)
    return _items or [("NONE", "No car", "")]


class RF2_OT_vehicle_instance(Operator):
    """Choose the group of the car this new part belongs to. Parts of LFTIRE turn with the wheel, for example"""
    bl_idname = "rf2.vehicle_instance"
    bl_label = "Choose Instance"
    bl_options = {"REGISTER", "UNDO"}
    bl_property = "instance"
    instance: EnumProperty(name="Instance", items=_instances)

    def invoke(self, context, event):
        context.window_manager.invoke_search_popup(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        context.object.rf2_part.instance = self.instance
        return {"FINISHED"}


class RF2VehiclePart(PropertyGroup):
    instance: StringProperty(name="Instance", description="Instance in the GEN this new part belongs to. Empty: the part "
                                                          "gets an instance of its own that is fixed to the car")
    lod_in: FloatProperty(name="LOD In", default=0.0, min=0.0)
    lod_out: FloatProperty(name="LOD Out", default=250.0, min=1.0, description="Distance up to which the part is drawn")
    shadow: BoolProperty(name="Casts Shadow", default=True)
    reflect: BoolProperty(name="In Reflections", default=True)


class VIEW3D_PT_rf2_vehicle(Panel):
    bl_label = "rF2 Vehicle"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "rFactor 2"
    bl_order = 5

    @classmethod
    def poll(cls, context):
        return any(o.get(V.ROOT) for o in context.scene.objects)

    def draw(self, context):
        l, root, ob = self.layout, car_of(context), context.object
        l.label(text=root.name if root else "Select a part of a car", icon="AUTO")
        l.operator(RF2_OT_vehicle_add.bl_idname, icon="ADD")
        if ob is not None and ob.type == "MESH" and root_of(ob) is not None:
            box = l.box()
            if ob.get(MESH) and ob.name == ob.get("rf2_import_name"):
                box.label(text=ob[MESH], translate=False)
                box.label(text="Instance: %s" % ob.get(INST, "?"), translate=False)
            else:
                st = ob.rf2_part
                box.label(text="New part: " + ob.name if not ob.get(MESH) else ob.name, translate=False)
                row = box.row(align=True)
                row.prop(st, "instance")
                row.operator(RF2_OT_vehicle_instance.bl_idname, text="", icon="DOWNARROW_HLT")
                row = box.row(align=True)
                row.prop(st, "lod_in")
                row.prop(st, "lod_out")
                row = box.row()
                row.prop(st, "shadow")
                row.prop(st, "reflect")
        l.operator(EXPORT_OT_rf2_vehicle.bl_idname, icon="EXPORT")


props = (RF2VehiclePart,)
classes = (EXPORT_OT_rf2_vehicle, RF2_OT_vehicle_add, RF2_OT_vehicle_instance, VIEW3D_PT_rf2_vehicle)
