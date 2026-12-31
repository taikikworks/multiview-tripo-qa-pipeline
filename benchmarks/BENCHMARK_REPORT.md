# Empirical 7-Asset Benchmark & Condition A–E Ablation Report (`v0.5.0` / `v0.5.1`)

This report separates three distinct evaluations so denominators, human approvals, and actual vs. simulated credit figures remain explicit:
1. **7-Category Asset Showcase:** 7 published subjects (`medieval_knight`, `triceratops`, `slr_camera`, `fictional_laptop`, `wooden_armchair`, `battle_axe`, `shiba_inu`). Actual Tripo3D credits billed during the `v0.5.0` live run across the 3 new subjects totaled **180 credits** (`60` credits each, Attempt 1 pass).
2. **Condition A–E Comparative Study (`benchmarks/empirical_ablation_v05.json`):** Uses **14 recorded stage snapshots** (8 ground-truth defective + 6 clean) from **4 subjects** (`wooden_armchair`, `battle_axe`, `shiba_inu`, `fictional_laptop`). Under Condition E (which includes explicit `HUMAN_APPROVED` human escalations), all 8 defective and 6 clean snapshots matched the recorded ground truth (`F1 = 1.000`). The simulated credit aggregate per clean-passing stage fell **40%** from Condition A (`100.0` credits = `600 ÷ 6`) to Condition E (`60.0` credits = `360 ÷ 6`). Because multiple stages from the same subjects are included and Conditions A–D represent counterfactual replays over recorded stages, actual per-finished-asset billed cost and unseen-subject generalization require separate future benchmarks.
3. **Zero-API Synthetic Fault-Injection Test (`multiview-qa benchmark-synthetic`):** 7 procedurally generated meshes (2 clean + 5 defect-injected) verifying quantitative mesh QA (`F1 = 1.000`).

### Reproducing the Condition A–E Aggregation from Raw Data

The raw `v0.5.0` dataset (`benchmarks/empirical_ablation_v05.json`) is preserved unchanged. Reproduce the exact table at any time via:

```bash
python -c "import json; from pathlib import Path; from multiview_qa.qa.consensus import evaluate_ablation_experiment; d=json.loads(Path('benchmarks/empirical_ablation_v05.json').read_text(encoding='utf-8')); print(json.dumps(evaluate_ablation_experiment(d['ablation_records']), indent=2))"
```

---

## 1. End-to-End 7-Asset Benchmark Summary

| # | Asset | Category | Pre-Flight Risk | Phase 2 (Multi-View Gate) | Phase 3 (Tripo3D v3.1 + 3+1) | Phase 5 (Blender 5.2+ Game-Ready Output) | Outcome |
| :-: | :--- | :--- | :---: | :--- | :--- | :--- | :--- |
| 1 | **Medieval Heavy Knight** | `humanoid` | `LOW_MEDIUM` (`0.35`) | **PASS (R3)** · Geo `9.18/10` · `3/3 OK` | **PASS (A1 — 4/4)** · Ref `9.06/10` · IoU `0.920–0.946` | Welded `76,318 → 7,342` · `29,997` tris · `1.85m` · 18-bone rig | **PASS** |
| 2 | **Triceratops** | `dinosaur` | `MEDIUM` (`0.50`) | **R3 Escalated → Human Fix → PASS** · Geo `9.38/10` | **PASS (A1 — 4/4)** · Ref `9.28/10` · IoU `0.935–0.964` | Welded `51,202 → 4` · `29,999` tris · `7.50m` · 21-bone rig | **PASS** *(Human-in-the-Loop)* |
| 3 | **Classic 35mm SLR Camera** | `hard_surface` | `HIGH` (`0.75`) | **R3 Escalated → `HUMAN_APPROVED`** · Geo `9.22/10` | **Ref PASS / Blind `2/3 OK`** · IoU `0.940–0.959` | Welded `94,048 → 11,379` · Ortho dial bake · `44,813` tris | **`HUMAN_APPROVED`** *(Hybrid)* |
| 4 | **Fictional 14" Laptop** | `difficult_hinged` | `EXTREME` (`0.95`) | **PASS** · `3/3 OK` | **ESCALATED (3/3 Failed)** · Clamshell occlusion | Gate halted auto-progression; Blender rebuild (`8,016` tris) | **ESCALATED** *(Boundary Case)* |
| 5 | **Mid-Century Oak Armchair** *(v0.5.0)* | `furniture` | `MEDIUM_HIGH` (`0.58`) | **R1 Caught (`0/3`) → R2 PASS** · Quant `PASS` (`IoU 1.000`) · `3/3 OK` | **PASS (A1 — 4/4)** · Ref **`9.30/10`** · Sym IoU `0.997–0.999` · `60` cr | Welded `89,858 → 1,991` (66 pinholes) · `19,992` tris · `0.78m` · Direct FBX/GLB `PASS` · 7-map PBR + ORM `PASS` · LOD0–3 (`1.0→0.970`) · `UCX` `362` tris | **PASS** |
| 6 | **Viking Bearded Battle Axe** *(v0.5.0)* | `weapon` | `MEDIUM` (`0.50`) | **R1 & R2 Caught (`1/3`) → R3 `HUMAN_APPROVED`** · Quant `PASS` (`IoU 0.975`) | **PASS (A1 — 4/4)** · Ref **`9.00/10`** · 4-view IoU `0.926–0.944` · `60` cr | Welded `33,316 → 468` (6 pinholes) · `15,000` tris · `0.72m` · Direct FBX/GLB `PASS` · 7-map PBR + ORM `PASS` · LOD0–3 (`1.0→0.931`) · `compare PASS` (`p95 1.29%`) · `UCX` `622` tris | **PASS** *(P2 `HUMAN_APPROVED`)* |
| 7 | **Red Shiba Inu** *(v0.5.0)* | `quadruped` | `LOW_MEDIUM` (`0.35`) | **R1–R3 Caught (Quant `FAIL 0.862`) → Left Fix → Quant `PASS` (`0.995`) + `HUMAN_APPROVED`** | **PASS (A1 — 4/4)** · Ref **`8.90/10`** · Sym IoU `0.993–0.994` · 4×5-pad paws · `60` cr | Welded `49,024 → 24` (**99.95%**) · `28,000` tris · `0.45m` · **21-bone quadruped rig (`0` unassigned verts, `-0.74%` vol Δ)** · Direct FBX/GLB `PASS` · 7-map PBR + ORM `PASS` · LOD0–3 (`1.0→0.963`) · `UCX` `648` tris | **PASS** *(P2 `HUMAN_APPROVED`)* |

**Key v0.5.0 Result:** All **3/3** new assets cleared **Tripo3D v3.1 on Attempt 1** (`4/4` unanimous pass) with **0 wasted retries** (`180` total Tripo3D credits across all 3 assets) because Phase 2 caught and eliminated every major 3D contradiction *before* billing.

---

## 2. Controlled Comparative Study (Conditions A–E — 14 Stage Snapshots from 4 Subjects)

Computed directly by `multiview_qa.qa.consensus.evaluate_ablation_experiment()` over **14 recorded stage snapshots** (8 ground-truth defective + 6 clean) from 4 subjects (`wooden_armchair`, `battle_axe`, `shiba_inu`, `fictional_laptop`) stored in [`empirical_ablation_v05.json`](empirical_ablation_v05.json). **Note:** Credits in Conditions A–D are counterfactual replay sums across the 14 snapshots (`600`, `540`, `300`, `300`) and Condition E totals `360` across the 14 snapshots (including `180` across the 3 failed laptop attempts + `180` actually paid for the 3 new `v0.5.0` assets):

| Condition | Gate Configuration | TP | FN (Leaks) | FP | TN | Defect Detection (TPR) | Defect Leak Rate (FNR) | False Reject (FPR) | F1 Score | Simulated Credits / Clean Stage |
| :--- | :--- | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: |
| **A** | No QA *(counterfactual replay)* | 0 | 8 | 0 | 6 | `0.0%` | `100.0%` | `0.0%` | `0.000` | `100.0` (`600÷6`) |
| **B** | 1-Agent Blind Critic *(Agent B alone, replay)* | 4 | 4 | 0 | 6 | `50.0%` | `50.0%` | `0.0%` | `0.667` | `90.0` (`540÷6`) |
| **C** | 3-Agent Unanimous Blind Panel *(replay)* | 7 | 1 | 1 | 5 | `87.5%` | `12.5%` | `16.7%` | `0.875` | **`60.0`** (`300÷5`) |
| **D** | Quantitative QA (`multiview_qa`) + 3-Agent Blind *(replay)* | 7 | 1 | 1 | 5 | `87.5%` | `12.5%` | `16.7%` | `0.875` | **`60.0`** (`300÷5`) |
| **E** | **Full Pipeline** *(Quant + 3-Agent + 3+1 Ref + Direct FBX/GLB & Texture QA + `HUMAN_APPROVED` Escalation)* | **8** | **0** | **0** | **6** | **`100.0%`** | **`0.0%`** | **`0.0%`** | **`1.000`** | **`60.0`** (`360÷6`) |

### Concrete Defects Caught Only by Stronger Gates

1. **Why 3-Agent Beats 1-Agent (Condition B → C: Defect Detection `50.0% → 87.5%`):**
   - On **`battle_axe` Round 1**, Blind Agent B voted **`OK` (false pass)** while Agents A & C independently caught that mirroring `01_front` to `03_back` reversed the 3D physical leather grip helix (`\` vs `/`).
   - On **`battle_axe` Round 2**, Blind Agent B again voted **`OK`** while Agents A & C caught that the `02_left` blade edge was ~15% oversized vertically.
   - On **`shiba_inu` Round 1**, Blind Agent B voted **`OK`** while Agents A & C caught a 1.2-ear-height tail elevation contradiction between the front/back views and the side profile.
   - In all three cases, a single-agent gate would have paid Tripo3D credits on geometrically contradictory inputs; the 3-agent panel blocked 100% of them and cut Tripo3D credits per clean pass from **`90.0 → 60.0`** (**-33% cost** vs 1-Agent, **-40% cost** vs No QA).

2. **Why Quantitative QA Complements Visual Critics (Condition C → D):**
   - On **`shiba_inu` Round 3**, rebuilding `04_right` to strict 0° without updating `02_left` immediately triggered a deterministic `multiview-qa check-views` **`FAIL` (`mirror_iou = 0.8621 < 0.92`)**. Rebuilding `02_left` raised `mirror_iou` to **`0.9952` (`PASS`)** before spending a single Tripo3D credit.
   - Conversely, on **`wooden_armchair` Round 1**, quantitative QA passed (`0.0%` drift, `1.000` mirror IoU) because the views were symmetric—yet all 3 blind critics caught a far-side 3rd leg stub and front/back perspective ground mismatch. **Neither quantitative checks nor visual critics alone suffice; both are required.**

3. **Why Direct FBX/GLB Re-Import & Texture QA Matter (Condition D → E: `87.5% → 100.0%`):**
   - During live dogfooding of `wooden_armchair` Phase 5, **direct FBX re-import** (`Preview/fbx_direct_import.png`) exposed a **white untextured FBX** even though external PBR reconstruction looked fine: Blender's FBX exporter silently dropped `Base Color` linkage whenever a `ShaderNodeMix` (AO multiply) sat between `TexImage` and `Principled BSDF`.
   - Simultaneously, `multiview-qa check-textures` flagged `T_WoodenArmchair_Albedo.png` (`37.6% near_black_ratio`) because UV gutter pixels outside the 16-pass dilation radius remained pure `(0, 0, 0)`.
   - Fixing both bugs in `scripts/blender_postprocess_template.py` (linking Albedo directly to `Principled BSDF -> Base Color` and filling unreached UV gutters with safe mean/flat-normal values) resolved FBX direct re-import (`texture_nodes: 2 → 3`, full color parity across FBX/GLB/External PBR) and turned `check-textures` to **`PASS` (0 failures, 0 warnings)** on all 3 new assets.

4. **Why Explicit `HUMAN_APPROVED` Separation Matters (Condition C/D `FPR 16.7%` → Condition E `FPR 0.0%`):**
   - On **`battle_axe` Round 3**, only a 2–3% cosmetic top-tip variance remained (`Quant PASS`, `mirror_iou = 0.9749`). Strict automatic `3/3` rejection caused a false reject (`FPR = 16.7%`), whereas structured `ESCALATED → HUMAN_APPROVED` let a human approve progression with an explicit audit record—yielding a **`9.00/10`** Tripo3D Attempt 1 asset.

5. **Note on Condition F (Heterogeneous Cross-Vendor Panels):**
   - `src/multiview_qa/qa/multi_model.py` implements unified Gemini + OpenAI + Anthropic adapters wired into `evaluate_cross_model_panel()`. Live Condition F testing requires all three vendor API keys and is left ready for multi-vendor community benchmarks.

---

## 3. Visual Evidence — New v0.5.0 Categories

### Mid-Century Oak Armchair (`furniture` — 9/9 Backrest Slats Separated, Direct FBX/GLB/PBR Parity)
| Phase 2 Multi-View | Tripo3D v3.1 8-View QA (`9.30/10`) | Direct FBX vs. Direct GLB vs. External PBR |
| :---: | :---: | :---: |
| ![Armchair Views](../showcase/wooden_armchair/multiview_sheet.jpg) | ![Armchair Tripo](../showcase/wooden_armchair/tripo_qa_sheet.jpg) | ![Armchair Comparison](../showcase/wooden_armchair/material_comparison.jpg) |

### Viking Bearded Battle Axe (`weapon` — Exact 15k Tris, LOD0–LOD3 + `compare PASS`)
| Phase 2 Multi-View | Tripo3D v3.1 8-View QA (`9.00/10`) | Direct FBX vs. Direct GLB vs. External PBR |
| :---: | :---: | :---: |
| ![Axe Views](../showcase/battle_axe/multiview_sheet.jpg) | ![Axe Tripo](../showcase/battle_axe/tripo_qa_sheet.jpg) | ![Axe Comparison](../showcase/battle_axe/material_comparison.jpg) |

### Red Shiba Inu (`quadruped` — 21-Bone Auto-Rigged FBX, `-0.74%` Pose Volume Delta)
| Phase 2 Multi-View | Tripo3D v3.1 8-View QA (`8.90/10`) | Direct FBX vs. GLB vs. PBR | 21-Bone Quadruped Rest vs. Action Pose |
| :---: | :---: | :---: | :---: |
| ![Shiba Views](../showcase/shiba_inu/multiview_sheet.jpg) | ![Shiba Tripo](../showcase/shiba_inu/tripo_qa_sheet.jpg) | ![Shiba Comparison](../showcase/shiba_inu/material_comparison.jpg) | ![Shiba Pose](../showcase/shiba_inu/pose_compare_sheet.jpg) |

---

## 4. Honest Engineering Observation on LOD Surface Deviation

Running `multiview-qa compare` between `LOD0` and `LOD1` (50% decimation) across the 3 new assets surfaced a useful metric nuance:
- **Silhouette preservation (`min_iou`)** stayed above **`0.992`** on all 3 assets (`battle_axe`: `0.9957`, `shiba_inu`: `0.9963`, `wooden_armchair`: `0.9924`).
- **Vertex-to-vertex p95 distance** passed on `battle_axe` (`1.29% <= 1.50%`), while `shiba_inu` (`2.18%`) and `wooden_armchair` (`2.38%`) exceeded the strict `1.50%` default solely due to wider vertex spacing on smooth decimated surfaces rather than visual silhouette drift. When comparing decimated LODs with large flat/smooth regions, pair silhouette IoU with point-to-surface tolerance or adjust `--max-p95-pct 2.5`.
