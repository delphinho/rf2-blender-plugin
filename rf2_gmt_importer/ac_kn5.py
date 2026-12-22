"""Readers for Assetto Corsa model files: KN5 models, KSANIM animations and the INI files that
place and animate them. Pure Python + numpy (no bpy), so it can be tested outside Blender.

Conventions
-----------
KN5 matrices are D3D style 4x4 row-vector matrices (translation in the last row); a node's world
matrix is  local @ parent_world.  KSANIM v2 keys are quaternion (x, y, z, w), translation and
scale; the local matrix of a key is  S @ R @ T  with R the row form of the quaternion.
AC is Y-up. rFactor 2 GMT space is the same with Z negated (GMT = AC * (1, 1, -1)).
"""

import os
import re
import struct

import numpy as np

KN5_MAGIC = b"sc6969"


class KN5Error(Exception):
    pass


class _Reader:
    def __init__(self, data):
        self.b = data
        self.o = 0

    def i32(self):
        v = struct.unpack_from("<i", self.b, self.o)[0]
        self.o += 4
        return v

    def u8(self):
        v = self.b[self.o]
        self.o += 1
        return v

    def f32(self, n=1):
        v = struct.unpack_from("<%df" % n, self.b, self.o)
        self.o += 4 * n
        return v if n > 1 else v[0]

    def string(self):
        n = self.i32()
        if n < 0 or n > 1 << 20:
            raise KN5Error("bad string length at %d" % (self.o - 4))
        v = self.b[self.o:self.o + n].decode("latin-1")
        self.o += n
        return v

    def raw(self, n):
        if n < 0 or self.o + n > len(self.b):
            raise KN5Error("unexpected end of file at %d" % self.o)
        v = self.b[self.o:self.o + n]
        self.o += n
        return v


# ---------------------------------------------------------------------------
# KN5
# ---------------------------------------------------------------------------

def quat_matrix(q):
    """Quaternion (x, y, z, w) -> 3x3 rotation, row-vector form (v' = v @ R)."""
    x, y, z, w = [float(c) for c in q]
    n = x * x + y * y + z * z + w * w
    if n < 1e-12:
        return np.eye(3)
    s = 2.0 / n
    c = np.array([
        [1 - s * (y * y + z * z), s * (x * y - z * w), s * (x * z + y * w)],
        [s * (x * y + z * w), 1 - s * (x * x + z * z), s * (y * z - x * w)],
        [s * (x * z - y * w), s * (y * z + x * w), 1 - s * (x * x + y * y)],
    ])
    return c.T


def matrix_quat(R):
    """3x3 row-vector rotation -> quaternion (x, y, z, w)."""
    m = np.asarray(R, float).T            # column form
    t = m[0, 0] + m[1, 1] + m[2, 2]
    if t > 0:
        s = np.sqrt(t + 1.0) * 2
        w, x, y, z = 0.25 * s, (m[2, 1] - m[1, 2]) / s, (m[0, 2] - m[2, 0]) / s, (m[1, 0] - m[0, 1]) / s
    elif m[0, 0] > m[1, 1] and m[0, 0] > m[2, 2]:
        s = np.sqrt(1.0 + m[0, 0] - m[1, 1] - m[2, 2]) * 2
        w, x, y, z = (m[2, 1] - m[1, 2]) / s, 0.25 * s, (m[0, 1] + m[1, 0]) / s, (m[0, 2] + m[2, 0]) / s
    elif m[1, 1] > m[2, 2]:
        s = np.sqrt(1.0 + m[1, 1] - m[0, 0] - m[2, 2]) * 2
        w, x, y, z = (m[0, 2] - m[2, 0]) / s, (m[0, 1] + m[1, 0]) / s, 0.25 * s, (m[1, 2] + m[2, 1]) / s
    else:
        s = np.sqrt(1.0 + m[2, 2] - m[0, 0] - m[1, 1]) * 2
        w, x, y, z = (m[1, 0] - m[0, 1]) / s, (m[0, 2] + m[2, 0]) / s, (m[1, 2] + m[2, 1]) / s, 0.25 * s
    q = np.array([x, y, z, w])
    return q / np.linalg.norm(q)


class Node:
    """One KN5 node. kind: 'transform', 'mesh' or 'skinned'."""

    def __init__(self, kind, name):
        self.kind = kind
        self.name = name
        self.children = []
        self.parent = None
        self.active = True
        self.matrix = np.eye(4)          # transforms only
        # meshes
        self.pos = self.nrm = self.uv = None
        self.idx = None
        self.material = -1
        self.visible = True
        self.cast_shadows = True
        self.transparent = False
        self.lod_in = self.lod_out = 0.0
        self.bones = []                  # skinned: [(name, bind matrix)]
        self.weights = self.bone_idx = None

    def walk(self):
        yield self
        for c in self.children:
            yield from c.walk()

    def find(self, name):
        low = name.lower()
        for n in self.walk():
            if n.name.lower() == low:
                return n
        return None

    def world(self):
        m = np.eye(4)
        n = self
        while n is not None:
            if n.kind == "transform":
                m = m @ n.matrix
            n = n.parent
        return m

    def __repr__(self):
        return "<%s %s>" % (self.kind, self.name)


class KN5:
    def __init__(self):
        self.version = 0
        self.textures = []       # [{'name', 'data'}]
        self.materials = []      # [{'name', 'shader', 'blend', 'alpha_tested', 'props', 'maps'}]
        self.root = None
        self.path = ""


def read_kn5(path, load_textures=True):
    with open(path, "rb") as fh:
        data = fh.read()
    if data[:6] != KN5_MAGIC:
        raise KN5Error("%s is not a KN5 model (or it is encrypted)" % os.path.basename(path))
    r = _Reader(data)
    r.o = 6
    k = KN5()
    k.path = path
    k.version = r.i32()
    if k.version > 6:
        raise KN5Error("KN5 version %d is not supported" % k.version)
    if k.version > 5:
        r.i32()
    for _ in range(r.i32()):
        r.i32()
        name = r.string()
        size = r.i32()
        blob = r.raw(size)
        k.textures.append({"name": name, "data": blob if load_textures else None, "size": size})
    for _ in range(r.i32()):
        m = {"name": r.string(), "shader": r.string()}
        m["blend"] = r.u8()
        m["alpha_tested"] = bool(r.u8())
        if k.version > 4:
            m["depth"] = r.i32()
        props = {}
        for _ in range(r.i32()):
            pname = r.string()
            props[pname] = (r.f32(), r.f32(2), r.f32(3), r.f32(4))
        m["props"] = props
        maps = {}
        for _ in range(r.i32()):
            mname = r.string()
            slot = r.i32()
            maps[mname] = r.string()
        m["maps"] = maps
        k.materials.append(m)

    def node(parent):
        cls = r.i32()
        name = r.string()
        nchild = r.i32()
        active = r.u8()
        kind = {1: "transform", 2: "mesh", 3: "skinned"}.get(cls)
        if kind is None:
            raise KN5Error("unknown node type %d at byte %d" % (cls, r.o))
        n = Node(kind, name)
        n.parent = parent
        n.active = bool(active)
        if cls == 1:
            n.matrix = np.array(r.f32(16), float).reshape(4, 4)
        else:
            n.cast_shadows, n.visible, n.transparent = bool(r.u8()), bool(r.u8()), bool(r.u8())
            if cls == 3:
                for _ in range(r.i32()):
                    n.bones.append((r.string(), np.array(r.f32(16), float).reshape(4, 4)))
            nv = r.i32()
            stride = 11 if cls == 2 else 19
            v = np.frombuffer(r.raw(nv * stride * 4), "<f4").reshape(nv, stride).astype(np.float64)
            n.pos, n.nrm, n.uv = v[:, 0:3], v[:, 3:6], v[:, 6:8]
            if cls == 3:
                n.weights, n.bone_idx = v[:, 11:15], v[:, 15:19].astype(np.int64)
            ni = r.i32()
            n.idx = np.frombuffer(r.raw(ni * 2), "<u2").astype(np.int64).reshape(-1, 3)
            n.material = r.i32()
            r.i32()                                  # layer
            if cls == 2:
                n.lod_in, n.lod_out = r.f32(), r.f32()
                r.f32(4)                             # bounding sphere
                n.visible = bool(r.u8()) and n.visible   # renderable
            else:
                r.raw(8)
        for _ in range(nchild):
            n.children.append(node(n))
        return n

    k.root = node(None)
    return k


# ---------------------------------------------------------------------------
# KSANIM
# ---------------------------------------------------------------------------

def read_ksanim(path):
    """{node name: (n,4,4) local matrices}."""
    with open(path, "rb") as fh:
        data = fh.read()
    r = _Reader(data)
    ver = r.i32()
    if ver not in (1, 2):
        raise KN5Error("%s: KSANIM version %d is not supported" % (os.path.basename(path), ver))
    out = {}
    for _ in range(r.i32()):
        name = r.string()
        n = r.i32()
        if ver == 1:
            m = np.frombuffer(r.raw(n * 64), "<f4").reshape(n, 4, 4).astype(np.float64)
        else:
            k = np.frombuffer(r.raw(n * 40), "<f4").reshape(n, 10).astype(np.float64)
            m = np.zeros((n, 4, 4))
            for i in range(n):
                m[i, :3, :3] = np.diag(k[i, 7:10]) @ quat_matrix(k[i, 0:4])
                m[i, 3, :3] = k[i, 4:7]
                m[i, 3, 3] = 1.0
        out[name] = m
    return out


def decompose(m):
    """Row matrix -> (translation, rotation 3x3, scale)."""
    s = np.linalg.norm(m[:3, :3], axis=1)
    s[s < 1e-12] = 1.0
    R = m[:3, :3] / s[:, None]
    U, _, Vt = np.linalg.svd(R)
    R = U @ Vt
    return m[3, :3].copy(), R, s


def compose(t, R, s):
    m = np.eye(4)
    m[:3, :3] = np.diag(s) @ R
    m[3, :3] = t
    return m


def _slerp(q0, q1, f):
    d = float(np.dot(q0, q1))
    if d < 0:
        q1, d = -q1, -d
    if d > 0.9995:
        q = q0 + f * (q1 - q0)
    else:
        a = np.arccos(d)
        q = (np.sin((1 - f) * a) * q0 + np.sin(f * a) * q1) / np.sin(a)
    return q / np.linalg.norm(q)


def sample_track(mats, times, duration, cubic=False):
    """Sample one node's key matrices at `times` (seconds). The keys are spread evenly over
    `duration` and loop. A last key equal to the first is treated as the loop end."""
    n = len(mats)
    if n == 0:
        return None
    if n == 1:
        return np.repeat(mats[:1], len(times), 0)
    keys = mats
    closing = np.allclose(mats[0], mats[-1], atol=1e-5)
    if closing:
        keys = mats[:-1]
    n = len(keys)
    parts = [decompose(m) for m in keys]
    T = np.array([p[0] for p in parts])
    Q = np.array([matrix_quat(p[1]) for p in parts])
    S = np.array([p[2] for p in parts])
    for i in range(1, n):                      # keep quaternion signs continuous
        if np.dot(Q[i], Q[i - 1]) < 0:
            Q[i] = -Q[i]
    out = np.zeros((len(times), 4, 4))
    for j, t in enumerate(times):
        u = (float(t) % duration) / duration * n
        i0 = int(np.floor(u)) % n
        f = u - np.floor(u)
        i1 = (i0 + 1) % n
        if cubic:
            p0, p1, p2, p3 = T[(i0 - 1) % n], T[i0], T[i1], T[(i0 + 2) % n]
            pos = 0.5 * ((2 * p1) + (-p0 + p2) * f + (2 * p0 - 5 * p1 + 4 * p2 - p3) * f * f
                         + (-p0 + 3 * p1 - 3 * p2 + p3) * f ** 3)
        else:
            pos = T[i0] + f * (T[i1] - T[i0])
        if cubic:
            c = []
            for m in (i0 - 1, i0, i1, i0 + 2):
                qm = Q[m % n]
                c.append(-qm if np.dot(qm, Q[i0]) < 0 else qm)
            q = 0.5 * ((2 * c[1]) + (-c[0] + c[2]) * f + (2 * c[0] - 5 * c[1] + 4 * c[2] - c[3]) * f * f
                       + (-c[0] + 3 * c[1] - 3 * c[2] + c[3]) * f ** 3)
            q = q / np.linalg.norm(q)
        else:
            q = _slerp(Q[i0], Q[i1], f)
        sc = S[i0] + f * (S[i1] - S[i0])
        out[j] = compose(pos, quat_matrix(q), sc)
    return out


# ---------------------------------------------------------------------------
# INI (models_*.ini and CSP ext_config.ini)
# ---------------------------------------------------------------------------

def read_ini(path):
    """[(section, {KEY: value})] in file order; repeated sections such as [ANIMATED_...] are kept
    apart. Comments after ';' '#' or '//' are dropped."""
    out = []
    cur = None
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = re.split(r"\s*(?:;|#|//)", line, 1)[0].strip()
            if not line:
                continue
            if line.startswith("[") and line.endswith("]"):
                cur = {}
                out.append((line[1:-1].strip(), cur))
            elif "=" in line and cur is not None:
                k, v = line.split("=", 1)
                cur[k.strip().upper()] = v.strip()
    return out


def _floats(text, n=None):
    vals = [float(x) for x in re.split(r"[,\s]+", text.strip()) if x]
    return vals if n is None else (vals + [0.0] * n)[:n]


class AnimSpec:
    """One animated node from ext_config.ini."""

    def __init__(self, node):
        self.node = node
        self.ksanim = ""            # file name
        self.duration = 0.0
        self.cubic = False
        self.spin_axis = None       # WINDMILL: local axis
        self.spin_speed = 0.0
        self.unsupported = ""       # e.g. MOVE_ALONG, WEATHERVANE

    def __repr__(self):
        return "<AnimSpec %s %s %s>" % (self.node, self.ksanim or "", self.unsupported)


def ext_config_animations(path):
    """Animated nodes declared in a Custom Shaders Patch ext_config.ini."""
    specs = []
    for sec, kv in read_ini(path):
        if not sec.upper().startswith("ANIMATED_"):
            continue
        node = kv.get("NODE") or kv.get("NODES") or ""
        if not node:
            continue
        for name in [x.strip() for x in node.split(",") if x.strip()]:
            s = AnimSpec(name)
            s.ksanim = kv.get("ANIMATION", "")
            try:
                s.duration = float(kv.get("DURATION", "0") or 0)
            except ValueError:
                s.duration = 0.0
            s.cubic = kv.get("CUBIC_INTERPOLATION", "0").strip() not in ("0", "")
            vane = any(k.startswith("WEATHERVANE") for k in kv)     # follows the wind: no fixed motion
            if vane and not s.ksanim:
                s.unsupported = "WEATHERVANE"
            elif "SPIN_AXIS" in kv or "WINDMILL_DIR" in kv:
                s.spin_axis = _floats(kv.get("SPIN_AXIS", "0,0,1"), 3)
                try:
                    s.spin_speed = float(kv.get("SPEED_MULT", "1") or 1)
                except ValueError:
                    s.spin_speed = 1.0
            for key in ("MOVE_ALONG", "ROTATE_AROUND"):
                if key in kv and not s.ksanim:
                    s.unsupported = key
            specs.append(s)
    return specs


def ext_config_uv_flow(path):
    """[(material pattern, u speed, v speed)] of materials whose texture is scrolled by a shader
    (stPerPixelNM_UVflow) - used for rotor discs, which turn that way instead of being animated."""
    out = []
    for _sec, kv in read_ini(path):
        if "UVFLOW" not in kv.get("SHADER", "").upper():
            continue
        speed = (0.0, 0.0)
        for k, v in kv.items():
            if k.startswith("PROP_"):
                parts = [x.strip() for x in v.split(",")]
                if parts[0].lower() == "offsetnmspeed":
                    try:
                        speed = tuple(_floats(",".join(parts[1:]), 2))
                    except ValueError:
                        pass
        for m in kv.get("MATERIALS", "").split(","):
            if m.strip():
                out.append((m.strip().replace("?", "*"), speed[0], speed[1]))
    return out


def find_ext_config(kn5_path):
    """ext_config.ini of the track a KN5 belongs to (searched upwards a few levels)."""
    d = os.path.dirname(os.path.abspath(kn5_path))
    for _ in range(3):
        for cand in (os.path.join(d, "extension", "ext_config.ini"), os.path.join(d, "ext_config.ini")):
            if os.path.isfile(cand):
                return cand
        d = os.path.dirname(d)
    return ""


def find_ksanim(name, kn5_path, ext_config=""):
    dirs = []
    for base in (ext_config, kn5_path):
        if base:
            d = os.path.dirname(os.path.abspath(base))
            dirs += [d, os.path.join(d, "animations"), os.path.join(d, "extension"),
                     os.path.join(os.path.dirname(d), "animations")]
    low = name.lower()
    for d in dirs:
        if not os.path.isdir(d):
            continue
        for f in os.listdir(d):
            if f.lower() == low:
                return os.path.join(d, f)
    return ""
