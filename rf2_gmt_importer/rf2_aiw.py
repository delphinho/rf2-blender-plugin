# SPDX-License-Identifier: GPL-3.0-or-later
"""AIW files (AI waypoints): show waypoints, driving paths and corridors as editable lines and write changes back.

The text of the file is kept; only values that were edited are replaced. Conventions, checked against real files:
- positions are world coordinates (x, y up, z); wp_perp points to the right of the driving direction
- wp_pathinfo2=(path, lateral, ?, speed): lateral offset along wp_perp, right positive; paths: FASTEST, LEFT, RIGHT
- wp_width=(road left, road right, far left, far right), wp_dwidth=(collision left/right, cut left/right);
  far and collision are the same value; the cut values are added to the road width (negative = inside the road)
- wp_oriantation=(path, pitch, yaw, roll) of the path from the neighbours: yaw = atan2(-dx, -dz), pitch = asin(dy)
- WP_PTRS=(previous, next, branch waypoint, path); wp_bitfields 1 = not part of a path (pit boxes)
"""

import os
import re

import bpy
import numpy as np
from bpy.props import BoolProperty, EnumProperty, FloatProperty, StringProperty
from bpy.types import Operator, Panel
from bpy_extras.io_utils import ExportHelper, ImportHelper

from . import rf2_lines as LN

TOL = 1e-3
PATHS = ("FASTEST", "LEFT", "RIGHT")


class AIW:
    KEYS = ("wp_pos", "wp_perp", "wp_normal", "wp_width", "wp_dwidth", "wp_score", "wp_branchid", "wp_bitfields",
            "wp_ptrs")

    def __init__(self, text):
        self.lines = text.split("\n")
        self.where = {}                    # (key, waypoint[, path]) -> line number
        vals = {}
        wp, self.header = -1, {}
        rx = re.compile(r"^\s*(\w+)\s*=\s*\(?([^)/]*)")
        for i, line in enumerate(self.lines):
            m = rx.match(line)
            if not m:
                continue
            key = m.group(1).lower()
            if key == "wp_pos":
                wp += 1
            if wp < 0:
                self.header[key] = i
                continue
            v = m.group(2)
            if key in ("wp_pathinfo2", "wp_oriantation"):
                k = (key, wp, int(float(v.split(",")[0])))
            else:
                k = (key, wp)
            self.where[k] = i
            if key in self.KEYS or len(k) == 3:
                vals[k] = [float(x) for x in v.split(",")]
        self.n = n = wp + 1
        if n < 2:
            raise ValueError("no waypoints found")

        def arr(key, w, default=0.0):
            a = np.full((n, w), default, np.float64)
            for i in range(n):
                v = vals.get((key, i))
                if v:
                    a[i, :min(w, len(v))] = v[:w]
            return a
        self.pos, self.perp, self.normal = arr("wp_pos", 3), arr("wp_perp", 3), arr("wp_normal", 3)
        w, d = arr("wp_width", 4), arr("wp_dwidth", 4)
        self.road, self.far, self.collision, self.cut = w[:, :2], w[:, 2:], d[:, :2], d[:, 2:]
        self.score = arr("wp_score", 2)
        self.branch = arr("wp_branchid", 1)[:, 0].astype(int)
        self.offpath = (arr("wp_bitfields", 1)[:, 0].astype(int) & 1) == 1
        self.ptrs = arr("wp_ptrs", 4, -1).astype(int)
        self.lat, self.speed = np.zeros((n, 3)), np.full((n, 3), -1.0)
        self.ori = np.zeros((n, 3, 3))
        for i in range(n):
            for p in range(3):
                v = vals.get(("wp_pathinfo2", i, p))
                if v and len(v) >= 2:
                    self.lat[i, p] = v[1]
                    self.speed[i, p] = v[3] if len(v) > 3 else -1.0
                v = vals.get(("wp_oriantation", i, p))
                if v and len(v) >= 4:
                    self.ori[i, p] = v[1:4]

    # -- text -------------------------------------------------------------------------------------------------
    def text(self):
        return "\n".join(self.lines)

    def put(self, key, index, value, digits):
        """Replace one number of a line, everything else stays as it is."""
        i = self.where.get(key) if isinstance(key, tuple) else self.header.get(key)
        if i is None:
            return
        line = self.lines[i]
        if "(" in line:
            a = line.index("(") + 1
            b = line.index(")", a)
        else:
            a = line.index("=") + 1
            b = len(line)
        parts = line[a:b].split(",")
        if index < len(parts):
            parts[index] = "%.*f" % (digits, value)
            self.lines[i] = line[:a] + ",".join(parts) + line[b:]

    # -- geometry ---------------------------------------------------------------------------------------------
    def neighbours(self):
        i = np.arange(self.n)
        p, x = self.ptrs[:, 0], self.ptrs[:, 1]
        return (np.where((p >= 0) & (p < self.n), p, i), np.where((x >= 0) & (x < self.n), x, i))

    def main(self):
        """Indices of the main path in driving order, starting at the start/finish line."""
        m = np.nonzero((self.branch == 0) & ~self.offpath)[0]
        if not len(m):
            return m
        nxt = self.neighbours()[1]
        order, seen, i = [], set(), int(m[np.argmin(self.score[m, 1])])
        while i not in seen and self.branch[i] == 0:
            seen.add(i)
            order.append(i)
            i = int(nxt[i])
        return np.array(order)

    def line(self, key):
        """World points of a line: waypoint indices and rF2 coordinates."""
        ids = np.nonzero(~self.offpath)[0]
        if key == "waypoints":
            return np.arange(self.n), self.pos.copy()
        if key.startswith("path"):
            p = int(key[4])
            return ids, self.pos[ids] + self.perp[ids] * self.lat[ids, p:p + 1]
        name, side = key.split("_")
        j = 0 if side == "l" else 1
        w = {"road": self.road, "cut": self.road + self.cut, "collision": self.collision}[name][ids, j:j + 1]
        return ids, self.pos[ids] + self.perp[ids] * w * (-1 if j == 0 else 1)

    def recorded(self, path):
        m = (self.branch == 0) & ~self.offpath
        return bool(np.any(np.abs(self.lat[m, path]) > 1e-4) or np.any(self.speed[m, path] > 0))

    # -- edits ------------------------------------------------------------------------------------------------
    def set_width(self, name, ids, side, value):
        """name road / cut / collision; the cut value counts from the road edge as in the file."""
        for i, v in zip(ids, value):
            if name == "road":
                self.road[i, side] = v = max(0.0, v)
                self.put(("wp_width", i), side, v, 3)
            elif name == "cut":
                self.cut[i, side] = v
                self.put(("wp_dwidth", i), 2 + side, v, 3)
            else:
                self.collision[i, side] = self.far[i, side] = v = max(0.0, v)
                self.put(("wp_dwidth", i), side, v, 3)
                self.put(("wp_width", i), 2 + side, v, 3)

    def set_lateral(self, path, ids, value):
        for i, v in zip(ids, value):
            self.lat[i, path] = v
            self.put(("wp_pathinfo2", i, path), 1, v, 4)
        self._orient(ids, (path,))

    def _around(self, ids):
        p, x = self.neighbours()
        m = np.zeros(self.n, bool)
        m[ids] = True
        return np.nonzero(m | m[p] | m[x])[0]

    def _orient(self, ids, paths=(0, 1, 2)):
        """Heading and pitch of the paths around changed waypoints; roll stays."""
        p, x = self.neighbours()
        for q in paths:
            pts = self.pos + self.perp * self.lat[:, q:q + 1]
            for i in self._around(ids):
                d = pts[x[i]] - pts[p[i]]
                ln = np.linalg.norm(d)
                if ln < 1e-6 or self.offpath[i]:
                    continue
                d /= ln
                self.ori[i, q, 0], self.ori[i, q, 1] = np.arcsin(d[1]), np.arctan2(-d[0], -d[2])
                self.put(("wp_oriantation", i, q), 1, self.ori[i, q, 0], 4)
                self.put(("wp_oriantation", i, q), 2, self.ori[i, q, 1], 4)

    def move(self, ids, new):
        """Move waypoints: position, perpendicular, headings, lap distances."""
        old = self.pos.copy()
        main = self.main()
        for i, v in zip(ids, new):
            self.pos[i] = v
            for k in range(3):
                self.put(("wp_pos", i), k, v[k], 4)
        p, x = self.neighbours()
        for i in self._around(ids):
            t = self.pos[x[i]] - self.pos[p[i]]
            c = np.cross(self.normal[i], t)
            ln = np.linalg.norm(c)
            if ln > 1e-6 and not self.offpath[i]:
                self.perp[i] = c / ln
                for k in range(3):
                    self.put(("wp_perp", i), k, self.perp[i, k], 4)
        self._orient(ids)
        # lap distance along the main path
        if len(main) > 2 and np.isin(main, ids).any():
            step = lambda a: np.linalg.norm(a[np.roll(main, -1)] - a[main], axis=1)
            diff = step(self.pos) - step(old)
            delta = np.r_[0.0, np.cumsum(diff)[:-1]]
            if np.abs(np.cumsum(diff)).max() > 5e-4:
                was = self.score[main, 1].copy()
                sect = self.score[main, 0].copy()
                rest = np.nonzero(self.branch != 0)[0]
                self.score[main, 1] += delta
                self.score[rest, 1] += np.interp(self.score[rest, 1], was, delta)
                for i in np.r_[main, rest]:
                    self.put(("wp_score", i), 1, self.score[i, 1], 3)
                self._header_add("lap_length", diff.sum())
                for s in (1, 2):
                    first = np.nonzero((sect == s) & (np.roll(sect, 1) != s))[0]
                    if len(first):
                        self._header_add("sector_%d_length" % s, delta[first[0]])

    def _header_add(self, key, value):
        i = self.header.get(key)
        if i is not None and abs(value) > 5e-7:
            m = re.search(r"=\s*\(?\s*(-?[\d.]+)", self.lines[i])
            if m:
                self.put(key, 0, float(m.group(1)) + value, 6)


# ---------------------------------------------------------------------------
# Blender side
# ---------------------------------------------------------------------------

LINES = (            # key, name, colour, shown after import
    ("waypoints", "Waypoints", (0.9, 0.9, 0.9), True),
    ("path0", "Path Fast", (0.05, 0.8, 0.1), True),
    ("path1", "Path Left", (0.1, 0.35, 1.0), True),
    ("path2", "Path Right", (1.0, 0.45, 0.0), True),
    ("road_l", "Road Width Left", (1.0, 0.9, 0.1), True),
    ("road_r", "Road Width Right", (1.0, 0.9, 0.1), True),
    ("cut_l", "Cut Corridor Left", (1.0, 0.03, 0.03), False),
    ("cut_r", "Cut Corridor Right", (1.0, 0.03, 0.03), False),
    ("collision_l", "Collision Left", (0.6, 0.1, 0.9), False),
    ("collision_r", "Collision Right", (0.6, 0.1, 0.9), False),
)
LIFT = {"waypoints": 0.05, "path0": 0.12, "path1": 0.10, "path2": 0.08, "road": 0.10, "cut": 0.16, "collision": 0.05}


def collection():
    return next((c for c in bpy.data.collections if c.get("rf2_aiw_text")), None)


def load(coll=None):
    coll = coll or collection()
    t = bpy.data.texts.get(coll["rf2_aiw_text"]) if coll else None
    return AIW(t.as_string()) if t else None


def line_objects(coll):
    return {ob["rf2_aiw_line"]: ob for ob in coll.objects if ob.get("rf2_aiw_line")}


def _edges(a, ids):
    """Pairs of neighbouring waypoints that are both part of the line."""
    pos = np.full(a.n, -1)
    pos[ids] = np.arange(len(ids))
    prv, nxt = a.neighbours()
    out = set()
    for i in ids:
        for j in (nxt[i], prv[i]):
            u, v = pos[i], pos[j]
            if u >= 0 and v >= 0 and u != v:
                out.add((min(u, v), max(u, v)))
    return sorted(out)


def build(context, path):
    text, crlf = LN.read_file(path)
    a = AIW(text)
    old = collection()
    if old is not None:
        t = bpy.data.texts.get(old["rf2_aiw_text"])
        LN.remove_collection(old)
        if t is not None:
            bpy.data.texts.remove(t)
    coll = bpy.data.collections.new("AIW " + os.path.splitext(os.path.basename(path))[0])
    context.scene.collection.children.link(coll)
    coll["rf2_aiw_text"] = LN.store_text("rf2_" + os.path.basename(path), text).name
    coll["rf2_aiw_path"], coll["rf2_aiw_crlf"] = os.path.abspath(path), crlf
    st = context.scene.rf2_track_tools
    for key, name, color, show in LINES:
        ids, pts = a.line(key)
        ob = LN.mesh_object("AIW " + name, LN.to_blender(pts), _edges(a, ids), coll)
        LN.int_attribute(ob.data, "rf2_wp", ids)
        ob["rf2_aiw_line"] = key
        LN.add_modifier(ob, LN.material("rF2 AIW " + name.rsplit(" L", 1)[0].rsplit(" R", 1)[0]
                                        if key[-2:] in ("_l", "_r") else "rF2 AIW " + name, color),
                        thickness=st.line_thickness, lift=LIFT[key.split("_")[0]])
        ob.hide_viewport = not show
    return a


# "Show Cut Track": areas in the colours of the rF2 editor
CUT_AREAS = (("rF2 Cut Track Left", (0.95, 0.95, 0.95)), ("rF2 Cut Track Right", (0.05, 0.25, 1.0)),
             ("rF2 Cut Track Illegal", (1.0, 0.03, 0.03)))


def cut_track_object(coll=None):
    coll = coll or collection()
    return next((o for o in coll.objects if o.get("rf2_aiw_cut_track")), None) if coll else None


def cut_track_mesh(context, a):
    """Vertices (Blender axes), faces and area number per face: legal left and right of the waypoints up to the
    cut line, illegal from there to the far line. The areas follow the visible ground."""
    from .rf2_rdtgen import strands
    look = LN.ground(context)
    verts, faces, kinds = [], [], []
    P, R = LN.to_blender(a.pos), LN.to_blender(a.perp)
    legal = np.maximum(a.road + a.cut, 0.0)
    far = np.maximum(a.collision, legal)
    inner, outer = 4, 5                                      # strips per side, enough to follow kerbs and banks
    for run, closed in strands(a, True):
        first = len(verts)
        for i in run:
            for s in (0, 1):
                d = R[i] * (-1 if s == 0 else 1)
                z = P[i][2]
                offs = [(legal[i, s] * k / inner, 0.10) for k in range(inner + 1)]
                offs += [(legal[i, s] + (far[i, s] - legal[i, s]) * k / outer, 0.06) for k in range(outer + 1)]
                last = 0.0
                for q, lift in offs:
                    p = P[i] + d * q
                    guess = z + (d[2] * (q - last))
                    last = q
                    h = look(p[0], p[1], guess)
                    z = guess if h is None else h
                    verts.append((p[0], p[1], z + lift))
        n, w = len(run), inner + outer + 2
        for j in range(n if closed else n - 1):
            u, v = first + j * 2 * w, first + ((j + 1) % n) * 2 * w
            for s in (0, 1):
                for k in range(w - 1):
                    if k == inner:                           # the cut line itself: next strip starts there again
                        continue
                    c = (u + s * w + k, u + s * w + k + 1, v + s * w + k + 1, v + s * w + k)
                    faces.append(c if s == 0 else c[::-1])
                    kinds.append(2 if k > inner else s)
    return verts, faces, kinds


def show_cut_track(context, coll, on):
    """LINES: one line across the track per waypoint, from cut edge to cut edge, as in the ModDev AIW editor"""
    ob = cut_track_object(coll)
    if ob is not None:
        me = ob.data
        bpy.data.objects.remove(ob)
        bpy.data.meshes.remove(me)
    if not on:
        return None
    a, st = load(coll), context.scene.rf2_track_tools
    if st.cut_style == "LINES":
        ids = np.nonzero(~a.offpath)[0]
        w = np.maximum(a.road + a.cut, 0.0)[ids]
        ends = np.concatenate([a.pos[ids] - a.perp[ids] * w[:, :1], a.pos[ids] + a.perp[ids] * w[:, 1:]])
        n = len(ids)
        ob = LN.mesh_object("AIW Cut Track", LN.to_blender(ends), [(k, k + n) for k in range(n)], coll)
        LN.add_modifier(ob, LN.material("rF2 Cut Track Lines", (0.0, 1.0, 1.0)), thickness=st.line_thickness * 0.5,
                        lift=0.2)
        ob.show_in_front = True
    else:
        verts, faces, kinds = cut_track_mesh(context, a)
        ob = LN.mesh_object("AIW Cut Track", [], [], coll)
        me = ob.data
        me.from_pydata(verts, [], faces)
        for name, color in CUT_AREAS:
            me.materials.append(LN.area_material(name, color))
        me.polygons.foreach_set("material_index", np.array(kinds, dtype=np.int32))
        me.update()
    ob["rf2_aiw_cut_track"] = True
    ob.hide_select = True
    return ob


def refresh(coll, a):
    for key, ob in line_objects(coll).items():
        LN.set_coords(ob, LN.to_blender(a.line(key)[1]))


def sync(coll):
    """Read the edited lines into the AIW text. Returns (AIW, number of changed values)."""
    a = load(coll)
    if a is None:
        raise ValueError("The AIW text is missing in this file")
    obs = line_objects(coll)
    moved = {}
    for key, name, _c, _s in LINES:
        ob = obs.get(key)
        if ob is None:
            continue
        ids, pts = a.line(key)
        wp = LN.read_attribute(ob.data, "rf2_wp", np.int32, -1)
        co = LN.to_rf2(LN.coords(ob))
        if len(wp) != len(ids) or len(set(wp.tolist())) != len(wp) or set(wp.tolist()) != set(ids.tolist()):
            raise ValueError("'%s' no longer has one point per waypoint. Points can be moved but not added or "
                             "deleted - undo that change or load the AIW again" % ob.name)
        pos = np.empty((a.n, 3))
        pos[wp] = co
        co = pos[ids]
        ch = np.linalg.norm(co - pts, axis=1) > TOL
        if ch.any():
            moved[key] = (ids[ch], co[ch])
    count = 0
    if "waypoints" in moved:
        a.move(*moved.pop("waypoints"))
        count += 1
    for key, (ids, co) in moved.items():
        off = ((co - a.pos[ids]) * a.perp[ids]).sum(1) / (a.perp[ids] ** 2).sum(1)
        if key.startswith("path"):
            a.set_lateral(int(key[4]), ids, off)
        else:
            name, side = key.split("_")
            side = 0 if side == "l" else 1
            w = -off if side == 0 else off
            a.set_width(name, ids, side, w - a.road[ids, side] if name == "cut" else w)
        count += len(ids)
    if count:
        store(coll, a)
    return a, count


def store(coll, a):
    t = bpy.data.texts[coll["rf2_aiw_text"]]
    t.clear()
    t.write(a.text())
    refresh(coll, a)
    if cut_track_object(coll) is not None:
        show_cut_track(bpy.context, coll, True)


def selected_waypoints(coll, a):
    """Waypoints of all selected points of the AIW lines (of lines in edit mode, or of selected lines)."""
    m = np.zeros(a.n, bool)
    obs = line_objects(coll).values()
    active = [o for o in obs if o.mode == "EDIT"] or [o for o in obs if o.select_get()]
    for ob in active:
        s = LN.selected(ob)
        m[LN.read_attribute(ob.data, "rf2_wp", np.int32, 0)[s]] = True
    return np.nonzero(m & ~a.offpath)[0]


class IMPORT_OT_rf2_aiw(Operator, ImportHelper):
    """Show waypoints, driving paths and corridors of an AIW file as editable lines"""
    bl_idname = "import_scene.rf2_aiw"
    bl_label = "Import rF2 AIW"
    bl_options = {"REGISTER", "UNDO"}
    filename_ext = ".aiw"
    filter_glob: StringProperty(default="*.aiw;*.AIW", options={"HIDDEN"})

    def execute(self, context):
        try:
            a = build(context, self.filepath)
        except (OSError, ValueError) as e:
            self.report({"ERROR"}, "AIW not loaded: %s" % e)
            return {"CANCELLED"}
        for p, n in enumerate(PATHS):
            if not a.recorded(p):
                self.report({"WARNING"}, "Path %s is empty in this file (lies on the waypoints, no speeds)" % n)
        self.report({"INFO"}, "%d waypoints loaded, %d on the main path" % (a.n, len(a.main())))
        return {"FINISHED"}


class EXPORT_OT_rf2_aiw(Operator, ExportHelper):
    """Write the AIW file with the edited lines. An existing file is kept once as .bak"""
    bl_idname = "export_scene.rf2_aiw"
    bl_label = "Export rF2 AIW"
    filename_ext = ".aiw"
    filter_glob: StringProperty(default="*.aiw;*.AIW", options={"HIDDEN"})

    @classmethod
    def poll(cls, context):
        return collection() is not None

    def invoke(self, context, event):
        self.filepath = collection().get("rf2_aiw_path", "track.aiw")
        self.filename_ext = os.path.splitext(self.filepath)[1] or ".aiw"
        return ExportHelper.invoke(self, context, event)

    def execute(self, context):
        coll = collection()
        try:
            with LN.object_mode(context):
                a, _n = sync(coll)
            LN.write_file(self.filepath, a.text(), coll.get("rf2_aiw_crlf", True))
        except (OSError, ValueError) as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        self.report({"INFO"}, "%s written" % os.path.basename(self.filepath))
        return {"FINISHED"}


class RF2_OT_aiw_apply(Operator):
    """Take over moved points: paths and corridors snap back to the cross line of their waypoint, and everything
    that belongs to a moved waypoint follows it"""
    bl_idname = "rf2.aiw_apply"
    bl_label = "Apply Moved Points"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return collection() is not None

    def execute(self, context):
        try:
            with LN.object_mode(context):
                _a, n = sync(collection())
        except ValueError as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        self.report({"INFO"}, "Changes applied" if n else "Nothing was moved")
        return {"FINISHED"}


class RF2_OT_aiw_cut_track(Operator):
    """Show how far the car may go before it counts as a cut, like "show cut track" in the ModDev AIW editor.
    Renewed when changes are applied"""
    bl_idname = "rf2.aiw_cut_track"
    bl_label = "Show Cut Track"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return collection() is not None

    def execute(self, context):
        coll = collection()
        on = cut_track_object(coll) is None
        try:
            with LN.object_mode(context):
                if on:
                    sync(coll)
                show_cut_track(context, coll, on)
        except ValueError as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        return {"FINISHED"}


class RF2_OT_aiw_edit(Operator):
    """Show this line and edit its points (G moves them; O switches proportional editing on)"""
    bl_idname = "rf2.aiw_edit"
    bl_label = "Edit Line"
    bl_options = {"REGISTER", "UNDO"}
    line: StringProperty(options={"HIDDEN"})

    def execute(self, context):
        ob = line_objects(collection()).get(self.line)
        if ob is None:
            return {"CANCELLED"}
        if context.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        ob.hide_viewport = False
        ob.hide_set(False)
        for o in context.selected_objects:
            o.select_set(False)
        ob.select_set(True)
        context.view_layer.objects.active = ob
        bpy.ops.object.mode_set(mode="EDIT")
        context.tool_settings.mesh_select_mode = (True, False, False)
        return {"FINISHED"}


_SCOPE = (("SELECTED", "Selected Points", "Waypoints of the points that are selected in the AIW lines"),
          ("MAIN", "Whole Track", "All waypoints of the main path"),
          ("ALL", "Track and Pit Lane", "All waypoints that belong to a path"))
_SIDE = (("BOTH", "Both", ""), ("LEFT", "Left", ""), ("RIGHT", "Right", ""))


def _scope_ids(op, coll, a):
    if op.scope == "SELECTED":
        return selected_waypoints(coll, a)
    return a.main() if op.scope == "MAIN" else np.nonzero(~a.offpath)[0]


class RF2_OT_aiw_set(Operator):
    """Set or change corridor widths and path offsets by numbers"""
    bl_idname = "rf2.aiw_set"
    bl_label = "Set Values"
    bl_options = {"REGISTER", "UNDO"}

    target: EnumProperty(name="Value", items=(
        ("cut", "Cut Corridor", "Distance beyond the road edge, negative = inside"),
        ("road", "Road Width", "Distance of the road edge from the waypoint"),
        ("collision", "Collision / Far", "Distance of walls and barriers from the waypoint"),
        ("path0", "Path Fast", "Offset from the waypoint, right positive"),
        ("path1", "Path Left", "Offset from the waypoint, right positive"),
        ("path2", "Path Right", "Offset from the waypoint, right positive")))
    side: EnumProperty(name="Side", items=_SIDE)
    how: EnumProperty(name="Mode", items=(("SET", "Set", ""), ("ADD", "Add", "")))
    value: FloatProperty(name="Metres", default=0.0, precision=3, step=10)
    scope: EnumProperty(name="For", items=_SCOPE)

    @classmethod
    def poll(cls, context):
        return collection() is not None

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        for p in ("target", "how", "value", "scope"):
            self.layout.prop(self, p)
        if not self.target.startswith("path"):
            self.layout.prop(self, "side")

    def execute(self, context):
        coll = collection()
        try:
            with LN.object_mode(context):
                a, _n = sync(coll)
                ids = _scope_ids(self, coll, a)
                if not len(ids):
                    raise ValueError("No points of the AIW lines are selected")
                add = self.how == "ADD"
                if self.target.startswith("path"):
                    p = int(self.target[4])
                    a.set_lateral(p, ids, self.value + (a.lat[ids, p] if add else 0) * np.ones(len(ids)))
                else:
                    now = {"cut": a.cut, "road": a.road, "collision": a.collision}[self.target]
                    for s in {"BOTH": (0, 1), "LEFT": (0,), "RIGHT": (1,)}[self.side]:
                        a.set_width(self.target, ids, s, self.value + (now[ids, s] if add else 0) * np.ones(len(ids)))
                store(coll, a)
        except ValueError as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        self.report({"INFO"}, "%d waypoints changed" % len(ids))
        return {"FINISHED"}


class RF2_OT_aiw_measure(Operator):
    """Measure the visible road (or road with kerbs) in the scene at every waypoint and use it as corridor.
    Which objects are road and kerb is set under RDT Generator"""
    bl_idname = "rf2.aiw_measure"
    bl_label = "Corridor from Road Meshes"
    bl_options = {"REGISTER", "UNDO"}

    target: EnumProperty(name="Set", items=(("cut", "Cut Corridor", ""), ("road", "Road Width", "")))
    kerbs: BoolProperty(name="Include Kerbs", default=True, description="Kerbs count as part of the track")
    margin: FloatProperty(name="Margin", default=0.0, min=-5.0, max=10.0, unit="LENGTH",
                          description="Moves the corridor outwards (negative: inwards)")
    scope: EnumProperty(name="For", items=_SCOPE, default="MAIN")

    @classmethod
    def poll(cls, context):
        return collection() is not None

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        from . import rf2_rdtgen
        coll = collection()
        try:
            with LN.object_mode(context):
                a, _n = sync(coll)
                ids = _scope_ids(self, coll, a)
                if not len(ids):
                    raise ValueError("No points of the AIW lines are selected")
                pr = rf2_rdtgen.measure(context, a, ids)
                w = pr["paved"] if self.kerbs else pr["road"]
                n = 0
                for s in (0, 1):
                    ok = w[:, s] > 0.5
                    n += int(ok.sum())
                    v = w[ok, s] + self.margin
                    a.set_width(self.target, ids[ok], s, v - a.road[ids[ok], s] if self.target == "cut" else v)
                store(coll, a)
        except ValueError as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        miss = 2 * len(ids) - n
        self.report({"WARNING" if miss else "INFO"}, "%d edges measured%s" % (
            n, ", %d not found (unchanged)" % miss if miss else ""))
        return {"FINISHED"}


def track_file(scene, ext):
    """File with this ending next to the loaded SCN."""
    scn = scene.get("rf2_scn_path", "")
    d = os.path.dirname(scn)
    if not scn or not os.path.isdir(d):
        return ""
    hits = sorted((f for f in os.listdir(d) if f.lower().endswith(ext)),
                  key=lambda f: (os.path.splitext(f)[0].lower() != os.path.splitext(os.path.basename(scn))[0].lower(), f))
    return os.path.join(d, hits[0]) if hits else ""


class RF2_OT_track_file_load(Operator):
    """Load the file that lies next to the SCN"""
    bl_idname = "rf2.track_file_load"
    bl_label = "Load from Track Folder"
    bl_options = {"REGISTER", "UNDO"}
    kind: EnumProperty(items=(("aiw", "AIW", ""), ("cam", "CAM", "")), options={"HIDDEN"})

    @classmethod
    def poll(cls, context):
        return bool(context.scene.get("rf2_scn_path"))

    def execute(self, context):
        f = track_file(context.scene, "." + self.kind)
        if not f:
            self.report({"WARNING"}, "No .%s file next to the SCN" % self.kind)
            return {"CANCELLED"}
        return getattr(bpy.ops.import_scene, "rf2_" + self.kind)(filepath=f)


class VIEW3D_PT_rf2_aiw(Panel):
    bl_label = "rF2 AIW"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "rFactor 2"
    bl_order = 2
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        l = self.layout
        coll = collection()
        row = l.row(align=True)
        row.operator(RF2_OT_track_file_load.bl_idname, text="Load AIW of Track", icon="IMPORT").kind = "aiw"
        row.operator(IMPORT_OT_rf2_aiw.bl_idname, text="", icon="FILE_FOLDER")
        if coll is None:
            return
        obs = line_objects(coll)
        on = cut_track_object(coll) is not None
        row = l.row(align=True)
        row.operator(RF2_OT_aiw_cut_track.bl_idname, text="Hide Cut Track" if on else "Show Cut Track",
                     icon="HIDE_OFF" if on else "HIDE_ON", depress=on)
        row.prop(context.scene.rf2_track_tools, "cut_style", text="")
        col = l.column(align=True)
        for key, name, _c, _s in LINES:
            ob = obs.get(key)
            if ob is None:
                continue
            row = col.row(align=True)
            row.label(text=name, icon="EDITMODE_HLT" if ob.mode == "EDIT" else "NONE")
            row.prop(ob, "hide_viewport", text="", icon="RESTRICT_VIEW_ON" if ob.hide_viewport else "RESTRICT_VIEW_OFF",
                     emboss=False)
            row.operator(RF2_OT_aiw_edit.bl_idname, text="", icon="GREASEPENCIL").line = key
        l.prop(context.scene.rf2_track_tools, "line_thickness")
        col = l.column(align=True)
        col.operator(RF2_OT_aiw_apply.bl_idname, icon="CHECKMARK")
        col.operator(RF2_OT_aiw_set.bl_idname, icon="DRIVER_DISTANCE")
        col.operator(RF2_OT_aiw_measure.bl_idname, icon="MOD_SHRINKWRAP")
        l.operator(EXPORT_OT_rf2_aiw.bl_idname, text="Export AIW", icon="EXPORT")


classes = (IMPORT_OT_rf2_aiw, EXPORT_OT_rf2_aiw, RF2_OT_aiw_apply, RF2_OT_aiw_cut_track, RF2_OT_aiw_edit, RF2_OT_aiw_set,
           RF2_OT_aiw_measure, RF2_OT_track_file_load, VIEW3D_PT_rf2_aiw)
