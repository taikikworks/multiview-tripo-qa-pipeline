# Multi-View → Tripo3D → Game-Ready FBX/GLB (`multiview-qa`)

[English](README.md) | [日本語](README.ja.md)

**Know whether an AI-generated 3D model is safe to ship into your game engine—before it wastes credits or breaks in Unity/Unreal.**

`multiview-tripo-qa-pipeline` combines **deterministic quantitative QA** (multi-view images + 3D mesh topology/UVs + direct FBX/GLB re-import verification) with **multi-agent blind QA gates** and **resilient Tripo3D v3.1 + Blender 5.2+ automation**.

| Input Multi-View (Phase 2) | Raw Tripo3D 8-View QA (Phase 3) | Final Baked 2K PBR & Rigged FBX (Phase 5) |
| :---: | :---: | :---: |
| ![Knight Multi-View](showcase/medieval_knight/multiview_sheet.jpg) | ![Knight Tripo QA](showcase/medieval_knight/tripo_qa_sheet.jpg) | ![Knight Final PBR](showcase/medieval_knight/pbr_4view_sheet.jpg) |

---

## 5 Core Capabilities

1. **Zero-API-Key 3D Mesh Inspector (`multiview-qa inspect`):** Audit any `.glb`, `.obj`, or `.fbx` against game-engine/category presets (`unity`, `unreal`, `mobile`, `humanoid`, `quadruped`, `hard_surface`) with pure-Python GLB/OBJ parsing or optional Blender `bmesh` + `BVHTree` self-intersection checks.
2. **Deterministic Multi-View & Consensus Gate (`multiview_qa` + `qa_gate`):** Quantitatively checks resolution, white background purity, edge cropping, height/ground drift, optional bilateral Mirror IoU, duplicates, and floating debris—paired with a coded 3/3 & 3+1 consensus state machine separating `PASS` from `HUMAN_APPROVED` and `ESCALATED`.
3. **Billing-Safe Tripo3D Runner:** Accepts both `01_front.png` and `front.png`, validates images and output writability *before* billing, persists task IDs immediately for `--resume` recovery, and guards against double-billing on uncertain timeouts.
4. **Honest Direct Re-Import QA in Blender 5.2+:** Verifies empty-scene **direct FBX and GLB re-imports before any material reconstruction**, compares them side-by-side against external 6-map 2K PBR reconstruction (`Preview/material_comparison.png`), uses exact UV triangle rasterization for padding/overlap/bake-miss detection, and writes `Preview/reimport_qa_report.json` with a real `PASS`/`FAIL` exit code.
5. **Pre-Generation Risk Triage & Honest Failure Boundaries:** Flags structural Image-to-3D traps (like thin hinged laptops) *before* spending credits, backed by an empirical 4-asset showcase including a real escalation case.

---

## 10-Second Quickstart (No API Key or Blender Required!)

Try the offline quantitative QA tools immediately on the bundled sample assets:

```bash
pip install -e .

# 1. Inspect a 3D GLB against Unity game-ready rules + generate an HTML dashboard
multiview-qa inspect examples/sample_asset.glb --preset unity --html-out out/demo_report.html

# 2. Run quantitative orthographic QA on multi-view reference images
multiview-qa check-views examples/sample_views --preset humanoid

# 3. Check pre-generation Image-to-3D failure risk before spending credits
multiview-qa risk "fictional 14-inch laptop"

# 4. Run zero-API synthetic fault-injection QA benchmark (TPR / FPR / F1)
multiview-qa benchmark-synthetic

# 5. Dry-run the Tripo3D runner without an API key (validates views, paths & budget)
python scripts/tripo_multiview_runner.py \
  --dry-run --input-dir examples/sample_views --out-glb out/demo.glb --strict-views
```

*(Without `pip install -e .`, you can also invoke `python scripts/mesh_qa.py ...` and `python scripts/multiview_qa.py ...` directly.)*

---

## Full Production Quickstart (Tripo3D v3.1 + Blender 5.2+)

### 1. Run Tripo3D Multiview Generation Safely
Set `TRIPO_API_KEY` (or put it in `.env`; see `.env.example`):

```bash
# Check credit balance without specifying paths
python scripts/tripo_multiview_runner.py --balance-only

# Submit 4 views (accepts 01_front..04_right OR front..right) with budget cap & resume state
python scripts/tripo_multiview_runner.py \
  --input-dir ./views \
  --out-glb ./out/raw_tripo.glb \
  --strict-views \
  --max-credits 60 \
  --output-json ./out/tripo_summary.json

# If interrupted during polling/download, resume without re-billing:
python scripts/tripo_multiview_runner.py --resume --out-glb ./out/raw_tripo.glb
```

### 2. Render 8-View Headless QA Contact Sheet
```bash
blender -b --factory-startup --python-exit-code 1 \
  -P scripts/render_tripo_qa_sheet.py -- \
  --glb ./out/raw_tripo.glb \
  --out-dir ./out/qa_renders \
  --mode standard
```

### 3. Weld, Decimate, Bake 2K PBR 6-Maps & Run Direct FBX/GLB Re-Import QA
```bash
blender -b --factory-startup --python-exit-code 1 \
  -P scripts/blender_postprocess_template.py -- \
  --glb ./out/raw_tripo.glb \
  --out-dir ./out/export \
  --name MyAsset \
  --target-height 1.85 \
  --target-tris 30000 \
  --tex-res 2048 \
  --normal-format opengl \
  --device auto
```

Produces `Models/` (`_Static.fbx`, `.glb`), `Textures/` (6 PBR maps), and `Preview/`:
- `fbx_direct_import.png` / `glb_direct_import.png` (direct empty-scene re-imports *before* material rebuild)
- `pbr_reconstructed.png` & `material_comparison.png` (3-way side-by-side comparison)
- `uv_layout.png`, `uv_overlap.png`, `normal_visualization.png`, `wireframe.png`, `bake_error_map.png`
- `reimport_qa_report.json` (structured `PASS`/`WARN`/`FAIL` report; exits `2` on `FAIL`)

Generate a self-contained HTML QA dashboard from all artifacts:
```bash
multiview-qa report \
  --name MyAsset \
  --reimport-qa ./out/export/Preview/reimport_qa_report.json \
  --preview-dir ./out/export/Preview \
  --out ./out/export/qa_report.html
```

### 4. Auto-Rigging, LOD0–LOD3 Chain & Collision Proxy (Optional)
```bash
blender -b --factory-startup --python-exit-code 1 \
  -P scripts/blender_rig_and_lod.py -- \
  --model ./out/export/Models/MyAsset.glb \
  --out-dir ./out/rig_lod \
  --name MyAsset \
  --rig-template humanoid \
  --generate-lods \
  --generate-collision

# Audit surface deviation & 3-axis silhouette IoU between LOD0 and LOD1:
multiview-qa compare ./out/rig_lod/Models/MyAsset_LOD0.glb ./out/rig_lod/Models/MyAsset_LOD1.glb

# Audit PBR 6-map texture directory (PoT, normal-map unit length, flat-albedo check):
multiview-qa check-textures ./out/export/Textures --expected-res 2048
```

### 5. Install Antigravity Agent Skill & Independent Critics (Optional)
```bash
cp -r skill/nanobanana-tripo-fbx ~/.gemini/config/skills/
cp agents/*.md ~/.gemini/config/agents/
```

---

## Architecture Overview

```mermaid
flowchart TD
    R["Pre-Flight Risk Triage<br/>(multiview-qa risk)"] --> A["Phase 1: Orthographic Multi-View Generation<br/>(4-View or 6-View + 0 deg CAD Guide)"]
    A --> B["Phase 2 Gate (Max 3 Rounds)"]
    B --> B1["Quantitative Image QA (multiview_qa)<br/>+ @multiview-qa-critic"]
    B --> B2["@species-id-critic x 3 (Blind Panel)"]
    B1 --> B3{"PASS AND 3/3 OK?"}
    B2 --> B3
    B3 -- "No (R1-R2)" --> A
    B3 -- "No (R3 Cap)" --> H1["Human Escalation<br/>(HUMAN_APPROVED / Fix / Abort)"]
    B3 -- "Yes" --> C["Phase 3: Tripo3D v3.1 Runner<br/>(--resume / Double-Billing Guard)"]
    C --> D["8-View QA Render + 3+1 Gate<br/>(Max 2 Retries / 3 Total Attempts)"]
    D -- "PASS" --> F["Phase 4-5: Blender 5.2+ Post-Process<br/>Weld -> Exact UV Mask Bake -> FBX/GLB"]
    D -- "Exhausted" --> H2["Human Escalation<br/>(Part-Split / Blender Fallback)"]
    F --> G["Direct FBX & GLB Re-Import QA<br/>+ reimport_qa_report.json + HTML Report"]
```

---

## Empirical 4-Asset Benchmark

| Asset | Look / Style | Phase 2 (Multi-View Gate) | Phase 3 (Tripo3D v3.1 + 3+1 Gate) | Blender Post-Process & Final Output | Outcome |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **1. Medieval Heavy Knight** | Stylized Dark-Fantasy PBR | **PASS (R3)** · Geo `9.18/10` · Blind `3/3 OK` | **PASS (Attempt 1 — 4/4)** · Ref `9.06/10` · IoU `0.920–0.946` | Welded `76,318 → 7,342` edges · `29,997` tris · `1.85m` · 18-bone rig | **Full Pipeline Pass** |
| **2. Triceratops** | Hyper-Photorealistic Museum VFX | **Escalated R3 → Human Fix → PASS** · Geo `9.38/10` · Blind `3/3 OK` | **PASS (Attempt 1 — 4/4)** · Ref `9.28/10` · IoU `0.935–0.964` | Welded `51,202 → 4` edges · `29,999` tris · `7.50m` · 21-bone rig | **Full Pipeline Pass** *(Human-in-the-Loop)* |
| **3. Classic 35mm SLR Camera** | Precision Product (Unbranded) | **Escalated R3 → `HUMAN_APPROVED`** · Geo `9.22/10` (`0.22%` H-drift) | **Ref PASS / Blind `2/3 OK`** · Horiz IoU `0.940–0.959` | Welded `94,048 → 11,379` · World-Normal ortho bake restored dials · `44,813` tris | **Hybrid Pass** *(Tripo + Blender Ortho)* |
| **4. Fictional 14" Laptop** | Industrial Photorealistic | **PASS** · Blind `3/3 OK` | **Escalated (3/3 Attempts Failed)** · Thin-plate clamshell occlusion | Gate halted auto-progression as designed; `8,016`-tri showcase rebuilt in Blender | **Honest Boundary Case** |

### More Showcase Results

| Triceratops (Final 2K PBR) | Vintage 35mm SLR (Projected Dials) | Fictional Laptop (Post-Escalation Rebuild) |
| :---: | :---: | :---: |
| ![Triceratops PBR](showcase/triceratops/pbr_4view_sheet.jpg) | ![SLR PBR](showcase/slr_camera/pbr_4view_sheet.jpg) | ![Laptop PBR](showcase/fictional_laptop/pbr_4view_sheet.jpg) |

---

## Hard-Won Engineering Notes

- **glTF 2.0 UV Seam Splitting vs. True Non-Manifold Holes:** `multiview-qa inspect` separates spatial-welded geometric manifoldness (`non_manifold_edges`) from GPU/glTF UV-seam vertex splits (`raw_split_edges`) so valid glTF exports don't trigger false manifold failures.
- **Exact UV Occupancy Masking:** Never derive UV padding masks from baked alpha alone—ray misses leave gaps. `blender_postprocess_template.py` rasterizes the low-poly UV triangles directly to measure exact `uv_coverage_ratio`, `uv_overlap_ratio`, and `bake_miss_ratio`.
- **Never Apply `EdgeSplit` Before High-to-Low Baking:** Splitting hard edges before Cycles baking causes divergent ray-cast speckles; always bake on the welded continuous mesh with MikkTSpace tangents.

---

## Repository Structure

```text
multiview-tripo-qa-pipeline/
├── pyproject.toml                         # Package & `multiview-qa` CLI entry point
├── src/multiview_qa/
│   ├── cli.py                             # inspect / check-views / risk / report / presets
│   ├── config.py                          # Preset loader
│   ├── risk.py                            # Pre-generation failure risk classifier
│   ├── qa/
│   │   ├── multiview.py                   # Quantitative multi-view image QA
│   │   ├── mesh.py                        # Pure-Python GLB/OBJ + Blender bmesh QA
│   │   └── gate.py                        # 3/3 & 3+1 consensus state machine & blind staging
│   ├── blender/
│   │   └── mesh_inspect_worker.py         # Blender 5.2+ bmesh + BVHTree deep inspector
│   └── reports/
│       └── html_report.py                 # Standalone HTML QA dashboard generator
├── scripts/                               # Standalone runnable CLI & Blender scripts
├── presets/                               # Category & game-engine YAML QA presets
├── agents/                                # Independent read-only QA Critic prompts
├── skill/nanobanana-tripo-fbx/            # End-to-end Antigravity orchestration skill
├── examples/                              # API-key-free sample views + watertight sample GLB
├── tests/                                 # Automated test suite (pytest & unittest)
├── showcase/                              # 4-asset empirical visual evidence
├── CHANGELOG.md / ROADMAP.md / CONTRIBUTING.md / SECURITY.md
└── LICENSE (MIT)
```

See [ROADMAP.md](ROADMAP.md) for upcoming milestones (`v0.3.0`–`v1.0.0`). Released under the [MIT License](LICENSE).
