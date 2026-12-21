"""rFactor 2 skeletal animation (ANM) in Blender.

How rF2 animates a skinned GMT (verified on the stock files: joints stay connected):
for every bone, a key is a rotation + translation *relative to the bind pose, in the bone's own
frame*, and already contains the motion of its parents. With the bind matrix M (bone -> mesh space,
D3D row vectors) and the key D, a vertex skinned to the bone moves by  v' = v . M^-1 . D . M.
Bones of the ANM that are not in the GMT (biped helpers, the mesh node itself) are ignored.

In Blender every bone gets its own unparented pose bone, so a key maps 1:1 to the bone's local
transform; the keys need no hierarchy. GMT bind matrices are mirrored (det < 0) and sometimes scaled;
the Blender bone gets the nearest proper rotation and the rest is folded into a constant per bone.
"""

import os
import struct

import bpy
import numpy as np
from mathutils import Matrix, Quaternion, Vector

from . import gmt_format as G

ANM_SIGNATURE_OFFSET = 0x50
KEY_FLOATS = 11            # time, translation xyz, 3 unused, quaternion xyzw


# ---------------------------------------------------------------------------
# file format
# ---------------------------------------------------------------------------

def read_anm(path):
    with open(path, "rb") as fh:
        b = fh.read()
    if len(b) < 0x60:
        raise ValueError("%s: too short for an ANM file" % os.path.basename(path))
    typ, fps, dur, cnt = struct.unpack_from("<IffI", b, ANM_SIGNATURE_OFFSET)
    name = b[0x10:0x50].split(b"\0")[0].decode("latin-1")
    o, bones = 0x60, []
    while o + 72 <= len(b):
        bname = b[o:o + 32].split(b"\0")[0].decode("latin-1")
        par = b[o + 32:o + 64].split(b"\0")[0].decode("latin-1")
        idx, n = struct.unpack_from("<II", b, o + 64)
        if n > 100000 or o + 72 + n * 44 > len(b):
            break
        keys = np.frombuffer(b, "<f4", n * KEY_FLOATS, o + 72).reshape(n, KEY_FLOATS).astype(np.float64)
        bones.append({"name": bname, "parent": par, "index": idx, "keys": keys})
        o += 72 + n * 44
    return {"name": name, "type": typ, "fps": fps or 30.0, "duration": dur, "count": cnt, "bones": bones}


# ---------------------------------------------------------------------------
# bind pose -> Blender bones
# ---------------------------------------------------------------------------

_SW = np.eye(4)[[0, 2, 1, 3]]          # GMT <-> Blender axis swap


def bone_frames(bone_table, scale=1.0):
    """[(name, rest 4x4 Blender armature space, K 4x4, K^-1)] for every bone of the table.
    rest is orthonormal with det +1; the bind matrix is rest @ K."""
    out = []
    for name, M in zip(G.bone_names(bone_table), G.bone_matrices(bone_table)):
        Mb = _SW @ M.T @ _SW                               # column vectors, Blender axes
        Mb[:3, 3] *= scale
        A = Mb[:3, :3]
        det = np.linalg.det(A)
        s = abs(det) ** (1.0 / 3.0) if abs(det) > 1e-12 else 1.0
        F = np.diag([-1.0 if det < 0 else 1.0, 1.0, 1.0])
        U, _, Vt = np.linalg.svd(A @ F / s)
        R = U @ Vt
        if np.linalg.det(R) < 0:
            U[:, -1] *= -1
            R = U @ Vt
        rest = np.eye(4)
        rest[:3, :3] = R
        rest[:3, 3] = Mb[:3, 3]
        K = np.linalg.inv(rest) @ Mb
        out.append((name, rest, K, np.linalg.inv(K)))
    return out


def _key_matrix(k):
    """ANM key -> bone-local delta, column vectors, Blender axes."""
    x, y, z, w = k[7:11]
    q = Quaternion((w, x, y, z))
    if q.magnitude < 1e-9:
        q = Quaternion()
    q.normalize()
    D = np.eye(4)
    D[:3, :3] = np.array(q.to_matrix()).T      # rF2 applies R(q) to row vectors: column form R(q)^T
    D[:3, 3] = k[1:4]
    return _SW @ D @ _SW


def build_armature(context, mesh_ob, collection=None, scale=1.0):
    """Create an armature for a skinned GMT object and bind the mesh to it. Returns the armature."""
    import base64
    table = base64.b64decode(mesh_ob["gmt_bones"])
    frames = bone_frames(table, scale)
    arm = bpy.data.armatures.new(mesh_ob.name + "_rig")
    arm.display_type = "STICK"
    rig = bpy.data.objects.new(mesh_ob.name + "_rig", arm)
    coll = collection or (mesh_ob.users_collection[0] if mesh_ob.users_collection else context.scene.collection)
    coll.objects.link(rig)
    rig.matrix_world = mesh_ob.matrix_world.copy()
    rig.show_in_front = True

    heads = np.array([f[1][:3, 3] for f in frames]) if frames else np.zeros((0, 3))
    ext = float(np.ptp(heads, 0).max()) if len(heads) > 1 else 1.0
    length = max(0.02, min(0.3, ext * 0.08))

    prev_active = context.view_layer.objects.active
    prev_mode = context.mode
    if prev_mode != "OBJECT" and bpy.ops.object.mode_set.poll():
        bpy.ops.object.mode_set(mode="OBJECT")
    context.view_layer.objects.active = rig
    bpy.ops.object.mode_set(mode="EDIT")
    for name, rest, K, Ki in frames:
        eb = arm.edit_bones.new(name or "bone")
        eb.head = (0.0, 0.0, 0.0)
        eb.tail = (0.0, length, 0.0)
        eb.matrix = Matrix(rest.tolist())
        eb.length = length
        eb.use_deform = True
    bpy.ops.object.mode_set(mode="OBJECT")
    for pb in rig.pose.bones:
        pb.rotation_mode = "QUATERNION"
    context.view_layer.objects.active = prev_active

    mw = mesh_ob.matrix_world.copy()
    mesh_ob.parent = rig
    mesh_ob.matrix_parent_inverse = Matrix.Identity(4)
    mesh_ob.matrix_world = mw
    mod = mesh_ob.modifiers.new("rF2 Skeleton", "ARMATURE")
    mod.object = rig
    mod.use_vertex_groups = True
    mod.use_bone_envelopes = False
    rig["rf2_rig_for"] = mesh_ob.name
    mesh_ob["rf2_rig"] = rig.name
    return rig


def rig_of(ob):
    """The armature of an animated mesh, or the armature itself."""
    if ob is None:
        return None
    if ob.type == "ARMATURE":
        return ob
    for m in ob.modifiers:
        if m.type == "ARMATURE" and m.object is not None:
            return m.object
    return None


def mesh_of(rig):
    for ob in rig.children:
        if ob.type == "MESH" and ob.get("gmt_bones"):
            return ob
    return bpy.data.objects.get(rig.get("rf2_rig_for", ""))


# ---------------------------------------------------------------------------
# ANM -> Action
# ---------------------------------------------------------------------------

def anm_to_action(anm, bone_table, action_name, scene_fps, scale=1.0):
    """Build an Action with location/rotation keys for the bones of the GMT."""
    frames = {n.lower(): (n, rest, K, Ki) for n, rest, K, Ki in bone_frames(bone_table, scale)}
    act = bpy.data.actions.new(action_name)
    data, last = [], 1.0
    for b in anm["bones"]:
        fr = frames.get(b["name"].lower())
        if fr is None or not len(b["keys"]):
            continue
        name, rest, K, Ki = fr
        keys = b["keys"]
        t = 1.0 + keys[:, 0] * scene_fps
        last = max(last, float(t[-1]))
        loc = np.zeros((len(keys), 3))
        rot = np.zeros((len(keys), 4))
        prev = None
        for i, k in enumerate(keys):
            B = K @ _key_matrix(k) @ Ki
            B[:3, 3] *= scale
            m = Matrix(B.tolist())
            q = m.to_quaternion()
            if prev is not None and prev.dot(q) < 0:   # keep quaternions continuous
                q.negate()
            prev = q
            loc[i] = m.to_translation()
            rot[i] = q
        data.append((name, t, loc, rot))
    return act, data, last


def assign_action(rig, act, data):
    """Assign the action to the armature and write the keys."""
    ad = rig.animation_data or rig.animation_data_create()
    ad.action = act
    if ad.action_slot is None and len(act.slots):
        ad.action_slot = act.slots[0]
    for name, t, loc, rot in data:
        if name not in rig.pose.bones:
            continue
        for path, vals in (('pose.bones["%s"].location' % name, loc),
                           ('pose.bones["%s"].rotation_quaternion' % name, rot)):
            for i in range(vals.shape[1]):
                fc = act.fcurve_ensure_for_datablock(rig, path, index=i, group_name=name)
                fc.keyframe_points.clear()
                fc.keyframe_points.add(len(t))
                co = np.empty(len(t) * 2)
                co[0::2] = t
                co[1::2] = vals[:, i]
                fc.keyframe_points.foreach_set("co", co)
                fc.keyframe_points.foreach_set("interpolation", [2] * len(t))  # LINEAR
                fc.update()


def skeleton_key(bone_table, scale=1.0):
    """Two skeletons can share an Action when every bone has the same name, scale and mirroring
    (the Action holds bone-local keys; where a bone stands does not matter)."""
    import hashlib
    parts = []
    for name, rest, K, Ki in bone_frames(bone_table, scale):
        # exact names: Action channels address pose bones by their case-sensitive name
        parts.append("%s:%.4f:%.4f:%.4f" % (name, K[0, 0], K[1, 1], K[2, 2]))
    return hashlib.md5("|".join(sorted(parts)).encode()).hexdigest()[:16]


def _find_action(anm_name, skel, bones=None):
    for a in bpy.data.actions:
        if a.get("rf2_anm", "").lower() == anm_name.lower() and a.get("rf2_skeleton") == skel:
            if bones is None or _action_bones(a) <= bones:     # never trust a stored key alone
                return a
    return None


def load_anm_on(rig, path, scene, action_cache=None, scale=1.0):
    """Load one ANM onto an armature. An Action already made for the same file and a matching
    skeleton is reused, so many marshals share one Action per animation."""
    import base64
    mesh = mesh_of(rig)
    if mesh is None or not mesh.get("gmt_bones"):
        raise ValueError("%s has no animated rF2 mesh" % rig.name)
    table = base64.b64decode(mesh["gmt_bones"])
    skel = skeleton_key(table, scale)
    rig["rf2_skeleton"] = skel
    fps = scene.render.fps / (scene.render.fps_base or 1.0)
    act = _find_action(os.path.basename(path), skel, {b.name for b in rig.data.bones})
    if act is None:
        anm = read_anm(path)
        name = os.path.splitext(os.path.basename(path))[0]
        act, data, last = anm_to_action(anm, table, name, fps, scale)
        act.use_fake_user = True
        act.use_frame_range = True
        act.frame_start, act.frame_end = 1.0, max(2.0, last)
        act["rf2_anm"] = os.path.basename(path)
        act["rf2_anm_path"] = os.path.abspath(path)
        act["rf2_skeleton"] = skel
        assign_action(rig, act, data)
    else:
        ad = rig.animation_data or rig.animation_data_create()
        ad.action = act
        if len(act.slots):
            ad.action_slot = act.slots[0]
    return act


def _action_bones(act):
    """Pose bone names an Action animates."""
    names = set()
    try:
        for layer in act.layers:
            for strip in layer.strips:
                for bag in strip.channelbags:
                    for fc in bag.fcurves:
                        p = fc.data_path
                        if p.startswith('pose.bones["'):
                            names.add(p[12:p.index('"]', 12)])
    except (AttributeError, ValueError):
        pass
    return names


def rig_skeleton(rig, mesh):
    """Always computed from the GMT bone table: a key stored by an older version of the add-on
    may have been made with a different rule."""
    import base64
    if mesh is not None and mesh.get("gmt_bones"):
        return skeleton_key(base64.b64decode(mesh["gmt_bones"]))
    return rig.get("rf2_skeleton")


def find_anm_file(scene, anm_name, hint=None):
    from . import rf2_matjson
    cands = []
    if hint:
        cands.append(hint)
    for d in rf2_matjson.scene_dirs(scene, "rf2_tex_dirs"):
        cands.append(os.path.join(d, anm_name))
    for c in cands:
        if os.path.isfile(c):
            return c
        d, fn = os.path.split(c)
        if os.path.isdir(d):
            for e in os.listdir(d):
                if e.lower() == fn.lower():
                    return os.path.join(d, e)
    return None


def resolve_action(rig, mesh, anm_name, scene):
    """The Action that plays anm_name on this skeleton: one made for the same skeleton, an older
    one that animates exactly these bones, or the ANM loaded again from its file."""
    skel = rig_skeleton(rig, mesh)
    bones = {b.name for b in rig.data.bones}
    cands = [a for a in bpy.data.actions if a.get("rf2_anm", "").lower() == anm_name.lower()]
    for a in cands:
        if skel and a.get("rf2_skeleton") == skel and _action_bones(a) <= bones:
            return a
    hint = next((a.get("rf2_anm_path") for a in cands if a.get("rf2_anm_path")), None)
    path = find_anm_file(scene, anm_name, hint)
    if path is None:
        return None
    return load_anm_on(rig, path, scene)


def anim_files(ob):
    """ANM file names referenced by the object's SCN instance."""
    out = []
    for line in str(ob.get("scn_anims", "")).split("\n"):
        for part in line.split():
            if part.lower().startswith("animfile="):
                out.append(part.split("=", 1)[1].strip())
    return out


class rest_pose:
    """Context manager: all armatures in rest position (export uses the bind pose, not the
    current animation frame)."""

    def __init__(self, context):
        self.context = context
        self.saved = []

    def __enter__(self):
        for arm in bpy.data.armatures:
            if arm.pose_position != "REST":
                self.saved.append((arm, arm.pose_position))
                arm.pose_position = "REST"
        if self.saved:
            self.context.view_layer.update()
        return self

    def __exit__(self, *exc):
        for arm, pp in self.saved:
            arm.pose_position = pp
        if self.saved:
            self.context.view_layer.update()
        return False


def apply_scene_range(scene, actions):
    ends = [a.frame_end for a in actions if a is not None]
    if ends:
        scene.frame_start = 1
        scene.frame_end = int(max(ends) + 0.5)


# ---------------------------------------------------------------------------
# operators / panel
# ---------------------------------------------------------------------------

from bpy.props import CollectionProperty, StringProperty  # noqa: E402
from bpy.types import Operator, Panel, OperatorFileListElement  # noqa: E402
from bpy_extras.io_utils import ImportHelper  # noqa: E402


def _target(context):
    ob = context.object
    if ob is None:
        return None, None
    if ob.type == "ARMATURE":
        return ob, mesh_of(ob)
    if ob.type == "MESH" and ob.get("gmt_bones"):
        return rig_of(ob), ob
    return None, None


class RF2_OT_add_skeleton(Operator):
    """Create the armature for an animated rF2 mesh (bind pose from the GMT bone table)"""
    bl_idname = "object.rf2_add_skeleton"
    bl_label = "Add Skeleton"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        rig, mesh = _target(context)
        return mesh is not None and rig is None

    def execute(self, context):
        rig, mesh = _target(context)
        build_armature(context, mesh)
        return {"FINISHED"}


class RF2_OT_load_anm(Operator, ImportHelper):
    """Load rFactor 2 ANM files as Actions onto the animated mesh's skeleton"""
    bl_idname = "object.rf2_load_anm"
    bl_label = "Load ANM"
    bl_options = {"REGISTER", "UNDO"}
    filename_ext = ".anm"
    filter_glob: StringProperty(default="*.anm;*.ANM", options={"HIDDEN"})
    files: CollectionProperty(type=OperatorFileListElement, options={"HIDDEN", "SKIP_SAVE"})
    directory: StringProperty(subtype="DIR_PATH", options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return _target(context)[1] is not None

    def execute(self, context):
        rig, mesh = _target(context)
        if rig is None:
            rig = build_armature(context, mesh)
        paths = [os.path.join(self.directory, f.name) for f in self.files if f.name] or [self.filepath]
        acts, first = [], None
        for p in paths:
            try:
                act = load_anm_on(rig, p, context.scene)
            except (ValueError, OSError, struct.error) as ex:
                self.report({"WARNING"}, "%s: %s" % (os.path.basename(p), ex))
                continue
            names = [n for n in str(mesh.get("rf2_extra_anims", "")).split("\n") if n]
            if act.get("rf2_anm") and act["rf2_anm"].lower() not in (n.lower() for n in names):
                names.append(act["rf2_anm"])
                mesh["rf2_extra_anims"] = "\n".join(names)
            acts.append(act)
            first = first or act
        if first is not None:
            rig.animation_data.action = first
            if len(first.slots):
                rig.animation_data.action_slot = first.slots[0]
            apply_scene_range(context.scene, acts)
        self.report({"INFO"}, "%d animation(s) loaded" % len(acts))
        return {"FINISHED"} if acts else {"CANCELLED"}


class RF2_OT_play_action(Operator):
    """Show this animation on the skeleton and play it"""
    bl_idname = "object.rf2_play_action"
    bl_label = "Play"
    anm: StringProperty()

    def execute(self, context):
        rig, mesh = _target(context)
        if rig is None:
            return {"CANCELLED"}
        try:
            act = resolve_action(rig, mesh, self.anm, context.scene)
        except (ValueError, OSError, struct.error) as ex:
            self.report({"WARNING"}, "%s: %s" % (self.anm, ex))
            return {"CANCELLED"}
        if act is None:
            self.report({"WARNING"}, "%s not found - load it with 'Load ANM'" % self.anm)
            return {"CANCELLED"}
        ad = rig.animation_data or rig.animation_data_create()
        ad.action = act
        if len(act.slots):
            ad.action_slot = act.slots[0]
        context.scene.frame_start = 1
        context.scene.frame_end = int(act.frame_end + 0.5)
        context.scene.frame_set(1)
        if not context.screen.is_animation_playing:
            bpy.ops.screen.animation_play()
        return {"FINISHED"}


class OBJECT_PT_rf2_animation(Panel):
    bl_label = "rFactor 2 Animation"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "object"

    @classmethod
    def poll(cls, context):
        return _target(context)[1] is not None

    def draw(self, context):
        l = self.layout
        rig, mesh = _target(context)
        if rig is None:
            l.label(text="No skeleton yet", icon="INFO")
            l.operator(RF2_OT_add_skeleton.bl_idname, icon="ARMATURE_DATA")
            return
        l.label(text="Skeleton: %s (%d bones)" % (rig.name, len(rig.data.bones)), icon="ARMATURE_DATA")
        cur = rig.animation_data.action if rig.animation_data else None
        cur_anm = cur.get("rf2_anm", "").lower() if cur is not None else ""
        names = []
        for fn in anim_files(mesh) + [n for n in str(mesh.get("rf2_extra_anims", "")).split("\n") if n]:
            if fn.lower() not in (n.lower() for n in names):
                names.append(fn)
        if cur_anm and cur_anm not in (n.lower() for n in names):
            names.append(cur.get("rf2_anm"))
        col = l.column(align=True)
        for fn in names:
            row = col.row(align=True)
            row.label(text=fn, icon="ACTION" if fn.lower() == cur_anm else "BLANK1")
            op = row.operator(RF2_OT_play_action.bl_idname, text="", icon="PLAY")
            op.anm = fn
        if not names:
            col.label(text="No animation")
        l.operator(RF2_OT_load_anm.bl_idname, icon="IMPORT")
        l.label(text="Move the skeleton (or the mesh) - the export keeps the bind pose", icon="INFO")


classes = (RF2_OT_add_skeleton, RF2_OT_load_anm, RF2_OT_play_action, OBJECT_PT_rf2_animation)
