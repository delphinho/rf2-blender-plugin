# SPDX-License-Identifier: GPL-3.0-or-later
"""
Reader for rFactor 2 / gMotor2 GMT mesh files (unencrypted, as written by
3DSimEd and the ISI/S397 exporters).

The layout was reverse engineered from sample files. Offsets in the header are
counted from byte 4 of the file (i.e. absolute = stored + 4).

    0x000  u32   offset of material block (rel. +4)
    0x004  u32   format flags (0x04000020 seen)
    0x008  8x vec3 bounding box corners
    ...
    0x13C  u32   vertex count
    0x140  u32   vertex buffer offset (rel. +4)
    0x144  u32   index count (u16 indices)
    0x148  u32   index buffer offset (rel. +4)
    0x14C  u32   section count
    0x150  u32   section table offset (rel. +4)   (156 bytes per section)
    0x164  u32   bone count (skinned meshes, format flag 0x4000)
    0x168  u32   bone table offset (rel. +4); equals the vertex offset when there are no bones
    0x17C  char[64] object name

Section (156 bytes):  u32 flags, nverts, ?, nindices, ?, ?, vstart, ?, istart,
                      material index, ...   Indices are relative to vstart.

Vertex (96 bytes):  pos f32x3, normal f32x3, colour u32 (D3DCOLOR, BGRA),
                    u32 0, 4x u8 bone index, 3x u8 weight + u8 influence count
                    (skinned meshes; static: 0 0 0 0 / 255 0 0 1),
                    tangent f32x3, binormal f32x3,
                    4x uv f32x2

Coordinates are left handed, Y up (Direct3D). Blender = (x, z, y).
"""

import re
import struct

try:
    import numpy as np
except ImportError:  # Blender always ships numpy; this is only for safety
    np = None

VERTEX_SIZE = 96
SECTION_SIZE = 156
BONE_SIZE = 240
# bone record (240 bytes): u32 0, u32 index, i32 parent @8 (-1 in all known files), name char[52] @12,
# u32 1, bind matrix (bone -> GMT space, D3D row vectors) @68, u32 1, its inverse @136,
# u32 2, 6 floats (0), scale f32x3 (1) @228
_BONE_PARENT, _BONE_NAME, _BONE_M, _BONE_MINV = 8, 12, 68, 136
HEADER_MIN = 0x1BC
SECTION_OFFSET = 0x374    # stored value (relative to byte 4)

_TEX_EXT = re.compile(rb"[\x20-\x7e]{1,63}?\.(?:dds|DDS|tga|TGA|bmp|BMP|png|PNG|jpg|JPG|jpeg|JPEG)\x00")


class GMTError(Exception):
    pass


class GMTSection:
    __slots__ = ("flags", "num_verts", "num_indices", "vert_start", "index_start", "material_index",
                 "palette")

    def __init__(self, flags, nv, ni, vs, is_, mi, palette=None):
        self.palette = palette          # skinned: global bone id per section-local bone index
        self.flags = flags
        self.num_verts = nv
        self.num_indices = ni
        self.vert_start = vs
        self.index_start = is_
        self.material_index = mi


CHROMAKEY = 0x80          # texture flag: alpha cutout (CUBETF_CHROMAKEY)
TEX0_FLAGS = 0x144        # first texture's flags inside a material block


class GMTMaterial:
    __slots__ = ("name", "shader", "textures", "raw")

    @property
    def cutout(self):
        return block_cutout(self.raw)

    @property
    def blended(self):
        """Alpha blended (glass, decals): source and destination blend are SRCALPHA / INVSRCALPHA."""
        return len(self.raw) >= 0x8C and struct.unpack_from("<2I", self.raw, 0x84) == (5, 6)

    @property
    def spec_power(self):
        return struct.unpack_from("<f", self.raw, 0x8C)[0] if len(self.raw) >= 0x90 else 1.0

    def __init__(self, name, shader, textures, raw=b""):
        self.name = name
        self.shader = shader
        self.textures = textures
        self.raw = raw  # original material block bytes (for lossless export)

    def __repr__(self):
        return "GMTMaterial(%r, %r, %r)" % (self.name, self.shader, self.textures)


class GMTMesh:
    """Parsed GMT. Arrays are numpy arrays in *Blender* space (Z up)."""

    def __init__(self):
        self.name = ""
        self.positions = None   # (n,3) float32
        self.normals = None     # (n,3) float32
        self.tangents = self.binormals = None   # (n,3) float32, GMT space
        self.colors = None      # (n,4) float32 0..1 RGBA
        self.uvs = []           # list of (n,2) float32, V already flipped
        self.triangles = None   # (m,3) int32, absolute vertex indices
        self.tri_material = None  # (m,) int32
        self.materials = []
        self.sections = []
        self.flags = 0
        self.lod_out = 500.0
        self.lod_in = 0.0
        self.pivot = (0.0, 0.0, 0.0)    # GMT space; moveable objects: vertices are relative to origin+pivot
        self.origin = (0.0, 0.0, 0.0)
        self.bone_table = b""           # raw bone records (skinned meshes), BONE_SIZE bytes each
        self.bone_names = []
        self.skin = None                # (n,8) uint8: 4 bone indices, 3 weights, influence count

    @property
    def skinned(self):
        return bool(self.bone_table)


def _cstr(data, off, size=64):
    raw = data[off:off + size]
    end = raw.find(b"\0")
    if end >= 0:
        raw = raw[:end]
    return raw.decode("latin-1", "replace")


def _is_name_field(data, off, size=64):
    """A zero padded printable ASCII string of length >= 1 filling `size` bytes."""
    if off < 0 or off + size > len(data):
        return False
    raw = data[off:off + size]
    end = raw.find(b"\0")
    if end <= 0:
        return False
    if any(c < 0x20 or c > 0x7e for c in raw[:end]):
        return False
    return not any(raw[end:])


def _is_empty_field(data, off, size=64):
    return off + size <= len(data) and not any(data[off:off + size])


def _is_texture_name(data, off, size=64):
    """An image file name; some exporters leave leftover memory behind the terminating zero."""
    return _TEX_EXT.match(data, off, off + size) is not None


_NAME = re.compile(rb"[\x20-\x7e]{1,63}\x00")
_SHADER = re.compile(rb"L2[A-Z0-9_]{2,61}\x00")


def _looks_like_material(data, off):
    if off + 0x104 > len(data):
        return False
    ntex = struct.unpack_from("<I", data, off + 0x100)[0]
    if ntex > 16:
        return False
    # fields may carry leftover memory behind the zero if shader and texture are clearly what they should be
    if (_NAME.match(data, off, off + 64) and _SHADER.match(data, off + 0x94, off + 0x94 + 64)
            and (ntex == 0 or _is_texture_name(data, off + 0x104))):
        return True
    if not _is_name_field(data, off):
        return False
    # shader name may be empty (seen in some exporter output)
    if not (_is_name_field(data, off + 0x94) or _is_empty_field(data, off + 0x94)):
        return False
    return ntex == 0 or _is_name_field(data, off + 0x104)


def _parse_materials(data, off, count):
    mats = []
    starts = []
    pos = off
    for i in range(count):
        if not _looks_like_material(data, pos):
            # resync: scan forward for the next plausible material header
            p = pos
            limit = len(data) - 0x104
            while p <= limit and not _looks_like_material(data, p):
                p += 4
            if p > limit:
                break
            pos = p
        starts.append(pos)
        # find start of the following material (variable sized blocks)
        nxt = pos + 0x104 + 64
        limit = len(data) - 0x104
        if i < count - 1:
            while nxt <= limit and not _looks_like_material(data, nxt):
                nxt += 4
            if nxt > limit:
                nxt = len(data)
        else:
            nxt = len(data)
        name = _cstr(data, pos)
        shader = _cstr(data, pos + 0x94)
        ntex = struct.unpack_from("<I", data, pos + 0x100)[0]
        textures = []
        if ntex:
            first = _cstr(data, pos + 0x104)
            if first:
                textures.append(first)
            search_from = pos + 0x104 + 64
            for m in _TEX_EXT.finditer(data, search_from, nxt):
                if len(textures) >= ntex:
                    break
                # only accept names that start a 64 byte field after zero bytes
                if m.start() > 0 and data[m.start() - 1] != 0:
                    continue
                textures.append(m.group()[:-1].decode("latin-1"))
        mats.append(GMTMaterial(name, shader, textures, bytes(data[pos:nxt])))
        pos = nxt
    return mats


def read_gmt(path):
    with open(path, "rb") as fh:
        data = fh.read()
    return parse_gmt(data)


def packed_layout(data):
    """GMT bytes with header offsets that match the file.

    Some exporters write the offsets of a 64-bit memory layout (section offset 0x3C8 instead of 0x374,
    larger section / triangle / bone records) although the blocks themselves are stored as usual, one after
    the other. The offsets are then rebuilt from the block sizes; other files are returned unchanged."""
    nv, vo, ni, io, ns, so, nt, to, npl, po, nb, bo = struct.unpack_from("<12I", data, 0x13C)
    if so == SECTION_OFFSET or not nv or not ns:
        return data
    to2 = SECTION_OFFSET + ns * SECTION_SIZE
    po2 = to2 + nt * 32
    bo2 = po2 + npl * 16
    vo2 = bo2 + nb * BONE_SIZE
    io2 = vo2 + nv * VERTEX_SIZE
    end2 = io2 + ni * 2
    if end2 + 4 > len(data):
        return data
    sections = [list(struct.unpack_from("<25I", data, SECTION_OFFSET + 4 + s * SECTION_SIZE)) for s in range(ns)]
    pal = sum(e[23] for e in sections) if nb else 0
    mo = struct.unpack_from("<I", data, 0)[0]
    # only accept the file if everything adds up: vertex and index ranges, palettes, material block
    if (sum(e[1] for e in sections) != nv or sum(e[3] for e in sections) != ni or end2 + pal != mo
            or any(e[6] + e[1] > nv or e[8] + e[3] > ni for e in sections)):
        return data
    out = bytearray(data)
    struct.pack_into("<I", out, 4, struct.unpack_from("<I", data, 4)[0] | FORMAT_FLAGS)
    struct.pack_into("<12I", out, 0x13C, nv, vo2, ni, io2, ns, SECTION_OFFSET, nt, to2, npl, po2, nb, bo2)
    if nb:
        shift = end2 - (io + ni * 2)
        for s, e in enumerate(sections):
            if e[23]:
                struct.pack_into("<I", out, SECTION_OFFSET + 4 + s * SECTION_SIZE + 96, e[24] + shift)
    return bytes(out)


def parse_gmt(data):
    if np is None:
        raise GMTError("numpy is required")
    if len(data) < HEADER_MIN:
        raise GMTError("file too small to be a GMT")
    data = packed_layout(data)

    mat_off, flags = struct.unpack_from("<II", data, 0)
    nv, vo, ni, io, ns, so = struct.unpack_from("<6I", data, 0x13C)
    vo += 4
    io += 4
    so += 4
    mat_off += 4

    if nv == 0 or vo + nv * VERTEX_SIZE > len(data) or io + ni * 2 > len(data):
        raise GMTError(
            "cannot be read: the header offsets do not fit the file. Either it comes from an encrypted "
            "MAS archive or it is an unknown GMT variant.")

    # vertex stride sanity check: buffers are contiguous in all known files
    if io - vo != nv * VERTEX_SIZE:
        stride = (io - vo) / float(nv)
        raise GMTError("unsupported vertex format (stride %.2f bytes, expected 96)" % stride)

    mesh = GMTMesh()
    mesh.flags = flags
    mesh.name = _cstr(data, 0x17C)
    mesh.lod_in, mesh.lod_out = struct.unpack_from("<2f", data, 0x100)
    mesh.pivot = struct.unpack_from("<3f", data, 0x114)
    mesh.origin = struct.unpack_from("<3f", data, 0x120)

    vdt = np.dtype([
        ("pos", "<f4", 3), ("nrm", "<f4", 3), ("col", "<u1", 4), ("unk", "<u4", 3),
        ("tan", "<f4", 3), ("bin", "<f4", 3), ("uv", "<f4", (4, 2)),
    ])
    V = np.frombuffer(data, vdt, nv, vo)
    I = np.frombuffer(data, "<u2", ni, io).astype(np.int64)

    # D3D left-handed Y-up  ->  Blender right-handed Z-up: (x, y, z) -> (x, z, y)
    mesh.positions = np.ascontiguousarray(V["pos"][:, [0, 2, 1]], dtype=np.float32)
    nb, bo = struct.unpack_from("<2I", data, 0x164)
    if 0 < nb < 1024 and bo + 4 + nb * BONE_SIZE <= len(data):
        mesh.bone_table = bytes(data[bo + 4:bo + 4 + nb * BONE_SIZE])
        mesh.bone_names = bone_names(mesh.bone_table)
        mesh.skin = np.ascontiguousarray(V["unk"]).view(np.uint8).reshape(nv, 12)[:, 4:12].copy()
    nrm = V["nrm"][:, [0, 2, 1]].astype(np.float32)
    ln = np.linalg.norm(nrm, axis=1)
    bad = ln < 1e-8
    ln[bad] = 1.0
    nrm /= ln[:, None]
    nrm[bad] = (0.0, 0.0, 1.0)
    mesh.normals = np.ascontiguousarray(nrm)
    mesh.tangents, mesh.binormals = V["tan"].copy(), V["bin"].copy()

    col = V["col"].astype(np.float32) / 255.0          # B, G, R, A
    mesh.colors = np.ascontiguousarray(col[:, [2, 1, 0, 3]])

    uvs = []
    for k in range(4):
        uv = V["uv"][:, k, :].astype(np.float32).copy()
        uv[:, 1] = 1.0 - uv[:, 1]
        uvs.append(uv)
    # drop trailing all-zero UV sets (but always keep the first)
    while len(uvs) > 1 and not np.any(V["uv"][:, len(uvs) - 1, :]):
        uvs.pop()
    mesh.uvs = uvs

    # sections
    sections = []
    if ns and so + ns * SECTION_SIZE <= len(data):
        for s in range(ns):
            e = struct.unpack_from("<25I", data, so + s * SECTION_SIZE)
            pal = None
            if mesh.bone_table and 0 < e[23] <= 256 and e[24] + 4 + e[23] <= len(data):
                pal = np.frombuffer(data, np.uint8, e[23], e[24] + 4).copy()
            sections.append(GMTSection(e[0], e[1], e[3], e[6], e[8], e[9], pal))
    if not sections:
        sections = [GMTSection(0, nv, ni, 0, 0, 0)]
    mesh.sections = sections
    if mesh.skin is not None:                 # section-local bone indices -> global bone ids
        for sec in sections:
            if sec.palette is not None and len(sec.palette):
                sl = mesh.skin[sec.vert_start:sec.vert_start + sec.num_verts, :4]
                sl[:] = sec.palette[np.minimum(sl, len(sec.palette) - 1)]

    tris = []
    tmat = []
    for sec in sections:
        n3 = (sec.num_indices // 3) * 3
        idx = I[sec.index_start:sec.index_start + n3] + sec.vert_start
        if idx.size == 0:
            continue
        t = idx.reshape(-1, 3)
        # discard triangles referencing vertices outside the section's range
        ok = (t >= 0).all(1) & (t < nv).all(1)
        t = t[ok]
        tris.append(t)
        tmat.append(np.full(len(t), sec.material_index, dtype=np.int32))
    if tris:
        mesh.triangles = np.ascontiguousarray(np.concatenate(tris).astype(np.int32))
        mesh.tri_material = np.concatenate(tmat)
    else:
        mesh.triangles = np.zeros((0, 3), np.int32)
        mesh.tri_material = np.zeros(0, np.int32)

    # materials
    if mat_off + 4 <= len(data):
        nmat = struct.unpack_from("<I", data, mat_off)[0]
        if 0 < nmat < 4096:
            mesh.materials = _parse_materials(data, mat_off + 4, nmat)
    return mesh


# ---------------------------------------------------------------------------
# SCN (scene) files
# ---------------------------------------------------------------------------

class SCNInstance:
    __slots__ = ("name", "mesh_files", "props", "parent")

    def __init__(self, name, parent=None):
        self.name = name
        self.mesh_files = []
        self.props = {}
        self.parent = parent


_SCN_KV = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(\([^)]*\)|\"[^\"]*\"|[^\s{}]+)")


class SCNFile:
    def __init__(self):
        self.instances = []
        self.search_paths = []
        self.material_paths = []
        self.mas_files = []


_SCN_LINEKEY = re.compile(r"^[ \t]*(SearchPath|MaterialPath|MASFile)[ \t]*=[ \t]*(.*?)[ \t]*$",
                          re.IGNORECASE | re.MULTILINE)


def read_scn(path):
    """Parse an SCN file. Returns an SCNFile."""
    with open(path, "rb") as fh:
        text = fh.read().decode("latin-1", "replace")
    # strip // comments
    text = re.sub(r"//[^\n]*", "", text)

    scn = SCNFile()
    # path keys take the whole rest of the line (paths may contain spaces)
    for m in _SCN_LINEKEY.finditer(text):
        key, val = m.group(1).lower(), m.group(2).strip().strip('"')
        if key == "searchpath":
            scn.search_paths.append(val)
        elif key == "materialpath":
            scn.material_paths.append(val)
        else:
            scn.mas_files.append(val)
    text = _SCN_LINEKEY.sub("", text)

    instances = scn.instances
    stack = []          # stack of SCNInstance or None (non-instance blocks)
    pending = None      # instance declared, waiting for its "{"

    tok_re = re.compile(r"\{|\}|" + _SCN_KV.pattern)
    for m in tok_re.finditer(text):
        tok = m.group(0)
        if tok == "{":
            stack.append(pending)
            pending = None
            continue
        if tok == "}":
            if stack:
                stack.pop()
            continue
        key = m.group(1)
        val = m.group(2).strip().strip('"')
        kl = key.lower()
        current = next((s for s in reversed(stack) if s is not None), None)
        if kl == "instance":
            inst = SCNInstance(val, current)
            instances.append(inst)
            pending = inst
        elif kl == "meshfile":
            target = stack[-1] if stack and stack[-1] is not None else current
            if target is not None:
                target.mesh_files.append(val)
        else:
            target = stack[-1] if stack and stack[-1] is not None else None
            if target is not None:
                target.props[key] = val
            elif kl in ("view", "actor"):
                pending = None
    return scn


# ---------------------------------------------------------------------------
# Writer
# ---------------------------------------------------------------------------

VERTEX_DTYPE = None if np is None else np.dtype([
    ("pos", "<f4", 3), ("nrm", "<f4", 3), ("col", "<u1", 4), ("unk", "<u4", 3),
    ("tan", "<f4", 3), ("bin", "<f4", 3), ("uv", "<f4", (4, 2)),
])
_TRI_DTYPE = None if np is None else np.dtype([
    ("i", "<u2", 3), ("axis", "<u2"), ("sec", "<u4"), ("ti", "<u4"), ("c", "<f4", 3), ("r", "<f4"),
])
SIGNATURE = bytes.fromhex("c8cfd2d8ced8e6c3d6ded8bebbabc190")
FORMAT_FLAGS = 0x04000020
SKINNED_FLAG = 0x4000
SECTION_FLAGS = 0x20004080
MAX_VERTS = 65535

# Standard single-texture L2DIFFUSET0 material block as written by 3DSimEd.
# (taken verbatim from a 3DSimEd export; name @0x00, shader @0x94, texture name @0x104)
_TEMPLATE_MATERIAL = bytes.fromhex(
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "00000000000000000000000000000000030090680000803f0000803f0000803f0000803f0000803f0000803f0000803f"
    "0000803f0000000000000000000000000000803f0000000000000000000000000000803f02000000010000000000a040"
    "000000004c32444946465553455430000000000000000000000000000000000000000000000000000000000000000000"
    "00000000000000000000000000000000000000000000a040cdcccc3d6666663f00000000000000000000000000000000"
    "000000000000000000000000000000000100000000000000000000000000000000000000000000000000000000000000"
    "00000000000000000000000000000000000000000000000000000000000000000000000018000000ffffffff01000000"
    "01000000030000000000803f00000000000000000000000001000000000000000000803f000000000000003f0000003f"
    "000020410000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000"
)


def _put_name(buf, off, text, size=64):
    raw = text.encode("latin-1", "replace")[:size - 1]
    buf[off:off + size] = raw + b"\0" * (size - len(raw))


def make_material_block(name, texture, shader="L2DIFFUSET0"):
    b = bytearray(_TEMPLATE_MATERIAL)
    _put_name(b, 0x00, name)
    _put_name(b, 0x94, shader)
    _put_name(b, 0x104, texture)
    return bytes(b)


def block_cutout(raw):
    """True if the first texture of a material block has the chroma-key (alpha cutout) flag."""
    if not raw or len(raw) < TEX0_FLAGS + 4 or struct.unpack_from("<I", raw, 0x100)[0] < 1:
        return False
    return bool(struct.unpack_from("<I", raw, TEX0_FLAGS)[0] & CHROMAKEY)


def set_block_cutout(raw, on):
    if not raw or len(raw) < TEX0_FLAGS + 4 or struct.unpack_from("<I", raw, 0x100)[0] < 1:
        return raw
    b = bytearray(raw)
    fl = struct.unpack_from("<I", b, TEX0_FLAGS)[0]
    struct.pack_into("<I", b, TEX0_FLAGS, (fl | CHROMAKEY) if on else (fl & ~CHROMAKEY))
    return bytes(b)


def rename_material_block(raw, name):
    b = bytearray(raw)
    _put_name(b, 0x00, name)
    return bytes(b)


class GMTWriteSection:
    """vertices: structured VERTEX_DTYPE array (GMT space), indices: (m,3) relative to section."""

    def __init__(self, vertices, indices, material_index, palette=None):
        self.vertices = vertices
        self.indices = indices
        self.material_index = material_index
        self.palette = palette          # skinned: bytes/list of global bone ids


def _f32(x):
    return float(np.float32(x))


def bone_names(table):
    return [_cstr(table, i * BONE_SIZE + _BONE_NAME, 52) for i in range(len(table) // BONE_SIZE)]


def bone_parents(table):
    return [struct.unpack_from("<i", table, i * BONE_SIZE + _BONE_PARENT)[0]
            for i in range(len(table) // BONE_SIZE)]


def bone_matrices(table):
    """(n,4,4) bind matrices, D3D row-vector convention (v_gmt = v_bone @ M)."""
    n = len(table) // BONE_SIZE
    out = np.zeros((n, 4, 4))
    for i in range(n):
        out[i] = np.array(struct.unpack_from("<16f", table, i * BONE_SIZE + _BONE_M)).reshape(4, 4)
    return out


def transform_bone_table(table, T):
    """Move/rotate the bind pose with the mesh. T: 4x4 in GMT space, row-vector convention
    (v' = v @ T). Animation files store keys relative to the bind pose and stay valid."""
    if not table or np.allclose(T, np.eye(4)):
        return table
    out = bytearray(table)
    Ti = np.linalg.inv(T)
    for i in range(len(table) // BONE_SIZE):
        b = i * BONE_SIZE
        M = np.array(struct.unpack_from("<16f", out, b + _BONE_M)).reshape(4, 4)
        Mi = np.array(struct.unpack_from("<16f", out, b + _BONE_MINV)).reshape(4, 4)
        struct.pack_into("<16f", out, b + _BONE_M, *(M @ T).ravel())
        struct.pack_into("<16f", out, b + _BONE_MINV, *(Ti @ Mi).ravel())
    return bytes(out)


def skin_to_weights(skin):
    """(n,8) skin bytes -> (n,4) bone indices, (n,4) float weights."""
    idx = skin[:, :4].astype(np.int32)
    w = np.zeros((len(skin), 4))
    w[:, :3] = skin[:, 4:7] / 255.0
    cnt = skin[:, 7].astype(np.int32)
    w[:, 3] = np.where(cnt >= 4, np.clip(1.0 - w[:, :3].sum(1), 0, 1), 0.0)
    w[np.arange(4)[None, :] >= cnt[:, None]] = 0.0
    return idx, w


def weights_to_skin(idx, w):
    """(n,k) bone indices and weights -> (n,8) skin bytes (up to 4 influences, weights sum to 255)."""
    n = len(idx)
    order = np.argsort(-w, axis=1)[:, :4]
    wi = np.take_along_axis(w, order, 1)
    ii = np.take_along_axis(idx, order, 1)
    if wi.shape[1] < 4:
        pad = 4 - wi.shape[1]
        wi = np.pad(wi, ((0, 0), (0, pad)))
        ii = np.pad(ii, ((0, 0), (0, pad)))
    wi[wi < 1e-4] = 0.0
    tot = wi.sum(1)
    none = tot <= 0
    wi[none, 0], ii[none, 0], tot[none] = 1.0, 0, 1.0
    wi = wi / tot[:, None]
    cnt = (wi > 0).sum(1)
    q = np.round(wi * 255.0).astype(np.int32)
    q[:, 0] += 255 - q.sum(1)                      # rounding goes to the strongest influence
    ii[wi == 0] = 0
    out = np.zeros((n, 8), np.uint8)
    out[:, :4] = ii
    out[:, 4:7] = np.clip(q[:, :3], 0, 255)
    out[:, 7] = cnt
    return out


def billboard_box(sections):
    """(min, max) of the unfolded billboards, or None. Their corners lie on one point, the fourth UV set holds the
    distance to it (u sideways in any direction, v upwards). The header box has to hold the pictures, otherwise
    rF2 stops drawing them too early at the edge of the screen."""
    lo, hi = [], []
    for s in sections:
        t = s.vertices[np.asarray(s.indices, np.int64)]
        p, uv = t["pos"], t["uv"][:, :, 3].astype(np.float64)
        a, b = uv[:, 1] - uv[:, 0], uv[:, 2] - uv[:, 0]
        on = ((p[:, 0] == p[:, 1]).all(1) & (p[:, 0] == p[:, 2]).all(1)
              & (np.abs(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]) > 1e-9))
        if on.any():
            q, w = p[on].reshape(-1, 3).astype(np.float64), uv[on].reshape(-1, 2)
            side = np.abs(w[:, 0])
            lo.append((q - np.stack([side, -w[:, 1], side], 1)).min(0))
            hi.append((q + np.stack([side, w[:, 1], side], 1)).max(0))
    return (np.min(lo, 0), np.max(hi, 0)) if lo else None


def header_box(data):
    """(min, max) of the bounding box in the header"""
    c = np.frombuffer(data, "<f4", 24, 8).reshape(8, 3)
    return c.min(0), c.max(0)


def write_gmt_bytes(name, sections, material_blocks, lod_out=500.0, lod_in=0.0,
                    pivot=(0.0, 0.0, 0.0), origin=(0.0, 0.0, 0.0), flags=None, bone_table=b"",
                    bounds=None):
    """Assemble a complete GMT file. All geometry must already be in GMT space (relative to
    origin + pivot for moveable objects). bounds: (min, max) the header box must at least cover -
    for animated meshes that travel far from their bind pose, so they are not culled."""
    ns = len(sections)
    if ns == 0:
        raise GMTError("nothing to write")
    nv = sum(len(s.vertices) for s in sections)
    if nv > MAX_VERTS:
        raise GMTError("%d vertices - a GMT can hold at most %d. Split the object." % (nv, MAX_VERTS))
    nt = sum(len(s.indices) for s in sections)
    ni = nt * 3

    so = 0x374
    to = so + SECTION_SIZE * ns
    po = to + 32 * nt
    bo = po + 16 * nt
    vo = bo + len(bone_table)
    io = vo + VERTEX_SIZE * nv
    pal_o = io + 2 * ni
    pal_bytes = b"".join(bytes(bytearray(s.palette)) for s in sections if s.palette is not None) if bone_table else b""
    mo = pal_o + len(pal_bytes)

    verts = np.concatenate([s.vertices for s in sections]).astype(VERTEX_DTYPE, copy=False)
    pos = verts["pos"].astype(np.float32)
    pmin = pos.min(0).astype(np.float64)
    pmax = pos.max(0).astype(np.float64)
    for box in (bounds, billboard_box(sections)):
        if box is not None:
            pmin = np.minimum(pmin, np.asarray(box[0], np.float64))
            pmax = np.maximum(pmax, np.asarray(box[1], np.float64))
    center = ((pmin + pmax) / 2.0).astype(np.float32)
    radius = np.float32(np.linalg.norm(pmax - pmin) / 2.0)

    out = bytearray(0x378)
    if flags is None:
        flags = FORMAT_FLAGS | (SKINNED_FLAG if bone_table else 0)
    struct.pack_into("<II", out, 0, mo, flags)
    rmin = [float(v) for v in pmin]
    rmax = [float(v) for v in pmax]
    corners = []
    for y in (rmin[1], rmax[1]):
        corners += [(rmax[0], y, rmin[2]), (rmax[0], y, rmax[2]), (rmin[0], y, rmax[2]), (rmin[0], y, rmin[2])]
    for k, c in enumerate(corners):
        struct.pack_into("<3f", out, 8 + k * 12, *c)
    struct.pack_into("<f3f3f", out, 0xE0, radius, *center, *center)
    struct.pack_into("<2f", out, 0x100, lod_in, lod_out)
    struct.pack_into("<3f", out, 0x114, *pivot)
    struct.pack_into("<3f", out, 0x120, *origin)
    struct.pack_into("<16I", out, 0x13C, nv, vo, ni, io, ns, so, nt, to, nt, po,
                     len(bone_table) // BONE_SIZE, bo, 0, 0, 0, 0)
    _put_name(out, 0x17C, name)
    out[0x1BC:0x1BC + 16] = SIGNATURE

    # sections
    vstart = istart = 0
    sec_bytes = bytearray()
    tris_abs = []
    tri_sec = []
    for k, s in enumerate(sections):
        e = bytearray(SECTION_SIZE)
        struct.pack_into("<10I", e, 0, SECTION_FLAGS, len(s.vertices), 0, len(s.indices) * 3, 0, 0,
                         vstart, 0, istart, s.material_index)
        if bone_table and s.palette is not None and len(s.palette):
            struct.pack_into("<2I", e, 23 * 4, len(s.palette), pal_o)
            pal_o += len(s.palette)
        sec_bytes += e
        tris_abs.append(np.asarray(s.indices, np.int64) + vstart)
        tri_sec.append(np.full(len(s.indices), k, np.uint32))
        vstart += len(s.vertices)
        istart += len(s.indices) * 3
    tris_abs = np.concatenate(tris_abs)
    tri_sec = np.concatenate(tri_sec)

    # collision triangle table + planes
    P = pos.astype(np.float32)
    tp = P[tris_abs]                                  # (nt,3,3) float32
    cen = tp.mean(axis=1, dtype=np.float32)
    rad = np.sqrt(((tp - cen[:, None, :]) ** 2).sum(-1)).max(1)
    n = np.cross(tp[:, 2] - tp[:, 0], tp[:, 1] - tp[:, 0])
    ln = np.linalg.norm(n, axis=1)
    ln[ln == 0] = 1.0
    n = (n / ln[:, None]).astype(np.float32)
    ax = np.abs(n).argmax(1)
    axis = (ax * 2 + (n[np.arange(nt), ax] < 0)).astype(np.uint16)

    T = np.zeros(nt, _TRI_DTYPE)
    T["i"] = tris_abs.astype(np.uint16)
    T["axis"] = axis
    T["sec"] = tri_sec
    T["ti"] = np.arange(nt, dtype=np.uint32)
    T["c"] = cen
    T["r"] = rad
    PL = np.zeros((nt, 4), np.float32)
    PL[:, :3] = n

    rel = np.concatenate([np.asarray(s.indices, np.int64).ravel() for s in sections]).astype("<u2")

    out += sec_bytes
    out += T.tobytes()
    out += PL.tobytes()
    out += bone_table
    out += verts.tobytes()
    out += rel.tobytes()
    out += pal_bytes
    out += struct.pack("<I", len(material_blocks))
    for b in material_blocks:
        out += b
    return bytes(out)


def raw_sections_from_file(data):
    """Read sections exactly as stored (GMT space), for lossless re-writing/tests."""
    data = packed_layout(data)
    nv, vo, ni, io, ns, so = struct.unpack_from("<6I", data, 0x13C)
    V = np.frombuffer(data, VERTEX_DTYPE, nv, vo + 4)
    I = np.frombuffer(data, "<u2", ni, io + 4)
    nb = struct.unpack_from("<I", data, 0x164)[0]
    out = []
    for s in range(ns):
        e = struct.unpack_from("<25I", data, so + 4 + s * SECTION_SIZE)
        pal = data[e[24] + 4:e[24] + 4 + e[23]] if nb and e[23] else None
        out.append(GMTWriteSection(V[e[6]:e[6] + e[1]].copy(), I[e[8]:e[8] + e[3]].reshape(-1, 3).copy(), e[9], pal))
    return out
