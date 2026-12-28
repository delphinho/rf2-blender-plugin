# SPDX-License-Identifier: GPL-3.0-or-later
"""Sky and sun for the scene. The position of the sun is calculated from time, date and the place in the GDB file
of the track. The world and the viewport settings that were there before come back when it is switched off."""

import datetime
import math
import os
import re

import bpy
from mathutils import Vector

from . import rf2_lines as LN

WORLD, SUN = "rF2 Sky", "rF2 Sun"
_quiet = 0
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_START = datetime.date(2001, 1, 1)                 # a year without leap day


def read_gdb(path):
    """Place and date from a GDB file: latitude, longitude, timezone, dst (first and last day), day, north, hour"""
    with open(path, "rb") as fh:
        text = fh.read().decode("latin-1")
    text = re.sub(r"//[^\n]*", "", text)

    def num(key):
        m = re.search(r"^\s*%s\s*=\s*\(?\s*(-?\d+(?:\.\d+)?)" % key, text, re.M | re.I)
        return float(m.group(1)) if m else None
    out = {"latitude": num("Latitude"), "longitude": num("Longitude"), "timezone": num("TimezoneRelativeGMT"),
           "north": num("NorthDirection")}
    m = re.search(r"^\s*RaceDate\s*=\s*([A-Za-z]{3})[a-z]*\s+(\d{1,2})", text, re.M)
    if m and m.group(1).lower() in _MONTHS:
        try:
            d = datetime.date(2001, _MONTHS.index(m.group(1).lower()) + 1, int(m.group(2)))
            out["day"] = (d - _START).days + 1
        except ValueError:
            pass
    m = re.search(r"^\s*DSTRange\s*=\s*\(\s*([\d.]+)\s*,\s*([\d.]+)", text, re.M | re.I)
    if m:
        out["dst"] = (float(m.group(1)), float(m.group(2)))
    m = re.search(r"^\s*RaceStart\s*=\s*(\d{1,2}):(\d{2})", text, re.M | re.I)
    if m:
        out["hour"] = int(m.group(1)) + int(m.group(2)) / 60.0
    return {k: v for k, v in out.items() if v is not None}


def sun_position(hour, day, lat, lon, tz, dst=False):
    """(elevation, azimuth) in degrees, azimuth clockwise from north. hour is the clock time at the track"""
    b = 2 * math.pi * (day - 1 + (hour - 12) / 24) / 365
    decl = (0.006918 - 0.399912 * math.cos(b) + 0.070257 * math.sin(b) - 0.006758 * math.cos(2 * b)
            + 0.000907 * math.sin(2 * b) - 0.002697 * math.cos(3 * b) + 0.00148 * math.sin(3 * b))
    eot = 229.18 * (0.000075 + 0.001868 * math.cos(b) - 0.032077 * math.sin(b) - 0.014615 * math.cos(2 * b)
                    - 0.040849 * math.sin(2 * b))
    solar = hour - (1 if dst else 0) - tz + lon / 15 + eot / 60
    ha, la = math.radians(15 * (solar - 12)), math.radians(lat)
    up = math.sin(la) * math.sin(decl) + math.cos(la) * math.cos(decl) * math.cos(ha)
    east = -math.cos(decl) * math.sin(ha)
    north = math.cos(la) * math.sin(decl) - math.sin(la) * math.cos(decl) * math.cos(ha)
    return math.degrees(math.asin(max(-1, min(1, up)))), math.degrees(math.atan2(east, north)) % 360


def current(st):
    dst = st.sky_dst and st.sky_dst_from <= st.sky_day <= st.sky_dst_to
    return sun_position(st.sky_time, st.sky_day, st.sky_latitude, st.sky_longitude, st.sky_timezone, dst)


def date_text(day):
    d = _START + datetime.timedelta(days=day - 1)
    return "%d %s" % (d.day, _MONTHS[d.month - 1].capitalize())


def load_place(scene):
    """Fill place, date and time from the GDB next to the SCN, once per track. Returns the file name or ''"""
    global _quiet
    from .rf2_aiw import track_file
    st, path = scene.rf2_track_tools, track_file(scene, ".gdb")
    if not path or st.sky_gdb == path:
        return os.path.basename(st.sky_gdb)
    try:
        g = read_gdb(path)
    except OSError:
        return ""
    _quiet += 1
    try:
        st.sky_latitude, st.sky_longitude = g.get("latitude", 45.0), g.get("longitude", 0.0)
        st.sky_timezone = g.get("timezone", round(st.sky_longitude / 15))
        st.sky_day, st.sky_north = int(g.get("day", 172)), g.get("north", 0.0)
        st.sky_time = g.get("hour", 14.0)
        st.sky_dst = "dst" in g
        if "dst" in g:
            st.sky_dst_from, st.sky_dst_to = g["dst"]
        st.sky_gdb = path
    finally:
        _quiet -= 1
    return os.path.basename(path)


def _spaces():
    for screen in bpy.data.screens:
        for area in screen.areas:
            for sp in area.spaces:
                if sp.type == "VIEW_3D":
                    yield sp


def sun_object(scene):
    return next((o for o in scene.objects if o.type == "LIGHT" and o.get("rf2_sun")), None)


def _build(scene):
    w = next((x for x in bpy.data.worlds if x.get("rf2_sky")), None)
    if w is None:
        w = bpy.data.worlds.new(WORLD)
        w["rf2_sky"] = True
        if bpy.app.version < (5, 0, 0):
            w.use_nodes = True
        nt = w.node_tree
        nt.nodes.clear()
        sky, bg, out = [nt.nodes.new(t) for t in ("ShaderNodeTexSky", "ShaderNodeBackground", "ShaderNodeOutputWorld")]
        sky.location, bg.location, out.location = (-300, 0), (0, 0), (200, 0)
        types = {e.identifier for e in sky.bl_rna.properties["sky_type"].enum_items}
        sky.sky_type = "MULTIPLE_SCATTERING" if "MULTIPLE_SCATTERING" in types else "NISHITA"
        sky.sun_disc = False                       # the light comes from the lamp, it also works in Eevee
        nt.links.new(sky.outputs[0], bg.inputs[0])
        nt.links.new(bg.outputs[0], out.inputs[0])
    if scene.world != w:
        if scene.world is not None:
            scene["rf2_world_before"] = scene.world        # a real reference, so that saving keeps the world
        elif "rf2_world_before" in scene:
            del scene["rf2_world_before"]
        scene.world = w
    sun = sun_object(scene)
    if sun is None:
        lamp = bpy.data.lights.new(SUN, "SUN")
        lamp.angle = math.radians(0.53)
        sun = bpy.data.objects.new(SUN, lamp)
        sun["rf2_sun"], sun[LN.HELPER] = True, True
        scene.collection.objects.link(sun)
    return w, sun


def update(scene):
    """Move sun and sky to the chosen time"""
    st = scene.rf2_track_tools
    w, sun = _build(scene)
    el, az = current(st)
    a, e = math.radians(az + st.sky_north), math.radians(el)
    d = Vector((math.sin(a) * math.cos(e), math.cos(a) * math.cos(e), math.sin(e)))
    sun.rotation_mode = "QUATERNION"
    sun.rotation_quaternion = d.to_track_quat("Z", "Y")
    # thickness of the air in front of the sun: lower sun = weaker and warmer
    mass = 1.0 / (max(math.sin(e), 0.0) + 0.50572 * (max(el, -2.0) + 6.07995) ** -1.6364)
    rgb = [c * math.exp(-t * (mass - 1.0)) for c, t in ((1.0, 0.10), (0.94, 0.16), (0.82, 0.27))]
    fade = max(0.0, min(1.0, (el + 0.8) / 1.6))
    sun.data.energy = SUN_ENERGY * max(rgb) * fade * st.sun_strength
    sun.data.color = [c / max(rgb) for c in rgb]
    sky = next(n for n in w.node_tree.nodes if n.type == "TEX_SKY")
    sky.sun_elevation, sky.sun_rotation = e, a
    next(n for n in w.node_tree.nodes if n.type == "BACKGROUND").inputs[1].default_value = SKY_LEVEL * st.sky_strength


# a white surface in the midday sun comes out just about white
SUN_ENERGY, SKY_LEVEL = 3.0, 0.045


def switch(scene, on):
    if on:
        load_place(scene)
        update(scene)
        n = 0
        for sp in _spaces():
            if not (sp.shading.use_scene_lights and sp.shading.use_scene_world):
                sp.shading.use_scene_lights = sp.shading.use_scene_world = True
                n += 1
        if n:
            scene["rf2_sky_viewport"] = True
        return
    sun = sun_object(scene)
    if sun is not None:
        lamp = sun.data
        bpy.data.objects.remove(sun)
        if lamp.users == 0:
            bpy.data.lights.remove(lamp)
    if scene.world is not None and scene.world.get("rf2_sky"):
        w = scene.world
        scene.world = scene.get("rf2_world_before")
        if "rf2_world_before" in scene:
            del scene["rf2_world_before"]
        if w.users == 0:
            bpy.data.worlds.remove(w)
    if scene.get("rf2_sky_viewport"):
        for sp in _spaces():
            sp.shading.use_scene_lights = sp.shading.use_scene_world = False
        del scene["rf2_sky_viewport"]


def on_switch(self, context):
    switch(self.id_data, self.sky)


def on_change(self, context):
    if self.sky and not _quiet:
        update(self.id_data)


def draw(layout, st):
    layout.prop(st, "sky")
    if not st.sky:
        return
    box = layout.box()
    col = box.column(align=True)
    col.prop(st, "sky_time", slider=True)
    row = col.row(align=True)
    row.prop(st, "sky_day")
    row.label(text=date_text(st.sky_day))
    col.prop(st, "sky_north")
    col = box.column(align=True)
    col.prop(st, "sun_strength")
    col.prop(st, "sky_strength")
    el, _az = current(st)
    box.label(text="Sun %.0f° above the horizon" % el if el > 0 else "The sun is below the horizon", icon="LIGHT_SUN")
    box.prop(st, "sky_place", icon="TRIA_DOWN" if st.sky_place else "TRIA_RIGHT", emboss=False)
    if st.sky_place:
        col = box.column(align=True)
        for p in ("sky_latitude", "sky_longitude", "sky_timezone", "sky_dst"):
            col.prop(st, p)
        if st.sky_gdb:
            box.label(text="From " + os.path.basename(st.sky_gdb))
