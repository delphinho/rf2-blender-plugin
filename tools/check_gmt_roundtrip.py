"""Parse every GMT in a folder, re-write it with the addon's writer and compare.
Usage: python tools/check_gmt_roundtrip.py <folder>

identical      byte for byte
rounding       vertices, indices, materials identical; header and triangle table differ in the last digits
other table    same, but the file has another number of collision planes than triangles (the writer makes one each)
BOX            the bounding box differs by more than 1 cm (animated meshes may have a larger one: not counted)
DIFF           geometry or materials differ"""
import collections
import os
import struct
import sys

import _bootstrap  # noqa: F401
import numpy as np
import gmt_format as G


def parts(d):
    """Blocks that must match exactly: vertices, indices, everything behind them (bone palettes, materials)"""
    nv, vo, ni, io, ns, so = struct.unpack_from("<6I", d, 0x13C)
    nt, to, npl, po, nb, bo = struct.unpack_from("<6I", d, 0x154)
    return (d[vo + 4:vo + 4 + nv * G.VERTEX_SIZE], d[io + 4:io + 4 + ni * 2], d[io + 4 + ni * 2:]), nt, npl, nb


def check(d):
    m = G.parse_gmt(d)
    out = G.write_gmt_bytes(m.name, G.raw_sections_from_file(d), [x.raw for x in m.materials], m.lod_out,
                            m.lod_in, m.pivot, m.origin, m.flags, m.bone_table)
    d = G.packed_layout(d)
    if out == d:
        return "identical", ""
    (a, nt, npl, nb), (b, *_) = parts(d), parts(out)
    if a != b:
        return "DIFF", ", ".join(n for n, x, y in zip(("vertices", "indices", "materials"), a, b) if x != y)
    (lo, hi), (lo2, hi2) = G.header_box(d), G.header_box(out)
    off = float(max(np.abs(lo - lo2).max(), np.abs(hi - hi2).max()))
    if off > 0.01 and not (nb and (lo <= lo2 + 0.01).all() and (hi >= hi2 - 0.01).all()):
        return "BOX", "%.2f m" % off
    return ("rounding", "") if npl == nt else ("other table", "%d planes, %d triangles" % (npl, nt))


folder = sys.argv[1] if len(sys.argv) > 1 else "."
files = sorted({os.path.join(folder, f) for f in os.listdir(folder) if f.lower().endswith(".gmt")})
count = collections.Counter()
for fn in files:
    try:
        kind, text = check(open(fn, "rb").read())
    except Exception as ex:  # noqa: BLE001
        kind, text = "FAIL", str(ex)
    count[kind] += 1
    if kind in ("FAIL", "DIFF", "BOX"):
        print("%-5s %s: %s" % (kind, os.path.basename(fn), text))
print("%d files: %s" % (len(files), ", ".join("%d %s" % (n, k) for k, n in count.most_common())))
sys.exit(1 if count["FAIL"] + count["DIFF"] + count["BOX"] else 0)
