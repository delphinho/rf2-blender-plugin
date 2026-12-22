"""Assetto Corsa -> rFactor 2: turn KN5 nodes and their animation into GMT style meshes with bones
and ANM keys. numpy only.

An rF2 animated object is one skinned mesh, so an animated AC node with everything below it becomes
one mesh; every part that moves on its own becomes a rigid bone. ANM keys are the motion of a bone
relative to the bind pose, in the bone's own frame, with the parent motion already included:
    v' = v @ inv(M) @ D @ M          (row vectors, GMT space)
"""

import fnmatch
import struct

import numpy as np

from . import ac_kn5 as AC
from . import gmt_format as G

F4 = np.diag([1.0, 1.0, -1.0, 1.0])          # AC space <-> GMT space
FPS = 30.0
SCENE_ROOT = "SCENE ROOT"


def bone_record(index, name, M):
    r = bytearray(G.BONE_SIZE)
    struct.pack_into("<IIi", r, 0, 0, index, -1)
    raw = name.encode("latin-1", "replace")[:31]
    r[12:12 + len(raw)] = raw
    struct.pack_into("<I", r, 64, 1)
    struct.pack_into("<16f", r, 68, *np.asarray(M).ravel())
    struct.pack_into("<I", r, 132, 1)
    struct.pack_into("<16f", r, 136, *np.linalg.inv(M).ravel())
    struct.pack_into("<I", r, 200, 2)
    struct.pack_into("<3f", r, 228, 1, 1, 1)
    return bytes(r)


def meshes_under(node, include_hidden=False):
    return [n for n in node.walk() if n.kind == "mesh" and n.active and len(n.idx)
            and (include_hidden or n.visible)]


def mesh_arrays(node):
    """World space mesh in Blender axes: positions, normals, uvs (V up), triangles."""
    W = node.world() @ F4
    p = np.c_[node.pos, np.ones(len(node.pos))] @ W
    N = np.linalg.inv(W[:3, :3]).T
    nrm = node.nrm @ N
    ln = np.linalg.norm(nrm, axis=1)
    ln[ln < 1e-12] = 1.0
    pos = p[:, [0, 2, 1]]
    nrm = (nrm / ln[:, None])[:, [0, 2, 1]]
    tri = node.idx.copy()
    fn = np.cross(pos[tri[:, 1]] - pos[tri[:, 0]], pos[tri[:, 2]] - pos[tri[:, 0]])
    if float((fn * nrm[tri].sum(1)).sum()) < 0:      # winding must agree with the normals
        tri = tri[:, [0, 2, 1]]
    uv = node.uv.copy()
    uv[:, 1] = 1.0 - uv[:, 1]
    return pos, nrm, uv, tri


def _disc(node):
    """(centre, unit normal) of a flat, round mesh in its own space, else None (scrolled textures
    are also used for flat things that must not turn, such as foam on water)."""
    c = node.pos.mean(0)
    _u, s, vt = np.linalg.svd(node.pos - c, full_matrices=False)
    if s[1] < 1e-12 or s[2] / s[1] > 0.05 or s[0] / s[1] > 1.2:
        return None
    return (node.pos.min(0) + node.pos.max(0)) / 2.0, vt[2]


class Spin:
    def __init__(self, axis, centre):
        a = np.asarray(axis, float)
        self.axis = a / max(np.linalg.norm(a), 1e-12)
        self.centre = np.asarray(centre, float)

    def matrix(self, angle):
        """Rotation about the axis, row-vector 4x4, in the node's own space."""
        q = np.r_[np.sin(angle / 2) * self.axis, np.cos(angle / 2)]
        m = np.eye(4)
        m[:3, :3] = AC.quat_matrix(q)
        m[3, :3] = self.centre - self.centre @ m[:3, :3]
        return m


def find_spins(root, specs, flows, materials):
    """{id(node): Spin}: nodes that turn on the spot, from the wind animations and from flat discs
    whose texture is scrolled by the shader."""
    spins = {}
    for s in specs:
        if s.spin_axis is None or s.ksanim:
            continue
        n = root.find(s.node)
        if n is not None:
            spins[id(n)] = Spin(s.spin_axis, (0, 0, 0))
    for n in root.walk():
        if n.kind != "mesh" or not 0 <= n.material < len(materials):
            continue
        mname = materials[n.material]["name"].lower()
        if not any(fnmatch.fnmatchcase(mname, pat.lower()) for pat, _u, _v in flows):
            continue
        pl = _disc(n)
        if pl is None:
            continue
        target = n.parent if n.parent is not None and len(n.parent.children) == 1 else n
        if id(target) not in spins:
            c, axis = pl
            up = axis @ n.world()[:3, :3]
            if abs(up[1]) > 1e-6 and up[1] < 0:       # same sense for a disc and its hub
                axis = -axis
            spins[id(target)] = Spin(axis, c)
    return spins


class Animated:
    """Result of convert_animated()."""

    def __init__(self, name):
        self.name = name
        self.pos = self.nrm = self.uv = self.tri = None
        self.tri_material = None         # index into materials
        self.materials = []              # KN5 material indices
        self.bone_of_vertex = None
        self.bone_names = []
        self.bone_table = b""
        self.anm = None
        self.bounds = None               # (min, max) of the whole motion, Blender axes
        self.warnings = []


def _bone_name(name, used):
    base = "".join(c if c.isalnum() or c in "_-" else "_" for c in name).upper()[:27] or "BONE"
    n, i = base, 1
    while n in used:
        i += 1
        n = "%s_%d" % (base, i)
    used.add(n)
    return n


def convert_animated(kn5, top, tracks, duration, spins, cubic=False, rev_per_s=4.0, name=None,
                     include_hidden=False):
    """top: the animated node; tracks: {node name: (n,4,4)} from the KSANIM (may be empty for a part
    that only spins). Returns an Animated or None if there is nothing to draw."""
    meshes = meshes_under(top, include_hidden)
    if not meshes:
        return None
    out = Animated(name or top.name)
    low = {k.lower(): v for k, v in tracks.items()}
    if duration <= 0:
        # keys at 30 fps, as rF2 has no duration of its own; spinning parts get a short whole loop
        nk = max([len(v) for v in low.values()] or [0])
        duration = nk / FPS if nk > 1 else 2.0 / max(rev_per_s, 0.01)
    nk = max(2, int(round(duration * FPS)))
    times = np.arange(nk) * (duration / nk)

    # which nodes move on their own
    moving = {}
    for n in top.walk():
        if n.kind != "transform":
            continue
        t = low.get(n.name.lower())
        if t is not None and np.abs(t - t[0]).max() > 1e-5:
            moving[id(n)] = t
    bone_nodes = [n for n in top.walk() if n is top or id(n) in moving or id(n) in spins]

    def owner(n):
        while n is not top and id(n) not in moving and id(n) not in spins:
            n = n.parent
        return n

    # whole turns per loop
    turns = max(1, int(round(rev_per_s * duration)))

    parent_W = top.parent.world() if top.parent is not None else np.eye(4)
    local = {}

    def locals_of(n):
        """(nk,4,4) matrices of node n (row form)."""
        if id(n) not in local:
            t = moving.get(id(n))
            m = np.repeat((n.matrix if n.kind == "transform" else np.eye(4))[None], nk, 0)
            if t is not None:
                m = AC.sample_track(t, times, duration, cubic)
            sp = spins.get(id(n))
            if sp is not None:
                rot = np.array([sp.matrix(2 * np.pi * turns * k / nk) for k in range(nk)])
                m = rot @ m
            local[id(n)] = m
        return local[id(n)]

    world = {}

    def world_of(n):
        if id(n) not in world:
            up = np.repeat(parent_W[None], nk, 0) if n is top else world_of(n.parent)
            world[id(n)] = locals_of(n) @ up
        return world[id(n)]

    used = set()
    table = b""
    bones = []
    index = {}
    for i, n in enumerate(bone_nodes):
        W0 = n.world()
        # rigid bind frame at the node (or the centre it turns about)
        _t, R, _s = AC.decompose(W0)
        if np.linalg.det(R) < 0:
            R = -R
        M = np.eye(4)
        M[:3, :3] = F4[:3, :3] @ R @ F4[:3, :3]
        pivot = np.array([0, 0, 0, 1.0])
        if id(n) in spins:
            pivot[:3] = spins[id(n)].centre
        M[3, :3] = (pivot @ W0 @ F4)[:3]
        Mi = np.linalg.inv(M)
        X = F4 @ np.linalg.inv(W0) @ world_of(n) @ F4          # bind world -> world at time t
        D = M @ X @ Mi
        A = D[:, :3, :3]
        err = np.abs(A @ A.transpose(0, 2, 1) - np.eye(3)).max()
        if err > 0.01:
            out.warnings.append("%s: animated scale is not possible in rF2, ignored" % n.name)
        U, _s, Vt = np.linalg.svd(A)
        A = U @ Vt
        keys = np.zeros((nk, 11))
        keys[:, 0] = np.arange(nk) / FPS
        keys[:, 1:4] = D[:, 3, :3]
        prev = None
        for k in range(nk):
            q = AC.matrix_quat(A[k].T)
            if prev is not None and np.dot(q, prev) < 0:
                q = -q
            keys[k, 7:11] = prev = q
        bn = _bone_name(n.name, used)
        index[id(n)] = i
        table += bone_record(i, bn, M)
        par = SCENE_ROOT if n is top else bones[index[id(owner(n.parent))]]["name"]
        bones.append({"name": bn, "parent": par, "index": i, "keys": keys, "_X": X})

    # opaque parts first, see-through ones last
    def order(m):
        mat = kn5.materials[m.material] if 0 <= m.material < len(kn5.materials) else {}
        return (1 if mat.get("blend") == 1 else 0)
    meshes = sorted(meshes, key=order)
    P, N, UV, T, TM, BV = [], [], [], [], [], []
    base = 0
    for m in meshes:
        pos, nrm, uv, tri = mesh_arrays(m)
        if m.material not in out.materials:
            out.materials.append(m.material)
        P.append(pos); N.append(nrm); UV.append(uv); T.append(tri + base)
        TM.append(np.full(len(tri), out.materials.index(m.material)))
        BV.append(np.full(len(pos), index[id(owner(m))]))
        base += len(pos)
    out.pos, out.nrm, out.uv = np.concatenate(P), np.concatenate(N), np.concatenate(UV)
    out.tri, out.tri_material = np.concatenate(T), np.concatenate(TM)
    out.bone_of_vertex = np.concatenate(BV)
    if base > G.MAX_VERTS:
        out.warnings.append("%s: %d vertices, more than the %d one GMT can hold" % (out.name, base, G.MAX_VERTS))
    out.bone_names = [b["name"] for b in bones]
    out.bone_table = table

    # box of the whole motion
    lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
    for i, b in enumerate(bones):
        v = out.pos[out.bone_of_vertex == i]
        X = b.pop("_X")
        if not len(v):
            continue
        a, z = v.min(0), v.max(0)
        c = np.array([(x, y, w, 1.0) for x in (a[0], z[0]) for y in (a[2], z[2]) for w in (a[1], z[1])])
        w = (c @ X)[..., :3].reshape(-1, 3)
        lo, hi = np.minimum(lo, w.min(0)), np.maximum(hi, w.max(0))
    out.bounds = (lo[[0, 2, 1]], hi[[0, 2, 1]])
    out.anm = {"name": out.name, "type": 1, "fps": FPS, "duration": nk / FPS, "count": len(bones),
               "bones": bones}
    return out


def to_gmt_mesh(name, pos, nrm, uv, tri, tri_material, materials, bone_table=b"", bone_of_vertex=None,
                lod_out=0.0):
    """GMTMesh (Blender axes), as gmt_format.parse_gmt would return it."""
    m = G.GMTMesh()
    m.name = name
    m.positions = pos.astype(np.float32)
    m.normals = nrm.astype(np.float32)
    m.colors = np.ones((len(pos), 4), np.float32)
    m.uvs = [uv.astype(np.float32)]
    m.triangles = tri.astype(np.int32)
    m.tri_material = tri_material.astype(np.int32)
    m.materials = materials
    m.lod_out = lod_out
    m.flags = G.FORMAT_FLAGS
    if bone_table:
        m.flags |= G.SKINNED_FLAG
        m.bone_table = bone_table
        m.bone_names = G.bone_names(bone_table)
        sk = np.zeros((len(pos), 8), np.uint8)
        sk[:, 0] = bone_of_vertex
        sk[:, 4] = 255
        sk[:, 7] = 1
        m.skin = sk
    return m
