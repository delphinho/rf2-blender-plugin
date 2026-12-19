import json, math

NL = "\r\n"


def _num(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if math.isnan(v) or math.isinf(v):
        return "0"
    a = abs(v)
    r = repr(float(v))
    if a == 0 or (1e-3 <= a < 1e7):
        if "e" in r or "E" in r:  # python sci for e.g. 1e-05 can't happen in this range, keep safe
            r = format(v, ".17g")
        if "." not in r:
            r += ".0"
        return r
    # Java Double.toString scientific form: d.dddE[-]n
    m, e = ("%r" % float(v)).lower().split("e") if "e" in r.lower() else (format(v, ".16e").split("e"))
    mant = float(m)
    exp = int(e)
    while abs(mant) >= 10:
        mant /= 10; exp += 1
    ms = repr(mant)
    if "." not in ms:
        ms += ".0"
    return "%sE%d" % (ms, exp)


def dumps(o, level=0):
    if isinstance(o, dict):
        if not o:
            return "{ }"
        ind = "  " * (level + 1)
        parts = ["%s%s : %s" % (ind, json.dumps(k, ensure_ascii=False), dumps(v, level + 1)) for k, v in o.items()]
        return "{" + NL + ("," + NL).join(parts) + NL + "  " * level + "}"
    if isinstance(o, list):
        if not o:
            return "[ ]"
        return "[ " + ", ".join(dumps(x, level) for x in o) + " ]"
    if isinstance(o, str):
        return json.dumps(o, ensure_ascii=False)
    if o is None:
        return "null"
    return _num(o)
