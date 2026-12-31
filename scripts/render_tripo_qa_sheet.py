"""Blender 5.2+ headless multi-angle QA sheet renderer for raw Tripo3D GLB outputs.

Produces matching orthographic views + 3/4 perspective renders and a combined
contact sheet so independent QA agents (@species-id-critic x3 and
@tripo-reference-critic x1) can visually audit Tripo3D output before repair/rigging.

Usage:
  blender -b --factory-startup --python-exit-code 1 -P render_tripo_qa_sheet.py -- \
    --glb path/to/tripo_raw.glb --out-dir path/to/qa_renders --mode standard
  blender -b --factory-startup --python-exit-code 1 -P render_tripo_qa_sheet.py -- \
    --glb path/to/tripo_raw.glb --out-dir path/to/qa_renders --mode upright_beetle
"""
import argparse
import json
import math
import struct
import sys
import zlib
from pathlib import Path

import bpy
import numpy as np
from mathutils import Euler, Matrix, Vector


def parse_args() -> argparse.Namespace:
    argv = sys.argv
    if "--" in argv:
        argv = argv[argv.index("--") + 1 :]
    else:
        argv = []
    ap = argparse.ArgumentParser(description="Render multi-angle QA sheet for raw Tripo3D GLB")
    ap.add_argument("--glb", required=True, help="Input Tripo3D .glb file path")
    ap.add_argument("--out-dir", required=True, help="Output directory for PNG renders and JSON metadata")
    ap.add_argument(
        "--mode",
        choices=["standard", "upright_beetle", "upright_front_top"],
        default="standard",
        help="standard: default Tripo orientation (+X forward, +Z up); upright_beetle: Mode B beetle restore Euler(-90,-90,0); upright_front_top: Mode B upright top-as-front restore Euler(0,-90,0)",
    )
    ap.add_argument("--res", type=int, default=768, help="Per-view square resolution (default: 768)")
    ap.add_argument(
        "--pitch-deg",
        type=float,
        default=0.0,
        help="Optional Y-axis pitch restore rotation in degrees applied in standard mode (e.g. -36.0 for 36-deg tilted 4-view input)",
    )
    return ap.parse_args(argv)


def clear_scene() -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)


def setup_render_engine(scene: bpy.types.Scene, res: int) -> str:
    chosen = None
    for eng in ("BLENDER_EEVEE", "BLENDER_EEVEE_NEXT", "CYCLES"):
        try:
            scene.render.engine = eng
            chosen = eng
            break
        except TypeError:
            continue
    if chosen is None:
        raise RuntimeError("No supported render engine available.")

    if chosen == "CYCLES":
        scene.cycles.device = "CPU"
        scene.cycles.samples = 24
        scene.cycles.use_denoising = True
    elif hasattr(scene, "eevee"):
        if hasattr(scene.eevee, "taa_render_samples"):
            scene.eevee.taa_render_samples = 24

    scene.render.resolution_x = res
    scene.render.resolution_y = res
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.render.film_transparent = False

    # Color management: neutral/standard so white background stays clean
    for vt in ("Khronos PBR Neutral", "Standard", "AgX"):
        try:
            scene.view_settings.view_transform = vt
            break
        except TypeError:
            continue
    try:
        scene.view_settings.look = "None"
    except TypeError:
        pass
    scene.view_settings.exposure = 0.0
    return chosen


def setup_white_studio_world(scene: bpy.types.Scene) -> None:
    world = bpy.data.worlds.new("QA_WhiteWorld")
    scene.world = world
    nt = getattr(world, "node_tree", None)
    if nt is not None:
        bg = next((n for n in nt.nodes if n.type == "BACKGROUND"), None)
        if bg is not None:
            bg.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)
            bg.inputs["Strength"].default_value = 0.55
    else:
        world.color = (1.0, 1.0, 1.0)


def setup_studio_lights(center: Vector, radius: float) -> None:
    # Balanced shadow-softened 4-direction studio lights calibrated to avoid blowing out metallic albedo
    specs = [
        ("Key_TopFront", (1.4, 1.2, 1.8), 65.0, 2.8),
        ("Fill_Left", (0.4, 1.8, 0.9), 45.0, 3.2),
        ("Fill_Right", (-0.6, -1.8, 0.9), 45.0, 3.2),
        ("Bounce_Bottom", (0.2, 0.0, -2.0), 55.0, 3.5),
    ]
    dist = max(radius * 2.8, 1.5)
    for name, dir_v, energy_base, size_mul in specs:
        ldata = bpy.data.lights.new(name=name, type="AREA")
        ldata.shape = "DISK"
        ldata.size = max(radius * size_mul, 0.5)
        # Scale energy with distance squared so illumination is scale-invariant
        ldata.energy = energy_base * (dist / 2.5) ** 2
        lobj = bpy.data.objects.new(name=name, object_data=ldata)
        bpy.context.collection.objects.link(lobj)
        d = Vector(dir_v).normalized()
        lobj.location = center + d * dist
        aim = (center - lobj.location).to_track_quat("-Z", "Y")
        lobj.rotation_euler = aim.to_euler()


def import_and_orient_glb(glb_path: Path, mode: str, pitch_deg: float = 0.0) -> list[bpy.types.Object]:
    res = bpy.ops.import_scene.gltf(filepath=str(glb_path))
    if res != {"FINISHED"}:
        raise RuntimeError(f"Failed to import GLB: {glb_path}")

    bpy.context.view_layer.update()
    roots = [o for o in bpy.context.scene.objects if o.parent is None]
    if mode == "upright_beetle":
        rot = Euler((-math.pi / 2.0, -math.pi / 2.0, 0.0), "XYZ").to_matrix().to_4x4()
        for r in roots:
            r.matrix_world = rot @ r.matrix_world
        bpy.context.view_layer.update()
    elif mode == "upright_front_top":
        rot = Euler((0.0, -math.pi / 2.0, 0.0), "XYZ").to_matrix().to_4x4()
        for r in roots:
            r.matrix_world = rot @ r.matrix_world
        bpy.context.view_layer.update()
    elif abs(pitch_deg) > 1e-6:
        rot = Euler((0.0, math.radians(pitch_deg), 0.0), "XYZ").to_matrix().to_4x4()
        for r in roots:
            r.matrix_world = rot @ r.matrix_world
        bpy.context.view_layer.update()

    meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    if not meshes:
        raise RuntimeError(f"No mesh objects found in GLB: {glb_path}")
    return meshes


def world_bounds(meshes: list[bpy.types.Object]) -> tuple[Vector, Vector, Vector, Vector, int, int]:
    depsgraph = bpy.context.evaluated_depsgraph_get()
    pts = []
    total_verts = 0
    total_tris = 0
    for ob in meshes:
        ev = ob.evaluated_get(depsgraph)
        me = ev.to_mesh()
        try:
            me.calc_loop_triangles()
            total_verts += len(me.vertices)
            total_tris += len(me.loop_triangles)
            mw = ev.matrix_world
            for corner in ob.bound_box:
                pts.append(mw @ Vector(corner))
        finally:
            ev.to_mesh_clear()

    bmin = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    bmax = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    center = (bmin + bmax) * 0.5
    size = bmax - bmin
    return bmin, bmax, center, size, total_verts, total_tris


def set_camera_basis(cam_obj: bpy.types.Object, location: Vector, target: Vector, up_vec: Vector) -> None:
    forward = (target - location).normalized()
    z_axis = -forward  # Blender camera looks along -Z
    x_axis = up_vec.cross(z_axis)
    if x_axis.length < 1e-6:
        raise ValueError("Camera up_vec is parallel to viewing direction.")
    x_axis.normalize()
    y_axis = z_axis.cross(x_axis).normalized()
    rot_m = Matrix((x_axis, y_axis, z_axis)).transposed().to_4x4()
    cam_obj.matrix_world = Matrix.Translation(location) @ rot_m


def render_views(
    scene: bpy.types.Scene,
    center: Vector,
    size: Vector,
    out_dir: Path,
    mode: str,
) -> list[tuple[str, Path]]:
    cam_data = bpy.data.cameras.new("QA_Cam")
    cam_data.clip_start = 0.001
    cam_data.clip_end = 1000.0
    cam_obj = bpy.data.objects.new("QA_Cam", cam_data)
    bpy.context.collection.objects.link(cam_obj)
    scene.camera = cam_obj

    max_dim = max(size.x, size.y, size.z, 1e-4)
    radius = size.length * 0.5
    ortho_dist = max_dim * 3.0
    ortho_scale = max_dim * 1.18

    if mode == "upright_beetle":
        # +Y forward, +Z up, -X left, +X right (6-view dorsal-first convention)
        view_defs = [
            ("01_top", "ORTHO", Vector((0, 0, 1)), Vector((0, 1, 0))),
            ("02_bottom", "ORTHO", Vector((0, 0, -1)), Vector((0, 1, 0))),
            ("03_front", "ORTHO", Vector((0, 1, 0)), Vector((0, 0, 1))),
            ("04_back", "ORTHO", Vector((0, -1, 0)), Vector((0, 0, 1))),
            ("05_left", "ORTHO", Vector((-1, 0, 0)), Vector((0, 0, 1))),
            ("06_right", "ORTHO", Vector((1, 0, 0)), Vector((0, 0, 1))),
            ("07_iso_front", "PERSP", Vector((-0.85, 1.0, 0.75)).normalized(), Vector((0, 0, 1))),
            ("08_iso_rear", "PERSP", Vector((0.85, -1.0, 0.70)).normalized(), Vector((0, 0, 1))),
        ]
    else:
        # Tripo3D standard multiview GLB orientation in Blender: +X forward, +Z up, +Y subject-left, -Y subject-right
        view_defs = [
            ("01_front", "ORTHO", Vector((1, 0, 0)), Vector((0, 0, 1))),
            ("02_left", "ORTHO", Vector((0, 1, 0)), Vector((0, 0, 1))),
            ("03_back", "ORTHO", Vector((-1, 0, 0)), Vector((0, 0, 1))),
            ("04_right", "ORTHO", Vector((0, -1, 0)), Vector((0, 0, 1))),
            ("05_top", "ORTHO", Vector((0, 0, 1)), Vector((-1, 0, 0))),
            ("06_bottom", "ORTHO", Vector((0, 0, -1)), Vector((-1, 0, 0))),
            ("07_iso_front", "PERSP", Vector((1.0, 0.85, 0.65)).normalized(), Vector((0, 0, 1))),
            ("08_iso_rear", "PERSP", Vector((-1.0, -0.85, 0.65)).normalized(), Vector((0, 0, 1))),
        ]

    rendered: list[tuple[str, Path]] = []
    for name, cam_type, dir_v, up_v in view_defs:
        cam_data.type = cam_type
        if cam_type == "ORTHO":
            cam_data.ortho_scale = ortho_scale
            loc = center + dir_v * ortho_dist
        else:
            cam_data.lens = 50.0
            fov = cam_data.angle
            persp_dist = (radius / max(math.sin(fov * 0.5), 0.1)) * 1.18
            loc = center + dir_v * persp_dist
        set_camera_basis(cam_obj, loc, center, up_v)
        out_path = out_dir / f"{name}.png"
        scene.render.filepath = str(out_path)
        bpy.ops.render.render(write_still=True)
        rendered.append((name, out_path))

    return rendered


def _write_rgb_png(dst: Path, rgb_u8: np.ndarray) -> None:
    """Pure-Python/NumPy RGB PNG writer (avoids Blender Image.save() empty-file quirks)."""
    h, w, _ = rgb_u8.shape
    raw = b"".join(b"\x00" + rgb_u8[y].tobytes() for y in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")
    dst.write_bytes(png)


def save_grid_sheet(panel_paths: list[Path], dst: Path, cols: int, rows: int, pad: int = 8) -> None:
    imgs = []
    w = h = None
    for p in panel_paths:
        im = bpy.data.images.load(str(p), check_existing=False)
        try:
            iw, ih = im.size[0], im.size[1]
            if w is None:
                w, h = iw, ih
            arr = np.empty(iw * ih * 4, dtype=np.float32)
            im.pixels.foreach_get(arr)
            # Flip vertically from Blender bottom-to-top to standard top-to-bottom RGB
            arr = arr.reshape((ih, iw, 4))[::-1, :, :3]
            imgs.append(arr)
        finally:
            bpy.data.images.remove(im)

    if not imgs or w is None or h is None:
        return

    out_w = cols * w + (cols + 1) * pad
    out_h = rows * h + (rows + 1) * pad
    canvas = np.full((out_h, out_w, 3), 0.90, dtype=np.float32)

    for idx, arr in enumerate(imgs[: cols * rows]):
        r = idx // cols
        c = idx % cols
        y0 = r * (h + pad) + pad
        x0 = c * (w + pad) + pad
        canvas[y0 : y0 + h, x0 : x0 + w, :] = arr

    rgb_u8 = np.clip(np.rint(canvas * 255.0), 0, 255).astype(np.uint8)
    _write_rgb_png(dst, rgb_u8)


def main() -> int:
    args = parse_args()
    glb_path = Path(args.glb).resolve()
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    if not glb_path.exists():
        print(f"ERROR: GLB not found: {glb_path}", file=sys.stderr)
        return 1

    clear_scene()
    scene = bpy.context.scene
    engine = setup_render_engine(scene, args.res)
    setup_white_studio_world(scene)

    meshes = import_and_orient_glb(glb_path, args.mode, args.pitch_deg)
    bmin, bmax, center, size, total_verts, total_tris = world_bounds(meshes)
    setup_studio_lights(center, size.length * 0.5)

    rendered = render_views(scene, center, size, out_dir, args.mode)

    # Primary 3x2 sheet matching reference layout
    ortho_panels = [p for _, p in rendered[:6]]
    sheet_path = out_dir / "tripo_qa_sheet.png"
    save_grid_sheet(ortho_panels, sheet_path, cols=3, rows=2)

    # Perspective 2x1 sheet (front 3/4 + rear 3/4)
    persp_panels = [p for name, p in rendered if "iso" in name]
    iso_sheet_path = out_dir / "tripo_qa_iso_sheet.png"
    if len(persp_panels) >= 2:
        save_grid_sheet(persp_panels[:2], iso_sheet_path, cols=2, rows=1)
    elif len(persp_panels) == 1:
        save_grid_sheet(persp_panels[:1], iso_sheet_path, cols=1, rows=1)

    meta = {
        "glb": str(glb_path),
        "mode": args.mode,
        "engine": engine,
        "mesh_objects": len(meshes),
        "vertices": total_verts,
        "triangles": total_tris,
        "bbox_min": [round(v, 5) for v in bmin],
        "bbox_max": [round(v, 5) for v in bmax],
        "dimensions": [round(v, 5) for v in size],
        "sheet": str(sheet_path),
        "iso_sheet": str(iso_sheet_path),
        "views": {name: str(p) for name, p in rendered},
    }
    meta_path = out_dir / "tripo_qa_meta.json"
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    print("@@JSON@@" + json.dumps(meta, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
