"""Parse an SCN with the lossless patcher and check that a no-op patch is byte identical.
Usage: python tools/check_scn_roundtrip.py <file.scn>"""
import sys

import _bootstrap  # noqa: F401
import rf2_scn as S

raw = open(sys.argv[1], "rb").read()
text = raw.decode("latin-1")
spans = S.parse_spans(text)
out, _ = S.patch_scn(text)
print("%d instances, no-op patch identical: %s" % (len(spans), out.encode("latin-1") == raw))
