"""Parse every GMT in a folder, re-write it with the addon's writer and compare.
Usage: python tools/check_gmt_roundtrip.py <folder>"""
import glob
import os
import struct
import sys

import _bootstrap  # noqa: F401
import numpy as np
import gmt_format as G

folder = sys.argv[1] if len(sys.argv) > 1 else "."
files = sorted(glob.glob(os.path.join(folder, "*.gmt")))
same = close = bad = 0
for fn in files:
    d = open(fn, "rb").read()
    try:
        m = G.parse_gmt(d)
        out = G.write_gmt_bytes(m.name, G.raw_sections_from_file(d), [x.raw for x in m.materials], m.lod_out,
                               m.lod_in, m.pivot, m.origin, m.flags, m.bone_table)
    except Exception as ex:  # noqa: BLE001
        print("FAIL  %s: %s" % (os.path.basename(fn), ex))
        bad += 1
        continue
    if out == d:
        same += 1
        continue
    # differences only in float rounding of radius/planes/spheres?
    nv, vo, ni, io, ns, so, nt, to, npl, po = struct.unpack_from("<10I", d, 0x13C)
    a, b = np.frombuffer(d, np.uint8), np.frombuffer(out, np.uint8)
    nb, bo = struct.unpack_from("<2I", d, 0x164)
    start = (bo if nb else vo) + 4
    structural = len(d) != len(out) or (a[start:] != b[start:]).any()
    if structural:
        print("DIFF  %s" % os.path.basename(fn))
        bad += 1
    else:
        close += 1
print("%d files: %d identical, %d identical except float rounding, %d different" % (len(files), same, close, bad))
sys.exit(1 if bad else 0)
