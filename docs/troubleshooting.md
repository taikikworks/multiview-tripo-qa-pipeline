# Troubleshooting Guide

Common failure modes encountered across Tripo3D, Blender 5.2+, and quantitative 3D QA—along with verified fixes.

## 1. Tripo3D API Runner (`scripts/tripo_multiview_runner.py`)

### "Existing state file detected" (Exit Code 4)
- **Cause:** The double-billing guard found an existing `<out_glb>.state.json` from a prior submission or uncertain timeout.
- **Fix:**
  - To recover the already-billed task without spending new credits:
    ```bash
    python scripts/tripo_multiview_runner.py --resume --out-glb path/to/model.glb
    ```
  - To intentionally start a fresh paid submission: pass `--force-new`.

### "POST /task ended with an uncertain network/timeout error"
- **Cause:** The HTTP request timed out after connecting, so the server may have accepted the task.
- **Fix:** Check your Tripo3D dashboard for the latest task ID and recover it via:
  ```bash
  python scripts/tripo_multiview_runner.py --task-id <TASK_ID> --out-glb path/to/model.glb
  ```

### View File Not Found (`01_front.png` vs `front.png`)
- Both numbered (`01_front..04_right`) and plain (`front..right`) `.png`/`.jpg` naming are supported. Run `--validate-only` before spending credits to verify file detection and image integrity.

---

## 2. Blender 5.2+ Post-Processing & Baking

### White Speckles or Ray-Miss Holes in Baked PBR Maps
- **Cause:** Either `cage_extrusion` is too tight/wide, or `EdgeSplit` was applied to the low-poly mesh before Cycles High-to-Low baking.
- **Fix:**
  - Inspect `Preview/bake_error_map.png` (red pixels show exact ray-miss areas inside the true UV occupancy mask).
  - Never apply `EdgeSplit` before baking; keep the welded continuous MikkTSpace mesh.
  - Tune `--cage-ratio` (default `0.004`, try `0.002` for thin cloth/cape hems or `0.008` for deep armor recesses).

### High Non-Manifold Count Reported on Valid GLB Files
- **Cause:** glTF 2.0 splits vertices along UV seams and hard normals in GPU buffers.
- **Fix:** `multiview-qa inspect` automatically separates **spatial-welded geometric non-manifold edges** (`non_manifold_edges`) from **glTF UV-seam split edges** (`raw_split_edges`). Use `blender_postprocess_template.py` to weld raw Tripo GLBs via `--weld-dist-ratio` before decimation.

### PyYAML Missing Inside Blender's Bundled Python
- **Cause:** `scripts/blender_assemble_parts.py` accepts `.yaml` when `PyYAML` is available inside Blender's Python, or `.json` with zero extra dependencies.
- **Fix:** Convert YAML to JSON first with system Python (`python -c "import yaml, json, pathlib; ..."`) or install PyYAML into Blender's Python environment.

### GPU Bake Fails or Crashes on Older Drivers
- **Fix:** Pass `--device cpu` explicitly to `scripts/blender_postprocess_template.py` for deterministic, driver-independent baking.

---

## 3. Multi-View Quantitative QA (`multiview-qa check-views`)

### Asymmetric Subjects Fail Mirror IoU
- **Cause:** Characters holding a weapon in one hand or asymmetric cameras naturally fail bilateral `left` vs `fliplr(right)` IoU checks.
- **Fix:** Pass `--no-symmetry` or use a preset with `bilateral_symmetry: false` (e.g., `--preset hard_surface`).
