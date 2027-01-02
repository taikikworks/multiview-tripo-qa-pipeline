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
5. **Pre-Generation Risk Triage & Honest Failure Boundaries:** Flags structural Image-to-3D traps (like thin hinged laptops) *before* spending credits, backed by a **7-category asset showcase**, a **14-snapshot Condition A–E comparative analysis** across 4 subjects, and a zero-API **synthetic fault-injection test** (`F1 = 1.000`).

---

## 10-Second Quickstart (No API Key or Blender Required!)

### Option A: Install via `pip` and Inspect Your Own `.glb` / `.obj`

Installing from Git or a wheel bundles all 16 QA presets, 2 part-split manifests, and the synthetic benchmark directly inside the package (note: `pip install` does not unpack the repository's `examples/` folder into your current directory):

```bash
pip install "git+https://github.com/taikikworks/multiview-tripo-qa-pipeline.git@v0.5.11"

# 1. List all 16 built-in presets & 2 part-split manifests
multiview-qa presets

# 2. Inspect any local GLB against Unity rules + generate an HTML report
multiview-qa inspect path/to/your_model.glb --preset unity --html-out out/report.html

# 3. Check pre-generation Image-to-3D risk & get a ready-to-run part-split Blender command
#    (returns both `assembly_argv` and `assembly_command` pointing to packaged absolute paths;
#     laptop_assembly.yaml enforces per-part grounding for `keyboard_base` and world-axis dimensions for `hinge`)
multiview-qa risk "fictional 14-inch laptop"
multiview-qa plan-parts "fictional 14-inch laptop"

# 4. Run zero-API synthetic fault-injection QA test (7 procedural meshes, F1 = 1.000)
multiview-qa benchmark-synthetic
```

### Option B: Clone the Repository to Try the Bundled `examples/`

```bash
git clone https://github.com/taikikworks/multiview-tripo-qa-pipeline.git
cd multiview-tripo-qa-pipeline
pip install -e .

# 1. Inspect the bundled sample GLB + generate HTML report (links ../examples/sample_asset.glb)
multiview-qa inspect examples/sample_asset.glb --preset unity --html-out out/demo_report.html

# 2. Run quantitative orthographic QA on the bundled multi-view sample images
multiview-qa check-views examples/sample_views --preset humanoid

# 3. Dry-run the Tripo3D runner without an API key (validates views, paths & credit budget)
python scripts/tripo_multiview_runner.py \
  --dry-run --input-dir examples/sample_views --out-glb out/demo.glb --strict-views --max-credits 60
```

*(To view the interactive `<model-viewer>` inside `out/demo_report.html`, serve the repository root over HTTP via `python -m http.server` and open `http://localhost:8000/out/demo_report.html`. All KPI cards, check tables, embedded diagnostics, and JSON work fully offline as a standalone HTML file.)*

---

## Full Production Quickstart (Tripo3D v3.1 + Blender 5.2+)

### 1. Run Tripo3D Multiview Generation Safely
Set `TRIPO_API_KEY` (or put it in `.env`; see `.env.example`):

```bash
# Check credit balance without specifying paths
python scripts/tripo_multiview_runner.py --balance-only

# Submit 4 views (accepts 01_front..04_right OR front..right) with single-task & session budget caps
#   --max-credits    : single-task cap
#   --session-budget : total session budget across attempts (GateSession.max_credits)
#   --session-spent  : cumulative credits already spent prior to this attempt
python scripts/tripo_multiview_runner.py \
  --input-dir ./views \
  --out-glb ./out/raw_tripo.glb \
  --strict-views \
  --max-credits 60 \
  --session-budget 120 \
  --session-spent 60 \
  --output-json ./out/tripo_summary.json

# If interrupted during polling/download, resume without re-billing:
python scripts/tripo_multiview_runner.py --resume --out-glb ./out/raw_tripo.glb
```

> **Pre-Publish GLB/FBX Re-Import QA, Distant Export Precision, UV Union Limit, 4-View Framing & YAML Comments (`v0.5.11`):**
> - **Shared State Locking (`GateSession`):** Concurrent threads and independent local processes sharing the same `--state-json` file are serialized via a fixed sibling `<state>.lock` file (`msvcrt.locking` on Windows, `fcntl.flock` on POSIX) plus unique-temp-file atomic `os.replace()`. Every update reloads and validates the latest state inside the lock so incurred charges, `accounted_task_ids`, history, human decisions, and stricter `max_credits` are never overwritten (direct `save()` on a stale snapshot raises `ConcurrentStateModificationError`).
> - **Budget Validation & Omitted vs. `0`:** Gate, Runner, and `TripoProvider` reject negative numbers, `NaN`, `±inf`, and booleans before state mutation or API calls and preserve corrupted state files byte-for-byte (`CORRUPTED_STATE`). Under an active budget cap (including `0`), omitting `next_attempt_estimated_credits` or setting `null` halts retries (`BUDGET_EXCEEDED` / `halt_budget_unknown_cost`), whereas explicit `0` is a valid zero-cost estimate.
> - **Multi-Part Float64 Distance QA, Distant Export Precision, Mandatory Pre-Publish GLB/FBX Re-Import QA & Fail-Closed Publication (`qa/assembly.py` + `blender_assemble_parts.py`):**
>   - **Supported `generator` values:** Parts without an explicit `mesh` support `procedural_box` (default when `generator` is omitted) and `procedural_cylinder`. Unknown strings, empty/whitespace values, `null`, booleans, numbers, lists, or objects fail pre-flight with the part ID, field name, and value (exit `2`).
>   - **Order-independent float64 QA, distant export decomposition & mandatory pre-publish GLB/FBX re-import QA:** Procedural `size_m` requires all 3 components finite and strictly `> 0`; imported meshes prune zero-area faces using the 6-permutation-invariant float32 half-ULP check (`imported_triangle_has_area()`) before and after baking transforms (`0` positive-area faces fail as `degenerate_mesh`). Multi-part assemblies compute an order-independent `(min + max) / 2` float64 origin (`compute_order_independent_frame`) and apply part `location_m` offsets and grounding in Python `float64`. On export, `split_float32_translation()` decomposes each part's target world XY and grounded Z into an FBX/glTF-exact float32 node translation plus a small float64 residual applied to a temporary export mesh copy (preserving `7.900 mm` / `7.999 mm` gaps within `0.001 mm` at `0 m`, `150 m`, and `±4,096 m` in both GLB and FBX). Before publishing any file, both staged GLB and staged FBX are re-imported into isolated empty Blender scenes and re-verified in Python `float64`: any single-format drift or fault fails closed (`verdict="FAIL"`, exit `2`, `outputs=null`, preserving pre-existing GLB, FBX, and PNG byte-for-byte). *(Note: file-level coordinate precision preserved in GLB/FBX is distinct from downstream game-engine float32 vertex-shader precision at extreme world coordinates.)*
>   - **External `mesh` UV preservation, pre-join 8-layer union limit, strict `reproject_uv` & YAML inline comments:** Explicit `mesh` paths (`.glb`, `.gltf`, `.fbx`, `.obj`) resolve relative to the loaded manifest's parent directory, decouple shared datablocks, bake parent transforms once, and flip winding on negative-determinant transforms. Existing UV layers, seams, out-of-`[0,1]` coordinates, and material references are preserved by default (UV-less objects receive Smart UVs before joining). Before returning early or prepending a collision-free unified index-0 UV channel, `compute_required_uv_layers()` enforces **Blender's 8-UV-layer compatibility limit** (distinct from the general glTF 2.0 specification limit) across the union of all joined UV names (`same9` / `different9` fail pre-export as `uv_layer_limit_exceeded` while `same8` / `different8` retain all 8 layers across GLB and FBX re-imports). `reproject_uv` accepts **strict JSON/YAML booleans only** (`true` / `false`); the zero-dependency fallback YAML parser (`parse_simple_yaml()`) strips quote-aware inline `# ...` comments matching PyYAML while preserving `#` inside single/double quotes (`'panel #1.obj'`) and rejecting non-booleans (`"false"`, `'false'`, `false#literal`, `0`, `null`, `[]`, `{}`).
>   - **Scale- & aspect-invariant 4-view Cycles preview framing:** `compute_preview_camera_framing()` projects all 8 corners of the post-grounding AABB into each view's camera basis (`front`, `side`, `top`, `hero`) to derive exact `ortho_scale`, perspective distance (`fill=0.88`), and per-view `clip_start` / `clip_end`, eliminating edge clipping and far-clip disappearance across `1 m` to `800+ m` and tall/wide aspect ratios.
>   - **Single canonical publish lock, fail-closed denial & 4-file atomic commit:** All writes to an `--out-dir` acquire `<out_dir.parent>/.<out_dir.name>.multiview_qa_publish.lock` (independent of `TEMP`/`TMP`/`TMPDIR`, or an explicit shared `lock_path`) with no fallback path on denial/timeout (`OutputCommitLockDeniedError` / `OutputCommitLockTimeoutError`, `0` writes, `@@ASSEMBLY@@{"verdict": "FAIL", "report": null}`, exit `2`). Post-lock commit, rollback, and failure-report writing complete within one held lock (preserving unrecovered `.bak` files via `RollbackIncompleteError` on double failure).
> - **Safe Blind Staging:** `stage_blind_images()` creates an exclusive per-run `blind_<unique>` subdirectory under `staging_dir` and rolls back even partially written files on copy failure without touching sources, sibling files, or prior runs.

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

## Empirical Benchmark & Evaluation Scope

We keep three distinct evaluations separate so denominators and assumptions stay transparent:
1. **7-Category Asset Showcase:** 7 completed/boundary showcase assets (`medieval_knight`, `triceratops`, `slr_camera`, `fictional_laptop`, `wooden_armchair`, `battle_axe`, `shiba_inu`). Actual Tripo3D credits billed for the 3 new `v0.5.0` assets totaled **180 credits** (60 credits each, Attempt 1 pass).
2. **Condition A–E Comparative Study (14 Stage Snapshots from 4 Subjects):** Uses **14 recorded stage snapshots** (8 defective + 6 clean) from 4 subjects (`wooden_armchair`, `battle_axe`, `shiba_inu`, `fictional_laptop`). Under Condition E (which includes explicit human `HUMAN_APPROVED` decisions), all 8 defective and 6 clean snapshots matched the recorded ground truth (`F1 = 1.000`). The simulated credit aggregate per clean-passing stage dropped **40%** from Condition A (`100.0` credits = `600 ÷ 6`) to Condition E (`60.0` credits = `360 ÷ 6`). Because multiple stages from the same subjects are included and Conditions A–D are counterfactual replays over recorded stages, actual billed cost per finished asset and detection rates on unseen subjects require separate future validation.
3. **Synthetic Fault-Injection Test (`multiview-qa benchmark-synthetic`):** Offline procedural test over 7 controlled meshes (2 clean + 5 defect-injected) verifying quantitative mesh QA (`F1 = 1.000`, zero API cost).

Full dataset, formulas, and reproduction command: [benchmarks/BENCHMARK_REPORT.md](benchmarks/BENCHMARK_REPORT.md) · [benchmarks/empirical_ablation_v05.json](benchmarks/empirical_ablation_v05.json).

### Condition A–E Comparative Replay (14 Recorded Stage Snapshots from 4 Subjects)

| Condition | Gate Configuration | Defect Detection (TPR) | Defect Leak (FNR) | False Reject (FPR) | F1 Score | Simulated Credits / Clean Stage |
| :--- | :--- | :-: | :-: | :-: | :-: | :-: |
| **A** | No QA *(counterfactual replay)* | `0.0%` (0/8) | `100.0%` (8/8) | `0.0%` (0/6) | `0.000` | `100.0` (`600÷6`) |
| **B** | 1-Agent Blind Critic *(Agent B alone, replay)* | `50.0%` (4/8) | `50.0%` (4/8) | `0.0%` (0/6) | `0.667` | `90.0` (`540÷6`) |
| **C** | 3-Agent Unanimous Blind Panel *(replay)* | `87.5%` (7/8) | `12.5%` (1/8) | `16.7%` (1/6) | `0.875` | `60.0` (`300÷5`) |
| **D** | Quantitative QA + 3-Agent Blind *(replay)* | `87.5%` (7/8) | `12.5%` (1/8) | `16.7%` (1/6) | `0.875` | `60.0` (`300÷5`) |
| **E** | **Full Pipeline** *(Quant + 3-Agent + 3+1 Ref + Direct FBX/GLB & Texture QA + `HUMAN_APPROVED`)* | **`100.0%`** (8/8) | **`0.0%`** (0/8) | **`0.0%`** (0/6) | **`1.000`** | **`60.0`** (`360÷6`) |

### 7-Category Asset Results

| Asset | Category / Style | Phase 2 (Multi-View Gate) | Phase 3 (Tripo3D v3.1 + 3+1 Gate) | Blender Post-Process & Final Output | Outcome |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **1. Medieval Heavy Knight** | `humanoid` · Stylized PBR | **PASS (R3)** · Geo `9.18/10` · `3/3 OK` | **PASS (A1 — 4/4)** · Ref `9.06/10` · IoU `0.920–0.946` | Welded `76,318 → 7,342` · `29,997` tris · `1.85m` · 18-bone rig | **PASS** |
| **2. Triceratops** | `dinosaur` · Museum VFX | **R3 Escalated → Fix → PASS** · Geo `9.38/10` | **PASS (A1 — 4/4)** · Ref `9.28/10` · IoU `0.935–0.964` | Welded `51,202 → 4` · `29,999` tris · `7.50m` · 21-bone rig | **PASS** *(Human-in-the-Loop)* |
| **3. Classic 35mm SLR Camera** | `hard_surface` · Product | **R3 Escalated → `HUMAN_APPROVED`** · Geo `9.22/10` | **Ref PASS / Blind `2/3 OK`** · IoU `0.940–0.959` | Welded `94,048 → 11,379` · Ortho dial bake · `44,813` tris | **Hybrid `HUMAN_APPROVED`** |
| **4. Fictional 14" Laptop** | `difficult_hinged` · Product | **PASS** · `3/3 OK` | **Escalated (3/3 Failed)** · Thin-plate occlusion | Gate halted auto-progression; Blender rebuild (`8,016` tris) | **Honest Boundary Case** |
| **5. Mid-Century Oak Armchair** | `furniture` · Photoreal PBR | **R1 Caught (`0/3`) → R2 PASS** · Quant `PASS` (`1.000`) | **PASS (A1 — 4/4)** · Ref **`9.30/10`** · 9/9 slats separated | Welded `89,858 → 1,991` · `19,992` tris · Direct FBX/GLB & 7-map PBR `PASS` · LOD0–3 + `UCX` | **PASS** |
| **6. Viking Bearded Battle Axe** | `weapon` · Realistic PBR | **R1 & R2 Caught (`1/3`) → R3 `HUMAN_APPROVED`** · Quant `PASS` | **PASS (A1 — 4/4)** · Ref **`9.00/10`** · IoU `0.926–0.944` | Welded `33,316 → 468` · `15,000` tris · Direct FBX/GLB & 7-map PBR `PASS` · LOD0–3 + `compare PASS` | **PASS** *(P2 `HUMAN_APPROVED`)* |
| **7. Red Shiba Inu** | `quadruped` · Realistic PBR | **R1–R3 Caught (Quant `0.862`) → Left Fix → Quant `0.995`** | **PASS (A1 — 4/4)** · Ref **`8.90/10`** · 4×5-pad paws | Welded `49,024 → 24` · `28,000` tris · **21-bone quadruped rig (`-0.74%` vol Δ)** · LOD0–3 + `UCX` | **PASS** *(P2 `HUMAN_APPROVED`)* |

### Showcase Highlights (v0.5.0 Direct FBX / GLB / PBR Verification & Auto-Rigging)

| Oak Armchair (FBX vs. GLB vs. PBR) | Battle Axe (FBX vs. GLB vs. PBR) | Shiba Inu (21-Bone Quadruped Rest vs. Action) |
| :---: | :---: | :---: |
| ![Armchair Comparison](showcase/wooden_armchair/material_comparison.jpg) | ![Axe Comparison](showcase/battle_axe/material_comparison.jpg) | ![Shiba Pose](showcase/shiba_inu/pose_compare_sheet.jpg) |

| Triceratops (Final 2K PBR) | Vintage 35mm SLR (Projected Dials) | Fictional Laptop (Post-Escalation Rebuild) |
| :---: | :---: | :---: |
| ![Triceratops PBR](showcase/triceratops/pbr_4view_sheet.jpg) | ![SLR PBR](showcase/slr_camera/pbr_4view_sheet.jpg) | ![Laptop PBR](showcase/fictional_laptop/pbr_4view_sheet.jpg) |

---

## Hard-Won Engineering Notes

- **glTF 2.0 UV Seam Splitting vs. True Non-Manifold Holes:** `multiview-qa inspect` separates spatial-welded geometric manifoldness (`non_manifold_edges`) from GPU/glTF UV-seam vertex splits (`raw_split_edges`) so valid glTF exports don't trigger false manifold failures.
- **Exact UV Occupancy Masking:** Never derive UV padding masks from baked alpha alone—ray misses leave gaps. `blender_postprocess_template.py` rasterizes the low-poly UV triangles directly to measure exact `uv_coverage_ratio`, `uv_overlap_ratio`, and `bake_miss_ratio`.
- **Direct FBX Albedo Linkage & Safe UV Gutter Fill (Dogfooding Fixes):** Blender's FBX exporter drops `Base Color` linkage if an AO `ShaderNodeMix` node sits between `TexImage` and `Principled BSDF`; linking Albedo directly guarantees full-color FBX direct re-imports. Filling unreached UV gutters after 16-pass dilation prevents mipmap black bleed and eliminates false near-black failures in `check-textures`.

---

## Repository Structure

```text
multiview-tripo-qa-pipeline/
├── pyproject.toml                         # Package & `multiview-qa` CLI entry point
├── src/multiview_qa/
│   ├── cli.py                             # inspect / check-views / check-textures / compare / risk / plan-parts / report / benchmark-synthetic
│   ├── config.py                          # importlib.resources preset loader
│   ├── part_split.py                      # Part-split planner
│   ├── risk.py                            # Pre-generation failure risk classifier
│   ├── presets/                           # Packaged 16 YAML QA presets + 2 part_split manifests
│   ├── benchmarks/                        # Packaged synthetic fault-injection benchmark
│   ├── providers/                         # Pluggable MeshProvider registry + packaged tripo_runner.py
│   ├── qa/                                # multiview, mesh, compare, texture, gate, consensus, multi_model
│   ├── blender/                           # Blender 5.2+ bmesh + BVHTree deep inspector
│   └── reports/                           # Standalone HTML QA dashboard generator
├── scripts/                               # Standalone Blender post-process/rig/assemble & compat CLI wrappers
├── agents/                                # Independent read-only QA Critic prompts
├── skill/nanobanana-tripo-fbx/            # End-to-end Antigravity orchestration skill
├── examples/                              # API-key-free sample views + watertight sample GLB
├── tests/                                 # Automated test suite (pytest & unittest)
├── showcase/                              # 7-category empirical visual evidence
├── benchmarks/                            # Synthetic fault benchmark + v0.5.0 Condition A-E ablation data & report
├── CHANGELOG.md / ROADMAP.md / CONTRIBUTING.md / SECURITY.md
└── LICENSE (MIT)
```

See [ROADMAP.md](ROADMAP.md) for upcoming milestones (`v0.6.0`–`v1.0.0`). Released under the [MIT License](LICENSE).
