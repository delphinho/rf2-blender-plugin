# SPDX-License-Identifier: GPL-3.0-or-later
"""Generator for the road details map (RDT) from the scene and the AIW. Channels: R dust, G rubber,
B overlay mask (0), A puddles (255 = none). The map is laid over the track with WorldPlanar UVs:
column = x / coverage, row = z / coverage, repeating."""

import fnmatch
import json
import os

import bpy
import numpy as np
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty, PointerProperty, StringProperty
from bpy.types import Operator, Panel, PropertyGroup
from bpy_extras.io_utils import ExportHelper
from mathutils import Vector

from . import rf2_aiw as AI
from . import rf2_billboard as BB
from . import rf2_cam as CAM
from . import rf2_dds as DDS
from . import rf2_lines as LN
from . import rf2_matjson as MJ
from . import rf2_rdt as RDT
from . import rf2_shaders as SH
from . import rf2_sky as SKY
from . import rf2_visibility as VIS

ROAD, KERB, HARD, SOFT, OPEN, SKIP = 1, 2, 3, 4, 5, 0       # OPEN: the road goes on (pit entry)


def _thickness(self, context):
    LN.set_thickness(self.line_thickness)


def _loose_nonrender():
    """Objects with Render=False outside of the import's collection (switched by the user, copies)"""
    colls = set(LN.nonrender_collections())
    return [o for o in bpy.data.objects if o.type == "MESH" and str(o.get("scn_Render", "")).strip().lower() == "false"
            and not colls & set(o.users_collection)]


def show_nonrender(on):
    for c in LN.nonrender_collections():
        c.hide_viewport = not on
    for o in _loose_nonrender():
        o.hide_viewport = not on


def _group_switch(find):
    def get(self):
        return any(not c.hide_viewport for c in find())

    def put(self, on):
        for c in find():
            c.hide_viewport = not on
    return get, put


_aiw_get, _aiw_set = _group_switch(lambda: [c for c in (AI.collection(),) if c])
_cam_get, _cam_set = _group_switch(lambda: [c for c in (CAM.collection(),) if c])


def _cut_style(self, context):
    coll = AI.collection()
    if coll is not None and AI.cut_track_object(coll) is not None:
        with LN.object_mode(context):
            AI.show_cut_track(context, coll, True)


def _view(scene):
    return scene.view_settings


def set_game_colors(scene, on):
    """Blender's default (AgX) makes strong colours paler; "Standard" shows the textures' own colours."""
    names = {i.identifier for i in _view(scene).bl_rna.properties["view_transform"].enum_items}
    want = "Standard" if on else "AgX" if "AgX" in names or not names else "Filmic"
    try:
        _view(scene).view_transform = want
        _view(scene).look = "None"
    except TypeError:
        pass


class RF2TrackTools(PropertyGroup):
    cut_style: EnumProperty(name="Cut Track", update=_cut_style, items=(
        ("LINES", "Lines", "One line per waypoint from cut edge to cut edge, as in ModDev"),
        ("AREAS", "Areas", "Coloured ground: white = legal, left side; blue = legal, right side; red = cut")))
    game_colors: BoolProperty(
        name="Unchanged Texture Colours", get=lambda s: s.id_data.view_settings.view_transform == "Standard",
        set=lambda s, v: set_game_colors(s.id_data, v),
        description="View transform Standard. Off: AgX, Blender's default, which makes strong colours paler")
    nonrender: BoolProperty(
        name="Non-Render Objects", get=lambda s: any(not c.hide_viewport for c in LN.nonrender_collections())
        or any(not o.hide_viewport for o in _loose_nonrender()), set=lambda s, v: show_nonrender(v),
        description="Show objects that rF2 does not draw (Render=False): invisible walls, timing lines. They are "
                    "exported either way")
    show_aiw: BoolProperty(name="AIW", get=_aiw_get, set=_aiw_set, description="Show the AIW lines")
    show_cam: BoolProperty(name="Cameras", get=_cam_get, set=_cam_set, description="Show the CAM cameras and zones")
    billboards: BoolProperty(
        name="Billboards", get=lambda s: BB.shown(), set=lambda s, v: BB.show(v),
        description="Pictures that turn towards the active camera, e.g. spectators")
    crowd: BoolProperty(name="Spectators", default=True, update=VIS.update,
                        description="Show the spectators in the 3D View and in renders. They are exported either way")
    session: EnumProperty(name="Session", default="RACE", update=VIS.update, items=(
        ("RACE", "Race", "As in a race: usually full grandstands"),
        ("PRACTICE", "Practice", "As in practice: usually few spectators"),
        ("BOTH", "Both", "Everything at the same time")),
        description="Objects that the track shows only in some sessions (VisGroups 64, 256), e.g. spectators")
    detail: EnumProperty(name="Detail", default="ALL", update=VIS.update, items=(
        ("ALL", "Everything", "All objects, no matter what their VisGroups say"),
        ("FULL", "Full", "Objects of the circuit detail Full"), ("HIGH", "High", ""), ("MEDIUM", "Medium", ""),
        ("LOW", "Low", "With the simple objects that stand in for others on Low")),
        description="Circuit detail setting of the game (VisGroups). Hidden objects are exported either way")
    lod: EnumProperty(name="Distance", default="ALL", update=VIS.update, items=(
        ("ALL", "All Models", "Near and far models at the same time"),
        ("BEST", "Best Models", "Hide far models where there is a nearer model of the same thing"),
        ("CAMERA", "From Active Camera", "As the game shows them from the active camera (LODIn, LODOut). Press "
                                         "the button after moving the camera")),
        description="Which models of different viewing distances to show. Hidden objects are exported either way")
    line_thickness: FloatProperty(name="Line Thickness", default=0.2, min=0.01, soft_max=5.0, unit="LENGTH",
                                  update=_thickness, description="Display only")
    road_names: StringProperty(
        name="Road", default="racesurface*, road*, -*runoff*, -*edge*",
        description="Objects or materials of the driving surface, separated by commas. * stands for anything, a "
                    "leading - excludes")
    kerb_names: StringProperty(name="Kerbs", default="kerb*, curb*, *_kerb*, *_curb*",
                               description="Objects or materials of the kerbs; L2IBLCURB materials always count")
    size: EnumProperty(name="Resolution", default="4096",
                       items=(("2048", "2048", ""), ("4096", "4096", ""), ("8192", "8192", "Takes much longer")))
    coverage: FloatProperty(name="Coverage", default=0.0, min=0.0, soft_max=16384.0, precision=1,
                            description="Edge length of the map in metres. 0 = as the materials have it now, or the "
                                        "smallest power of two that holds the track")
    use_mesh: BoolProperty(name="Visible Road Meshes", default=True,
                           description="Measure where the road surface is really visible, not covered by grass or kerbs")
    use_aiw: BoolProperty(name="Road Width of the AIW", default=True,
                          description="Used where no road mesh is found; together with the meshes the narrower one counts")
    dust: EnumProperty(name="Dust", items=(("NEW", "Generate", ""), ("KEEP", "Keep from Current Map", ""),
                                           ("NONE", "None", "")))
    dust_strength: FloatProperty(name="Strength", default=0.6, min=0.0, max=1.0, subtype="FACTOR")
    dust_width: FloatProperty(name="Width", default=1.0, min=0.1, soft_max=5.0, unit="LENGTH")
    dust_noise: FloatProperty(name="Irregular", default=0.5, min=0.0, max=1.0, subtype="FACTOR")
    dust_kerb: BoolProperty(name="No Dust next to Kerbs", default=True)
    dust_soft: BoolProperty(name="Less Dust next to Asphalt", default=True,
                            description="Less next to asphalt or concrete than next to grass and gravel")
    dust_line: BoolProperty(name="Keep Racing Line Clean", default=True)
    rubber: EnumProperty(name="Rubber", items=(("NEW", "Generate", ""), ("KEEP", "Keep from Current Map", ""),
                                               ("NONE", "None", "")))
    fast: BoolProperty(name="Fast Path", default=True)
    side: BoolProperty(name="Left and Right Path", default=False)
    load: BoolProperty(name="Stronger in Braking Zones and Corners", default=True,
                       description="From the speeds and the curvature of the path")
    rubber_strength: FloatProperty(name="Strength", default=0.6, min=0.0, max=1.0, subtype="FACTOR")
    rubber_width: FloatProperty(name="Width", default=1.0, min=0.3, max=3.0)
    pit: BoolProperty(name="Pit Lane", default=True)
    crossings: BoolProperty(name="Leave Bridges and Underpasses Clean", default=True,
                            description="The map lies on both levels where the track passes over itself")
    puddles: BoolProperty(name="Keep Puddles from Current Map", default=True)
    assign: EnumProperty(name="Use in Materials", items=(
        ("USED", "Materials with RDT", "Materials that use a road details map now"),
        ("ALL", "All Road and Kerb Materials", ""), ("NONE", "None", "Only write the file")))
    path: StringProperty(options={"HIDDEN"})
    sky: BoolProperty(name="Sky and Sun", default=False, update=SKY.on_switch,
                      description="Create a sky and a sun at the right position for the time of day. Off: they are "
                                  "removed and the previous world comes back")
    sky_time: FloatProperty(name="Time", default=14.0, min=0.0, max=24.0, step=25, precision=2,
                            update=SKY.on_change, description="Clock time at the track in hours, 14.5 = 14:30")
    sky_day: IntProperty(name="Day", default=172, min=1, max=365, update=SKY.on_change, description="Day of the year")
    sky_north: FloatProperty(name="North", default=0.0, min=-360.0, max=360.0, step=500, precision=1,
                             update=SKY.on_change, description="Turns the path of the sun around the track, degrees")
    sun_strength: FloatProperty(name="Sun", default=1.0, min=0.0, soft_max=3.0, update=SKY.on_change)
    sky_strength: FloatProperty(name="Sky", default=1.0, min=0.0, soft_max=3.0, update=SKY.on_change)
    sky_place: BoolProperty(name="Place", default=False)
    sky_latitude: FloatProperty(name="Latitude", default=45.0, min=-90.0, max=90.0, update=SKY.on_change)
    sky_longitude: FloatProperty(name="Longitude", default=0.0, min=-180.0, max=180.0, update=SKY.on_change)
    sky_timezone: FloatProperty(name="Time Zone", default=0.0, min=-12.0, max=14.0, update=SKY.on_change)
    sky_dst: BoolProperty(name="Daylight Saving Time", default=False, update=SKY.on_change)
    sky_dst_from: FloatProperty(default=88.0)
    sky_dst_to: FloatProperty(default=301.0)
    sky_gdb: StringProperty()


# ---------------------------------------------------------------------------
# measuring the visible road
# ---------------------------------------------------------------------------

def _patterns(text):
    p = [x.strip().lower() for x in text.replace(";", ",").split(",") if x.strip()]
    return [x for x in p if x[0] != "-"], [x[1:].strip() for x in p if x[0] == "-"]


def _match(names, pats):
    yes, no = pats
    return any(fnmatch.fnmatchcase(n, p) for n in names for p in yes) and not any(
        fnmatch.fnmatchcase(n, p) for n in names for p in no)


class Surface:
    """Classifies what a ray hits."""

    def __init__(self, st):
        self.road, self.kerb, self.known = _patterns(st.road_names), _patterns(st.kerb_names), {}

    def kind(self, ob, slot):
        key = (ob.name, slot)
        k = self.known.get(key)
        if k is None:
            k = self.known[key] = self._kind(ob, slot)
        return k

    def _kind(self, ob, slot):
        if LN.is_helper(ob) or LN.is_nonrender(ob):
            return SKIP
        mat = ob.material_slots[slot].material if slot < len(ob.material_slots) else None
        shader = str(mat.get("rf2_shader", "")) if mat else ""
        names = [ob.name.lower()] + ([mat.name.lower()] if mat else [])
        if shader == "L2IBLCURB" or _match(names, self.kerb):
            return KERB
        if _match(names, self.road):
            return ROAD
        if shader == "L2IBLROAD" or any(w in n for n in names for w in ("tarm", "asph", "conc", "runoff", "road")):
            return HARD
        return SOFT


def measure(context, a, ids, limit=32.0, step=0.4, tick=None):
    """Visible road left and right of waypoints, in metres from the waypoint (0 = not found).
    road: driving surface, paved: with kerbs, beside: what lies next to the road"""
    scene, st = context.scene, context.scene.rf2_track_tools
    dg = context.evaluated_depsgraph_get()
    surf = Surface(st)
    down = Vector((0, 0, -1))

    def look(p, z):
        """Topmost visible surface at p near height z: (kind, height)"""
        o, seen, top = Vector((p[0], p[1], z + 1.0)), None, None
        for _ in range(12):
            ok, loc, _nrm, face, ob, _m = scene.ray_cast(dg, o, down, distance=4.0 - (z + 1.0 - o.z))
            if not ok:
                break
            org = ob.original
            me = ob.data
            slot = me.polygons[face].material_index if getattr(me, "polygons", None) and face < len(me.polygons) else 0
            k = surf.kind(org, slot)
            if k in (ROAD, KERB):
                if top is None or top[1] - loc.z < 0.06:            # below a painted line or decal
                    return k, loc.z
                break
            if k != SKIP and top is None:
                top = (k, loc.z)
            if top is not None and top[1] - loc.z >= 0.06:
                break
            o = Vector((o.x, o.y, loc.z - 0.002))
        return top or (None, z)

    n = len(ids)
    road, paved, beside = np.zeros((n, 2)), np.zeros((n, 2)), np.zeros((n, 2), int)
    P, R = LN.to_blender(a.pos[ids]), LN.to_blender(a.perp[ids])
    for i in range(n):
        for s in (0, 1):
            d = R[i] * (-1 if s == 0 else 1)
            at = lambda q: P[i] + d * q
            z, q, edge, pav, last_in = P[i][2], 0.0, 0.0, 0.0, None
            while q <= limit:
                k, zz = look(at(q), z)
                if k == ROAD and pav == edge:
                    edge = pav = q
                    z, last_in = zz, q
                elif k in (ROAD, KERB) and last_in is not None:
                    pav, z, last_in = q, zz, q
                elif q - (last_in if last_in is not None else 0.0) > (0.9 if last_in is not None else 4.0):
                    break
                q += step
            if last_in is None:
                continue

            def refine(lo, kinds):
                hi, zr = lo + step, z
                for _ in range(5):
                    mid = (lo + hi) / 2
                    k, _z = look(at(mid), zr)
                    lo, hi = (mid, hi) if k in kinds else (lo, mid)
                return lo
            e0, p0 = edge, pav
            road[i, s] = refine(e0, (ROAD,))
            paved[i, s] = road[i, s] if p0 == e0 else refine(p0, (ROAD, KERB))
            beside[i, s] = look(at(road[i, s] + 0.45), z)[0] or SOFT
        if tick and not i % 50:
            tick(i / n)
    return {"road": road, "paved": paved, "beside": beside}


# ---------------------------------------------------------------------------
# painting
# ---------------------------------------------------------------------------

def noise(x, z, scale, seed):
    """Smooth random field, about -1.5 .. 1.5"""
    g = np.random.RandomState(seed).randn(256, 256).astype(np.float32)
    u, v = x / scale, z / scale
    i, j = np.floor(u).astype(np.int64), np.floor(v).astype(np.int64)
    f, h = (u - i).astype(np.float32), (v - j).astype(np.float32)
    f, h = f * f * (3 - 2 * f), h * h * (3 - 2 * h)
    i0, i1, j0, j1 = i & 255, (i + 1) & 255, j & 255, (j + 1) & 255
    return np.clip(((g[j0, i0] * (1 - f) + g[j0, i1] * f) * (1 - h)
                    + (g[j1, i0] * (1 - f) + g[j1, i1] * f) * h) * 1.5, -1.5, 1.5)


def _smooth(v, k, closed):
    if k < 1:
        return v
    w = np.hanning(2 * k + 3)[1:-1]
    p = np.pad(v, ((k, k),) + ((0, 0),) * (v.ndim - 1), mode="wrap" if closed else "edge")
    return np.apply_along_axis(lambda y: np.convolve(y, w / w.sum(), "valid"), 0, p)


def _median(v, closed):
    p = np.pad(v, ((1, 1), (0, 0)), mode="wrap" if closed else "edge")
    return np.median(np.stack([p[:-2], p[1:-1], p[2:]]), axis=0)


def _load(a, ids, path, closed):
    """0..1: how hard tyres work along the path (braking and cornering)"""
    X = (a.pos + a.perp * a.lat[:, path:path + 1])[ids][:, [0, 2]]
    X = _smooth(X, 2, closed)
    nx, pv = np.roll(X, -1, 0), np.roll(X, 1, 0)
    ds = np.maximum(np.linalg.norm(nx - X, axis=1), 0.1)
    t0, t1 = X - pv, nx - X
    turn = np.arctan2(t0[:, 0] * t1[:, 1] - t0[:, 1] * t1[:, 0], (t0 * t1).sum(1))
    k = np.abs(_smooth(turn / ds, 3, closed))
    v = a.speed[ids, path].copy()
    if (v > 0).mean() > 0.9:
        v = np.maximum(_smooth(v, 2, closed), 5.0)
        acc = _smooth((np.roll(v, -1) ** 2 - v ** 2) / 2 / ds, 2, closed)
        ld = 0.75 * np.clip(-acc / 9.0, 0, 1) + 0.6 * np.clip(v * v * k / 9.81 / 1.6, 0, 1) \
            + 0.3 * np.clip(acc / 5.0, 0, 1) * (v < 42)
    else:
        ld = 0.8 * np.clip(k * 45.0, 0, 1)
    if not closed:
        ld[[0, -1]] = 0
    return np.clip(_smooth(ld, 2, closed), 0, 1)


def _strand(img, a, ids, closed, edges, beside, st, cover, clean, weight):
    """Paint one driving path between its edges into img[..., 0:2]; None = channel stays"""
    size = img.shape[0]
    px = cover / size
    m = len(ids)
    if m < 2:
        return
    last = m if closed else m - 1
    P, R = a.pos[ids], a.perp[ids]
    nxt = np.r_[np.arange(1, m), 0]
    ln = np.linalg.norm(P[nxt] - P, axis=1)[:last]
    cnt = np.maximum(np.ceil(ln / (0.5 * px)).astype(int), 1)
    seg = np.repeat(np.arange(last), cnt)
    f = (np.arange(len(seg)) - np.repeat(np.r_[0, np.cumsum(cnt)[:-1]], cnt)) / np.repeat(cnt, cnt)
    ip = lambda v: v[seg] * (1 - f).reshape((-1,) + (1,) * (v.ndim - 1)) + v[nxt[seg]] * f.reshape(
        (-1,) + (1,) * (v.ndim - 1))
    C, D, E = ip(P)[:, [0, 2]], ip(R)[:, [0, 2]], ip(edges)
    near = np.where(f < 0.5, seg, nxt[seg])
    skip = clean[ids][near]
    s = np.r_[0, np.cumsum(ln)][seg] + f * ln[seg]
    use = {}
    fast = a.recorded(0) if a.branch[ids[0]] == 0 else True
    if st.rubber == "NEW":
        for q, w, on in ((0, 1.0, st.fast), (1, 0.45, st.side), (2, 0.45, st.side)):
            if on:
                ld = _load(a, ids, q, closed) if st.load else np.full(m, 0.45)
                use[q] = (ip(a.lat[ids, q]), ip(ld), w * weight)
    line = ip(a.lat[ids, 0])
    base = np.where((beside == OPEN) | ((beside == KERB) & st.dust_kerb), 0.0,
                    np.where((beside == HARD) & st.dust_soft, 0.8, 1.0)) * st.dust_strength
    base = base[near]
    half = 0.5 * px
    far = float(E.max()) + 0.8
    offs = np.arange(0, far, half)
    order = np.concatenate([[o, -o] if o else [0.0] for o in offs[::-1]])        # from outside to the centre
    irr = st.dust_noise
    for o in order:
        side = 0 if o < 0 else 1
        q = E[:, side] - abs(o)                          # metres inside the edge
        ok = np.nonzero(q > -0.6)[0]
        if not len(ok):
            continue
        w = C[ok] + D[ok] * o
        ix = np.floor(w[:, 0] / px).astype(np.int64) % size
        iy = np.floor(w[:, 1] / px).astype(np.int64) % size
        if st.dust == "NEW":
            qq = q[ok]
            v = np.zeros(len(ok), np.float32)
            t = np.nonzero((qq < st.dust_width * (1 + irr) + 0.6) & (base[ok, side] > 0) & ~skip[ok])[0]
            if len(t):
                x, z = w[t, 0], w[t, 1]
                wd = st.dust_width * (1 + 0.6 * irr * noise(x, z, 9.0, 1))
                b = base[ok][t, side] * (1 + irr * (0.16 * noise(x, z, 1.4, 2) + 0.16 * noise(x, z, 0.4, 3)))
                v[t] = b * np.clip((wd + 0.35 - qq[t]) / 0.7, 0, 1)
                if st.dust_line and fast:
                    v[t] *= np.clip(np.abs(o - line[ok][t]) - 2.0, 0, 1)
            img[iy, ix, 0] = (np.clip(v, 0, 1) * 255 + 0.5).astype(np.uint8)
        if st.rubber == "NEW":
            g = np.zeros(len(ok), np.float32)
            for lat, ld, wt in use.values():
                l = (o - lat[ok]) / st.rubber_width
                t = np.nonzero((np.abs(l) < 7.0) & ~skip[ok])[0]
                if not len(t):
                    continue
                l, p, sl = l[t], ld[ok][t], s[ok][t]
                shape = (0.50 * np.exp(-(l / (1.75 - 0.3 * p)) ** 2) + 0.42 * np.exp(-((np.abs(l) - 0.8) / 0.42) ** 2)
                         + 0.16 * np.exp(-(l / 3.4) ** 2))
                streak = 1 + 0.11 * noise(sl / 9.0, l / 0.16, 1.0, 4) + 0.05 * noise(sl, l * 0, 25.0, 5)
                v = np.clip((0.17 + 0.67 * p) * st.rubber_strength / 0.6 * shape * streak * wt, 0, 0.9)
                g[t] = 1 - (1 - g[t]) * (1 - v)
            g *= np.clip((q[ok] + 0.3) / 0.5, 0, 1)
            img[iy, ix, 1] = (np.clip(g, 0, 1) * 255 + 0.5).astype(np.uint8)


def crossings(a):
    """Waypoints where another part of the track lies above or below"""
    ids = np.nonzero(~a.offpath)[0]
    P = a.pos[ids]
    out = np.zeros(a.n, bool)
    for k in range(0, len(ids), 256):
        d = np.linalg.norm(P[k:k + 256, None][:, :, [0, 2]] - P[None][:, :, [0, 2]], axis=2)
        hit = (d < 24) & (np.abs(P[k:k + 256, None, 1] - P[None, :, 1]) > 2.5)
        # neighbours along the track on a steep hill do not count
        gap = np.abs(ids[k:k + 256, None] - ids[None])
        out[ids[k:k + 256]] = (hit & (gap > 12)).any(1)
    return out


def strands(a, pit):
    """[(waypoints in driving order, closed)], pit lanes first so that the main path is painted over them"""
    prv, nxt = a.neighbours()
    out = []
    if pit:
        for b in sorted(set(a.branch[~a.offpath].tolist()) - {0}):
            ids = np.nonzero((a.branch == b) & ~a.offpath)[0]
            left = set(ids.tolist())
            while left:
                start = next((i for i in sorted(left) if prv[i] not in left or prv[i] == i), min(left))
                run, i = [], start
                while i in left:
                    left.discard(i)
                    run.append(i)
                    i = int(nxt[i])
                if len(run) > 1:
                    out.append((np.array(run), False))
    m = a.main()
    out.append((m, len(m) > 2 and nxt[m[-1]] == m[0]))
    return out


def current(scene):
    """(material, JSON, image path, coverage) of the road details map most materials use, or None"""
    m = RDT.usual_source()
    if m is None:
        return None
    d = RDT._json(m)
    sc = (RDT._params(d).get("UV_Scale") or {}).get("RoadDetails")
    world = (d.get("preprocessorFlags") or {}).get("ROADDETAILSUV") == "WorldPlanar"
    cover = 1.0 / abs(sc[0]) if world and isinstance(sc, list) and sc and sc[0] else 0.0
    return m, d, MJ.tex_finder_for(m, scene).find(str(RDT.rdt_entry(d)["Texture"])), cover


def _image(path, size):
    """uint8 RGBA of an image file, first row on top, scaled to size"""
    known = {i.name for i in bpy.data.images}
    img = bpy.data.images.load(path, check_existing=False)
    img.colorspace_settings.name = "Non-Color"
    img.alpha_mode = "CHANNEL_PACKED"
    w, h = img.size
    px = np.empty(w * h * 4, np.float32)
    img.pixels.foreach_get(px)
    if img.name not in known:
        bpy.data.images.remove(img)
    px = (px.reshape(h, w, 4)[::-1] * 255 + 0.5).astype(np.uint8)
    if w > size and w % size == 0 and h % size == 0:
        fy, fx = h // size, w // size
        return px.reshape(size, fy, size, fx, 4).mean((1, 3)).round().astype(np.uint8)
    return px[(np.arange(size) * h // size)[:, None], np.arange(size) * w // size]


def generate(context, a, tick=lambda f: None):
    """(RGBA image, coverage in metres, messages)"""
    st, scene = context.scene.rf2_track_tools, context.scene
    msg = []
    size = int(st.size)
    ids = np.nonzero(~a.offpath)[0] if st.pit else a.main()
    P = a.pos[ids][:, [0, 2]]
    need = float((P.max(0) - P.min(0)).max()) + 2 * 30.0
    cur = current(scene)
    auto = 256.0
    while auto < need:
        auto *= 2
    cover = st.coverage or (cur[3] if cur and cur[3] else auto)
    if cover < need:
        msg.append("The track is %.0f m wide, more than the coverage of %.0f m: parts of the map overlap" % (need, cover))
    img = np.zeros((size, size, 4), np.uint8)
    img[..., 3] = 255
    keep = [c for c, on in ((0, st.dust == "KEEP"), (1, st.rubber == "KEEP"), (2, st.puddles), (3, st.puddles)) if on]
    if keep:
        if cur and cur[2] and abs(cur[3] - cover) < 0.01 * cover:
            old = _image(cur[2], size)
            for c in keep:
                img[..., c] = old[..., c]
        elif st.dust == "KEEP" or st.rubber == "KEEP":
            raise ValueError("Nothing to keep: no current road details map with the same coverage was found")
    if st.dust != "NEW" and st.rubber != "NEW":
        return img, cover, msg
    if not (st.use_mesh or st.use_aiw):
        raise ValueError("Choose road meshes, the AIW width or both for the road width")
    if st.rubber == "NEW" and st.fast and not a.recorded(0):
        msg.append("The Fast Path of this AIW is empty, the rubber follows the waypoints")
    clean = crossings(a) if st.crossings else np.zeros(a.n, bool)
    edge = a.road.copy()
    beside = np.full((a.n, 2), SOFT)
    if st.use_mesh:
        r = measure(context, a, ids, tick=lambda f: tick(0.5 * f))
        w, found = r["road"], r["road"] > 1.0
        beside[ids] = r["beside"]
        if st.use_aiw:
            near = found & (np.abs(w - a.road[ids]) < 1.5)
            edge[ids] = np.where(near, w, np.where(found, np.minimum(w, a.road[ids]), a.road[ids]))
            beside[ids] = np.where(found & (w > a.road[ids] + 1.5), OPEN, r["beside"])
        else:
            if not found.any():
                raise ValueError("No road mesh found under the AIW. Check the road names")
            edge[ids] = np.where(found, w, 0)
        if (~found).mean() > 0.02:
            msg.append("No road mesh found at %.0f %% of the edges" % (100 * (~found).mean()))
    runs = strands(a, st.pit)
    for k, (run, closed) in enumerate(runs):
        e = _median(edge[run], closed)
        _strand(img, a, run, closed, e, beside[run], st, cover, clean, 1.0 if k == len(runs) - 1 else 0.6)
        tick(0.5 + 0.3 * (k + 1) / len(runs))
    return img, cover, msg


def assign(scene, name, cover, which):
    """Give materials the new map: texture, WorldPlanar mapping, scale"""
    if which == "NONE":
        return 0
    used, free = RDT.materials()
    n = 0
    for m in used + (free if which == "ALL" else []):
        d = MJ.get_json(m)
        if RDT.rdt_entry(d) is None:
            SH.add_texture(d, RDT.SLOT, name)
        RDT.rdt_entry(d)["Texture"] = name
        pf = d.get("preprocessorFlags") or {}
        pf["ROADDETAILSMAP"], pf["ROADDETAILSUV"] = "@Null", "WorldPlanar"
        d["preprocessorFlags"] = dict(sorted(pf.items()))
        cb = RDT._params(d)
        uv = cb.get("UV_Scale") or {}
        old = uv.get("RoadDetails")
        if not (isinstance(old, list) and len(old) == 2 and all(abs(x * cover - 1) < 1e-6 for x in old)):
            uv["RoadDetails"] = [1.0 / cover, 1.0 / cover]
            cb["UV_Scale"] = dict(sorted(uv.items(), key=lambda kv: (kv[0][:1].islower(), kv[0])))
        RDT._store(m, d, scene)
        n += 1
    return n


class EXPORT_OT_rf2_rdt(Operator, ExportHelper):
    """Create the road details map from the chosen sources and save it as DDS (DXT5 with mipmaps)"""
    bl_idname = "export_image.rf2_rdt"
    bl_label = "Generate RDT"
    bl_options = {"REGISTER", "UNDO"}
    filename_ext = ".dds"
    filter_glob: StringProperty(default="*.dds", options={"HIDDEN"})

    @classmethod
    def poll(cls, context):
        return AI.collection() is not None

    def invoke(self, context, event):
        st = context.scene.rf2_track_tools
        base = os.path.splitext(os.path.basename(context.scene.get("rf2_scn_path", "") or "track"))[0]
        self.filepath = st.path or os.path.join(os.path.dirname(bpy.data.filepath) or os.path.expanduser("~"),
                                                base.lower() + "_rdt.dds")
        return ExportHelper.invoke(self, context, event)

    def execute(self, context):
        st, wm = context.scene.rf2_track_tools, context.window_manager
        wm.progress_begin(0, 1000)
        try:
            with LN.object_mode(context):
                a, _n = AI.sync(AI.collection())
                img, cover, msg = generate(context, a, lambda f: wm.progress_update(int(f * 1000)))
                DDS.write(self.filepath, img)
        except (ValueError, OSError, RuntimeError) as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        finally:
            wm.progress_end()
        st.path = self.filepath
        folder, name = os.path.split(os.path.abspath(self.filepath))
        dirs = [folder] + [d for d in MJ.scene_dirs(context.scene, "rf2_tex_dirs")
                           if os.path.normcase(d) != os.path.normcase(folder)]
        context.scene["rf2_tex_dirs"] = "|".join(dirs)
        for i in bpy.data.images:
            if i.filepath and os.path.normcase(os.path.abspath(bpy.path.abspath(i.filepath))) == os.path.normcase(
                    os.path.join(folder, name)):
                i.reload()
        n = assign(context.scene, os.path.splitext(name)[0], cover, st.assign)
        for t in msg:
            self.report({"WARNING"}, t)
        self.report({"INFO"}, "%s written: covers %g m%s" % (
            name, cover, ", used in %d material(s)" % n if n else ""))
        return {"FINISHED"}


class RF2_OT_rdtgen_names(Operator):
    """Use the names of the selected objects"""
    bl_idname = "rf2.rdtgen_names"
    bl_label = "Use Selected Objects"
    bl_options = {"REGISTER", "UNDO"}
    target: EnumProperty(items=(("road_names", "Road", ""), ("kerb_names", "Kerbs", "")), options={"HIDDEN"})

    def execute(self, context):
        import re
        names = sorted({re.sub(r"[\d.]+$", "", o.name.lower()) + "*" for o in context.selected_objects
                        if o.type == "MESH" and not LN.is_helper(o)})
        if not names:
            self.report({"WARNING"}, "No mesh objects selected")
            return {"CANCELLED"}
        setattr(context.scene.rf2_track_tools, self.target, ", ".join(names))
        return {"FINISHED"}


class VIEW3D_PT_rf2_scene(Panel):
    bl_label = "rF2 Scene"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "rFactor 2"
    bl_order = 0

    def draw(self, context):
        st, col = context.scene.rf2_track_tools, self.layout.column(align=True)
        col.label(text="Show")
        for p, there in (("nonrender", True), ("show_aiw", AI.collection()), ("show_cam", CAM.collection()),
                         ("billboards", BB.modifiers())):
            row = col.row(align=True)
            row.enabled = bool(there)
            row.prop(st, p, toggle=True, icon="HIDE_OFF" if getattr(st, p) else "HIDE_ON")
        row = col.row(align=True)
        if VIS.skipped(context.scene):
            row.operator(VIS.RF2_OT_load_spectators.bl_idname, icon="IMPORT")
        else:
            row.enabled = any(o.get(VIS.SPECTATOR) for o in context.scene.objects)
            row.prop(st, "crowd", toggle=True, icon="HIDE_OFF" if st.crowd else "HIDE_ON")
        VIS.draw(self.layout, st, context.scene)
        self.layout.prop(st, "game_colors")
        SKY.draw(self.layout, st)


class VIEW3D_PT_rf2_rdtgen(Panel):
    bl_label = "rF2 RDT Generator"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "rFactor 2"
    bl_order = 4
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        l, st = self.layout, context.scene.rf2_track_tools
        if AI.collection() is None:
            l.label(text="Load the AIW first.", icon="INFO")
            l.operator(AI.RF2_OT_track_file_load.bl_idname, text="Load AIW of Track", icon="IMPORT").kind = "aiw"
        box = l.box()
        box.label(text="Road Width from")
        box.prop(st, "use_mesh")
        box.prop(st, "use_aiw")
        for p in ("road_names", "kerb_names"):
            row = box.row(align=True)
            row.prop(st, p)
            row.operator(RF2_OT_rdtgen_names.bl_idname, text="", icon="RESTRICT_SELECT_OFF").target = p
        box = l.box()
        box.prop(st, "dust")
        if st.dust == "NEW":
            for p in ("dust_strength", "dust_width", "dust_noise", "dust_kerb", "dust_soft", "dust_line"):
                box.prop(st, p)
        box = l.box()
        box.prop(st, "rubber")
        if st.rubber == "NEW":
            for p in ("fast", "side", "load", "rubber_strength", "rubber_width"):
                box.prop(st, p)
        box = l.box()
        for p in ("pit", "crossings", "puddles", "size", "coverage", "assign"):
            box.prop(st, p)
        l.operator(EXPORT_OT_rf2_rdt.bl_idname, icon="BRUSH_DATA")


props = (RF2TrackTools,)
classes = VIS.classes + (VIEW3D_PT_rf2_scene, EXPORT_OT_rf2_rdt, RF2_OT_rdtgen_names, VIEW3D_PT_rf2_rdtgen)
