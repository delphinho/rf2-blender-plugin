# SPDX-License-Identifier: GPL-3.0-or-later
"""Lossless SCN editing: parse instance blocks with their text positions and patch only
what changed. Everything else (MaterialPath, SearchPath, View, lights, groups, comments,
order, whitespace) is kept byte for byte."""

import re

_TOK = re.compile(r'\{|\}|([A-Za-z_][A-Za-z0-9_]*)[ \t]*=[ \t]*(\([^)\r\n]*\)|"[^"\r\n]*"|[^\s{}]+)')
_LINE_KEYS = re.compile(r"^[ \t]*(SearchPath|MaterialPath|MASFile)[ \t]*=.*$", re.IGNORECASE | re.MULTILINE)


class InstSpan:
    __slots__ = ("name", "start", "name_span", "open", "close", "entries", "indent")

    def __init__(self, name, start, name_span=(0, 0)):
        self.name = name
        self.start = start      # index of "Instance"
        self.name_span = name_span
        self.open = -1          # index of "{"
        self.close = -1         # index of "}"
        self.entries = []       # (key, value, value_start, value_end)
        self.indent = "\t"

    def values(self, key):
        kl = key.lower()
        return [e for e in self.entries if e[0].lower() == kl]


def _mask(text):
    """Blank out // comments and whole-line path keys (same length, positions stay valid)."""
    def blank(m):
        return re.sub(r"[^\r\n]", " ", m.group(0))
    t = re.sub(r"//[^\r\n]*", blank, text)
    return _LINE_KEYS.sub(blank, t)


REF_KEYS = ("includeins", "excludeins", "trackingins")


def parse_spans(text, refs=None):
    """Return instance spans. If refs is a list, (key, value, start, end) of every
    instance-name reference (IncludeIns=, TrackingIns=, ...) is appended to it."""
    masked = _mask(text)
    insts = []
    stack = []          # InstSpan or None per open block
    pending = None
    for m in _TOK.finditer(masked):
        tok = m.group(0)
        if tok == "{":
            if pending is not None:
                pending.open = m.start()
                stack.append(pending)
                pending = None
            else:
                stack.append(None)
            continue
        if tok == "}":
            if stack:
                top = stack.pop()
                if top is not None:
                    top.close = m.start()
            continue
        key, val = m.group(1), m.group(2)
        if refs is not None and key.lower() in REF_KEYS:
            refs.append((key, val, m.start(2), m.end(2)))
        if key.lower() == "instance":
            inst = InstSpan(val, m.start(), (m.start(2), m.end(2)))
            insts.append(inst)
            pending = inst
            continue
        pending = None if key.lower() in ("view", "reflectionmapper", "actor", "light") else pending
        if stack and stack[-1] is not None:
            inst = stack[-1]
            if not inst.entries:
                ls = text.rfind("\n", 0, m.start()) + 1
                inst.indent = re.match(r"[ \t]*", text[ls:m.start()]).group(0) or "\t"
            inst.entries.append((key, val, m.start(2), m.end(2)))
    return [i for i in insts if i.open >= 0 and i.close >= 0]


def _line_start(text, pos):
    return text.rfind("\n", 0, pos) + 1


def _line_end_incl(text, pos):
    e = text.find("\n", pos)
    return len(text) if e < 0 else e + 1


ANIM_KEYS = ("animfile", "autostart", "playbackrate")


def anim_lines(text, inst):
    """An instance can have several AnimFile= entries, each with its own AutoStart/PlaybackRate on
    the same line. Returns them as text lines ("AnimFile=X AutoStart=(0) ...")."""
    lines = []
    for key, val, a, b in inst.entries:
        kl = key.lower()
        if kl == "animfile":
            lines.append(["%s=%s" % (key, val), a])
        elif kl in ANIM_KEYS and lines and "\n" not in text[lines[-1][1]:a]:
            lines[-1][0] += " %s=%s" % (key, val)
    return [l for l, _ in lines]


def path_values(text, key):
    """Values of top-level lines like SearchPath=... / MaterialPath=..."""
    out = []
    for line in text.splitlines():
        t = line.strip()
        if t.lower().startswith(key.lower() + "="):
            out.append(t.split("=", 1)[1].split("//")[0].strip())
    return out


def _norm_path(v):
    return v.replace("/", "\\").strip().strip("\\").lower()


def add_path_lines(text, key, values):
    """Add SearchPath=/MaterialPath= lines that are not there yet, after the last existing one (so
    the SCN's own folders keep priority). Returns (text, number added)."""
    have = {_norm_path(v) for v in path_values(text, key)}
    new = []
    for v in values:
        if v and _norm_path(v) not in have:
            have.add(_norm_path(v))
            new.append(v)
    if not new:
        return text, 0
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(newline)
    last = max((i for i, l in enumerate(lines) if l.strip().lower().startswith(key.lower() + "=")), default=-1)
    ins = ["%s=%s" % (key, v) for v in new]
    if last < 0:
        lines = ins + lines
    else:
        lines = lines[:last + 1] + ins + lines[last + 1:]
    return newline.join(lines), len(new)


def make_instance_block(name, props, newline="\r\n", indent="\t", extra_lines=()):
    """props: ordered list of (key, value); MeshFile first, rest on the same line like rF2 exporters.
    extra_lines: further complete lines (e.g. AnimFile entries)."""
    line = " ".join("%s=%s" % (k, v) for k, v in props)
    extra = "".join("%s%s%s" % (indent, l, newline) for l in extra_lines)
    return "Instance=%s%s{%s%s%s %s%s}%s" % (name, newline, newline, indent, line, newline, extra, newline)


def patch_scn(text, changes=None, new_blocks=None, remove=None, renames=None, add_lines=None):
    """changes: {instance_name: {key: new_value}} (names = names in the current text);
    new_blocks: list of str; remove: set of names; renames: {old_name: new_name} - renames the
    Instance and every IncludeIns/ExcludeIns/TrackingIns reference. Returns (new_text, stats)."""
    renames = {k.lower(): v for k, v in (renames or {}).items() if k.lower() != v.lower()}
    changes = changes or {}
    new_blocks = new_blocks or []
    remove = {n.lower() for n in (remove or ())}
    newline = "\r\n" if "\r\n" in text else "\n"
    refs = []
    insts = parse_spans(text, refs)
    edits = []
    stats = {"changed": 0, "added": len(new_blocks), "removed": 0, "renamed": 0, "references": 0}
    if renames:
        for inst in insts:
            new = renames.get(inst.name.lower())
            if new and inst.name.lower() not in remove:
                edits.append((inst.name_span[0], inst.name_span[1], new))
                stats["renamed"] += 1
        for key, val, a, b in refs:
            new = renames.get(val.lower())
            if new:
                edits.append((a, b, new))
                stats["references"] += 1
    by_name = {}
    for inst in insts:
        by_name.setdefault(inst.name.lower(), inst)
    for name, kv in changes.items():
        inst = by_name.get(name.lower())
        if inst is None or not kv:
            continue
        inserts = []
        touched = False
        for key, new in kv.items():
            occ = inst.values(key)
            if occ:
                k, v, a, b = occ[-1]
                if v != new:
                    edits.append((a, b, new))
                    touched = True
            else:
                inserts.append("%s=%s" % (key, new))
        if inserts:
            ls = _line_start(text, inst.close)
            edits.append((ls, ls, inst.indent + " ".join(inserts) + " " + newline))
            touched = True
        stats["changed"] += touched
    for name, lines in (add_lines or {}).items():
        inst = by_name.get(name.lower())
        if inst is None or not lines:
            continue
        ls = _line_start(text, inst.close)
        edits.append((ls, ls, "".join(inst.indent + l + newline for l in lines)))
        stats["changed"] += 1
    for inst in insts:
        if inst.name.lower() in remove:
            a = _line_start(text, inst.start)
            b = _line_end_incl(text, inst.close)
            edits.append((a, b, ""))
            stats["removed"] += 1
    if new_blocks:
        if insts:
            pos = _line_end_incl(text, insts[-1].close)
            # keep a missing final newline from swallowing the new block
            prefix = "" if text[pos - 1:pos] == "\n" else newline
        else:
            pos, prefix = len(text), ("" if text.endswith("\n") else newline)
        block = prefix + "".join(b.replace("\r\n", "\n").replace("\n", newline) for b in new_blocks)
        edits.append((pos, pos, block))
    # apply back to front (stable for equal positions: inserts keep order)
    edits.sort(key=lambda e: (e[0], e[1]), reverse=True)
    out = text
    for a, b, rep in edits:
        out = out[:a] + rep + out[b:]
    return out, stats
