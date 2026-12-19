"""Re-write every material JSON in rF2 Material Editor format and compare.
Usage: python tools/check_json_roundtrip.py <Materials folder>"""
import glob
import json
import os
import sys

import _bootstrap  # noqa: F401
import rf2_jsonfmt as F

folder = sys.argv[1] if len(sys.argv) > 1 else "."
ok, other = 0, []
for fn in sorted(glob.glob(os.path.join(folder, "*.json"))):
    raw = open(fn, "rb").read()
    if F.dumps(json.loads(raw.decode("utf-8-sig"))).encode("utf-8") == raw:
        ok += 1
    else:
        other.append(os.path.basename(fn))
print("%d identical; not in Material Editor format (only rewritten when edited): %s" % (ok, other or "-"))
