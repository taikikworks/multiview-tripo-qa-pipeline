# Multi-View → Tripo3D → Game-Ready FBX/GLB: Multi-Agent QA-Gated 3D Asset Pipeline

[English](README.md) | [日本語](README.ja.md)

An agent-orchestrated, **human-in-the-loop QA pipeline** for turning multi-view orthographic reference sheets into game-ready 3D assets (2K PBR 6-map atlas + Dual FBX/GLB) using **Tripo3D v3.1** and **Blender 5.2+**.

> **What this repository is (and is not):**  
> This is **not** a magic "1-click prompt-to-perfect-3D" script. AI 3D pipelines routinely suffer from cross-view proportion drift, anatomical/structural hallucinations, UV seam splits, and silent export corruption. This repository packages a **multi-agent QA gate architecture** (quantitative geometry audits + 3-agent blind verification panels + reference fidelity checks + hard retry/escalation caps), portable CLI scripts, and an **empirical 4-asset benchmark**—including an honest failure/escalation boundary case.

---

## Architecture Overview

Every stage is guarded by **independent, read-only Critic subagents** and hard escalation limits so broken geometry never silently propagates into rigging or game engines.

```mermaid
flowchart TD
    A["Phase 1: Orthographic Multi-View Generation<br/>(4-View or 6-View + 0 deg CAD Proportion Guide)"] --> B["Phase 2 Gate (Max 3 Rounds)"]
    B --> B1["@multiview-qa-critic<br/>Python IoU / Drift / Alignment / Bg Check"]
    B --> B2["@species-id-critic x 3 (Parallel Blind Panel)<br/>Subject Recognition & Defect Audit"]
    B1 --> B3{"Geometry PASS<br/>AND 3/3 Blind OK?"}
    B2 --> B3
    B3 -- "No (Rounds 1-2)" --> A
    B3 -- "No (Round 3 Exhausted)" --> H1["Human Escalation<br/>(Proceed / Targeted Fix / Abort)"]
    B3 -- "Yes" --> C["Phase 3: Tripo3D v3.1 multiview_to_model<br/>(scripts/tripo_multiview_runner.py)"]
    C --> D["Headless 8-View QA Render<br/>(scripts/render_tripo_qa_sheet.py)"]
    D --> E["Phase 3 Gate (Max 2 Retries / 3 Total Attempts)"]
    E --> E1["@species-id-critic x 3 (Parallel Blind Panel)<br/>3D Subject Recognition & Artifact Audit"]
    E --> E2["@tripo-reference-critic x 1<br/>Tripo Render vs Approved Design Sheet"]
    E1 --> E3{"4/4 Unanimous PASS?"}
    E2 --> E3
    E3 -- "No (Attempts 1-2)" --> C
    E3 -- "No (Attempt 3 Exhausted)" --> H2["Human Escalation<br/>(Proceed / Blender Fallback / Abort)"]
    E3 -- "Yes" --> F["Phase 4-5: Blender 5.2+ Post-Processing<br/>(scripts/blender_postprocess_template.py)<br/>UV Seam Weld -> Decimate -> Cycles 2K PBR 6-Map Bake<br/>-> Optional Rigging -> FBX & GLB Export"]
    F --> G["Mandatory Empty-Scene FBX Re-Import QA<br/>(Bounds / Polycount / Weights / Cycles 4-View Visual Audit)"]
```

### Core Design Principles

1. **Blind 3-Agent Unanimous Panel (`@species-id-critic` × 3):** Critics receive **no filenames, no target labels, and no prompt history**—images are copied to anonymized `blind_01..N` staging paths before inspection. All 3 must independently identify the exact intended subject and report zero major defects.
2. **Quantitative + Visual Geometry Gate (`@multiview-qa-critic`):** Runs Python/NumPy/PIL checks (silhouette bounding-box height/depth drift, left-right mirror IoU, ground-line alignment, pure-white background contamination) before issuing `PASS` or `FAIL`.
3. **Reference Fidelity Gate (`@tripo-reference-critic`):** Directly compares 8-view Blender orthographic/perspective renders of the raw Tripo3D GLB against the approved Phase 2 design sheets to catch proportion drift, missing/fused limbs, and texture hallucinations.
4. **Hard Escalation Boundaries:** Maximum **3 rounds** in Phase 2 and **2 retries (3 total attempts)** in Phase 3. When AI hits a structural wall, the pipeline stops burning credits/tokens and returns concrete evidence to the human operator.

---

## Empirical 4-Asset Benchmark

We tested this exact architecture across four distinct categories and look styles—ranging from organic museum VFX to precision hard-surface products—to map both its strengths and its failure boundary.

| Asset | Look / Style | Phase 2 (Multi-View Gate) | Phase 3 (Tripo3D v3.1 + 3+1 Gate) | Blender Post-Process & Final Output | Outcome |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **1. Medieval Heavy Knight** | Stylized Dark-Fantasy PBR | **PASS (Round 3)**<br/>Geo `9.18/10` · Blind `3/3 OK` | **PASS (Attempt 1 — 4/4)**<br/>Ref `9.06/10` · Blind `3/3 OK`<br/>IoU `0.920–0.946` | Welded `76,318 → 7,342` non-manifold edges · `29,997` tris · `1.85m` · 18-bone rig (`0` unassigned) · 2K PBR 6 maps | **Full Pipeline Pass** |
| **2. Triceratops** | Hyper-Photorealistic Museum VFX | **Escalated R3 → Human Fix → PASS**<br/>Geo `9.38/10` · Blind `3/3 OK`<br/>*(Fixed 4-hoof → textbook 3-hoof forefeet)* | **PASS (Attempt 1 — 4/4)**<br/>Ref `9.28/10` · Blind `3/3 OK`<br/>IoU `0.935–0.964` · 14/14 epoccipitals `≤2.5°` | Welded `51,202 → 4` non-manifold edges · `29,999` tris · `7.50m` adult scale · 21-bone rig (100% rigid skull/frill lock) · 2K PBR 6 maps | **Full Pipeline Pass** *(w/ Human-in-the-Loop)* |
| **3. Classic 35mm SLR Camera** | Precision Product (Unbranded) | **Escalated R3 → Human Approved**<br/>Geo `9.22/10` (`0.22%` H-drift, Top/Bot IoU `0.9666`) · Blind `1/3 OK` *(lever arm)* | **Ref PASS / Blind `2/3 OK`**<br/>Horiz IoU `0.940–0.959` · Optical axis shift `0.08%` *(4-slot API blind on top/bottom)* | Welded `94,048 → 11,379` edges · **World-Normal ortho projection** restored top dials & baseplate · `44,813` tris · 4-bone functional rig | **Hybrid Pass** *(Tripo + Blender Ortho Projection)* |
| **4. Fictional 14" Laptop** | Industrial Photorealistic | **PASS**<br/>Blind `3/3 OK` | **Escalated (3/3 Attempts Failed)**<br/>Mode A / Mode B / 36° tilted all failed *(thin-plate clamshell occlusion)* | Gate halted auto-progression as designed; final `8,016`-tri showcase rebuilt in Blender after human escalation | **Honest Boundary Case** *(Gate Prevented Silent Failure)* |

---

### Visual Showcase

#### 1. Medieval Heavy Knight (Stylized Dark-Fantasy PBR)
*Approved 4-view sheet → Raw Tripo3D 8-view QA → Final Baked 2K PBR & Rig Pose Verification*

| Phase 2 Approved Multi-View | Phase 3 Raw Tripo3D QA Sheet |
| :---: | :---: |
| ![Knight Multi-View](showcase/medieval_knight/multiview_sheet.jpg) | ![Knight Tripo QA](showcase/medieval_knight/tripo_qa_sheet.jpg) |

| Final Re-Imported FBX (2K PBR 4-View) | 18-Bone Generic Rig Pose Verification |
| :---: | :---: |
| ![Knight Final PBR](showcase/medieval_knight/pbr_4view_sheet.jpg) | ![Knight Pose Compare](showcase/medieval_knight/pose_compare_sheet.jpg) |

---

#### 2. Triceratops (Hyper-Photorealistic Museum VFX)
*Demonstrates the blind panel catching subtle anatomical errors (4-hoof vs. paleontologically accurate 3-hoof forefeet), followed by a clean 1st-attempt Tripo3D pass (`9.28/10`) and rigid skull/frill skinning.*

| Phase 2 Approved Multi-View | Phase 3 Raw Tripo3D QA Sheet |
| :---: | :---: |
| ![Triceratops Multi-View](showcase/triceratops/multiview_sheet.jpg) | ![Triceratops Tripo QA](showcase/triceratops/tripo_qa_sheet.jpg) |

| Final Re-Imported FBX (2K PBR 4-View) | 21-Bone Quadruped Rig Pose Verification |
| :---: | :---: |
| ![Triceratops Final PBR](showcase/triceratops/pbr_4view_sheet.jpg) | ![Triceratops Pose Compare](showcase/triceratops/pose_compare_sheet.jpg) |

---

#### 3. Classic Vintage 35mm SLR Camera (Precision Hard-Surface Product)
*Tripo3D `multiview_to_model` only accepts 4 horizontal views, leaving the top plate and bottom baseplate under-detailed. During Phase 4 Cycles baking, Blender's World-Normal masks projected the approved `05_top` and `06_bottom` orthographic sheets cleanly onto the welded 2K atlas (restoring shutter speed markings `B–1000`, frame counter `12`, DOF scale, and satin baseplate).*

| Phase 2 Approved 6-View | Phase 3 Raw Tripo3D QA Sheet |
| :---: | :---: |
| ![SLR Multi-View](showcase/slr_camera/multiview_sheet.jpg) | ![SLR Tripo QA](showcase/slr_camera/tripo_qa_sheet.jpg) |

| Final Re-Imported FBX (2K PBR + Projected Dials) | 4-Bone Functional Rig (Focus Ring / Shutter) |
| :---: | :---: |
| ![SLR Final PBR](showcase/slr_camera/pbr_4view_sheet.jpg) | ![SLR Pose Compare](showcase/slr_camera/pose_compare_sheet.jpg) |

---

#### 4. Fictional 14-inch Laptop (Honest Escalation Boundary)
*Even with a passing 6-view sheet, 4-view Image-to-3D fundamentally struggles with ultra-thin hinged clamshells (either the keyboard/screen is occluded horizontally, or upright/tilted passes project bottom rubber feet onto the palmrest). After 3 failed Tripo attempts, the 3+1 gate correctly halted and escalated to the user rather than shipping distorted geometry. Final showcase below was modeled in Blender after human escalation.*

| Phase 2 Approved 6-View | Final Blender-Rebuilt PBR & Hinge Rig Verification |
| :---: | :---: |
| ![Laptop Multi-View](showcase/fictional_laptop/multiview_sheet.jpg) | ![Laptop Final PBR](showcase/fictional_laptop/pbr_4view_sheet.jpg) |

---

## Hard-Won Engineering Lessons (Tripo3D + Blender 5.2+)

These failure modes were discovered and fixed directly inside the scripts and skill instructions:

- **Tripo UV Seam Splits (50K–94K Non-Manifold Edges):** Raw Tripo3D GLBs frequently split vertices along every UV island border. Always weld with `bmesh.ops.remove_doubles(dist=1e-4)` before decimation or baking (in our Triceratops run, this reduced non-manifold edges from `51,202` down to `4`).
- **Never Apply `EdgeSplit` Before High-to-Low Cycles Baking:** Splitting normals on a low-poly hard-surface target causes divergent ray-cast gaps at 90° edges, producing white pixel speckles in baked maps. Always bake onto the **welded, continuous mesh** using MikkTSpace tangent normals.
- **Deterministic Transforms (`ob.data.transform`):** In headless Blender scripts, `bpy.ops.object.transform_apply()` can silently no-op depending on selection/active-object context. Bake rotation/scale directly into mesh vertices via `ob.data.transform(Matrix)` and reset `matrix_world = Matrix.Identity(4)`.
- **Pure-Python PNG Writing + 18-Pass UV Padding:** `bpy.data.images.save()` in headless Blender occasionally produces zero-byte or color-shifted outputs. `scripts/blender_postprocess_template.py` extracts pixel buffers via NumPy, runs an 18-pass 8-neighbor UV island dilation filter to eliminate mipmap seam bleeding, and writes deterministic PNGs using `zlib`/`struct`.
- **4-Slot Tripo Blind-Spot Recovery:** Because Tripo3D `multiview_to_model` only accepts `[front, left, back, right]`, top/bottom details (camera dials, baseplate engravings) are recovered during Phase 4 Cycles baking via Blender World-Normal (`+Z` / `-Z`) orthographic projection from the approved Phase 2 `05_top` / `06_bottom` images.

---

## Quickstart

### 1. Prerequisites

- **Python 3.10+** with packages in `requirements.txt`:
  ```bash
  pip install -r requirements.txt
  ```
- **Blender 5.2+** (tested on Blender 5.2.1; Cycles CPU or OptiX/CUDA GPU)
- **Tripo3D API Key** (set as environment variable `TRIPO_API_KEY`; see `.env.example`)
- *(Optional, for full agent orchestration)* **Antigravity** (or any agent framework supporting Markdown skills + read-only subagent prompts) with an image-generation tool (e.g., Nano Banana / Gemini Image).

### 2. Install the Agent Skill & Independent Critics (Antigravity)

Copy the skill and critic definitions into your global or workspace agent config directory:

```bash
# Skill definition
cp -r skill/nanobanana-tripo-fbx ~/.gemini/config/skills/

# Independent read-only QA Critics
cp agents/*.md ~/.gemini/config/agents/
```

*(Ensure `TRIPO_API_KEY` is exported in your environment before invoking the pipeline.)*

### 3. Standalone CLI Usage (Works Without Any Agent Framework)

Even if you only want the deterministic Tripo3D + Blender 5.2+ automation scripts, all three scripts work standalone from the terminal:

#### Step A: Submit 4-View Images to Tripo3D v3.1
Place `01_front.png`, `02_left.png`, `03_back.png`, and `04_right.png` in `./views/`:
```bash
export TRIPO_API_KEY="tsk_your_key_here"   # PowerShell: $env:TRIPO_API_KEY="tsk_your_key_here"
python scripts/tripo_multiview_runner.py \
  --input-dir ./views \
  --out-glb ./out/raw_tripo.glb \
  --geometry-quality detailed \
  --texture-quality detailed
```

#### Step B: Render the 8-View Headless QA Contact Sheet
```bash
blender -b --factory-startup --python-exit-code 1 \
  -P scripts/render_tripo_qa_sheet.py -- \
  --glb ./out/raw_tripo.glb \
  --out-dir ./out/qa_renders \
  --mode standard
```
Produces 6 orthographic views, 2 isometric 3/4 views, `tripo_qa_sheet.png`, and `tripo_qa_meta.json` (bounds, polycount, non-manifold edge count).

#### Step C: Weld, Decimate, Bake 2K PBR 6-Maps, Export FBX/GLB & Run Re-Import QA
```bash
blender -b --factory-startup --python-exit-code 1 \
  -P scripts/blender_postprocess_template.py -- \
  --glb ./out/raw_tripo.glb \
  --out-dir ./out/export \
  --name MyAsset \
  --target-height 1.85 \
  --target-tris 30000 \
  --tex-res 2048
```
Outputs:
- `MyAsset_Static.fbx` & `MyAsset.glb` (normalized to `-Y` forward, `+Z` up, `Z_min = 0.000m`)
- 2K PBR 6-map atlas (`_Albedo.png`, `_Normal.png`, `_MetallicSmoothness.png`, `_AO.png`, `_Roughness.png`, `_CoatMask.png`)
- `reimport_qa_4view.png` & `reimport_qa_report.json` generated by clearing the scene to empty and re-importing the final FBX.

---

## Honest Limitations & Cost Profile

- **Not Zero-Cost / Not Instant:** Full 3-agent blind panels + iterative image generation + Tripo3D retries consume meaningful LLM vision tokens, image-generation quota, and Tripo3D API credits. Expect **15–45 minutes per asset** including QA cycles and baking.
- **Human-in-the-Loop by Design:** Hard-surface mechanical products and strict paleontological/anatomical accuracy still benefit from human escalation calls (as shown in our Triceratops, SLR Camera, and Laptop benchmarks).
- **Thin-Plate & Hinged Mechanisms:** 4-view Image-to-3D excels at organic creatures, characters, armor, statues, and compact mechanical bodies, but struggles with thin-sheet hinged assemblies (laptops, eyeglasses, open umbrellas). For those, let the Phase 3 gate stop early and switch to procedural/CAD modeling in Blender.
- **Rigging Customization:** `scripts/blender_postprocess_template.py` handles static mesh cleanup, 2K PBR baking, and FBX/GLB re-import QA generically; character/creature skeletal rigs (18-bone knight, 21-bone quadruped, functional camera dials) are asset-specific and intended to be layered on top per asset class.

---

## Repository Structure

```text
multiview-tripo-qa-pipeline/
├── README.md                              # English documentation
├── README.ja.md                           # Japanese documentation
├── LICENSE                                # MIT License
├── .env.example                           # Environment variable template
├── requirements.txt                       # Python dependencies (requests, Pillow, numpy)
├── agents/                                # Independent read-only QA Critic prompts
│   ├── multiview-qa-critic.md             # Quantitative geometry & cross-view consistency critic
│   ├── species-id-critic.md               # Blind 3-agent subject recognition & defect critic
│   └── tripo-reference-critic.md          # Tripo3D render vs. approved design sheet critic
├── skill/
│   └── nanobanana-tripo-fbx/
│       └── SKILL.md                       # End-to-end multi-agent orchestration skill
├── scripts/                               # Standalone portable Python & Blender 5.2+ scripts
│   ├── tripo_multiview_runner.py          # Tripo3D v2 OpenAPI multiview_to_model CLI runner
│   ├── render_tripo_qa_sheet.py           # Headless Blender 8-view QA contact sheet renderer
│   └── blender_postprocess_template.py    # Weld, decimate, 2K PBR 6-map bake, FBX/GLB & re-import QA
└── showcase/                              # Lightweight visual evidence across 4 benchmark assets
    ├── medieval_knight/
    ├── triceratops/
    ├── slr_camera/
    └── fictional_laptop/
```

---

## License

Released under the [MIT License](LICENSE).
