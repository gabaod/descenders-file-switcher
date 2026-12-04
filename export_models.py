"""
Blender export script for Descenders File Switcher.

Run it through Blender (the app's "Import .blend models" button does this for you):

    blender -b your_model.blend --python export_models.py -- <output_dir>

It writes <output_dir>/<model_name>.npz containing, per material, a triangle
mesh (positions, normals, UVs, indices) already evaluated with the armature
pose that is saved in the .blend file, in world space (Blender Z-up).

It also stores the armature bone positions and empties (locators) in the
file's "rig" section so rider placement can be refined later.
"""
import json
import os
import re
import sys

import bpy
import numpy as np


def _args():
    argv = sys.argv
    return argv[argv.index("--") + 1:] if "--" in argv else []


def _safe_name(path):
    stem = os.path.splitext(os.path.basename(path))[0]
    stem = re.sub(r"\s*\(\d+\)\s*$", "", stem)          # "bike_enduro (1)" -> "bike_enduro"
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", stem).strip("_") or "model"


def _foreach(coll, attr, count, width, dtype=np.float32):
    a = np.zeros(count * width, dtype=dtype)
    coll.foreach_get(attr, a)
    return a.reshape(count, width) if width > 1 else a


def _corner_uvs(me, n_loops):
    layer = me.uv_layers.active
    if layer is None:
        return np.zeros((n_loops, 2), np.float32)
    try:                                     # Blender 3.5+ / 5.x
        return _foreach(layer.uv, "vector", n_loops, 2)
    except Exception:
        pass
    try:                                     # older fallback
        return _foreach(layer.data, "uv", n_loops, 2)
    except Exception:
        return np.zeros((n_loops, 2), np.float32)


def _corner_normals(me, n_loops):
    try:                                     # Blender 4.1+ / 5.x
        return _foreach(me.corner_normals, "vector", n_loops, 3)
    except Exception:
        pass
    try:                                     # older
        return _foreach(me.loops, "normal", n_loops, 3)
    except Exception:
        return None


def collect_objects():
    """Every mesh object as (object, hidden_in_blender). Hidden ones are exported too (and flagged), because
    e.g. a hidden Shorts mesh is still needed for the shorts preview. The app ignores hidden parts that it
    can't place on a clothing slot."""
    out = []
    for o in bpy.data.objects:
        if o.type != "MESH":
            continue
        try:
            hidden = bool(o.hide_get() or o.hide_viewport or not o.visible_get())
        except Exception:
            hidden = bool(o.hide_viewport)
        out.append((o, hidden))
    # Keep only the highest detail level when LODs exist
    lod = re.compile(r"_?LOD(\d+)$", re.I)
    if any(lod.search(o.name) for o, _ in out):
        kept = []
        for o, h in out:
            m = lod.search(o.name)
            if m and int(m.group(1)) != 0:
                print(f"[export]   skipped {o.name} (lower detail LOD)")
            else:
                kept.append((o, h))
        out = kept
    return out


def export_object(ob, dg):
    """Return {material_name: (pos, nrm, uv, idx)} for one object, in world space."""
    ev = ob.evaluated_get(dg)
    me = ev.to_mesh(preserve_all_data_layers=True, depsgraph=dg)
    try:
        me.calc_loop_triangles()
        n_tri = len(me.loop_triangles)
        n_loop = len(me.loops)
        n_vert = len(me.vertices)
        if n_tri == 0:
            return {}
        co = _foreach(me.vertices, "co", n_vert, 3)
        tri_v = _foreach(me.loop_triangles, "vertices", n_tri, 3, np.int32)
        tri_l = _foreach(me.loop_triangles, "loops", n_tri, 3, np.int32)
        tri_m = _foreach(me.loop_triangles, "material_index", n_tri, 1, np.int32)
        uv = _corner_uvs(me, n_loop)
        nrm = _corner_normals(me, n_loop)
        if nrm is None:
            vn = _foreach(me.vertices, "normal", n_vert, 3)
            nrm_c = vn[tri_v.reshape(-1)]
        else:
            nrm_c = nrm[tri_l.reshape(-1)]

        M = np.array(ev.matrix_world, dtype=np.float64)
        R = M[:3, :3]
        pos_c = co[tri_v.reshape(-1)].astype(np.float64)
        pos_w = pos_c @ R.T + M[:3, 3]
        try:
            nrm_w = nrm_c.astype(np.float64) @ np.linalg.inv(R)       # inverse-transpose
        except np.linalg.LinAlgError:
            nrm_w = nrm_c.astype(np.float64)
        ln = np.linalg.norm(nrm_w, axis=1, keepdims=True)
        ln[ln == 0] = 1
        nrm_w = nrm_w / ln
        uv_c = uv[tri_l.reshape(-1)]

        slots = ev.material_slots
        out = {}
        mat_per_corner = np.repeat(tri_m, 3)
        for mi in np.unique(tri_m):
            if 0 <= mi < len(slots) and slots[mi].material is not None:
                mname = slots[mi].material.name
            else:
                mname = "None"
            sel = (mat_per_corner == mi)
            out[mname] = (pos_w[sel].astype(np.float32), nrm_w[sel].astype(np.float32),
                          uv_c[sel].astype(np.float32))
        return out
    finally:
        ev.to_mesh_clear()


def weld(pos, nrm, uv):
    """Merge identical corners -> indexed mesh."""
    packed = np.concatenate([pos, nrm, uv], axis=1)
    packed = np.round(packed, 5)
    uniq, inv = np.unique(packed, axis=0, return_inverse=True)
    inv = np.asarray(inv).reshape(-1)
    return (uniq[:, 0:3].astype(np.float32), uniq[:, 3:6].astype(np.float32),
            uniq[:, 6:8].astype(np.float32), inv.astype(np.uint32))


def rig_info():
    info = {"bones": [], "empties": []}
    for o in bpy.data.objects:
        if o.type == "ARMATURE" and o.pose:
            mw = o.matrix_world
            for pb in o.pose.bones:
                info["bones"].append({
                    "armature": o.name, "name": pb.name,
                    "head": [float(x) for x in (mw @ pb.head)],
                    "tail": [float(x) for x in (mw @ pb.tail)],
                })
        elif o.type == "EMPTY":
            info["empties"].append({"name": o.name,
                                    "loc": [float(x) for x in o.matrix_world.translation]})
    return info


def main():
    args = _args()
    out_dir = args[0] if args else os.path.dirname(bpy.data.filepath)
    os.makedirs(out_dir, exist_ok=True)
    name = _safe_name(bpy.data.filepath)

    dg = bpy.context.evaluated_depsgraph_get()
    objs = collect_objects()
    print(f"[export] {name}: {len(objs)} mesh objects")

    merged = {}          # (object name, material) -> list of (pos, nrm, uv)
    hidden_objs = set()
    for ob, hidden in objs:
        try:
            parts = export_object(ob, dg)
        except Exception as e:
            print(f"[export]   SKIPPED {ob.name}: {e}")
            continue
        if not parts:
            print(f"[export]   skipped {ob.name} (no faces)")
            continue
        print(f"[export]   {ob.name}: " + ", ".join(f"{m}={len(v[0]) // 3} tris" for m, v in parts.items())
              + ("   [hidden in Blender - exported anyway]" if hidden else ""))
        if hidden:
            hidden_objs.add(ob.name)
        for m, v in parts.items():
            merged.setdefault((ob.name, m), []).append(v)

    arrays, parts_meta = {}, []
    all_pos = []
    for i, ((obname, mat), chunks) in enumerate(sorted(merged.items())):
        pos = np.concatenate([c[0] for c in chunks])
        nrm = np.concatenate([c[1] for c in chunks])
        uv = np.concatenate([c[2] for c in chunks])
        p, n, u, idx = weld(pos, nrm, uv)
        arrays[f"pos_{i}"], arrays[f"nrm_{i}"], arrays[f"uv_{i}"], arrays[f"idx_{i}"] = p, n, u, idx
        parts_meta.append({"material": mat, "object": obname, "hidden": obname in hidden_objs,
                           "triangles": int(len(idx) // 3)})
        all_pos.append(p)

    if not parts_meta:
        print("[export] ERROR: nothing exported (no visible mesh objects)")
        sys.exit(2)

    allp = np.concatenate(all_pos)
    meta = {"name": name, "source": os.path.basename(bpy.data.filepath),
            "blender": bpy.app.version_string, "parts": parts_meta,
            "bounds": [allp.min(axis=0).tolist(), allp.max(axis=0).tolist()],
            "rig": rig_info()}
    path = os.path.join(out_dir, name + ".npz")
    np.savez_compressed(path, meta=np.array(json.dumps(meta)), **arrays)
    print(f"EXPORT_OK {path}")


main()
