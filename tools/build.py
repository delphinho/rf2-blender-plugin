"""Build the installable Blender extension zip: python tools/build.py"""
import os
import re
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "rf2_gmt_importer")
manifest = open(os.path.join(SRC, "blender_manifest.toml"), encoding="utf-8").read()
version = re.search(r'^version\s*=\s*"([^"]+)"', manifest, re.M).group(1)
os.makedirs(os.path.join(ROOT, "dist"), exist_ok=True)
out = os.path.join(ROOT, "dist", "rf2_gmt_importer-%s.zip" % version)
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for fn in sorted(os.listdir(SRC)):
        if fn.endswith((".py", ".toml", ".json")):
            z.write(os.path.join(SRC, fn), fn)
print(out)
